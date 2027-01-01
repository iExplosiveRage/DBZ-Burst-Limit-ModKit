"""voice: your own voice lines for a slot.

    python -m blmodkit voice list   --mod mods\\My_Slot
    python -m blmodkit voice export --mod mods\\My_Slot --out voice_wavs
    python -m blmodkit voice set    --mod mods\\My_Slot --cue 110 --wav line.wav
    python -m blmodkit voice add    --mod mods\\My_Slot --move 0x464 --wav final_shine.wav --frame 4

`set` replaces what a voice cue says (every move that uses the cue). `add` makes a NEW cue and plays
it in one move, instead of that move's own line. Both write the US and the JP bank (--wav-jp = another
clip for JP), fit the clip to the loudness of the character's other lines and make the lip-sync keys.
The slot's other lines keep their bytes.
"""
import os
import re

import numpy as np

from . import adx
from .amk import SECOND_SET, Amk, lipgen_pcm
from .csb import Csb
from .moves import Files, find_slot, targets
from .moveset import Moveset
from .util import ID_TO_CODE, KitError, info, warn

LANGS = ("US", "JP")
MAX_SECONDS = 20


def banks(slot):
    """{'US': archive path, 'JP': ...} of the slot's voice banks that are in the mod."""
    from . import slotfile
    out = {p.split("/")[2]: p for p in slot.voice_paths() if slotfile.mod_file(slot.folder, p)}
    if not out:
        raise KitError("the slot has no voice bank of its own (vox_csb in slot.toml) - new-slot makes one")
    return out


def load_bank(data):
    return Csb(bytes(data) + bytes(64))


def cue_clips(bank, cue_row):
    """The clip rows (SOUND_ELEMENT) a cue can play: random variants = several."""
    syn = {r["synname"]: r for r in bank["SYNTH"].rows}
    el = {r["name"]: r for r in bank["SOUND_ELEMENT"].rows}
    out, todo, seen = [], [cue_row["synth"]], set()
    while todo:
        n = todo.pop(0)
        if n in seen:
            continue
        seen.add(n)
        if n in el:
            out.append(el[n])
        elif n in syn:
            todo += [x for x in (syn[n]["lnkname"] or "").split("\n") if x]
    return out


def level(x):
    """Loudness in dB of the parts that aren't silence."""
    x = np.asarray(x, np.float64)
    loud = x[np.abs(x) > 300]
    return 20 * np.log10(np.sqrt((loud ** 2).mean())) if len(loud) else None


def bank_level(bank, n=12):
    """Typical loudness of the special-move shouts (cues 110-119), else of any lines."""
    rows = [c for c in bank["CUE"].rows if 110 <= c["id"] < 120] + list(bank["CUE"].rows)
    out, seen = [], set()
    for c in rows:
        for e in cue_clips(bank, c):
            if e["name"] in seen or not e["data"] or not 4000 < e["nsmpl"] < 60000:
                continue
            seen.add(e["name"])
            _h, pcm = adx.decode(adx.aax_segments(e["data"])[0][0])
            v = level(pcm)
            if v:
                out.append(v)
            if len(out) >= n:
                return float(np.median(out))
    return float(np.median(out)) if out else None


def prepare(path, rate, ref, keep_level):
    """A WAV as the bank wants it: mono, its rate, the loudness of the other lines."""
    src, x = adx.read_wav(path)
    if len(x) / src > MAX_SECONDS:
        raise KitError("%s is %.0f s long - at most %d s for a voice line" % (path, len(x) / src, MAX_SECONDS))
    x = np.asarray(adx.resample(x, src, rate), np.float64)
    now = level(x)
    if now is None:
        raise KitError("%s is silent" % path)
    if not keep_level and ref is not None:
        x *= 10 ** ((ref - now) / 20)
    peak = np.abs(x).max()
    if peak > 31500:
        x *= 31500 / peak
    return adx.to_int16(x)


def put_clip(bank, cue, pcm, rate, code):
    """Cue `cue` plays pcm: its own clip + synth rows (made once, filled again on the next run)."""
    cues, syn, el = bank["CUE"], bank["SYNTH"], bank["SOUND_ELEMENT"]
    S = {r["synname"]: r for r in syn.rows}
    E = {r["name"]: r for r in el.rows}

    def chain(row):
        """(top synth, leaf synth, clip) of a cue with a plain top -> leaf -> clip tree."""
        top = S.get(row["synth"])
        kids = [k for k in (top["lnkname"] or "").split("\n") if k] if top else []
        if kids and kids[0] in S and S[kids[0]]["lnkname"] in E:
            return top, S[kids[0]], E[S[kids[0]]["lnkname"]]
        return None
    row = next((r for r in cues.rows if r["id"] == cue), None)
    model = chain(row) if row else None
    like = row if model else None
    for r in sorted(cues.rows, key=lambda r: abs(r["id"] - 112)):
        if model:
            break
        model, like = chain(r), r
    if not model:
        raise KitError("the voice bank has no line to take the settings from")
    top_n, leaf_n, clip_n = ("Synth/KIT_%s/%d" % (code, cue) + s for s in ("", "/line", "_wav"))
    data = adx.aax_wrap(adx.encode(pcm, rate, 500))
    if clip_n in E:
        E[clip_n].update(data=data, sfreq=rate, nsmpl=len(pcm))
    else:
        el.rows.append(el.new_row(model[2], name=clip_n, data=data, sfreq=rate, nsmpl=len(pcm)))
        syn.rows.append(syn.new_row(model[0], synname=top_n, lnkname=leaf_n + "\n"))
        syn.rows.append(syn.new_row(model[1], synname=leaf_n, lnkname=clip_n))
    if row is None:
        cues.rows.append(cues.new_row(like, name="%d_KIT_%s" % (cue, code), id=cue, synth=top_n))
    else:
        row["synth"] = top_n
    for t in (cues, syn, el, bank.top):
        t.forget_layout()


def write_line(fs, slot, cue, wav, wav_jp, keep_level, lips):
    for lang, arc in banks(slot).items():
        bank = load_bank(fs.read_path(arc))
        rate = next((r["sfreq"] for r in bank["SOUND_ELEMENT"].rows if r["data"]), 22050)
        src = wav_jp if lang == "JP" and wav_jp else wav
        pcm = prepare(src, rate, None if keep_level else bank_level(bank), keep_level)
        put_clip(bank, cue, pcm, rate, slot.code)
        fs.new[arc] = bank.serialize()
        info("  %s: cue %d = %s (%.2f s)" % (lang, cue, os.path.basename(src), len(pcm) / rate))
        if lang == "US" or "US" not in banks(slot):
            lip = (pcm, rate)
    if lips and slot.file("vox_amk"):
        a = Amk.parse(fs.read("vox_amk"))
        n, keys = lipgen_pcm([int(v) for v in lip[0]], lip[1])
        second = cue + SECOND_SET < len(a.entries) and not a.entries[cue + SECOND_SET].empty()
        for i in [cue] + ([cue + SECOND_SET] if second else []):
            a.set(i, n, keys)
        fs.put("vox_amk", a.serialize())
        info("  lip sync: %d frames, %d mouth keys" % (n, len(keys)))


# ----------------------------------------------------------------------------- commands

def run_list(mod, slot_code=None):
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    bs = banks(slot)
    lang = "US" if "US" in bs else "JP"
    bank = load_bank(fs.read_path(bs[lang]))
    used = {}
    if slot.file("m0"):
        ms = Moveset(fs.read("m0"))
        for b in ms.bsks.values():
            for s, r in b.recs.items():
                for k in r.events(3):
                    used.setdefault(k[4], set()).add(s)
    print("%s (%s): voice cues in the %s bank" % (slot.name, slot.code, lang))
    print("   cue  clips  seconds  name                               moves")
    for c in sorted(bank["CUE"].rows, key=lambda r: r["id"]):
        cl = cue_clips(bank, c)
        mv = sorted(used.get(c["id"], ()))
        print("  %4d  %5d  %7s  %-33s  %s" % (
            c["id"], len(cl), "%.2f" % (sum(e["nsmpl"] / e["sfreq"] for e in cl) / len(cl)) if cl else "-",
            c["name"][:33], " ".join("0x%x" % m for m in mv[:6]) + (" ..." if len(mv) > 6 else "")))
    print("Moves = the move records that play the cue (`moves list` names them).")


def run_export(mod, out, cue=None, lang=None, slot_code=None):
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    n = 0
    for lg, arc in banks(slot).items():
        if lang and lg != lang.upper():
            continue
        bank = load_bank(fs.read_path(arc))
        d = os.path.join(out, lg)
        for c in bank["CUE"].rows:
            if cue is not None and c["id"] != cue:
                continue
            for i, e in enumerate(cue_clips(bank, c)):
                if not e["data"]:
                    continue
                os.makedirs(d, exist_ok=True)
                h, pcm = adx.decode(adx.aax_segments(e["data"])[0][0])
                name = re.sub(r"[^A-Za-z0-9_-]+", "_", c["name"])
                adx.write_wav(os.path.join(d, "%03d_%s%s.wav" % (c["id"], name, "_%d" % (i + 1) if i else "")),
                              pcm, h["rate"])
                n += 1
    if not n:
        raise KitError("nothing to export%s" % (" for cue %d" % cue if cue is not None else ""))
    info("%d clip(s) written to %s (to listen to - they are the game's sounds, don't share them)" % (
        n, os.path.abspath(out)))


def run_set(mod, cue, wav, wav_jp=None, keep_level=False, lips=True, slot_code=None, dry_run=False):
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    bank = load_bank(fs.read_path(next(iter(banks(slot).values()))))
    if cue not in {r["id"] for r in bank["CUE"].rows}:
        raise KitError("the bank has no cue %d - see `voice list` (`voice add` makes a new one)" % cue)
    write_line(fs, slot, cue, wav, wav_jp, keep_level, lips)
    fs.save(dry_run)


def run_add(mod, moves, wav, frame=None, wav_jp=None, keep_level=False, lips=True, keep_shout=False, only=False,
            slot_code=None, dry_run=False):
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    ms = Moveset(fs.read("m0"))
    ids = targets(ms, moves, only)
    used = set()
    for arc in banks(slot).values():
        used |= {r["id"] for r in load_bank(fs.read_path(arc))["CUE"].rows}
    cue = max(used) + 1
    if cue > 999:
        raise KitError("the voice bank is full")
    write_line(fs, slot, cue, wav, wav_jp, keep_level, lips)
    for rid in ids:
        for _i, _b, r in ms.records(rid):
            ev = r.events()
            old = [k for k in ev if k[3] == 3]
            at = frame if frame is not None else old[0][0] if old else 2
            fr = ms.frames(r)
            if fr and at >= fr:
                warn("0x%x ends on frame %d - the line on frame %d won't play" % (rid, fr, at))
            if not keep_shout:
                ev = [k for k in ev if k[3] != 3]
            ev.append([at, 999, 2, 3, cue, 0, 0])
            r.set_events(ev)
            info("  0x%x: cue %d on frame %d%s" % (rid, cue, at, "" if keep_shout or not old else
                                                   " instead of %s" % ", ".join(str(k[4]) for k in old)))
    fs.put("m0", ms.to_bytes())
    fs.save(dry_run)


def run_reset(game, mod, slot_code=None, dry_run=False):
    """The base character's voice banks and lip-sync keys again."""
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    base = game.character_files(ID_TO_CODE[slot.base])
    for lang, arc in banks(slot).items():
        src = next((p for p in base["vox_csb"] if p.split("/")[2] == lang), None)
        if src:
            fs.new[arc] = game.read(src)
    if slot.file("vox_amk") and "vox_amk" in base:
        fs.put("vox_amk", game.read(base["vox_amk"]))
    info("Voice back to %s's. A move that plays an added line is silent until `moves reset`." % ID_TO_CODE[slot.base])
    fs.save(dry_run)

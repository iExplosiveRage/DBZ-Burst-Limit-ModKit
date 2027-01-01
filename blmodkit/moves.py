"""moves: look at and change a slot's moves (speed, damage, animation).

    python -m blmodkit moves list  --mod mods\\My_Slot
    python -m blmodkit moves speed --mod mods\\My_Slot --move 0x464 --startup 30
    python -m blmodkit moves speed --mod mods\\My_Slot --move 0x464 --rate 1.3
    python -m blmodkit moves damage --mod mods\\My_Slot --move 0x464 --scale 1.2
    python -m blmodkit moves animation --mod mods\\My_Slot --move 0x464 --from PIC:0x460
    python -m blmodkit moves reset --mod mods\\My_Slot

A move is named by the id `list` shows. An edit also goes to the move's air version and its
Aura Spark version (--only = just that id). The files are backed up first
(%LOCALAPPDATA%\\blmodkit\\cache\\backup\\<mod>\\<time>\\).
"""
import os
import shutil
import struct
import time

import numpy as np

from . import slotfile
from .moveset import Moveset, first_active, hit_keys, is_shot, key, ticks_to
from .util import CODE_TO_ID, ID_TO_CODE, KitError, cache_dir, info, warn

RATE_MIN, RATE_MAX = 0.1, 4.0


def parse_id(text):
    try:
        v = int(str(text).strip(), 0)
    except ValueError:
        raise KitError("move id %r - use an id from `moves list`, e.g. 0x464" % text)
    if not 0 <= v < 0x1000:
        raise KitError("move id %r is out of range" % text)
    return v


def find_slot(mod, slot_code=None):
    _, slots = slotfile.read(mod)
    slot = (slots[0] if slots else None) if not slot_code else next(
        (s for s in slots if s.code == slot_code.upper()), None)
    if slot is None:
        raise KitError("no such slot in %s" % mod)
    return slot


class Files:
    """The slot's own files, read once, written together (with a backup of the old ones)."""

    def __init__(self, mod, slot):
        self.mod, self.slot = mod, slot
        self.new = {}

    def path(self, arc):
        p = slotfile.mod_file(self.mod, arc) if arc else None
        if not p:
            raise KitError("%s is not in the mod - make the slot with new-slot first" % (arc or "the file"))
        return p

    def read_path(self, arc):
        if arc in self.new:
            return self.new[arc]
        with open(self.path(arc), "rb") as fh:
            return fh.read()

    def read(self, k):
        arc = self.slot.file(k)
        if not arc:
            raise KitError("slot.toml names no %s file, so the base character's own is used - add one (new-slot "
                           "does) before changing it" % k)
        return self.read_path(arc)

    def put(self, k, data):
        self.new[self.slot.file(k)] = data

    def save(self, dry_run=False):
        changed = {a: d for a, d in self.new.items() if d != open(self.path(a), "rb").read()}
        if dry_run or not changed:
            info("Dry run - nothing written" if dry_run else "Nothing to change")
            return
        name = os.path.basename(os.path.abspath(self.mod))
        root = cache_dir("backup", name)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        bak, n = os.path.join(root, stamp), 1
        while os.path.exists(bak):
            n += 1
            bak = os.path.join(root, "%s_%d" % (stamp, n))
        for arc in changed:
            dst = os.path.join(bak, *arc.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(self.path(arc), dst)
        for arc, data in changed.items():       # all of them first: the files belong together
            with open(self.path(arc) + ".new", "wb") as fh:
                fh.write(data)
        for arc in changed:
            os.replace(self.path(arc) + ".new", self.path(arc))
        for arc in changed:
            info("  wrote %s" % arc)
        info("  the old file(s): %s" % bak)
        self.new = {}


def targets(ms, moves, only=False):
    ids = []
    for m in moves:
        rid = parse_id(m)
        if rid not in ms.main.recs:
            raise KitError("the moveset has no move 0x%x - see `moves list` (--all shows every record)" % rid)
        for r in ([rid] if only else ms.family(rid)):
            if r not in ids:
                ids.append(r)
    return ids


# ----------------------------------------------------------------------------- list

def describe(ms, rid, shots=None):
    """Numbers of one move: dict(frames, rate, active, startup, total, hits, damage, voice, effects)."""
    r = ms.main.recs[rid]
    rk = r.keys(4)
    fr = ms.frames(r)
    act = first_active(r)
    hits = [k for k in hit_keys(r) if k[3] < len(ms.main.hits)]
    eff = [k[4] for k in r.events(4)]
    dmg = sum(ms.main.hit_damage(k[3]) for k in hits)
    for e in sorted(set(e for e in eff if is_shot(e))):
        dmg += (shots or {}).get(e, 0)
    return dict(id=rid, motion=r.motion, own=r.own_motion, frames=fr, active=act,
                startup=ticks_to(rk, act) if act is not None else None,
                total=ticks_to(rk, fr) if fr else None, hits=len(hits), damage=dmg,
                voice=sorted({k[4] for k in r.events(3)}), effects=sorted(set(eff)),
                rates=[(k[0], round(k[3], 3)) for k in rk])


def label(c):
    """How a command reads for the player."""
    s = c.path[-1] if len(c.path) == 1 else " > ".join(c.path)
    if c.slots and c.slots[0] in (0x514, 0x550, 0x551, 0x58C, 0x58D):
        s = "Ultimate (Up + B)"
    elif c.state & 0x40:
        s += " (after a dash)"
    return s + (" (Aura Spark)" if c.aura else "")


def forms_text(mask):
    return "" if not mask & 0xFF else "forms " + ",".join(str(i) for i in range(8) if mask >> i & 1)


def rows(ms, shots=None, everything=False, max_form=7):
    """[(name, describe-dict)]: the specials and Ultimates first, then ki blasts and strikes. Commands only
    a form above max_form can do are left out (unless everything)."""
    out, seen = [], set()
    for c in ms.commands():
        if not c.slots or c.slots[0] in seen or c.slots[0] not in ms.main.recs or c.btn & 0x80:
            continue
        if not everything and c.mask & 0xFF and not c.mask & ((2 << max_form) - 1):
            continue
        rid = c.slots[0]
        seen.add(rid)
        d = describe(ms, rid, shots)
        d["air"] = next((s for s in c.slots[1:] if s in ms.main.recs), None)
        special = len(c.path) == 1 and c.btn & 8 and c.dir
        d["group"] = 0 if special else 1 if len(c.path) == 1 else 2
        d["forms"] = forms_text(c.mask)
        out.append((label(c), d))
    out.sort(key=lambda x: (x[1]["group"], x[1]["id"]) if x[1]["group"] < 2 else (2, 0))
    if everything:
        for rid in sorted(ms.main.recs):
            if rid not in seen:
                d = describe(ms, rid, shots)
                d.update(air=None, group=3, forms="")
                out.append(("-", d))
    return out


def load(mod, slot_code=None):
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    try:
        ms = Moveset(fs.read("m0"))
    except (ValueError, AssertionError) as e:
        raise KitError("the moveset can't be read: %s" % e)
    return slot, fs, ms


def shot_damage(fs):
    """{effect id: damage of the shots it fires} from the slot's effect file."""
    from .movefx import shot_damages
    try:
        return shot_damages(fs.read("bsp"))
    except KitError:
        return {}


def run_list(mod, slot_code=None, everything=False, strings=False):
    slot, fs, ms = load(mod, slot_code)
    print("%s (%s): moves" % (slot.name, slot.code))
    print("  id     air    input                           start-up  total  hits  damage  voice        forms")
    for name, d in rows(ms, shot_damage(fs), everything, slot.max_form or 0):
        if d["group"] == 2 and not (strings or everything):
            continue
        t = lambda v: "-" if v is None else str(v)  # noqa: E731
        print("  0x%03x  %-5s  %-30s  %8s  %5s  %4d  %6d  %-11s  %s" % (
            d["id"], "0x%x" % d["air"] if d["air"] else "-", name[:30], t(d["startup"]), t(d["total"]), d["hits"],
            d["damage"], ",".join(map(str, d["voice"]))[:11] or "-", d["forms"]))
    print("Start-up / total: game ticks (60 per second) until the first hit or shot / until the motion ends.")
    print("Damage: every hit and shot added up, before the game's own scaling.")
    if not (strings or everything):
        print("--strings also lists the rush / smash strings, --all every record.")


# ----------------------------------------------------------------------------- speed

def scaled(rate_keys, factor, first, last):
    """The playback-rate keys with the rate x factor between the frames first and last."""
    rows = sorted((k[0], k[3]) for k in rate_keys)

    def at(f):
        v = 1.0
        for a, r in rows:
            if a <= f:
                v = r
        return v
    marks = {first: at(first)}
    marks.update({a: r for a, r in rows})
    if last is not None:
        marks.setdefault(last, at(last))
    out = []
    for a in sorted(marks):
        v = marks[a]
        if a >= first and (last is None or a < last):
            v = min(max(v * factor, min(v, RATE_MIN)), max(v, RATE_MAX))
        out.append([a, v])
    return out


def rate_rows(pairs):
    return [[f, i, 2, float(v), 0, 0, 0] for i, (f, v) in enumerate(pairs)]


def run_speed(mod, moves, rate=None, startup=None, first=0, last=None, only=False, slot_code=None, dry_run=False):
    if (rate is None) == (startup is None):
        raise KitError("give either --rate (1.2 = 20% faster) or --startup (ticks until the first hit / shot)")
    if rate is not None and not 0.1 <= rate <= 4:
        raise KitError("--rate must be between 0.1 and 4")
    if startup is not None and not 1 <= startup <= 600:
        raise KitError("--startup must be between 1 and 600")
    slot, fs, ms = load(mod, slot_code)
    for rid in targets(ms, moves, only):
        for _i, _b, r in ms.records(rid):
            old = r.keys(4)
            act = first_active(r)
            if startup is not None:
                if not act:
                    info("  0x%x: no hit or shot of its own - left as it is" % rid)
                    continue
                lo, hi = 0.05, 20.0
                for _ in range(40):
                    mid = (lo * hi) ** 0.5
                    if ticks_to(rate_rows(scaled(old, mid, 0, act)), act) > startup:
                        lo = mid
                    else:
                        hi = mid
                new = scaled(old, hi, 0, act)
            else:
                new = scaled(old, rate, first, last)
            r.set_keys(4, rate_rows(new))
            n, fr = r.keys(4), ms.frames(r)
            if act:
                got = ticks_to(n, act)
                info("  0x%x: start-up %d -> %d ticks%s" % (
                    rid, ticks_to(old, act), got, "" if not fr else ", whole move %d -> %d" % (
                        ticks_to(old, fr), ticks_to(n, fr))))
                if startup is not None and abs(got - startup) > 2:
                    warn("0x%x can't get closer to %d ticks (rates stay between %g and %g)" % (
                        rid, startup, RATE_MIN, RATE_MAX))
            elif fr:
                info("  0x%x: whole move %d -> %d ticks" % (rid, ticks_to(old, fr), ticks_to(n, fr)))
            else:
                info("  0x%x: rate changed" % rid)
            fast = [a for a, v in new if v > 2.5]
            if fast and r.keys(1):
                warn("0x%x plays faster than 2.5 frames a tick from frame %d: a hitbox that lasts 1-2 frames can be "
                     "skipped" % (rid, fast[0]))
    fs.put("m0", ms.to_bytes())
    fs.save(dry_run)


# ----------------------------------------------------------------------------- damage

def round5(v):
    return max(5, int(round(v / 5.0)) * 5)


def own_hits(b, ids):
    """Give the records `ids` hit table entries nobody else uses -> the entries they use now."""
    others = {k[3] for s, r in b.recs.items() if s not in ids for k in hit_keys(r)} | {0}
    remap = {}
    for s in ids:
        if s not in b.recs:
            continue
        for t, ks in b.recs[s].channels:
            if t != 1:
                continue
            for i, raw in enumerate(ks):
                k = key(1, raw)
                hid = k[3]
                if k[4] == 4 or hid >= len(b.hits):
                    continue
                if hid in others and hid not in remap:
                    remap[hid] = len(b.hits)
                    b.hits.append(bytearray(b.hits[hid]))
                if hid in remap:
                    ks[i] = raw[:4] + struct.pack(">I", remap[hid]) + raw[8:]
    return sorted({h for s in ids if s in b.recs for h in b.hit_ids(s)})


def run_damage(mod, moves, scale, only=False, slot_code=None, dry_run=False):
    if not 0 < scale <= 10:
        raise KitError("--scale must be between 0 and 10 (1.2 = 20% more)")
    slot, fs, ms = load(mod, slot_code)
    ids = targets(ms, moves, only)
    n = 0
    for b in ms.bsks.values():
        for h in own_hits(b, ids):
            for j in range(8):                  # a row per reaction; 0 = no damage in that case
                v = struct.unpack_from(">H", b.hits[h], 20 * j)[0]
                if v:
                    struct.pack_into(">H", b.hits[h], 20 * j, min(round5(v * scale), 30000))
                    n += 1
    from .movefx import MoveEffects
    fx = MoveEffects(fs, ms, ids)
    shots = fx.scale_damage(scale)
    if not n and not shots:
        raise KitError("these moves have no damage of their own (a cinematic's damage is in the game's code)")
    info("  %d hit value(s) and %d shot(s) x %g" % (n, shots, scale))
    if shots:
        fx.save()
    fs.put("m0", ms.to_bytes())
    fs.save(dry_run)


# ----------------------------------------------------------------------------- animation

def bind_height(skel):
    """Leg length: the waist joint above the lowest joint in the bind pose."""
    from .hits.formats import local_pose, skeleton, world_pose
    sk = skeleton(skel)
    _r, wt = world_pose(sk, *local_pose(sk, None, 0))
    waist = next(float(wt[i][1]) for i, b in enumerate(sk) if b["name"].strip().endswith("_WAIST"))
    legs = [float(wt[i][1]) for i, b in enumerate(sk) if "FOOT" in b["name"] or "TOE" in b["name"]]
    return max(waist - min(legs or [float(t[1]) for t in wt]), 0.1)


def joint(name):
    """Track name without the character: GOK_WAIST / XGOK_BODY -> WAIST / X_BODY."""
    n = name.strip()
    return "X" + n[4:] if n[:1] == "X" and n[4:5] == "_" else n[4:] if n[3:4] == "_" else n


def convert_motion(src, m, dst, scale):
    """Motion m of bank src for the tracks of bank dst (by joint name); positions x scale."""
    mo = src.motions[m]
    where = {}
    for i, n in enumerate(dst.names):
        where.setdefault(joint(n), i)
    tracks, lost = {}, []
    for t, chans in mo["tracks"].items():
        j = joint(src.names[t])
        if j not in where:
            lost.append(j)
            continue
        new = []
        for ch in chans:
            ch = dict(ch)
            if ch["type"] == 1:
                ch["vals"] = (ch["vals"].astype(np.float64) * scale).astype(">f4")
            new.append(ch)
        tracks[where[j]] = new
    return dict(frames=mo["frames"], extra=mo["extra"], tracks=tracks), lost


def moved_frames(rec, old_active, new_active, old_len, new_len):
    """Every key of a record (events, hitboxes, windows) moved so that the first hit / shot lands on
    new_active and the end stays the end."""
    def mv(f):
        if old_active and f <= old_active:
            v = f * new_active / old_active
        else:
            a, b = (old_active or 0), (new_active if old_active else 0)
            v = b + (f - a) * (new_len - b) / max(1, old_len - a)
        return int(min(max(round(v), 0), max(new_len, 1)))
    for c in rec.channels:
        c[1] = [struct.pack(">H", mv(struct.unpack_from(">H", raw, 0)[0])) + raw[2:] for raw in c[1]]


def run_animation(game, mod, moves, source, active=None, from_mod=None, keep_speed=False, only=False,
                  slot_code=None, dry_run=False):
    slot, fs, ms = load(mod, slot_code)
    if ":" not in source:
        raise KitError("--from must be CODE:move, e.g. PIC:0x460 (moves of a game character), or SELF:0x460")
    who, sid = source.split(":", 1)
    who, sid = who.strip().upper(), parse_id(sid)
    bcode = ID_TO_CODE.get(slot.base)
    if who == "SELF":
        src, sskel = ms, None
    elif who in CODE_TO_ID:
        f = game.character_files(who)
        src, sskel = Moveset(game.read(f["m0"])), game.read(f["skeleton"][(0, 0)])
    else:
        raise KitError("%s is not one of the game's characters (GOK, VGT, PIC ... or SELF)" % who)
    if sid not in src.main.recs:
        raise KitError("%s has no move 0x%x" % (who, sid))
    sr = src.main.recs[sid]
    if not sr.own_motion or sr.motion >= len(src.motions.motions) or src.motions.motions[sr.motion] is None:
        raise KitError("%s's move 0x%x uses one of the common animations - pick another move" % (who, sid))
    scale = 1.0
    if sskel is not None:
        skp = slot.costume_paths("skeleton").get((0, 0))
        own = fs.read_path(skp) if skp and slotfile.mod_file(mod, skp) else game.read(
            game.character_files(bcode)["skeleton"][(0, 0)])
        scale = bind_height(own) / bind_height(sskel)
        mo, lost = convert_motion(src.motions, sr.motion, ms.motions, scale)
        ms.motions.motions.append(mo)
        idx = len(ms.motions.motions) - 1
        info("  %s's animation %d (%d frames) added as %d%s" % (
            who, sr.motion, mo["frames"], idx, "" if abs(scale - 1) < 0.01 else ", fitted to the height x%.2f" % scale))
        if lost:
            info("  joints the slot doesn't have, left out: %s" % ", ".join(sorted(set(lost))))
    else:
        mo, idx = src.motions.motions[sr.motion], sr.motion
    sact = active if active is not None else first_active(sr)
    for rid in targets(ms, moves, only):
        for _i, _b, r in ms.records(rid):
            act, fr = first_active(r), ms.frames(r)
            new_act = sact if sact is not None else act
            if act and not new_act:
                new_act = act
            if new_act is not None and new_act >= mo["frames"]:
                raise KitError("the hit / shot would be on frame %d, after the animation's end (%d)" % (
                    new_act, mo["frames"]))
            before = ticks_to(r.keys(4), act) if act else None
            moved_frames(r, act, new_act if act else None, fr or mo["frames"], mo["frames"])
            r.head[0], r.head[1] = idx, 2
            r.head[9] = -1                      # the legs come from the animation, in the air too
            if not keep_speed:
                src_rates = [k for k in sr.keys(4)]
                r.set_keys(4, rate_rows([(k[0], k[3]) for k in src_rates]))
            now = first_active(r)
            info("  0x%x: now plays it%s" % (rid, "" if not act else " - hit / shot on frame %d, start-up %d -> %d "
                                             "ticks" % (now, before, ticks_to(r.keys(4), now))))
    data = ms.to_bytes()
    from .check import M0_LIMIT
    if len(data) > M0_LIMIT:
        raise KitError("the moveset would be %.2f MB - above %.1f MB the game can crash while loading" % (
            len(data) / 1e6, M0_LIMIT / 1e6))
    fs.put("m0", data)
    fs.save(dry_run)


# ----------------------------------------------------------------------------- reset

def run_reset(game, mod, slot_code=None, dry_run=False):
    """The base character's moveset and effect files again."""
    from .fx import restore
    slot = find_slot(mod, slot_code)
    fs = Files(mod, slot)
    fs.read("m0")
    fs.put("m0", game.read(game.character_files(ID_TO_CODE[slot.base])["m0"]))
    restore(game, fs, ID_TO_CODE[slot.base])
    info("Moves and effects back to %s's (the voice bank is kept: `voice reset`)" % ID_TO_CODE[slot.base])
    fs.save(dry_run)

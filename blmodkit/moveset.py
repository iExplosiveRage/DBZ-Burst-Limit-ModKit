"""Reading AND writing the moveset (BC<code>M0.AMB): containers, move records, motions.

The formats are described in hits/formats.py (#AMB, #AMM, #BSK, #BCM). This module adds writers, so
moves can be edited and put back: everything that isn't edited keeps its bytes' meaning and order.

A move record (#BSK) is played frame by frame on its motion. Its channels:
    type 0  cancel windows          type 1  hitboxes (hit table entry, joint, size, offset)
    type 3  travel speed            type 4  playback rate (1.0 = normal; frames per game tick)
    type 5  flags                   type 6  hand poses
    type 7  events: kind 0 common effects / commands, 1 common sounds, 2 the character's sounds
            (mode * 1000 + cue), 3 voice cue, 4 effect id (see movefx.py), 6 footsteps
Air versions of a record are at id + 0x200 in most cases (the command tree names them).
"""
import struct

import numpy as np

from .hits.formats import bcm_root

REC = ">HHIfIIIiiiIII"
KEY = 20
HIT = 0xA0


def _align(x, a=16):
    return (x + a - 1) // a * a


# ----------------------------------------------------------------------------- #AMB container

class Amb:
    """#AMB container: chunks in order, 16-byte aligned. nest = containers inside are opened too."""

    def __init__(self, d, nest=False):
        d = bytes(d)
        if d[:4] != b"#AMB":
            raise ValueError("not an #AMB container")
        self.hdr = d[:0x20]
        n, toff = struct.unpack_from(">II", d, 0x10)
        if toff != 0x20:
            raise ValueError("unexpected #AMB table offset")
        self.ents = []                  # [raw 16-byte entry, data (bytes / Amb) or None when empty]
        for i in range(n):
            raw = d[0x20 + 16 * i:0x30 + 16 * i]
            o, s = struct.unpack_from(">II", raw, 0)
            data = d[o:o + s] if s else None
            if nest and data is not None and data[:4] == b"#AMB":
                data = Amb(data)
            self.ents.append([raw, data])

    def to_bytes(self):
        n = len(self.ents)
        out = bytearray(self.hdr)
        doff = _align(0x20 + 16 * n)
        struct.pack_into(">II", out, 0x10, n, 0x20)
        struct.pack_into(">I", out, 0x18, doff)
        out += bytes(doff - len(out))
        for i, (raw, data) in enumerate(self.ents):
            if data is None:
                out[0x20 + 16 * i:0x30 + 16 * i] = raw
                continue
            b = data.to_bytes() if isinstance(data, Amb) else bytes(data)
            out += bytes(_align(len(out)) - len(out))
            t, fl = struct.unpack_from(">iI", raw, 8)
            out[0x20 + 16 * i:0x30 + 16 * i] = struct.pack(">IIiI", len(out), len(b), t, fl)
            out += b
        return bytes(out)

    def add(self, data, like):
        """A new chunk at the end with the entry flags of chunk `like` -> its index."""
        self.ents.append([bytes(self.ents[like][0]), data])
        return len(self.ents) - 1


# ----------------------------------------------------------------------------- #BSK move records

def key(t, raw):
    """One channel key -> [frame, order, kind, p0, p1, ...]."""
    fr, seq, kind = struct.unpack_from(">HBB", raw, 0)
    fmt = ">IHBBhhhh" if t == 1 else ">fIII" if t in (3, 4) else ">IIII"
    return [fr, seq, kind] + list(struct.unpack_from(fmt, raw, 4))


def key_bytes(t, k):
    fmt = ">IHBBhhhh" if t == 1 else ">fIII" if t in (3, 4) else ">IIII"
    return struct.pack(">HBB", k[0], k[1], k[2]) + struct.pack(fmt, *k[3:])


class Record:
    def __init__(self, head, channels):
        self.head = list(head)          # +0 motion, +1 bank, +5 flags, +7 / +8 pose banks, +9 air legs
        self.channels = channels        # [[type, [raw 20-byte key, ...]], ...]

    def copy(self):
        return Record(self.head, [[t, list(ks)] for t, ks in self.channels])

    @property
    def motion(self):
        return self.head[0]

    @property
    def own_motion(self):
        return self.head[1] == 2        # bank 2 = the character's motions, 0 = the common ones

    def keys(self, t):
        return [key(t, raw) for tt, ks in self.channels if tt == t for raw in ks]

    def set_keys(self, t, keys):
        """Replace every channel of type t with one channel (none when keys is empty)."""
        at = next((i for i, c in enumerate(self.channels) if c[0] == t), None)
        rest = [c for c in self.channels if c[0] != t]
        if keys:
            new = [t, [key_bytes(t, k) for k in keys]]
            if at is None:
                at = sum(1 for c in rest if c[0] < t)
            rest.insert(min(at, len(rest)), new)
        self.channels = rest

    def events(self, kind=None):
        return [k for k in self.keys(7) if kind is None or k[3] == kind]

    def set_events(self, rows):
        """rows of key(7, ...) form; sorted by frame, order numbers made again."""
        rows = sorted(rows, key=lambda k: (k[0], k[1]))
        for i, k in enumerate(rows):
            k[1] = min(i, 255)
        self.set_keys(7, rows)


class Bsk:
    def __init__(self, c):
        c = bytes(c)
        self.raw = c
        self.hdr = list(struct.unpack_from(">8I", c, 0))
        nslots, stab, nhit, htab = self.hdr[4:8]
        self.nslots = nslots
        self.recs = {}
        for s in range(nslots):
            o = struct.unpack_from(">I", c, stab + 4 * s)[0]
            if not o:
                continue
            r = list(struct.unpack_from(REC, c, o))
            chans = []
            for j in range(r[11]):
                t, n, ko = struct.unpack_from(">HHI", c, r[12] + 8 * j)
                chans.append([t, [bytes(c[ko + KEY * k:ko + KEY * (k + 1)]) for k in range(n)]])
            self.recs[s] = Record(r, chans)
        self.hits = [bytearray(c[htab + HIT * i:htab + HIT * (i + 1)]) for i in range(nhit)]

    def to_bytes(self):
        order = sorted(self.recs)
        rec_off = 0x20 + 4 * self.nslots
        tab_off = rec_off + 0x30 * len(order)
        key_off = tab_off + 8 * sum(len(self.recs[s].channels) for s in order)
        hit_off = key_off + KEY * sum(len(k) for s in order for _t, k in self.recs[s].channels)
        out = bytearray(hit_off + HIT * len(self.hits))
        h = list(self.hdr)
        h[4:8] = [self.nslots, 0x20, len(self.hits), hit_off]
        struct.pack_into(">8I", out, 0, *h)
        tpos, kpos = tab_off, key_off
        for i, s in enumerate(order):
            r = self.recs[s]
            ro = rec_off + 0x30 * i
            struct.pack_into(">I", out, 0x20 + 4 * s, ro)
            head = list(r.head)
            head[11], head[12] = len(r.channels), tpos
            struct.pack_into(REC, out, ro, *head)
            for t, keys in r.channels:
                struct.pack_into(">HHI", out, tpos, t, len(keys), kpos)
                tpos += 8
                for kb in keys:
                    out[kpos:kpos + KEY] = kb
                    kpos += KEY
        for i, hb in enumerate(self.hits):
            out[hit_off + HIT * i:hit_off + HIT * (i + 1)] = hb
        return bytes(out)

    def hit_ids(self, s):
        """Hit table entries a record's hitboxes use."""
        return sorted({k[3] for k in hit_keys(self.recs[s]) if k[3] < len(self.hits)})

    def hit_damage(self, hid):
        return struct.unpack_from(">H", self.hits[hid], 0)[0]


# ----------------------------------------------------------------------------- #AMM motion bank

class Motions:
    """The motion bank, editable. motions[i] = None or dict(frames, extra, tracks={track: [channel]}),
    channel = dict(type, times, vals, tflag)."""

    def __init__(self, c):
        c = bytes(c)
        if c[:4] != b"#AMM":
            raise ValueError("not an #AMM chunk")
        _hs, _z, _ver, nmot, mtab, ntrk, nameoff = struct.unpack_from(">7I", c, 4)
        self.names_raw = [c[nameoff + 32 * k:nameoff + 32 * k + 32] for k in range(ntrk)]
        self.names = [n.split(b"\0")[0].decode("latin1") for n in self.names_raw]
        self.motions = []
        for m in range(nmot):
            fr, extra, mo = struct.unpack_from(">HHI", c, mtab + 8 * m)
            if not mo:
                self.motions.append(None)
                continue
            tracks = {}
            for t in range(ntrk):
                nc, co = struct.unpack_from(">II", c, mo + 8 * t)
                chans = []
                for k in range(nc):
                    ty, _t2, nk, tf, to, vo = struct.unpack_from(">HHHHII", c, co + 16 * k)
                    chans.append(dict(type=ty, tflag=tf, times=np.frombuffer(c, np.uint8, nk, to),
                                      vals=np.frombuffer(c, ">i2" if ty == 0 else ">f4", 3 * nk, vo).reshape(-1, 3)))
                if chans:
                    tracks[t] = chans
            self.motions.append(dict(frames=fr, extra=extra, tracks=tracks))

    def to_bytes(self):
        nm, nt = len(self.motions), len(self.names)
        pos = 0x20 + 8 * nm
        mrec, ctab = {}, {}
        for i, m in enumerate(self.motions):
            if m is not None:
                mrec[i] = pos
                pos += 8 * nt
        for i, m in enumerate(self.motions):
            for t in sorted(m["tracks"]) if m else ():
                ctab[i, t] = pos
                pos += 16 * len(m["tracks"][t])
        times, vals = bytearray(), bytearray()
        loc = {}
        for i, m in enumerate(self.motions):
            for t in sorted(m["tracks"]) if m else ():
                for k, ch in enumerate(m["tracks"][t]):
                    loc[i, t, k] = (len(times), len(vals))
                    times += ch["times"].astype(np.uint8).tobytes()
                    times += bytes(-len(times) % 4)
                    vals += ch["vals"].astype(">i2" if ch["type"] == 0 else ">f4").tobytes()
                    vals += bytes(-len(vals) % 4)
        toff = pos
        voff = toff + len(times)
        noff = voff + len(vals)
        out = bytearray(toff)
        struct.pack_into(">4s7I", out, 0, b"#AMM", 0x20, 0, 2, nm, 0x20, nt, noff)
        for i, m in enumerate(self.motions):
            if m is None:
                continue
            struct.pack_into(">HHI", out, 0x20 + 8 * i, m["frames"], m["extra"], mrec[i])
            for t, chans in m["tracks"].items():
                struct.pack_into(">II", out, mrec[i] + 8 * t, len(chans), ctab[i, t])
                for k, ch in enumerate(chans):
                    a, b = loc[i, t, k]
                    struct.pack_into(">HHHHII", out, ctab[i, t] + 16 * k, ch["type"], 0, len(ch["times"]),
                                     ch["tflag"], toff + a, voff + b)
        return bytes(out) + bytes(times) + bytes(vals) + b"".join(self.names_raw)


# ----------------------------------------------------------------------------- the whole moveset

BTN = ((1, "X"), (2, "Y"), (4, "A"), (8, "B"), (0x10, "LB"), (0x20, "RB"), (0x40, "LT"))
DIRS = {0: "", 1: "Forward + ", 2: "Back + ", 4: "Up/Side + ", 8: "Down/Side + ", 16: "Up + ", 32: "Down + "}


class Command:
    """One record of the command tree with a name for its input."""

    def __init__(self, f, path):
        self.dir, self.btn, self.w1, self.state, self.mask = f[0], f[1], f[3], f[5], f[7]
        self.slots = [s for s in f[10:14] if s]
        self.path = path

    @property
    def aura(self):
        return bool(self.state & 0x8000)            # the version done in Aura Spark


def input_name(f):
    b = "+".join(n for v, n in BTN if f[1] & v) or "-"
    return DIRS.get(f[0], "dir%d + " % f[0]) + b


class Moveset:
    def __init__(self, data):
        self.amb = Amb(data)
        ids = [(i, e[1][:4]) for i, e in enumerate(self.amb.ents) if e[1] is not None]
        find = lambda magic: [i for i, m in ids if m == magic]  # noqa: E731
        if not find(b"#BSK") or not find(b"#AMM") or not find(b"#BCM"):
            raise ValueError("not a moveset file (BC...M0.AMB)")
        self.i_mot = find(b"#AMM")[0]
        # the first #BSK = every move; the others = changes for the transformed forms
        self.bsks = {i: Bsk(self.amb.ents[i][1]) for i in find(b"#BSK")}
        self.i_bsk = find(b"#BSK")[0]
        self.bcm = bytes(self.amb.ents[find(b"#BCM")[0]][1])
        self._motions = None

    @property
    def main(self):
        return self.bsks[self.i_bsk]

    @property
    def motions(self):
        if self._motions is None:
            self._motions = Motions(self.amb.ents[self.i_mot][1])
        return self._motions

    def frames(self, rec):
        """Length of a record's motion, or None when it plays a common motion."""
        if not rec.own_motion or rec.motion >= self.nmot:
            return None
        c = self.amb.ents[self.i_mot][1]
        return struct.unpack_from(">H", c, struct.unpack_from(">I", c, 0x14)[0] + 8 * rec.motion)[0]

    @property
    def nmot(self):
        return struct.unpack_from(">I", self.amb.ents[self.i_mot][1], 0x10)[0]

    def records(self, rid):
        """Every copy of record rid: [(chunk index, Bsk, Record)] (base + the forms' changes)."""
        return [(i, b, b.recs[rid]) for i, b in self.bsks.items() if rid in b.recs]

    def commands(self):
        """Every command of the tree, depth first: [Command]."""
        out, seen = [], set()

        def walk(r, path):
            for l in r.links:
                p = path + [input_name(l.f)]
                out.append(Command(l.f, p))
                if id(l) not in seen:
                    seen.add(id(l))
                    walk(l, p)
        walk(bcm_root(self.bcm), [])
        return out

    def family(self, rid):
        """The records that are the same move for the player: ground, air and Aura Spark versions."""
        cmds = self.commands()
        mine = [c for c in cmds if rid in c.slots]
        out = {rid}
        for c in mine:
            for o in cmds:
                if len(o.path) == len(c.path) == 1 and (o.dir, o.btn & 0x7F, o.mask) == (c.dir, c.btn & 0x7F, c.mask) \
                        and not (c.state | o.state) & 0x40:
                    out.update(o.slots)
            out.update(c.slots)
        return sorted(s for s in out if s in self.main.recs)

    def to_bytes(self):
        for i, b in self.bsks.items():
            self.amb.ents[i][1] = b.to_bytes()
        if self._motions is not None:
            self.amb.ents[self.i_mot][1] = self._motions.to_bytes()
        return self.amb.to_bytes()


# ----------------------------------------------------------------------------- timing

def is_shot(eid):
    """Effect ids that fire a projectile / beam (the others are only to look at)."""
    return eid < 4 or 350 <= eid < 450


def ticks_to(rate_keys, frame, limit=2000):
    """Game ticks (60 per second) until the motion reaches `frame`, with the playback-rate keys."""
    f, rate, n = 0.0, 1.0, 0
    rows = sorted((k[0], k[3]) for k in rate_keys)
    while f < frame and n < limit:
        for at, v in rows:
            if at <= f:
                rate = v
        f += rate
        n += 1
    return n


def hit_keys(rec):
    """The hitbox keys that can hit (class 4 only makes the rival guard: it isn't an attack)."""
    return [k for k in rec.keys(1) if k[3] != 0xFFFFFFFF and k[4] != 4]


def first_active(rec):
    """Motion frame of the first hitbox or shot, or None."""
    fr = [k[0] for k in hit_keys(rec)] + [k[0] for k in rec.events(4) if is_shot(k[4])]
    return min(fr) if fr else None

"""The effects ONE move uses: recolour them or change the damage of its shots, without touching
the other moves.

A move fires effect ids (events of channel type 7, kind 4):
    0-3, 350-449       the #AST table: shots (ki blasts, beams) with damage - 0x150-byte records
    4-299, 450-499     the #ASE table: charges, flashes, sparks - 0xB0-byte records
    300-349, 500+      common effects of the game (not the character's - can't be recoloured here)
Both tables are in BSP_<code>.AMB ([0.0] = #AST, [1.0] = #ASE). Their records name particle trees
(#AME) by (bank, index): bank 0 = group [1], 1 = the top level, 2 = group [0]; the particles name
textures of ESP<code>.NUT (or EAS) and models of <code>_MODEL.NUX by index.

Anything the move shares with another move is copied first (new effect id, new particle tree, new
texture with a handle of the slot's own block, new model), so only this move changes.
"""
import copy
import struct

import numpy as np

from . import textures as T
from .fx import COLOUR_WORDS, HueMap, ame_nodes, recolour_texture_bytes
from .moveset import Amb
from .ntxr import Nut
from .util import KitError, info, warn

AST, ASE = 0x150, 0xB0
MAX_CHUNKS = 64                 # the game keeps 64 effect pointers per side, without a check
MAX_MODELS = 16
NO_TEXTURE = 0x7F00
# #AST: (bank offset, index offset, texture-list offset or None = ESP)
AST_TREES = ((48, 54, None), (88, 94, None), (100, 106, None), (114, 122, 112), (142, 150, 140), (174, 182, 172))
AST_TEXTURES = ((68, 72), (76, 74), (244, 252), (248, 254))       # (size field: 0 = off, texture index)
PART_TEX = {0x200: 130, 0x201: 130, 0x202: 126, 0x203: 134}
PART_MODEL = 0x204, 136


def s16(d, o):
    return struct.unpack_from(">h", d, o)[0]


def u32(d, o):
    return struct.unpack_from(">I", d, o)[0]


def p16(d, o, v):
    struct.pack_into(">h", d, o, v)


def table(chunk, magic, size):
    """(header bytes, [records]) of an #AST / #ASE chunk."""
    if chunk is None or chunk[:4] != magic:
        raise KitError("the effect file has no %s table" % magic.decode())
    at = 12 if magic == b"#AST" else 8
    n, off = struct.unpack_from(">II", chunk, at)
    return bytes(chunk[:off]), [bytearray(chunk[off + size * i:off + size * (i + 1)]) for i in range(n)]


def build_table(head, recs, magic):
    h = bytearray(head)
    struct.pack_into(">I", h, 12 if magic == b"#AST" else 8, len(recs))
    return bytes(h) + b"".join(bytes(r) for r in recs)


def shot_damages(bsp):
    """{effect id: damage of the shots it fires (normal version)}."""
    _h, recs = table(Amb(bsp, nest=True).ents[0][1].ents[0][1], b"#AST", AST)
    out = {}
    for r in recs:
        if s16(r, 20) == 0:
            out[s16(r, 18)] = out.get(s16(r, 18), 0) + max(0, s16(r, 200))
    return out


def tex_file(sel):
    return "esp" if sel in (0, 1, 2, 3) else "eas" if sel in (4, 5, 7) else None


class MoveEffects:
    def __init__(self, files, ms, ids):
        self.f, self.ms, self.ids = files, ms, set(ids)
        self.bsp = Amb(files.read("bsp"), nest=True)
        g0, g1 = self.bsp.ents[0][1], self.bsp.ents[1][1]
        self.ast_head, self.ast = table(g0.ents[0][1], b"#AST", AST)
        self.ase_head, self.ase = table(g1.ents[0][1], b"#ASE", ASE)
        self.nuts, self.nux, self.dirty = {}, None, set()
        self.own_ast, self.own_ase = [], []
        self._owned = False

    # ------------------------------------------------------------------ effect ids
    def _events(self, mine):
        out = set()
        for b in self.ms.bsks.values():
            for s, r in b.recs.items():
                if (s in self.ids) == mine:
                    out |= {k[4] for k in r.events(4)}
        return out

    def own(self):
        """Make the records of these moves' effects their own (new ids where another move uses one)."""
        if self._owned:
            return
        self._owned = True
        mine, others = self._events(True), self._events(False)
        ast = {s16(r, 18) for r in self.ast if s16(r, 16) != 4} & mine
        ase = {s16(r, 106) for r in self.ase if s16(r, 106)} & mine
        used = mine | others
        for r in self.ast:
            used.add(s16(r, 18))
        for r in self.ase:
            used |= {s16(r, 106), s16(r, 108), s16(r, 110)}
        remap = {}
        todo = (ast | ase) & others
        while True:                     # a record that stops with a copied effect is copied too, so that
            more = {s16(r, 106) for r in self.ase if s16(r, 106) in ase                 # no old record changes
                    and {s16(r, 108), s16(r, 110)} & todo} - todo
            if not more:
                break
            todo |= more
        for e in sorted(todo):
            bands = ((360, 450),) if e in ast else ((4, 100), (450, 500)) if e < 100 else \
                ((100, 200),) if e < 200 else ((200, 300),) if e < 300 else ((450, 500),)
            free = next((v for a, z in bands for v in range(a, z) if v not in used), None)
            if free is None:
                raise KitError("no free effect id left for a copy of effect %d" % e)
            remap[e] = free
            used.add(free)
        for recs, mag, size, start, out in ((self.ast, ast, AST, 18, self.own_ast), (self.ase, ase, ASE, 106, self.own_ase)):
            for r in list(recs):
                e = s16(r, start)
                if e not in mag or (size == AST and s16(r, 16) == 4):
                    continue
                if e in remap:
                    r = bytearray(r)
                    recs.append(r)
                for o in ((start,) if size == AST else (106, 108, 110)):
                    if s16(r, o) in remap:
                        p16(r, o, remap[s16(r, o)])
                out.append(r)
        if remap:
            for b in self.ms.bsks.values():
                for s in self.ids & set(b.recs):
                    ev = b.recs[s].events()
                    for k in ev:
                        if k[3] == 4 and k[4] in remap:
                            k[4] = remap[k[4]]
                    b.recs[s].set_events(ev)
            info("  effects other moves use too, copied under new ids: %s" % ", ".join(
                "%d -> %d" % kv for kv in sorted(remap.items())))
        self.skipped = sorted(e for e in mine if e not in ast and e not in ase and (300 <= e < 350 or e >= 500))

    def scale_damage(self, k):
        self.own()
        n = 0
        for r in self.own_ast:
            total, per = s16(r, 200), s16(r, 202)
            if total > 0:
                hits = max(1, s16(r, 236))
                new = max(5, int(round(per * k / 5.0)) * 5)
                # usually total = per hit x hits; a few shots carry a rounded total
                tot = new * hits if total == per * hits else max(5, int(round(total * k / 5.0)) * 5)
                p16(r, 202, min(new, 30000))
                p16(r, 200, min(tot, 30000))
                n += 1
        return n

    # ------------------------------------------------------------------ particle trees
    def _get(self, bank, idx):
        e = self.bsp.ents if bank == 1 else self.bsp.ents[1 if bank == 0 else 0][1].ents if bank in (0, 2) else []
        if bank == 1 and idx < 2 or not 0 < idx < len(e):
            return None
        return e[idx]

    def _refs(self, r, size):
        """[(bank, index, where the index is, texture list)] of the trees a record shows."""
        out = []
        if size == AST:
            for bo, io, so in AST_TREES:
                if s16(r, io) > 0:
                    out.append((s16(r, bo), s16(r, io), io, s16(r, so) if so else 0))
        else:
            for io in (94, 96):
                if s16(r, io) > 0:
                    out.append((s16(r, 84), s16(r, io), io, s16(r, 82)))
            if s16(r, 162) > 0:
                out.append((s16(r, 160), s16(r, 162), 162, None))     # #ATR trail: names its own list
        return out

    def _count(self):
        g0, g1 = self.bsp.ents[0][1], self.bsp.ents[1][1]
        return sum(e[1] is not None for e in g0.ents + g1.ents + self.bsp.ents[2:])

    def _tex_refs(self, d, sel):
        """[(offset, struct format, file key, index)] of the textures a tree / trail uses."""
        out = []
        if d[:4] == b"#AME":
            f = tex_file(sel)
            for nd in ame_nodes(d, 0, len(d)):
                o = PART_TEX.get(nd["type"])
                if o and f and s16(d, nd["abs"] + o) >= 0:
                    out.append((nd["abs"] + o, ">h", f, s16(d, nd["abs"] + o)))
        elif d[:4] == b"#ATR":
            n, off = u32(d, 12), u32(d, 16)
            for i in range(n):
                f = tex_file(struct.unpack_from(">H", d, off + 0xC0 * i + 0x72)[0])
                for o in (0x54, 0x58):
                    v = u32(d, off + 0xC0 * i + o)
                    if f and v != 0xFFFFFFFF:
                        out.append((off + 0xC0 * i + o, ">I", f, v))
        return out

    def _pin_missing(self):
        """A few of the game's particles name a texture the bank doesn't have, and the game shows its
        default texture for them. Textures added at the end of the bank would fill those numbers, so
        they become a number no bank reaches."""
        sels = {}
        for recs, size in ((self.ast, AST), (self.ase, ASE)):
            for r in recs:
                for b, i, _o, t in self._refs(r, size):
                    sels.setdefault((b, i), t)
        for (b, i), sel in sels.items():
            e = self._get(b, i)
            if e is None or e[1] is None or isinstance(e[1], Amb) or e[1][:4] != b"#AME":
                continue
            d = bytearray(e[1])
            for o, fmt, k, v in self._tex_refs(e[1], sel):
                if v >= len(self._nut(k).entries):
                    struct.pack_into(fmt, d, o, NO_TEXTURE)
            e[1] = bytes(d)

    # ------------------------------------------------------------------ recolour
    def recolour(self, hue, saturation=1.0, keep_earthy=True):
        self.own()
        hmap = HueMap(hue, saturation, keep_earthy)
        own = [(r, AST) for r in self.own_ast] + [(r, ASE) for r in self.own_ase]
        if not own:
            raise KitError("these moves fire no effects of the character's own%s" % (
                " (only the game's common ones: %s)" % self.skipped if self.skipped else ""))
        mine = {id(r) for r, _ in own}
        rest = [(r, s) for rs, s in ((self.ast, AST), (self.ase, ASE)) for r in rs if id(r) not in mine]
        shared = {(b, i) for r, s in rest for b, i, _o, _t in self._refs(r, s)}
        self._pin_missing()
        # 1. trees: a copy of each one that another effect shows too
        new, done, bar = {}, {}, 0
        for r, size in own:
            for bank, idx, at, sel in self._refs(r, size):
                ent = self._get(bank, idx)
                if ent is None or ent[1] is None or isinstance(ent[1], Amb) or ent[1][:4] not in (b"#AME", b"#ATR"):
                    bar += bank in (4, 5, 7)
                    continue
                if (bank, idx) in shared:
                    if (bank, idx) not in new:
                        if self._count() >= MAX_CHUNKS:
                            warn("the effect file is full (%d): effect tree %d.%d is recoloured for the other moves "
                                 "too" % (MAX_CHUNKS, bank, idx))
                            new[bank, idx] = idx
                        else:
                            lst = self.bsp if bank == 1 else self.bsp.ents[1 if bank == 0 else 0][1]
                            new[bank, idx] = lst.add(bytes(ent[1]), idx)
                    p16(r, at, new[bank, idx])
                done.setdefault((bank, new.get((bank, idx), idx)), sel)
        # 2. textures the rest of the file uses (every tree that isn't ours, both lists to be safe)
        keep = {"esp": set(), "eas": set()}
        sels = {}
        for r, s in rest:
            for b, i, _o, t in self._refs(r, s):
                sels.setdefault((b, i), set()).add(t)
            if s == AST:
                keep["esp"] |= {s16(r, o) for z, o in AST_TEXTURES if struct.unpack_from(">f", r, z)[0]}
        keep_models = set()
        for bank, lst in ((0, self.bsp.ents[1][1].ents), (1, self.bsp.ents), (2, self.bsp.ents[0][1].ents)):
            for i, e in enumerate(lst):
                if (bank, i) in done or e[1] is None or isinstance(e[1], Amb):
                    continue
                for sel in sels.get((bank, i), {0, 4}):
                    for _o, _f, k, v in self._tex_refs(e[1], sel):
                        keep[k].add(v)
                if e[1][:4] == b"#AME":
                    keep_models |= {u32(e[1], n["abs"] + 136) for n in ame_nodes(e[1], 0, len(e[1])) if n["type"] == 0x204}
        tex, models = {}, {}
        words = 0

        def texture(k, i):
            if (k, i) not in tex:
                tex[k, i] = self._texture(k, i, hmap, i in keep[k])
            return tex[k, i]
        for (bank, idx), sel in done.items():
            ent = self._get(bank, idx)
            d = bytearray(ent[1])
            for o, fmt, k, v in self._tex_refs(bytes(d), sel):
                struct.pack_into(fmt, d, o, texture(k, v))
            if d[:4] == b"#AME":
                for nd in ame_nodes(bytes(d), 0, len(d)):
                    for o in COLOUR_WORDS.get(nd["type"], ()):
                        if o + 4 <= nd["size"]:
                            a = nd["abs"] + o
                            c = hmap(np.array([d[a], d[a + 1], d[a + 2]]))
                            if [int(x) for x in c] != list(d[a:a + 3]):
                                words += 1
                                d[a:a + 3] = bytes(int(x) for x in c)
                    if nd["type"] == PART_MODEL[0]:
                        a = nd["abs"] + PART_MODEL[1]
                        m = u32(d, a)
                        if m not in models:
                            models[m] = self._model(m, hmap, m in keep_models)
                        struct.pack_into(">I", d, a, models[m])
            ent[1] = bytes(d)
        for r in self.own_ast:
            for z, o in AST_TEXTURES:
                if struct.unpack_from(">f", r, z)[0]:
                    p16(r, o, texture("esp", s16(r, o)))
        info("  %d effect(s), %d particle tree(s), %d colour(s), %d texture(s), %d model(s) recoloured" % (
            len(own), len(done), words, len(tex), len(models)))
        if bar:
            info("  the aura part (BAR file) is shared by every move - left as it is")
        if self.skipped:
            info("  common effects of the game, left as they are: %s" % ", ".join(map(str, self.skipped)))

    def _handles(self):
        """Every texture handle the slot's files use now."""
        from .fixtex import slot_texture_files
        out = set()
        for arc, _f in slot_texture_files(self.f.mod, self.f.slot):
            out |= {g for g, _o, _d in T.scan_gidx(self.f.read_path(arc))}
        return out

    def _handle(self):
        if not hasattr(self, "_used"):
            self._used = self._handles()
        first, end = T.handle_block(self.f.slot.code)
        v = next((g for g in range(first, end) if g not in self._used), None)
        if v is None:
            raise KitError("the slot's texture handles are used up")
        self._used.add(v)
        return v

    def _nut(self, k):
        if k not in self.nuts:
            self.nuts[k] = Nut(self.f.read(k))
        return self.nuts[k]

    def _texture(self, k, i, hmap, shared):
        nut = self._nut(k)
        if not 0 <= i < len(nut.entries):
            return i
        e = nut.entries[i]
        if shared:
            e = copy.deepcopy(e)
            e.gidx = self._handle()
            nut.entries.append(e)
            i = len(nut.entries) - 1
        e.raw[e.header_size:] = recolour_texture_bytes(e.fmt, e.width, e.height, e.mips, e.data, hmap)
        self.dirty.add(k)
        return i

    def _model(self, m, hmap, shared):
        from . import nux
        if self.nux is None:
            self.nux = nux.parse(self.f.read("fx_model"))
            self._mtex = {}
        f = self.nux
        if not 0 <= m < len(f.models):
            return m
        if shared:
            if len(f.models) >= MAX_MODELS:
                warn("the effect models are full (%d): model %d keeps its colour" % (MAX_MODELS, m))
                return m
            f.models.append((len(f.models), copy.deepcopy(f.models[m][1])))
            m = len(f.models) - 1
        nd = f.models[m][1]
        mats = {id(x): x for p in nd.polygons for x in p.materials}
        outside = {tt[0] for i, n in f.models if n is not nd for p in n.polygons for x in p.materials for tt in x.textures}
        for x in mats.values():
            for j, tt in enumerate(x.textures):
                g = tt[0]
                if g not in self._mtex:
                    t = next((t for t in f.textures if t.gidx == g), None)
                    if t is None:
                        continue
                    if g in outside:
                        t = copy.deepcopy(t)
                        t.gidx = self._handle()
                        f.textures.append(t)
                    t.data = recolour_texture_bytes(t.fmt, t.width, t.height, t.mips, t.data, hmap)
                    self._mtex[g] = t.gidx
                    self._mtex[t.gidx] = t.gidx
                x.textures[j] = [self._mtex[g]] + list(tt[1:])
        for p in nd.polygons:
            if p.vs is not None and p.vs.dtype.names and "color" in p.vs.dtype.names:
                c = np.array(p.vs["color"])
                c[:, 1:4] = hmap(c[:, 1:4].astype(np.int32)).astype(np.uint8)
                p.vs["color"] = c
        self.dirty.add("fx_model")
        return m

    def save(self):
        g0, g1 = self.bsp.ents[0][1], self.bsp.ents[1][1]
        g0.ents[0][1] = build_table(self.ast_head, self.ast, b"#AST")
        g1.ents[0][1] = build_table(self.ase_head, self.ase, b"#ASE")
        self.f.put("bsp", self.bsp.to_bytes())
        for k in self.dirty & {"esp", "eas"}:
            self.f.put(k, self.nuts[k].to_bytes())
        if "fx_model" in self.dirty:
            from . import nux
            self.f.put("fx_model", nux.serialize(self.nux))


def run(mod, moves, hue, saturation=1.0, keep_earthy=True, only=False, slot_code=None, dry_run=False):
    from .moves import load, targets
    slot, files, ms = load(mod, slot_code)
    ids = targets(ms, moves, only)
    info("Recolouring the effects of %s to hue %.0f (the other moves keep theirs)" % (
        ", ".join("0x%x" % i for i in ids), hue))
    fx = MoveEffects(files, ms, ids)
    fx.recolour(hue, saturation, keep_earthy)
    fx.save()
    files.put("m0", ms.to_bytes())
    files.save(dry_run)

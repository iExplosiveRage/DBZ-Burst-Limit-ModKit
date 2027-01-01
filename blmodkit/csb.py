"""CRI @UTF tables: the voice / sound banks (.CSB) and the clips inside them (AAX). Reader + writer.

Layout (big-endian), offsets after the 8-byte '@UTF' + size header:
    u16 0 (version), u16 rows_off, u32 strings_off, u32 data_off, u32 name_off,
    u16 ncols, u16 row_width, u32 nrows, then ncols x {u8 flags, u32 name_off, [const]}
    flags: storage 0x10 none / 0x30 constant / 0x50 per-row ; type 0 u8 1 s8 2 u16 3 s16 4 u32 5 s32
           6 u64 7 s64 8 f32 0xA string 0xB data(u32 off, u32 size)
    rows follow the column list, strings follow the rows (pool starts '<NULL>\\0', then the table
    name, column names, then values in order of first use, de-duplicated), data follows the
    strings 8-aligned; every data blob starts 8-aligned and the whole table is padded to 8.
The game's banks read and written back unchanged come out byte for byte the same.
A CSB is a table of tables: CUE (id -> synth), SYNTH (tree: volume, random variants -> clip) and
SOUND_ELEMENT (the clips: one-segment AAX with ADX audio, see adx.py).
"""
import struct

TYPES = {0: ('>B', 1), 1: ('>b', 1), 2: ('>H', 2), 3: ('>h', 2), 4: ('>I', 4), 5: ('>i', 4),
         6: ('>Q', 8), 7: ('>q', 8), 8: ('>f', 4), 9: ('>d', 8), 0xA: ('>I', 4), 0xB: ('>II', 8)}
ST_NONE, ST_CONST, ST_ROW = 0x10, 0x30, 0x50


class Col:
    __slots__ = ('name', 'flags', 'const')

    def __init__(self, name, flags, const=None):
        self.name, self.flags, self.const = name, flags, const

    @property
    def typ(self):
        return self.flags & 0x0F

    @property
    def storage(self):
        return self.flags & 0xF0

    def __repr__(self):
        return 'Col(%r, 0x%02x, %r)' % (self.name, self.flags, self.const)


class UtfTable:
    def __init__(self, name, cols, rows, version=0, string_order=None, data_order=None):
        self.name = name
        self.cols = cols            # [Col]
        self.rows = rows            # [dict name -> value]; None for columns not stored per row
        self.version = version
        # optional layout hints recorded by parse() so serialize() can be byte-exact
        self.string_order = string_order
        self.data_order = data_order

    # ------------------------------------------------------------------ read
    @classmethod
    def parse(cls, raw):
        assert raw[:4] == b'@UTF', raw[:8]
        size, = struct.unpack_from('>I', raw, 4)
        t = raw[8:8 + size]
        version, rows_off, str_off, data_off, name_off, ncol, row_w, nrows = struct.unpack_from('>HHIIIHHI', t, 0)

        def s_at(o):
            e = t.index(b'\0', str_off + o)
            return t[str_off + o:e].decode('latin-1')

        def val(typ, p):
            f, n = TYPES[typ]
            if typ == 0xA:
                return s_at(struct.unpack_from(f, t, p)[0]), n
            if typ == 0xB:
                o, ln = struct.unpack_from(f, t, p)
                return (t[data_off + o:data_off + o + ln], o), n
            return struct.unpack_from(f, t, p)[0], n

        cols = []
        p = 24
        for _ in range(ncol):
            fl = t[p]
            nm = s_at(struct.unpack_from('>I', t, p + 1)[0])
            p += 5
            const = None
            if fl & 0xF0 == ST_CONST:
                const, n = val(fl & 0xF, p)
                if fl & 0xF == 0xB:
                    const = const[0]
                p += n
            cols.append(Col(nm, fl, const))
        assert p == rows_off, (p, rows_off)
        rows = []
        data_order = []
        for r in range(nrows):
            q = rows_off + r * row_w
            row = {}
            for c in cols:
                if c.storage == ST_ROW:
                    v, n = val(c.typ, q)
                    if c.typ == 0xB:
                        v, o = v
                        data_order.append((o, r, c.name))
                    row[c.name] = v
                    q += n
                elif c.storage == ST_CONST:
                    row[c.name] = c.const
                else:
                    row[c.name] = None
            rows.append(row)
        # string pool order (offsets) - reproduce exactly on write
        pool = t[str_off:data_off]
        strings = []
        o = 0
        while o < len(pool):
            e = pool.index(b'\0', o) if b'\0' in pool[o:] else len(pool)
            strings.append(pool[o:e].decode('latin-1'))
            o = e + 1
        tab = cls(s_at(name_off), cols, rows, version)
        tab.string_order = strings
        data_order.sort()
        tab.data_order = [(r, c) for _, r, c in data_order]
        return tab

    # ----------------------------------------------------------------- write
    def serialize(self):
        cols, rows = self.cols, self.rows
        # --- strings: '<NULL>', table name, then first use; reuse a recorded order if it still fits
        pool = bytearray()
        offs = {}

        def add(s):
            if s not in offs:
                offs[s] = len(pool)
                pool.extend(s.encode('latin-1') + b'\0')
            return offs[s]

        wanted = ['<NULL>', self.name] + [c.name for c in cols]
        for c in cols:
            if c.storage == ST_CONST and c.typ == 0xA:
                wanted.append(c.const)
        for row in rows:
            for c in cols:
                if c.storage == ST_ROW and c.typ == 0xA:
                    wanted.append(row[c.name])
        if self.string_order is not None and set(wanted) <= set(self.string_order):
            # keep the original pool (including any duplicates / empty strings at their places)
            for s in self.string_order:
                if s in offs:      # a duplicate entry in the original pool: keep the bytes
                    pool.extend(s.encode('latin-1') + b'\0')
                else:
                    add(s)
        else:
            for s in wanted:
                add(s)
        # --- data blobs, in the recorded order when it still matches, else row-major
        blobs = []
        order = []
        for r, row in enumerate(rows):
            for c in cols:
                if c.storage == ST_ROW and c.typ == 0xB:
                    order.append((r, c.name))
        if self.data_order is not None and sorted(self.data_order) == sorted(order):
            order = self.data_order
        data = bytearray()
        doff = {}
        for r, cn in order:
            b = rows[r][cn] or b''
            if len(b) == 0:                 # empty data: offset = where the next blob would go
                doff[(r, cn)] = (len(data), 0)
                continue
            data.extend(bytes(-len(data) & 7))        # every blob starts 8-aligned
            doff[(r, cn)] = (len(data), len(b))
            data.extend(b)
        # --- header / columns / rows
        colb = bytearray()
        for c in cols:
            colb.append(c.flags)
            colb += struct.pack('>I', offs[c.name])
            if c.storage == ST_CONST:
                colb += self._pack(c.typ, c.const, offs, None)
        row_w = sum(TYPES[c.typ][1] for c in cols if c.storage == ST_ROW)
        rowb = bytearray()
        for r, row in enumerate(rows):
            for c in cols:
                if c.storage == ST_ROW:
                    rowb += self._pack(c.typ, row[c.name], offs, doff.get((r, c.name)))
        rows_off = 24 + len(colb)
        str_off = rows_off + len(rowb)
        data_off = str_off + len(pool)
        data_off = (data_off + 7) & ~7
        size = data_off + len(data)
        size = (size + 7) & ~7
        hdr = struct.pack('>HHIIIHHI', self.version, rows_off, str_off, data_off, offs[self.name],
                          len(cols), row_w, len(rows))
        body = bytearray(hdr + colb + rowb + pool)
        body += b'\0' * (data_off - len(body))
        body += data
        body += b'\0' * (size - len(body))
        return b'@UTF' + struct.pack('>I', size) + bytes(body)

    @staticmethod
    def _pack(typ, v, offs, doff):
        f, n = TYPES[typ]
        if typ == 0xA:
            return struct.pack(f, offs[v])
        if typ == 0xB:
            return struct.pack(f, *(doff or (0, 0)))
        return struct.pack(f, v)

    # ------------------------------------------------------------ helpers
    def col(self, name):
        for c in self.cols:
            if c.name == name:
                return c
        raise KeyError(name)

    def new_row(self, template=None, **values):
        """a row with the template's values (or zero/'<NULL>' defaults), then `values`"""
        row = {}
        for c in self.cols:
            if template is not None:
                row[c.name] = template[c.name]
            elif c.storage == ST_CONST:
                row[c.name] = c.const
            elif c.storage == ST_NONE:
                row[c.name] = None
            elif c.typ == 0xA:
                row[c.name] = '<NULL>'
            elif c.typ == 0xB:
                row[c.name] = b''
            elif c.typ in (8, 9):
                row[c.name] = 0.0
            else:
                row[c.name] = 0
        for k, v in values.items():
            if k not in row:
                raise KeyError(k)
            row[k] = v
        return row

    def forget_layout(self):
        """drop recorded layout hints (after edits the pool / data are rebuilt in first-use order)"""
        self.string_order = None
        self.data_order = None
        return self


# ---------------------------------------------------------------------- CSB helpers
class Csb:
    """a CRI CSB cue sheet: top table TBLCSB whose rows hold nested @UTF tables"""

    def __init__(self, raw):
        self.top = UtfTable.parse(raw)
        self.sub = {}
        for row in self.top.rows:
            d = row['utf']
            self.sub[row['name']] = UtfTable.parse(d) if d[:4] == b'@UTF' else None

    @classmethod
    def load(cls, path):
        return cls(open(path, 'rb').read())

    def serialize(self):
        for row in self.top.rows:
            t = self.sub.get(row['name'])
            if t is not None:
                row['utf'] = t.serialize()
        return self.top.serialize()

    def __getitem__(self, name):
        return self.sub[name]

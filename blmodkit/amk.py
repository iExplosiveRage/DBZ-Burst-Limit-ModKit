"""#AMK lip-sync keys (BATTLE_<code>_VOX.AMK): reader, writer, keys from a clip's loudness.

  header 0x20: '#AMK', u32 0x20, u32 0, u32 1, u32 4 (bytes per key), u32 entries, u32 table, u32 0
  entry 16 B (index = voice cue id, + 230 for the second voice set of some transformed forms):
    u32 length in frames (60 per second), u32 keys, u32 1 when it has keys, u32 file offset
  key 4 B: u16 frame, u8 mouth shape (0 closed .. 5), u8 set (0 normal, 1 wide); holds until the next key
"""
import math
import struct

MAGIC = b'#AMK'
HEADER_SIZE = 0x20
SECOND_SET = 230          # sub_82175F08: lip index = cue + 230 for the second voice set (GOK/GHM form 2, ...)


class Entry:
    """One lip track. keys = [(frame, shape, set), ...]"""

    def __init__(self, length=0, keys=None, flag=None):
        self.length = length
        self.keys = list(keys or [])
        self.flag = (1 if self.keys else 0) if flag is None else flag
        self.offset = 0          # file offset as read (layout bookkeeping only)

    def empty(self):
        return not self.keys and self.length == 0 and self.flag == 0

    def __repr__(self):
        return 'Entry(len=%d keys=%d flag=%d)' % (self.length, len(self.keys), self.flag)


class Amk:
    def __init__(self):
        self.entries = []
        self.hdr = dict(h08=0, version=1, key_size=4, h1c=0)
        self.table_offset = HEADER_SIZE
        self.tail = b''          # bytes after the last key block (none in the game files; kept for round trips)
        self.shared = {}         # entry index -> index of an earlier entry whose key block it shares

    # ------------------------------------------------------------- read
    @classmethod
    def parse(cls, d):
        d = bytes(d)
        if d[:4] != MAGIC:
            raise ValueError('not an #AMK file')
        a = cls()
        hsize, h08, ver, ksz, n, toff, h1c = struct.unpack_from('>7I', d, 4)
        if hsize != HEADER_SIZE:
            raise ValueError('unexpected header size %#x' % hsize)
        a.hdr = dict(h08=h08, version=ver, key_size=ksz, h1c=h1c)
        a.table_offset = toff
        end = toff + 16 * n
        by_off = {}
        for i in range(n):
            ln, nk, fl, ko = struct.unpack_from('>4I', d, toff + 16 * i)
            keys = [struct.unpack_from('>HBB', d, ko + 4 * k) for k in range(nk)] if nk else []
            e = Entry(ln, keys, fl)
            e.offset = ko
            if nk:
                if ko in by_off:
                    a.shared[i] = by_off[ko]
                else:
                    by_off[ko] = i
                end = max(end, ko + 4 * nk)
            a.entries.append(e)
        a.tail = d[end:]
        return a

    @classmethod
    def load(cls, path):
        with open(path, 'rb') as f:
            return cls.parse(f.read())

    # ------------------------------------------------------------- write
    def serialize(self):
        n = len(self.entries)
        toff = self.table_offset
        pos = toff + 16 * n
        offs = [0] * n
        blocks = []
        for i, e in enumerate(self.entries):
            if not e.keys:
                offs[i] = e.offset if (e.offset and e.offset < toff) else 0
                continue
            j = self.shared.get(i)
            if j is not None and self.entries[j].keys == e.keys:
                offs[i] = offs[j]
                continue
            offs[i] = pos
            blocks.append(b''.join(struct.pack('>HBB', *k) for k in e.keys))
            pos += 4 * len(e.keys)
        out = bytearray()
        out += MAGIC + struct.pack('>7I', HEADER_SIZE, self.hdr['h08'], self.hdr['version'], self.hdr['key_size'], n, toff,
                                   self.hdr['h1c'])
        out += bytes(toff - len(out))
        for i, e in enumerate(self.entries):
            out += struct.pack('>4I', e.length, len(e.keys), e.flag, offs[i])
        for b in blocks:
            out += b
        out += self.tail
        return bytes(out)

    def save(self, path):
        with open(path, 'wb') as f:
            f.write(self.serialize())

    # ------------------------------------------------------------- editing
    def ensure(self, count):
        while len(self.entries) < count:
            self.entries.append(Entry())

    def set(self, index, length, keys):
        """replace (or create) entry `index`; keys = [(frame, shape, set)], frame 0 first, increasing"""
        keys = [tuple(int(v) for v in k) for k in keys]
        assert all(0 <= s <= 5 and w in (0, 1) for _, s, w in keys), 'shape 0..5, set 0/1'
        assert all(a[0] < b[0] for a, b in zip(keys, keys[1:])), 'frames must increase'
        self.ensure(index + 1)
        e = Entry(int(length), keys)
        self.entries[index] = e
        self.shared.pop(index, None)
        for k, v in list(self.shared.items()):
            if v == index:
                del self.shared[k]
        return e

    def compact(self):
        """drop the stale tail bytes some game files carry (the game never reads them)"""
        self.tail = b''

    def clear(self, index):
        if index < len(self.entries):
            self.set(index, 0, [])

    @staticmethod
    def lip_index(cue, second_set=False):
        return cue + (SECOND_SET if second_set else 0)


def lipgen_pcm(samples, rate, offset=2, set_level=0.55):
    """Very simple loudness -> mouth keys (60 fps). samples: mono int16 list.
    offset: frames the mouth leads the sound (the game's own tracks lead by ~2-4 frames).
    Returns (length, keys)."""
    per = rate / 60.0
    nfr = max(1, math.ceil(len(samples) / per))
    rms = []
    for f in range(nfr):
        seg = samples[int(f * per):int((f + 1) * per)]
        rms.append(math.sqrt(sum(x * x for x in seg) / len(seg)) if seg else 0.0)
    peak = max(rms) or 1.0
    lv = [r / peak for r in rms]
    shapes = []
    for f in range(nfr):
        v = lv[min(nfr - 1, f + offset)]
        if v < 0.06:
            s, w = 0, 0
        elif v < 0.2:
            s, w = 2, 0
        elif v < 0.45:
            s, w = (1 if (f // 4) % 2 else 4), 0
        elif v < 0.75:
            s, w = (3 if (f // 5) % 2 else 1), int(v >= set_level)
        else:
            s, w = 5, 1
        shapes.append((s, w))
    shapes[-1] = (0, 0)
    keys = []
    for f, sw in enumerate(shapes):
        if not keys or keys[-1][1:] != sw:
            keys.append((f, sw[0], sw[1]))
    return nfr, keys

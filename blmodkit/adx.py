"""CRI ADX audio (type 3, 4 bits, 18-byte frames, mono): encoder + decoder, the AAX wrapper and WAV.

The decoder is the game's own formula:
    scale  = (u16 frame[0] & 0x1FFF) + 1
    sample = clamp16(((c1 * h1 + c2 * h2) >> 12) + nibble * scale)       nibble = signed 4 bit, high first
    a frame with bit 0x8000 set ends the stream
    c1, c2 from the header's highpass cutoff and the sample rate (float32, truncated)
The encoder predicts from the decoded history, tries a spread of scales per frame and keeps the one
with the least error.
"""
import math
import struct
import wave

import numpy as np

from .csb import Col, UtfTable
from .util import KitError

FRAME = 18
SPF = 32                                # samples per frame
HEADER = 0x28


def coefs(cutoff, rate):
    """prediction coefficients exactly as the game computes them (sub_82479248, called from the ADX
    header parser): single-precision math, sqrtf(2), cos of (float)(2pi * cutoff) / rate, and
    fctiwz = truncation toward zero (not floor) for c1 = c * 8192 and c2 = c * c * -4096"""
    f = np.float32
    s2 = np.sqrt(f(2.0), dtype=np.float32)
    w = f(f(cutoff) * f(6.2831854820251465)) / f(rate)
    z = f(math.cos(float(w)))
    b = f(s2 - f(1.0))
    a = f(s2 - z)
    c = f(f(a - np.sqrt(f(f(a - b) * f(a + b)), dtype=np.float32)) / b)
    return int(f(c * f(8192.0))), int(f(f(c * c) * f(-4096.0)))


# --------------------------------------------------------------------------- header
def header(rate, nsamples, cutoff=500, channels=1, hist=(0, 0)):
    """the 0x28-byte version-4 header BL's voice clips use (data at 0x28, '(c)CRI' at 0x22)"""
    h = bytearray(HEADER)
    struct.pack_into('>HHBBBBIIHBB', h, 0, 0x8000, HEADER - 4, 3, FRAME, 4, channels, rate, nsamples,
                     cutoff, 4, 0)
    # 0x18: history words (the encoder's start state)
    struct.pack_into('>hh', h, 0x18, hist[0], hist[1])
    h[0x22:0x28] = b'(c)CRI'
    return bytes(h)


def parse_header(adx):
    if adx[0] != 0x80:
        raise ValueError('not ADX')
    off, = struct.unpack_from('>H', adx, 2)
    enc, bs, bits, ch, rate, n, hp, ver, flags = struct.unpack_from('>BBBBIIHBB', adx, 4)
    return dict(data_offset=off + 4, encoding=enc, block_size=bs, bits=bits, channels=ch, rate=rate,
                samples=n, highpass=hp, version=ver, flags=flags,
                copyright=adx[off - 2:off + 4] == b'(c)CRI')


# --------------------------------------------------------------------------- decode
def decode(adx):
    """ADX bytes -> (header dict, int16 numpy array) for mono type-3 unencrypted data"""
    h = parse_header(adx)
    if h['encoding'] != 3 or h['flags'] != 0 or h['channels'] != 1 or h['block_size'] != FRAME:
        raise ValueError('unsupported ADX %r' % h)
    c1, c2 = coefs(h['highpass'], h['rate'])
    n = h['samples']
    out = np.zeros(((n + SPF - 1) // SPF) * SPF, dtype=np.int16)
    pos = h['data_offset']
    h1 = h2 = 0
    k = 0
    while k < n and pos + FRAME <= len(adx):
        raw, = struct.unpack_from('>H', adx, pos)
        if raw & 0x8000:
            break
        scale = (raw & 0x1FFF) + 1
        fr = adx[pos + 2:pos + FRAME]
        for i in range(SPF):
            b = fr[i >> 1]
            nib = (b >> 4) if not (i & 1) else (b & 15)
            if nib >= 8:
                nib -= 16
            s = ((c1 * h1 + c2 * h2) >> 12) + nib * scale
            s = -32768 if s < -32768 else 32767 if s > 32767 else s
            h2, h1 = h1, s
            out[k] = s
            k += 1
        pos += FRAME
    return h, out[:n]


# --------------------------------------------------------------------------- encode
def _quant_frame(x, h1, h2, c1, c2, scale):
    """closed-loop quantise 32 samples with one scale -> (sse, nibbles, h1, h2)"""
    sse = 0
    nibs = []
    inv = 1.0 / scale
    for v in x:
        p = (c1 * h1 + c2 * h2) >> 12
        q = int(round((v - p) * inv))
        q = -8 if q < -8 else 7 if q > 7 else q
        s = p + q * scale
        s = -32768 if s < -32768 else 32767 if s > 32767 else s
        d = v - s
        sse += d * d
        nibs.append(q)
        h2, h1 = h1, s
    return sse, nibs, h1, h2


FACTORS = tuple(0.3 + 0.05 * i for i in range(50))     # scale candidates around peak/7


def encode(pcm, rate, cutoff=500):
    """int16 samples (mono) -> ADX bytes (header, frames, end marker)"""
    pcm = np.asarray(pcm, dtype=np.int64)
    n = len(pcm)
    c1, c2 = coefs(cutoff, rate)
    nfr = (n + SPF - 1) // SPF
    x = np.zeros(nfr * SPF, dtype=np.int64)
    x[:n] = pcm
    out = bytearray(header(rate, n, cutoff))
    h1 = h2 = 0
    for f in range(nfr):
        blk = [int(v) for v in x[f * SPF:(f + 1) * SPF]]
        # residual estimate with an open-loop pass from the current decoded history
        a1, a2 = h1, h2
        peak = 0
        for v in blk:
            p = (c1 * a1 + c2 * a2) >> 12
            r = abs(v - p)
            if r > peak:
                peak = r
            a2, a1 = a1, v
        if peak == 0 and h1 == 0 and h2 == 0:
            out += bytes(FRAME)          # stored 0 = scale 1, all nibbles 0
            continue
        base = max(1.0, peak / 7.0)
        cands = sorted({min(0x1000, max(1, int(round(base * k)))) for k in FACTORS})   # stored <= 0xFFF like CRI's own
        best = None
        for sc in cands:
            r = _quant_frame(blk, h1, h2, c1, c2, sc)
            if best is None or r[0] < best[0][0]:
                best = (r, sc)
        (sse, nibs, h1, h2), sc = best
        fr = bytearray(FRAME)
        struct.pack_into('>H', fr, 0, sc - 1)
        for i in range(0, SPF, 2):
            fr[2 + i // 2] = ((nibs[i] & 15) << 4) | (nibs[i + 1] & 15)
        out += fr
    out += b'\x80\x01\x00\x0e' + bytes(FRAME - 4)       # end marker frame, as in BL's clips
    return bytes(out)


# --------------------------------------------------------------------------- AAX
def aax_wrap(adx):
    """one-segment, non-looping AAX @UTF (columns data / lpflg) like BL's voice clips"""
    t = UtfTable('AAX', [Col('data', 0x5B), Col('lpflg', 0x50)], [{'data': adx, 'lpflg': 0}])
    return t.serialize()


def aax_segments(raw):
    if raw[:4] != b'@UTF':
        return [(raw, 0)]
    return [(r['data'], r['lpflg']) for r in UtfTable.parse(raw).rows]


# --------------------------------------------------------------------------- WAV / resampling

def read_wav(path):
    """-> (rate, mono float samples in the 16-bit range). WAV: 8 / 16 / 24 / 32-bit or float, any channels."""
    with open(path, "rb") as fh:
        d = fh.read()
    bad = KitError("%s is not a plain WAV file - export it as WAV, 16-bit PCM" % path)
    if d[:4] != b"RIFF" or d[8:12] != b"WAVE":
        raise bad
    fmt = raw = None
    q = 12
    while q + 8 <= len(d):
        size = struct.unpack_from("<I", d, q + 4)[0]
        if d[q:q + 4] == b"fmt ":
            fmt = d[q + 8:q + 8 + size]
        elif d[q:q + 4] == b"data":
            raw = d[q + 8:q + 8 + size]
            break
        q += 8 + size + (size & 1)
    if fmt is None or raw is None or len(fmt) < 16:
        raise bad
    tag, ch, rate, _bps, _al, bits = struct.unpack_from("<HHIIHH", fmt, 0)
    if tag == 0xFFFE and len(fmt) >= 26:            # "extensible": the real format follows
        tag = struct.unpack_from("<H", fmt, 24)[0]
    raw = raw[:len(raw) // max(1, bits // 8) * max(1, bits // 8)]
    if tag == 1 and bits == 8:
        a = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128) * 256
    elif tag == 1 and bits == 16:
        a = np.frombuffer(raw, "<i2").astype(np.float64)
    elif tag == 1 and bits == 24:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        a = (b[:, 0].astype(np.int64) | b[:, 1].astype(np.int64) << 8 | b[:, 2].astype(np.int8).astype(np.int64) << 16) / 256.0
    elif tag == 1 and bits == 32:
        a = np.frombuffer(raw, "<i4").astype(np.float64) / 65536.0
    elif tag == 3 and bits in (32, 64):
        a = np.nan_to_num(np.frombuffer(raw, "<f%d" % (bits // 8)).astype(np.float64)) * 32768.0
    else:
        raise bad
    if not ch or not rate:
        raise bad
    a = a[:len(a) // ch * ch].reshape(-1, ch).mean(axis=1)
    if not len(a):
        raise KitError("%s has no sound in it" % path)
    return rate, a


def write_wav(path, pcm, rate):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(pcm, dtype="<i2").tobytes())


def resample(pcm, src, dst, taps=32):
    """windowed-sinc resampler (Blackman-Harris, cutoff at the lower Nyquist); float in, float out"""
    if src == dst:
        return np.asarray(pcm, dtype=np.float64)
    x = np.asarray(pcm, dtype=np.float64)
    n_out = int(round(len(x) * dst / src))
    ratio = dst / src
    fc = min(1.0, ratio) * 0.97
    t = np.arange(n_out) / ratio                  # positions in source samples
    i0 = np.floor(t).astype(np.int64)
    out = np.zeros(n_out)
    xp = np.concatenate([np.zeros(taps), x, np.zeros(taps + 1)])
    for k in range(-taps + 1, taps + 1):
        idx = i0 + k
        d = t - idx
        w = 0.35875 + 0.48829 * np.cos(np.pi * d / taps) + 0.14128 * np.cos(2 * np.pi * d / taps) \
            + 0.01168 * np.cos(3 * np.pi * d / taps)
        w = np.where(np.abs(d) < taps, w, 0.0)
        out += xp[idx + taps] * fc * np.sinc(fc * d) * w
    return out


def to_int16(x):
    return np.clip(np.round(x), -32768, 32767).astype(np.int16)

"""
KeyFall - reads and writes standard MIDI files.

mido builds an object for every message, which took 9 seconds for a 2.3 MB file. This reader
only looks at what the game needs (notes, tempo, meter, track names) and is about ten times
faster. It is also forgiving: a damaged track gives the notes up to the damage instead of
refusing the whole file.
"""

import re
import struct
from collections import deque

# Runs of controller, pitch-bend and aftertouch messages a tick or so apart (recorded files
# hold hundreds of thousands), with and without repeated status bytes: skipped in one go
_RUN = re.compile(rb"(?:[\x00-\x7f][\xa0-\xbf\xe0-\xef][\x00-\x7f]{2})+")
_RUN_SHORT = re.compile(rb"(?:[\x00-\x7f]{3})+")


class MidiFileError(ValueError):
    """Not a MIDI file (or nothing in it can be read)."""


class MidiData:
    """ticks_per_beat, tempos [(tick, µs per beat)], meters [(tick, numerator, denominator)],
    names {track: name} and notes [(pitch, start tick, end tick, velocity, track, channel)]."""

    def __init__(self):
        self.ticks_per_beat = 480
        self.tempos, self.meters, self.names, self.notes = [], [], {}, []


def _varlen(d, i):
    n = 0
    while True:
        b = d[i]
        i += 1
        n = (n << 7) | (b & 0x7F)
        if b < 0x80:
            return n, i


def _text(raw):
    try:
        return raw.decode("utf-8").strip("\0 ")
    except UnicodeDecodeError:
        return raw.decode("latin-1").strip("\0 ")


def _read_track(d, i, end, track, out, smpte):
    tick, status = 0, 0
    held = {}                                     # (channel, pitch) -> [(start, velocity)...]
    notes = out.notes
    try:
        while i < end:
            b = d[i]                              # delta time (almost always one or two bytes)
            i += 1
            if b < 0x80:
                tick += b
            else:
                n = b & 0x7F
                while True:
                    b = d[i]
                    i += 1
                    n = (n << 7) | (b & 0x7F)
                    if b < 0x80:
                        break
                tick += n
            b = d[i]
            if b >= 0x80:
                i += 1
                if b < 0xF0:
                    status = b                    # (kept for messages that leave it out)
            else:
                b = status
                if not b:
                    return                        # data without a status: nothing to go on
            kind = b & 0xF0
            if kind == 0x90 or kind == 0x80:
                pitch, vel = d[i], d[i + 1]
                i += 2
                key = (b & 0x0F, pitch)
                if kind == 0x90 and vel:
                    q = held.get(key)
                    if q is None:
                        q = held[key] = deque()
                    q.append((tick, vel))
                elif held.get(key):               # first struck = first released
                    start, vel = held[key].popleft()
                    notes.append((pitch, start, tick, vel, track, b & 0x0F))
            elif kind == 0xB0 or kind == 0xE0 or kind == 0xA0:
                i += 2
                run, size = _RUN.match(d, i, end), 4
                if run:
                    status = d[run.end() - 3]
                else:
                    run, size = _RUN_SHORT.match(d, i, end), 3
                if run:
                    tick += sum(d[i:run.end():size])
                    i = run.end()
            elif kind == 0xC0 or kind == 0xD0:
                i += 1
            elif b == 0xFF:
                meta = d[i]
                n, i = _varlen(d, i + 1)
                if meta == 0x2F:
                    break
                raw = d[i:i + n]
                i += n
                if meta == 0x51 and n >= 3 and not smpte:
                    tempo = int.from_bytes(raw[:3], "big")
                    if tempo:
                        out.tempos.append((tick, tempo))
                elif meta == 0x58 and n >= 2 and raw[0] and raw[1] < 8:
                    out.meters.append((tick, raw[0], 1 << raw[1]))
                elif meta in (0x03, 0x04) and n:
                    out.names.setdefault(track, _text(raw))
            elif b == 0xF0 or b == 0xF7:
                n, i = _varlen(d, i)
                i += n
            elif b == 0xF2:
                i += 2
            elif b in (0xF1, 0xF3):
                i += 1
    except IndexError:
        pass                                      # cut off: keep what came before
    for (chan, pitch), starts in held.items():    # never released: they end with the track
        for start, vel in starts:
            notes.append((pitch, start, max(tick, start), vel, track, chan))


def read_midi(path) -> MidiData:
    """Parse a .mid file. Raises OSError or MidiFileError."""
    with open(path, "rb") as f:
        d = f.read()
    i = d.find(b"MThd")                           # (some files are wrapped in a RIFF container)
    if i < 0 or len(d) < i + 14:
        raise MidiFileError("not a MIDI file")
    size, _, _, division = struct.unpack(">IHHH", d[i + 4:i + 14])
    i += 8 + size
    out = MidiData()
    smpte = bool(division & 0x8000)
    if smpte:                                     # clock in frames: 120 BPM beats, fixed tempo
        out.ticks_per_beat = max(1, (256 - (division >> 8)) * (division & 0xFF) // 2)
    elif division:
        out.ticks_per_beat = division
    track = 0
    while i + 8 <= len(d):
        tag, size = d[i:i + 4], int.from_bytes(d[i + 4:i + 8], "big")
        i += 8
        end = min(len(d), i + size)
        if tag == b"MTrk":
            _read_track(d, i, end, track, out, smpte)
            track += 1
        i = end
    if not track:
        raise MidiFileError("no tracks")
    out.tempos.sort(key=lambda t: t[0])
    out.meters.sort(key=lambda m: m[0])
    return out


# ── Writing (tools/make_levels.py) ────────────────────────────────
def _put_varlen(n):
    out = bytearray([n & 0x7F])
    n >>= 7
    while n:
        out.insert(0, 0x80 | (n & 0x7F))
        n >>= 7
    return bytes(out)


def _meta(kind, data):
    return bytes([0xFF, kind]) + _put_varlen(len(data)) + data


def _track(events):
    """events: [(tick, order, bytes)]"""
    body, last = bytearray(), 0
    for tick, _, raw in sorted(events, key=lambda e: (e[0], e[1])):
        body += _put_varlen(tick - last) + raw
        last = tick
    body += _put_varlen(0) + _meta(0x2F, b"")
    return b"MTrk" + struct.pack(">I", len(body)) + bytes(body)


def write_midi(path, ticks_per_beat, tempos, meters, parts, title="", texts=()):
    """Write a type 1 file. parts: [(track name, channel, [(pitch, start tick, end tick,
    velocity)])]; texts end up as text events at the start (credits, licence)."""
    head = [(0, 0, _meta(0x03, title.encode("utf-8")))] if title else []
    head += [(0, 1, _meta(0x01, t.encode("utf-8"))) for t in texts]
    for tick, num, den in meters or [(0, 4, 4)]:
        head.append((tick, 2, _meta(0x58, bytes([num, den.bit_length() - 1, 24, 8]))))
    for tick, tempo in tempos or [(0, 500000)]:
        head.append((tick, 3, _meta(0x51, int(tempo).to_bytes(3, "big"))))
    chunks = [_track(head)]
    for name, chan, notes in parts:
        ev = [(0, 0, _meta(0x03, name.encode("utf-8"))), (0, 1, bytes([0xC0 | chan, 0]))]
        for pitch, start, end, vel in notes:
            ev.append((start, 3, bytes([0x90 | chan, pitch, max(1, min(127, vel))])))
            ev.append((max(end, start + 1), 2, bytes([0x80 | chan, pitch, 0])))
        chunks.append(_track(ev))
    with open(path, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, len(chunks), ticks_per_beat))
        f.write(b"".join(chunks))

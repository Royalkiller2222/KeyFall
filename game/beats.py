"""
KeyFall - where the beats and bars of a song are.

The highway draws them as lines that travel with the notes, the arranger keeps the notes on
strong beats, and flat files get their accents from them (game.dynamics). A MIDI file only says how long a bar is. Its bars often start in the wrong place:
most files of pieces with an upbeat simply count from the first note, and repeats can shift them
again. So the bar lines are looked for in the music itself: they fall where low left-hand notes,
long notes and full chords are, a bar apart, with as few odd bars as possible.
"""

import bisect
import math

import numpy as np

from game.constants import LEFT
from game.hands import clusters

STEP = 0.25                      # positions are looked at in 16ths (in quarter notes)
MAX_STEPS = 60000                # (a broken file can claim to last for days)


def follows_beats(notes) -> bool:
    """Whether the notes sit on the file's beats (8ths, triplets, 16ths). They don't in a
    recording of someone playing, where beat lines would only confuse. Long notes tell more than
    short ones: a broken chord in 32nds is many notes, but it is the melody that keeps time."""
    marks = np.array((0.0, 0.25, 1 / 3, 0.5, 2 / 3, 0.75, 1.0))
    place = np.array([n.beat for n in notes]) % 1.0
    long = np.minimum(2.0, [n.duration_sec for n in notes])
    on = np.abs(place[:, None] - marks).min(axis=1) < 0.021
    return bool(on.mean() > 0.6 or long[on].sum() > 0.6 * long.sum())


def _accents(notes, size):
    """How much every 16th of the song sounds like the start of a bar."""
    w = [0.0] * size
    for c in clusters(notes):
        k = round(c[0].beat / STEP)
        if abs(c[0].beat / STEP - k) > 0.08 or k >= size:
            continue
        low = min((n.pitch for n in c if n.hand == LEFT), default=None)
        w[k] += 0.4 * min(5, len(c)) + 0.5 * min(2.0, max(n.duration_sec for n in c))
        if low is not None:
            w[k] += 1.0 + 0.08 * max(0, min(24, 62 - low))
    return w


def _beat_len(num, den):
    """Beat length in 16ths: dotted beats in 6/8, 9/8 and 12/8."""
    step = 16 // den if den <= 16 else 1
    return step * 3 if den >= 8 and num % 3 == 0 and num > 3 else step


def find_beats(notes, meters, end) -> list:
    """[(position in quarter notes, starts a bar)] from the start to `end`, or [] when the
    notes follow no beat. meters: [(position in quarter notes, numerator, denominator)]."""
    if not notes or not follows_beats(notes):
        return []
    size = min(MAX_STEPS, int(end / STEP) + 1)
    if not meters or meters[0][0] > 0:
        meters = [(0.0, 4, 4)] + list(meters)
    bar, beat = [0] * size, [0] * size               # bar and beat length at every position
    for i, (pos, num, den) in enumerate(meters):
        until = meters[i + 1][0] if i + 1 < len(meters) else end + 1
        b = max(1, _beat_len(num, den))
        n = max(b, round(num * 4 / den / STEP))
        for k in range(max(0, round(pos / STEP)), min(size, round(until / STEP))):
            bar[k], beat[k] = n, b

    # The best chain of bar lines (dynamic programming): one more line at k, a bar after the
    # last one, or an odd number of beats after it for a price
    w = _accents(notes, size)
    plain = [w[k] for k in range(0, size, max(1, bar[0])) if w[k]]
    odd = 2.5 * (sum(plain) / len(plain) if plain else 1.0)
    best, back = [0.0] * size, [-1] * size
    for k in range(size):
        n, b = bar[k] or 16, beat[k] or 4
        if k < n:                                    # the first line, after an upbeat of k
            top, src = -0.35 * odd * (k > 0), -1
        else:
            top, src = best[k - n], k - n
        for gap in range(b, 2 * n, b):
            if gap != n and gap <= k and best[k - gap] - odd > top:
                top, src = best[k - gap] - odd, k - gap
        best[k], back[k] = top + w[k], src
    k = max(range(max(0, size - (bar[-1] or 16)), size), key=best.__getitem__)
    lines = []
    while k >= 0:
        lines.append(k)
        k = back[k]
    lines.reverse()

    out = [(k * STEP, False) for k in range(lines[0] % (beat[0] or 4), lines[0], beat[0] or 4)]
    for a, b in zip(lines, lines[1:] + [size]):
        out.extend((k * STEP, k == a) for k in range(a, b, beat[a] or 4))
    return out


class Beats:
    """How strong a moment is in its bar: 1 for the first beat down to 0.1 off the beat (0.35
    everywhere in songs without beat lines)."""

    def __init__(self, grid):
        self.times = [t for t, _ in grid]
        self.bar = [b for _, b in grid]
        self.pos, k = [], 0                       # which beat of its bar each line is
        for b in self.bar:
            k = 0 if b else k + 1
            self.pos.append(k)

    def strength(self, t):
        if len(self.times) < 2:
            return 0.35
        i = max(0, min(len(self.times) - 2, bisect.bisect_right(self.times, t) - 1))
        f = (t - self.times[i]) / max(1e-6, self.times[i + 1] - self.times[i])
        if f < -0.04:                                # an upbeat, before the first line
            f -= math.floor(f)
            return 0.5 if f > 0.96 or f < 0.04 else 0.3
        if f > 0.96:
            i, f = i + 1, 0.0
        if f < 0.04:
            return 1.0 if self.bar[i] else 0.75 if self.pos[i] == 2 else 0.6
        if abs(f - 0.5) < 0.04:
            return 0.38
        if min(abs(f - 1 / 3), abs(f - 2 / 3)) < 0.04:
            return 0.25
        return 0.2 if min(abs(f - 0.25), abs(f - 0.75)) < 0.04 else 0.1

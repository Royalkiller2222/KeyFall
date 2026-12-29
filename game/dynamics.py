"""
KeyFall - brings flat MIDI files to life.

Notation programs write every note equally loud, and that is how a machine sounds. For such
files shape() sets the loudness the way a pianist would: the tune above its accompaniment, the
beats a little stronger, and more of everything where the music climbs or gets busier. Files
that somebody has shaped already are left alone.
"""

from collections import Counter

import numpy as np

from game.beats import Beats
from game.constants import LEFT, RIGHT
from game.hands import clusters

TUNE, RIGHT_INNER, BASS, LEFT_INNER = 9, -8, -3, -13       # louder or softer by
MEDIUM_LOUD = 74                                           # (velocities go from 1 to 127)


def _around(times, values, before, after):
    """The average of the values from `before` seconds ago until `after` seconds ahead."""
    total = np.concatenate(([0.0], np.cumsum(values)))
    a = np.searchsorted(times, times - before)
    b = np.searchsorted(times, times + after, side="right")
    return (total[b] - total[a]) / (b - a)


def _shaped(notes) -> bool:
    """Whether somebody played or shaped this: then most notes differ from the one before them
    in the same hand. (Where p and f are all there is, nine in ten or more are the same.)"""
    same = pairs = 0
    for hand in (RIGHT, LEFT):
        loud = [n.velocity for n in notes if n.hand == hand]
        same += sum(1 for a, b in zip(loud, loud[1:]) if a == b)
        pairs += max(0, len(loud) - 1)
    return same < 0.8 * pairs


def shape(notes, grid):
    """Give the notes (sorted by time, with their hands) dynamics if the file has none."""
    chords = clusters(notes)
    if len(chords) < 8 or _shaped(notes):
        return
    flat = Counter(n.velocity for n in notes).most_common(1)[0][1] > 0.9 * len(notes)
    beats = Beats(grid)
    swell = np.zeros(len(chords))
    if flat:                                     # (otherwise the file has its louds and softs)
        times = np.array([c[0].time_sec for c in chords])
        tops = np.array([max(n.pitch for n in c) for c in chords], float)
        busy = np.array([len(c) for c in chords], float)
        climb = _around(times, tops, 1.0, 1.0) - _around(times, tops, 8.0, 8.0)
        reach = np.searchsorted(times, times + 2.0) - np.searchsorted(times, times - 2.0)
        busy = _around(times, busy, 2.0, 2.0) * reach
        swell = 7 * np.tanh(climb / 6) + 8 * np.tanh(busy / busy.mean() - 1)
    for c, extra in zip(chords, swell):
        right = [n.pitch for n in c if n.hand == RIGHT]
        left = [n.pitch for n in c if n.hand == LEFT]
        for n in c:
            part = ((TUNE if n.pitch == max(right) else RIGHT_INNER) if n.hand == RIGHT
                    else BASS if n.pitch == min(left) else LEFT_INNER)
            loud = (MEDIUM_LOUD if flat else n.velocity) + part + extra
            loud += 10 * (beats.strength(n.time_sec) - 0.4)
            n.velocity = int(max(24, min(120, loud)))

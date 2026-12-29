"""
KeyFall - arranger: every song at every level.

    judge(song)            how hard a chart is to play, from 1 (first lesson) to 10 (Liszt), and
                           which level that makes it
    make_level(song, L)    the song arranged for level L
    fill_levels(charts)    adds the levels a song folder has no file for

Easier levels are the original with notes left out, hand by hand. Notes on the beat, long
notes, the top of the right hand (the melody) and the bottom of the left (the bass) stay
longest, and each kept note rings until the next one, so the tune survives. How much goes is
found by searching for the fullest chart that is still under the level's rating. When too
little of a fast tune would be left, it is played slower instead, as a beginner would.

Harder levels of an easy piece add octaves, then notes of the chord that is sounding at that
moment and broken chords in the rests - never a pitch class the original doesn't have there.
Every step gives a version a little harder than the last; the levels are chosen among them so
that they lie about evenly apart.
"""

import bisect
import math
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Dict, List

import numpy as np

from game.beats import Beats
from game.constants import LEFT, RIGHT
from game.hands import clusters
from game.midi_handler import MidiNote, SongData

ARRANGER_VERSION = 7             # bump when the arranging changes (invalidates cached levels)
LEVELS = ["EASY", "MEDIUM", "HARD", "EXTREME"]


@dataclass(frozen=True)
class Level:
    rating: float                # the hardest it should be
    notes: tuple                 # most notes in a chord (right, left)
    span: tuple                  # widest chord in semitones (right, left)
    gap: float                   # the right hand never plays faster than this (seconds)
    bass: float                  # the left hand's gap, as a multiple of the right hand's
    low: int                     # keys used (EASY and MEDIUM fit a 61-key keyboard)
    high: int
    slow: tuple                  # how much slower than the original it may be played


SPEC = {
    "EASY":   Level(2.5, (1, 1), (0, 0), 0.24, 2.2, 36, 96, (1.0, 1.15, 1.3, 1.45, 1.6, 1.75)),
    "MEDIUM": Level(4.3, (2, 2), (9, 12), 0.14, 1.4, 36, 96, (1.0, 1.1, 1.2)),
    "HARD":   Level(6.4, (3, 3), (12, 13), 0.08, 1.0, 21, 108, (1.0,)),
}
KEEP_TUNE = 0.88                 # play it slower when less of the tune than this would be left
STEP = 0.8                       # neighbouring levels are at least about this far apart
# How hard the levels made by adding notes get, where the song has room for that
WANTED = {"MEDIUM": 3.4, "HARD": 5.2, "EXTREME": 7.2}
LONGEST = 270.0                  # but don't stretch it beyond this many seconds
# A song's only chart goes to the first level whose rating it stays under. EASY also means that
# a hand plays about one note at a time, not whole chords
EASY_CHORDS = 1.4
SLOTS = [("EASY", 2.7), ("MEDIUM", 4.6), ("HARD", 6.8), ("EXTREME", 99.0)]


# ── How hard is it? ───────────────────────────────────────────────
STRAIN_SEC = 1.1                 # how long effort lingers
STEP_SEC = 0.13                  # how often it's measured (no common tempo falls in step with it)


def _effort(times, sizes, spans, centers):
    """How much each chord of one hand adds: more for wide chords and for big jumps."""
    e = 1.0 + 0.4 * (sizes - 1) + 0.05 * np.maximum(0, spans - 7)
    if len(times) > 1:
        dt = np.maximum(0.02, np.diff(times))
        jump = np.clip(np.abs(np.diff(centers)) - 4, 0, 24)
        e[1:] += 0.05 * jump / (0.6 + 2.0 * dt)
    return e


def _strain(times, effort, at):
    """One hand's strain at the moments `at`: every chord adds its effort, which then fades."""
    out = np.zeros(len(at))
    if not len(times):
        return out
    block = 500.0 * STRAIN_SEC                    # (exp() has room for this much at a time)
    carry, start = 0.0, times[0]
    while start <= at[-1]:
        i = slice(*np.searchsorted(times, (start, start + block)))
        k = slice(*np.searchsorted(at, (start, start + block)))
        total = np.concatenate(([carry], carry + np.cumsum(
            effort[i] * np.exp((times[i] - start) / STRAIN_SEC))))
        seen = np.searchsorted(times[i], at[k], side="right")
        out[k] = total[seen] * np.exp(-(at[k] - start) / STRAIN_SEC)
        carry = total[-1] * math.exp(-block / STRAIN_SEC)
        start += block
    return out


def _rating(hands) -> float:
    """Difficulty from what the hands do: [(times, effort)] for each."""
    first = min(t[0] for t, _ in hands if len(t))
    last = max(t[-1] for t, _ in hands if len(t))
    at = first + STEP_SEC * np.arange(max(1, int((last - first) / STEP_SEC) + 1))
    total = np.sort(sum(_strain(t, e, at) ** 1.6 for t, e in hands) ** (1 / 1.6))
    top = float(total[int(0.94 * len(total)):].mean())       # the hardest passages
    x = 3.22 * math.log(max(0.5, top)) + 0.74 * math.log(max(20.0, last - first)) - 5.65
    return round(max(1.0, min(10.0, x)), 1)


def _played(notes):
    """(times, effort) of one hand's notes."""
    chords = clusters(notes)
    lo = np.array([min(n.pitch for n in c) for c in chords], float)
    hi = np.array([max(n.pitch for n in c) for c in chords], float)
    mean = np.array([sum(n.pitch for n in c) / len(c) for c in chords], float)
    times = np.array([c[0].time_sec for c in chords], float)
    return times, _effort(times, np.array([len(c) for c in chords], float), hi - lo, mean)


def rate(notes) -> float:
    """Difficulty from 1.0 to 10.0. The numbers were fitted to 58 piano pieces, from the
    Gymnopédie (2) to Chopin's ballades (9); they are off by 0.7 on average."""
    if not notes:
        return 1.0
    return _rating([_played([n for n in notes if n.hand == h]) for h in (RIGHT, LEFT)])


def judge(song: SongData):
    """Work out how hard a chart is, and the level it belongs to when nothing else says so."""
    song.rating = rate(song.notes)
    song.fits = next(name for name, top in SLOTS if song.rating < top)
    if song.fits == "EASY" and song.notes:
        chords = sum(len(clusters([n for n in song.notes if n.hand == h])) for h in (RIGHT, LEFT))
        if len(song.notes) > EASY_CHORDS * chords:
            song.fits = "MEDIUM"


# ── Leaving notes out ─────────────────────────────────────────────
def _outer(chord, hand):
    """The note of a chord that carries the line: the top one in the right hand, the lowest in
    the left."""
    return max(chord, key=lambda n: n.pitch) if hand == RIGHT else min(chord, key=lambda n: n.pitch)


def _weights(chords, hand, beats):
    """How much each chord of a hand matters, and whether it lies under a held outer note."""
    out, held = [], []
    for c in chords:
        n = _outer(c, hand)
        t = n.time_sec
        held = [h for h in held if h.time_sec + h.duration_sec > t + 0.06 and h.time_sec > t - 2.0]
        inner = any((h.pitch > n.pitch) if hand == RIGHT else (h.pitch < n.pitch) for h in held)
        w = beats.strength(t) + 0.5 * min(1.5, n.duration_sec) + 0.35 * n.velocity / 127
        if n.duration_sec < 0.09:                  # grace notes and trills
            w *= 0.5
        out.append((w * (0.3 if inner else 1.0), inner))
        held.extend(c)
    return out


def _choose(chords, weights, gap):
    """Indexes of the chords to keep: at least `gap` seconds apart, with the greatest total
    weight there is (weighted interval scheduling)."""
    times = [c[0].time_sec for c in chords]
    best, take = [0.0], []
    for i, t in enumerate(times):
        j = bisect.bisect_right(times, t - gap + 1e-6, 0, i)     # chords far enough back
        with_it = weights[i][0] + best[j]
        take.append((with_it > best[i], j))
        best.append(max(best[i], with_it))
    keep, i = [], len(chords)
    while i > 0:
        taken, j = take[i - 1]
        if taken:
            keep.append(i - 1)
            i = j
        else:
            i -= 1
    return keep[::-1]


def _voicing(chord, hand, most, span):
    """The notes of a chord one hand keeps: the outer one, then those that leave the fullest
    sound (thirds and sixths before octaves)."""
    line = _outer(chord, hand)
    out = [line]
    rest = [n for n in chord if n is not line and abs(n.pitch - line.pitch) <= span]
    rest.sort(key=lambda n: ({3: 0, 4: 0, 8: 1, 9: 1, 5: 2, 7: 2, 12: 4}.get(
        abs(n.pitch - line.pitch), 3), -abs(n.pitch - line.pitch)))
    for n in rest:
        if len(out) >= most:
            break
        if all(abs(n.pitch - o.pitch) > 2 for o in out):
            out.append(n)
    return out


class _Hand:
    """One hand of an easier level, prepared for trying out how much of it to keep. single: one
    note at a time (EASY)."""

    def __init__(self, notes, hand, most, span, beats, single):
        chords = clusters(notes)
        weights = _weights(chords, hand, beats)
        self.line = sum(w for w, inner in weights if not inner)
        if single:                                 # don't cut into a held melody note
            pairs = [(c, w) for c, w in zip(chords, weights) if not w[1]]
            chords, weights = [c for c, _ in pairs], [w for _, w in pairs]
        self.chords, self.weights, self.single = chords, weights, single
        self.voiced = [_voicing(c, hand, most, span) for c in chords]
        self.times = np.array([c[0].time_sec for c in chords], float)
        ps = [[n.pitch for n in v] for v in self.voiced]
        self.sizes = np.array([len(p) for p in ps], float)
        self.spans = np.array([max(p) - min(p) for p in ps], float)
        self.centers = np.array([sum(p) / len(p) for p in ps], float)
        self._kept = {}

    def keep(self, gap):
        """Indexes of the chords to keep when they must be at least gap seconds apart."""
        if gap not in self._kept:
            self._kept[gap] = _choose(self.chords, self.weights, gap)
        return self._kept[gap]

    def played(self, keep):
        t = self.times[keep]
        return t, _effort(t, self.sizes[keep], self.spans[keep], self.centers[keep])

    def left(self, keep):
        """How much of the hand's line is still there, 0..1."""
        kept = sum(self.weights[i][0] for i in keep if not self.weights[i][1])
        return kept / self.line if self.line else 1.0

    def notes(self, keep):
        chords, out = self.chords, []
        for a, i in enumerate(keep):
            j = keep[a + 1] if a + 1 < len(keep) else len(chords)
            t = chords[i][0].time_sec
            until = chords[j][0].time_sec if j < len(chords) else math.inf
            # ring through what was left out, but keep the original's rests
            sound = max(n.time_sec + n.duration_sec for c in chords[i:j] for n in c)
            for n in self.voiced[i]:
                end = n.time_sec + n.duration_sec
                if j > i + 1:
                    end = max(end, min(sound, until - 0.03))
                if self.single or end > until + 0.4:
                    end = min(end, max(until - 0.03, t + 0.08))
                out.append(replace(n, duration_sec=max(0.08, end - n.time_sec)))
        return out


def _settle(notes, low, high):
    """Keep every note inside the level's keys, and drop doubled ones."""
    out, busy = [], {}
    for n in sorted(notes, key=lambda n: (n.time_sec, n.pitch)):
        p = n.pitch
        while p < low:
            p += 12
        while p > high:
            p -= 12
        if busy.get(p, -1.0) > n.time_sec - 0.02:   # that key is still down
            prev = next(m for m in reversed(out) if m.pitch == p)
            if n.time_sec - prev.time_sec < 0.06:
                continue
            prev.duration_sec = max(0.05, n.time_sec - prev.time_sec - 0.02)
        busy[p] = n.time_sec + n.duration_sec
        out.append(replace(n, pitch=p))
    return out


def _calm_bass(notes):
    """EASY: bass notes hop at most an octave, moving to the nearest octave when they would."""
    last = None
    for n in notes:
        if n.hand == LEFT:
            if last is not None:
                while n.pitch - last > 12 and n.pitch - 12 >= 36:
                    n.pitch -= 12
                while last - n.pitch > 12 and n.pitch + 12 <= 59:
                    n.pitch += 12
            last = n.pitch
    return notes


def _slower(notes, k):
    return notes if k == 1.0 else [replace(n, time_sec=n.time_sec * k,
                                           duration_sec=n.duration_sec * k) for n in notes]


def _thin(song, spec, limit, slow):
    """The song `slow` times slower with as many notes as a rating of `limit` allows: (the
    hands, what to keep of each, how much of the tune is left)."""
    beats = Beats([(t * slow, bar) for t, bar in song.grid])
    played = _slower(song.notes, slow)
    sides = [[n for n in played if n.hand == h] for h in (RIGHT, LEFT)]
    tune = RIGHT if len(sides[RIGHT]) > 0.15 * len(played) else LEFT
    single = spec.notes == (1, 1)
    hands = [_Hand(ns, h, spec.notes[h], spec.span[h], beats, single)
             for h, ns in zip((RIGHT, LEFT), sides)]

    def trial(gaps):
        keep = [hand.keep(gap) for hand, gap in zip(hands, gaps)]
        return keep, _rating([hand.played(k) for hand, k in zip(hands, keep)])

    def fullest(lo, hi, best, gaps):
        """The smallest gap that is easy enough: lo is too hard, hi (best) is all right."""
        for _ in range(7):
            mid = math.sqrt(lo * hi)
            found = trial(gaps(mid))
            if found[1] <= limit:
                hi, best = mid, found
            else:
                lo = mid
        return hi, best

    def both(gap):
        return [gap if h == tune else gap * spec.bass for h in (RIGHT, LEFT)]

    best = trial(both(spec.gap))
    if best[1] > limit:
        gap, best = fullest(spec.gap, 1.6, trial(both(1.6)), both)
        gaps = both(gap)
        for h in (tune, RIGHT + LEFT - tune):       # one hand may have room for more: in even
            if best[1] < limit - 0.3:               # 16ths the gap leaves all or half of them
                gaps[h], best = fullest(min(spec.gap, gaps[h]), gaps[h], best,
                                        lambda g: [g if i == h else x for i, x in enumerate(gaps)])
    return hands, best[0], hands[tune].left(best[0][tune])


def reduce_to(song: SongData, level: str, limit: float):
    """The song with notes left out until its rating is at most `limit`, and what else the level
    asks for: (notes, how many times slower they are played)."""
    spec = SPEC[level]
    best = None
    most = LONGEST / max(1.0, song.duration_sec - song.first_note_sec)
    for slow in spec.slow:
        if best and slow > most:
            break
        hands, keep, left = _thin(song, spec, limit, slow)
        score = left - 0.22 * (slow - 1.0)
        if best is None or score > best[0]:
            best = (score, hands, keep, slow)
        if left >= KEEP_TUNE:
            break
    _, hands, keep, slow = best
    notes = [n for hand, k in zip(hands, keep) for n in hand.notes(k)]
    notes.sort(key=lambda n: (n.time_sec, n.pitch))
    if spec.notes == (1, 1):
        notes = _calm_bass(notes)
    return _settle(notes, spec.low, spec.high), slow


# ── Adding notes ──────────────────────────────────────────────────
class _Harmony:
    """What is sounding when: the pitch classes an added note may have."""

    def __init__(self, notes):
        self.notes = notes
        self.starts = [n.time_sec for n in notes]
        self.longest = max((n.duration_sec for n in notes), default=0.0)

    def at(self, t0, t1):
        """Pitch classes sounding between t0 and t1, those heard longest first, without any
        that rub against a stronger one (a semitone apart)."""
        weight = {}
        i = bisect.bisect_left(self.starts, t0 - self.longest - 0.01)
        while i < len(self.notes) and self.starts[i] < t1:
            n = self.notes[i]
            sounding = min(t1, n.time_sec + n.duration_sec) - max(t0, n.time_sec)
            if sounding > 0.02:
                pc = n.pitch % 12
                weight[pc] = weight.get(pc, 0.0) + sounding * (1.3 if n.hand == LEFT else 1.0)
            i += 1
        out = []
        for pc in sorted(weight, key=weight.get, reverse=True):
            if all((pc - o) % 12 not in (1, 11) for o in out):
                out.append(pc)
        return out[:4]


ADDED = -1                       # .track of notes the arranger made up


def _add(notes, pitch, like, start, dur, vel, hand):
    notes.append(MidiNote(pitch=pitch, time_sec=start, duration_sec=max(0.06, dur),
                          velocity=max(20, min(120, int(vel))), track=ADDED, hand=hand,
                          beat=like.beat))


def _octaves(notes, hand, strong, beats, low, high):
    """Double a hand's line at the octave, where there is time to play it."""
    own = clusters([n for n in notes if n.hand == hand and n.track != ADDED])
    extra = []
    for i, c in enumerate(own):
        line = _outer(c, hand)
        ps = [n.pitch for n in c]
        t = line.time_sec
        room = own[i + 1][0].time_sec - t if i + 1 < len(own) else 1.0
        if beats.strength(t) < strong or room < (0.17 if hand == LEFT else 0.13):
            continue
        p = line.pitch - 12
        if hand == RIGHT and p < 48:
            p = line.pitch + 12
        if max(ps + [p]) - min(ps + [p]) > 12 or len(ps) > 3 or p in ps or not low <= p <= high:
            continue
        _add(extra, p, line, t, line.duration_sec, line.velocity * 0.82, hand)
    return extra


def _chords(notes, harmony, beats, strong):
    """Fill the right hand's octaves and single notes with a chord note in between."""
    extra = []
    for c in clusters([n for n in notes if n.hand == RIGHT]):
        ps = sorted(n.pitch for n in c)
        line = _outer(c, RIGHT)
        if (len(ps) > 3 or line.duration_sec < 0.2 or beats.strength(line.time_sec) < strong
                or line.pitch < 55 or line.track == ADDED):
            continue
        pcs = harmony.at(line.time_sec, line.time_sec + min(0.5, line.duration_sec))
        inside = [p for p in range(line.pitch - 9, line.pitch - 2)
                  if p % 12 in pcs and all(abs(p - q) > 2 for q in ps) and p > ps[-1] - 12]
        if inside:
            _add(extra, inside[-1], line, line.time_sec, line.duration_sec, line.velocity * 0.72,
                 RIGHT)
    return extra


def _fill(extra, harmony, hand, like, t, until, step, ladder_of):
    """A broken chord between two chords of a hand: a note every `step` seconds, walking up
    and down the chord notes that ladder_of(pitch classes) offers."""
    n = int(round((until - t) / step)) - 1
    if n < 1 or until - t < step * 1.6:
        return
    gap = (until - t) / (n + 1)
    ladder = ladder_of(harmony.at(t, min(until, t + 1.0)))
    if len(ladder) < 2:
        return
    walk = ladder + ladder[-2:0:-1]
    soft = 0.78 if hand == LEFT else 0.62 if ladder[0] < like.pitch else 0.5
    for j in range(n):
        _add(extra, walk[j % len(walk)], like, t + gap * (j + 1), gap * 1.05,
             like.velocity * soft, hand)


def _ripples(notes, harmony, step, end):
    """Broken chords in the left hand's rests, up from the bass and back."""
    left = clusters([n for n in notes if n.hand == LEFT])
    right = [n for n in notes if n.hand == RIGHT]
    starts = [n.time_sec for n in right]
    extra = []
    for i, c in enumerate(left):
        t = c[0].time_sec
        until = left[i + 1][0].time_sec if i + 1 < len(left) else min(end, t + 2.0)
        base = min(n.pitch for n in c)
        k = bisect.bisect_left(starts, t - 0.05)
        above = [n.pitch for n in right[k:k + 12] if n.time_sec < until]
        top = min(min(above, default=84) - 1, base + 19)
        _fill(extra, harmony, LEFT, min(c, key=lambda n: n.pitch), t, until, step,
              lambda pcs: [p for p in range(base + 3, top + 1) if p % 12 in pcs])
    return extra


def _cascades(notes, harmony, step, end):
    """Broken chords around the right hand's long notes: down from the melody and back up, or,
    where the left hand leaves no room below it, softly above."""
    right = clusters([n for n in notes if n.hand == RIGHT])
    left = [n for n in notes if n.hand == LEFT]
    starts = [n.time_sec for n in left]
    extra = []
    for i, c in enumerate(right):
        line = _outer(c, RIGHT)
        t = line.time_sec
        until = right[i + 1][0].time_sec if i + 1 < len(right) else min(end, t + 1.5)
        until = min(until, t + max(line.duration_sec, step * 2))
        k = bisect.bisect_left(starts, t - 1.0)
        below = [n.pitch for n in left[k:k + 24] if n.time_sec < until]
        floor = max(line.pitch - 14, max(below, default=40) + 1)

        def ladder(pcs):
            down = [p for p in range(line.pitch - 3, floor - 1, -1) if p % 12 in pcs]
            return down if len(down) > 1 else [
                p for p in range(line.pitch + 3, min(100, line.pitch + 16)) if p % 12 in pcs]
        _fill(extra, harmony, RIGHT, line, t, until, step, ladder)
    return extra


def _divisions(song, beat):
    """Into how many notes the song itself divides a beat (2, 4, 8 or 3, 6, 12), as note
    lengths: (those that lie well in the hand, [a virtuoso's, if that is any faster])."""
    beats = Beats(song.grid)
    thirds = sum(1 for n in song.notes if beats.strength(n.time_sec) == 0.25)
    halves = sum(1 for n in song.notes if beats.strength(n.time_sec) in (0.2, 0.38))
    unit = beat / (3 if thirds > halves else 2)
    calm = [unit / k for k in (1, 2, 4) if unit / k >= 0.13]
    fast = [unit / k for k in (1, 2, 3, 4, 6, 8) if unit / k >= 0.095][-1:]
    return calm, [d for d in fast if not calm or d < 0.9 * calm[-1]]


def _versions(song, goal):
    """The song with more and more notes added: [(rating, notes)], from the song itself to the
    first version rated `goal` (or the fullest there is)."""
    harmony, beats, end = _Harmony(song.notes), Beats(song.grid), song.duration_sec

    def octaves(hand, strong):
        keys = (24, 60) if hand == LEFT else (48, 100)
        return lambda ns: _octaves(ns, hand, strong, beats, *keys)

    calm, fast = _divisions(song, _beat_sec(song))
    ripples = [lambda ns, d=d: _ripples(ns, harmony, d, end) for d in calm + fast]
    cascades = [lambda ns, d=d: _cascades(ns, harmony, d, end) for d in calm + fast]
    start = (octaves(LEFT, 0.6), octaves(RIGHT, 0.55))
    more = (octaves(RIGHT, 0.0), lambda ns: _chords(ns, harmony, beats, 0.35), octaves(LEFT, 0.0))
    recipes = [start[:k] for k in range(3)] + [start + (r,) for r in ripples[:len(calm)]]
    recipes += [recipes[-1] + more[:k] for k in (1, 2, 3)]
    recipes += [recipes[-1] + (c,) for c in cascades[:len(calm)]]
    if fast:
        recipes += [start + (ripples[-1],) + more + (c,) for c in cascades[-2:]]

    done = {(): song.notes}
    out = [(rate(song.notes), song.notes)]
    for recipe in recipes[1:]:
        for k in range(1, len(recipe) + 1):              # what it shares with others is ready
            if recipe[:k] not in done:
                source = [replace(n) for n in done[recipe[:k - 1]]]
                done[recipe[:k]] = _settle(source + recipe[k - 1](source), 21, 108)
        notes = done[recipe]
        if len(notes) > len(out[-1][1]):
            out.append((rate(notes), notes))
        if out[-1][0] >= goal:
            break
    return out


@lru_cache(maxsize=1)                                    # (HARD and EXTREME both ask for it)
def _harder_levels(song: SongData, own: str) -> Dict[str, List[MidiNote]]:
    """The levels above a song's own one, with notes added, about evenly apart."""
    above = LEVELS[LEVELS.index(own) + 1:]
    first = song.rating
    goal = max(WANTED["EXTREME"], first + STEP * len(above))
    versions = _versions(song, goal)
    ratings = [r for r, _ in versions]
    top = min(max(ratings), goal)
    out, last = {}, 0
    for k, level in enumerate(above, 1):
        want = min(max(WANTED[level], first + STEP * k), first + (top - first) * k / len(above))
        room = [j for j in range(last + 1, len(versions) - (len(above) - k))
                if ratings[j] > ratings[last]]
        last = min(room, key=lambda j: abs(ratings[j] - want),
                   default=min(last + 1, len(versions) - 1))
        out[level] = versions[last][1]
    return out


def _beat_sec(song):
    if len(song.grid) > 2:
        gaps = sorted(b[0] - a[0] for a, b in zip(song.grid, song.grid[1:]))
        return max(0.2, min(2.0, gaps[len(gaps) // 2]))
    return max(0.2, min(2.0, 60.0 / max(20.0, song.bpm)))


# ── Whole songs ───────────────────────────────────────────────────
def make_level(song: SongData, level: str) -> SongData:
    """The song arranged for a level below or above its own."""
    if not song.rating:
        judge(song)
    rating, own = song.rating, song.difficulty or song.fits
    down = LEVELS.index(own) - LEVELS.index(level)
    if down > 0 or level == "EASY":
        limit = max(1.0, min(SPEC[level].rating, rating - STEP * down))
        notes, slow = reduce_to(song, level, limit)
    else:
        notes, slow = _harder_levels(song, own)[level], 1.0
    out = SongData(title=song.title, filename=song.filename, notes=notes, bpm=song.bpm / slow,
                   grid=[(t * slow, bar) for t, bar in song.grid], meter=song.meter,
                   name=song.name, composer=song.composer, made=True)
    out.measure()
    judge(out)
    return out


def fill_levels(charts: Dict[str, SongData], make=make_level) -> Dict[str, SongData]:
    """Adds the levels that are missing: from the next harder chart there is (fewer notes), or
    from the hardest one (more notes). make(song, level) builds one, e.g. from a cache."""
    have = [lv for lv in LEVELS if lv in charts]
    out = dict(charts)
    for lv in LEVELS:
        if lv in charts or not have:
            continue
        harder = [h for h in have if LEVELS.index(h) > LEVELS.index(lv)]
        song = make(charts[harder[0] if harder else have[-1]], lv)
        if song and song.note_count:
            out[lv] = song
    return {lv: out[lv] for lv in LEVELS if lv in out}

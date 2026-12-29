"""
KeyFall - which hand plays which note.

The highway colours every note by hand (right: cyan, left: pink), Song Select can hand one of
them to the game, and the arranger thins or fills each hand on its own. MIDI files rarely say
who plays what, so assign_hands() works it out when a song is parsed:

  1. from the file's parts (track + channel) when they are the two hands: by their names
     ("right", "LH", "upper" ...) or, failing that, by how high they lie;
  2. otherwise by the shortest path through the song: every chord is cut into a lower and an
     upper part so that both hands stay within reach and move as little as possible.
"""

import re

from game.constants import LEFT, RIGHT

CLUSTER_SEC = 0.035          # notes starting this close together are one chord
MAX_SPAN = 16                # semitones a hand reaches at a stretch (a tenth)

_RIGHT_WORDS = {"right", "rh", "r", "treble", "upper", "up", "high", "soprano", "melody", "discant",
                "droite", "rechts", "rechte", "destra", "derecha", "oben", "righthand"}
_LEFT_WORDS = {"left", "lh", "l", "bass", "lower", "down", "low", "accompaniment", "gauche",
               "links", "linke", "sinistra", "izquierda", "unten", "lefthand"}


def clusters(notes, gap=CLUSTER_SEC):
    """The song's chords: lists of notes that start together (notes sorted by time)."""
    out = []
    for n in notes:
        if out and n.time_sec - out[-1][0].time_sec <= gap:
            out[-1].append(n)
        else:
            out.append([n])
    return out


def assign_hands(notes, part_names=None):
    """Set .hand on every note. notes are sorted by time; note.track is the index of the part
    it comes from and part_names maps those indexes to the names found in the file."""
    if not notes:
        return
    if not _from_parts(notes, part_names or {}):
        _from_reach(notes)


# ── 1. The file's own parts ───────────────────────────────────────
def _hint(name):
    """The hand a part's name speaks of ("RH", "Piano left", "upperStaff" ...), or None."""
    words = {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+", name or "")}
    r, l = bool(words & _RIGHT_WORDS), bool(words & _LEFT_WORDS)
    return RIGHT if r and not l else LEFT if l and not r else None


def _from_parts(notes, names):
    parts = {}
    for n in notes:
        parts.setdefault(n.track, []).append(n)
    if len(parts) < 2:
        return False
    mean = {t: sum(n.pitch for n in ns) / len(ns) for t, ns in parts.items()}
    hand = {t: _hint(names.get(t)) for t in parts}
    if RIGHT in hand.values() and LEFT in hand.values():
        r = [mean[t] for t, h in hand.items() if h == RIGHT]
        l = [mean[t] for t, h in hand.items() if h == LEFT]
        mid = (sum(r) / len(r) + sum(l) / len(l)) / 2
        hand = {t: h if h is not None else (RIGHT if mean[t] >= mid else LEFT)
                for t, h in hand.items()}
    else:                                    # no names: the parts that lie higher are the right
        order = sorted(parts, key=mean.get)
        best, cut = -1.0, None
        for i in range(1, len(order)):       # the cut that leaves the clearest difference
            lo = [n.pitch for t in order[:i] for n in parts[t]]
            hi = [n.pitch for t in order[i:] for n in parts[t]]
            a, b = sum(lo) / len(lo), sum(hi) / len(hi)
            score = (b - a) ** 2 * len(lo) * len(hi)
            if b - a >= 4 and score > best:
                best, cut = score, i
        if cut is None:
            return False
        hand = {t: (LEFT if i < cut else RIGHT) for i, t in enumerate(order)}
    sides = {LEFT: [], RIGHT: []}
    for n in notes:
        sides[hand[n.track]].append(n)
    if min(len(v) for v in sides.values()) < 0.04 * len(notes):
        return False                         # e.g. a melody track on top of a full piano part
    for ns in sides.values():                # one hand has to be able to play its part
        cs = clusters(ns)
        wide = sum(1 for c in cs if len(c) > 5
                   or max(n.pitch for n in c) - min(n.pitch for n in c) > MAX_SPAN + 1)
        if wide > 0.05 * len(cs):
            return False
    for n in notes:
        n.hand = hand[n.track]
    return True


# ── 2. Reach and movement ─────────────────────────────────────────
def _hand_cost(ps):
    """How awkward these pitches are for one hand (0 for anything comfortable)."""
    if not ps:
        return 0.0
    span = ps[-1] - ps[0]
    cost = 4.0 * max(0, len(ps) - 5)
    if span > MAX_SPAN:
        cost += 3.0 + 1.5 * (span - MAX_SPAN)
    elif span > 12:
        cost += 0.6 * (span - 12)
    return cost


def _move_cost(center, t, last):
    """Moving a hand from where it last played: far and fast costs the most."""
    if last is None:
        return 0.0
    where, when = last
    return abs(center - where) * 0.10 / (0.25 + max(0.0, t - when))


def _from_reach(notes):
    """Dynamic programming over the song's chords. A state is how many of the chord's notes the
    left hand takes; along with its cost it carries where each hand was last seen."""
    chords = clusters(notes)
    paths = [(0.0, None, None, None, 0)]     # (cost, left last, right last, back pointer, k)
    trail = []
    for chord in chords:
        ns = sorted(chord, key=lambda n: n.pitch)
        ps = [n.pitch for n in ns]
        t = ns[0].time_sec
        options = []
        for k in range(len(ps) + 1):
            lo, hi = ps[:k], ps[k:]
            c = _hand_cost(lo) + _hand_cost(hi)
            lc = sum(lo) / k if lo else None
            rc = sum(hi) / len(hi) if hi else None
            if lo:
                c += 0.12 * max(0.0, lc - 60)            # the left hand prefers the low half
            if hi:
                c += 0.12 * max(0.0, 57 - rc)
            options.append((c, k, lc, rc))
        cheapest = min(o[0] for o in options)
        options = [o for o in options if o[0] <= cheapest + 8.0]
        new = []
        for c, k, lc, rc in options:
            best = None
            for j, (pc, pl, pr, _, _) in enumerate(paths):
                cost = pc + c
                if lc is not None:
                    cost += _move_cost(lc, t, pl)
                    if rc is None and pr is not None and lc > pr[0]:     # crossing over
                        cost += 0.15 * (lc - pr[0])
                if rc is not None:
                    cost += _move_cost(rc, t, pr)
                    if lc is None and pl is not None and rc < pl[0]:
                        cost += 0.15 * (pl[0] - rc)
                if best is None or cost < best[0]:
                    best = (cost, (lc, t) if lc is not None else pl,
                            (rc, t) if rc is not None else pr, j, k)
            new.append(best)
        trail.append(new)
        paths = new
    j = min(range(len(paths)), key=lambda i: paths[i][0])
    for chord, states in zip(reversed(chords), reversed(trail)):
        _, _, _, back, k = states[j]
        for i, n in enumerate(sorted(chord, key=lambda n: n.pitch)):
            n.hand = LEFT if i < k else RIGHT
        j = back

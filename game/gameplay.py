"""
KeyFall - Gameplay Engine
Handles hit detection, scoring, XP, combos, practice tools and game state

Notes are processed with cursors and per-key queues, so a frame or a key press costs the
same whether a song has 300 notes or 300,000 (the old engine rescanned the whole song every
frame and on every key press).
"""

import bisect
import math
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set
from game.constants import *
from game.midi_handler import MidiNote, SongData

CHORD_WINDOW_SEC = 0.035   # notes starting this close together form one chord (LEARN waits)
LEAD_IN_SEC = 3.6          # from the start of a run to its first note, whatever the speed
RESUME_SEC = 1.6           # after a pause the song starts again this much earlier
FINISH_SEC = 1.6           # after the last note, for the finale
PENDING, HIT, MISSED, SKIPPED = 0, 1, 2, 3
_QUALITY = {"PERFECT": (SCORE_PERFECT, XP_PER_PERFECT),
            "GREAT":   (SCORE_GREAT,   XP_PER_GREAT),
            "GOOD":    (SCORE_GOOD,    XP_PER_GOOD)}


@dataclass
class HitResult:
    note: MidiNote
    quality: str             # PERFECT / GREAT / GOOD / MISS
    offset_ms: float = 0.0   # how far off the beat: < 0 early, > 0 late
    index: int = -1          # the note's place in the song (-1: a stray key press)
    score_earned: int = 0


@dataclass
class GameStats:
    score: int = 0
    combo: int = 0
    max_combo: int = 0
    multiplier: int = 1
    total_notes: int = 0         # the notes the player has to play
    hits_perfect: int = 0
    hits_great: int = 0
    hits_good: int = 0
    misses: int = 0
    xp_earned: int = 0
    offsets: list = field(default_factory=list)   # (song time, ms early (-) or late (+)) per hit
    missed_at: list = field(default_factory=list)                    # song times of the misses
    by_hand: list = field(default_factory=lambda: [[0, 0], [0, 0]])  # [right, left] x [hit, missed]

    @property
    def hit_count(self) -> int:
        return self.hits_perfect + self.hits_great + self.hits_good

    @property
    def judged(self) -> int:
        return self.hit_count + self.misses

    @property
    def accuracy(self) -> float:
        return self.hit_count / self.judged * 100.0 if self.judged else 100.0

    @property
    def full_combo(self) -> bool:
        return self.judged > 0 and self.misses == 0

    @property
    def average_offset(self) -> Optional[float]:
        """Average ms early (-) or late (+), None before there are enough hits to tell."""
        if len(self.offsets) < 8:
            return None
        ms = sorted(o for _, o in self.offsets)
        cut = len(ms) // 10                       # (without the wildest tenth on either side)
        ms = ms[cut:len(ms) - cut]
        return sum(ms) / len(ms)

    def get_grade(self) -> str:
        judged = self.judged
        if judged and self.hits_perfect == judged:
            return "GODLIKE"
        if judged and self.hits_perfect + self.hits_great == judged:
            return "SS"
        if self.full_combo:
            return "S"
        acc = self.accuracy
        return "A" if acc >= 90 else "B" if acc >= 78 else "C" if acc >= 62 else "F"


class XPSystem:
    """Manages player XP and level progression."""

    def __init__(self, current_xp: int = 0):
        self.total_xp = current_xp

    @property
    def level(self) -> int:
        return max(1, bisect.bisect_right(LEVEL_THRESHOLDS, self.total_xp))

    @property
    def xp_in_level(self) -> int:
        return self.total_xp - LEVEL_THRESHOLDS[self.level - 1]

    @property
    def xp_for_next_level(self) -> Optional[int]:
        """XP between this level and the next one (None at the top level)."""
        lv = self.level
        return LEVEL_THRESHOLDS[lv] - LEVEL_THRESHOLDS[lv - 1] if lv < len(LEVEL_THRESHOLDS) else None

    @property
    def level_progress(self) -> float:
        """0.0 to 1.0 progress through current level."""
        needed = self.xp_for_next_level
        return min(1.0, self.xp_in_level / needed) if needed else 1.0

    @property
    def rank(self) -> str:
        return RANKS[min(len(RANKS) - 1, (self.level - 1) * len(RANKS) // len(LEVEL_THRESHOLDS))]

    def add_xp(self, amount: int) -> bool:
        """Returns True if leveled up."""
        old_level = self.level
        self.total_xp += amount
        return self.level > old_level


class GameplayEngine:
    """
    Manages gameplay: timing, hit detection, scoring, modes.

    HARD     (PERFORM) the song keeps going; late notes and badly timed presses are misses.
    EASY     (LEARN) the song stops when a chord reaches the hit line and continues once
             every note of it has been played. Nothing is counted as a miss.
    TESTING  (WATCH) every note is played automatically; the run is not scored.

    player: None when the player has both hands, or RIGHT / LEFT to play one of them while the
    game plays the other.
    """

    def __init__(self, song: SongData, mode: str = MODE_HARD, player: Optional[int] = None):
        self.song = song
        self.mode = mode
        self.player = player

        self.is_playing = False
        self.song_complete = False
        self.used_autoplay = (mode == MODE_TESTING)   # autoplayed runs earn no XP/leaderboard
        self.used_tools = False                       # nor do runs with jumps, loops, new speeds
                                                      # or parts played in another mode

        # Song clock: (wall - start - paused) * speed - offset, frozen while paused.
        self._start_wall_time: float = 0.0
        self._total_pause: float = 0.0
        self._pause_start: float = 0.0
        self._pause_reasons: Set[str] = set()   # "menu" = pause menu, "wait" = LEARN waiting
        self._time_offset: float = 0.0
        self._playback_speed: float = 1.0
        self.current_time: float = 0.0
        self.loop: Optional[tuple] = None       # (from, to) in song seconds
        self._run_up_to = -math.inf             # where the song was paused: until there, notes
                                                # that were played already come by once more

        notes = song.notes
        self._starts = [n.time_sec for n in notes]
        self.state = bytearray(len(notes))       # PENDING / HIT / MISSED / SKIPPED per note
        self._mine = [player is None or n.hand == player for n in notes]
        self._paid = bytearray(len(notes))       # notes that have earned their XP
        self._play_cursor = 0                    # next note the game may have to play
        self._miss_cursor = 0                    # next note that can still become a miss
        self._wait_cursor = 0                    # LEARN: next chord to wait for
        self._by_pitch: Dict[int, List[int]] = {}
        self._by_class: Dict[tuple, List[int]] = {}   # (hand, pitch class) -> notes
        for i, n in enumerate(notes):
            if self._mine[i]:
                self._by_pitch.setdefault(n.pitch, []).append(i)
                self._by_class.setdefault((n.hand, n.pitch % 12), []).append(i)
        self._first_open: Dict[int, int] = {}    # id of a queue -> its first unplayed place
        self._waiting: Dict[int, int] = {}       # LEARN: pitch -> note index still to play
        self._brought: Dict[tuple, List[int]] = {}    # (hand, pitch class) -> the notes that two
                                                 # other letters just played, see brought_in()
        self.stats = GameStats(total_notes=sum(self._mine))
        last_on = notes[-1].time_sec if notes else 0.0
        self.last_note_sec = max((n.time_sec for i, n in enumerate(notes) if self._mine[i]),
                                 default=last_on)
        self._end_sec = max(last_on + 0.6, min(song.duration_sec, last_on + 4.0))

        # Callback for a note the game plays: fn(note, index, mine)
        self.on_auto_note = None
        # Callback for the jump from the end of a practice loop back to its start: fn()
        self.on_loop = None

        self._lane_pitch_map: List[int] = sorted({n.pitch for n in notes})

    @property
    def lane_pitch_map(self) -> List[int]:
        return self._lane_pitch_map

    @property
    def scored(self) -> bool:
        """Whether the run can go into the leaderboard."""
        return not (self.used_autoplay or self.used_tools)

    # ── Clock ─────────────────────────────────────────────────────
    @property
    def playback_speed(self) -> float:
        return self._playback_speed

    @playback_speed.setter
    def playback_speed(self, v: float):
        """Before start() this sets the run's speed; during a run the song goes on from where
        it is."""
        v = max(0.1, min(2.0, v))
        if self.is_playing and v != self._playback_speed:
            t = self.song_time_at(time.perf_counter())
            self._playback_speed = v
            self._set_clock(t)
            self.used_tools = True
        self._playback_speed = v

    def song_time_at(self, wall: float) -> float:
        """Song position at wall-clock time `wall` (time.perf_counter())."""
        if self._pause_reasons:
            wall = min(wall, self._pause_start)
        raw = wall - self._start_wall_time - self._total_pause
        return raw * self._playback_speed - self._time_offset

    def start(self, lead_in: float = LEAD_IN_SEC):
        """Start the run `lead_in` real seconds before the first note, so silence at the start
        of a file is skipped and slow speeds don't wait longer."""
        self.is_playing = True
        self._start_wall_time = time.perf_counter()
        self._total_pause = 0.0
        self._pause_reasons.clear()
        self._time_offset = lead_in * self._playback_speed - self.song.first_note_sec
        self.current_time = -self._time_offset

    @property
    def lead_left(self) -> float:
        """Real seconds until the first note is due (negative once it has passed)."""
        return (self.song.first_note_sec - self.current_time) / self._playback_speed

    @property
    def is_paused(self) -> bool:
        return bool(self._pause_reasons)

    def pause(self, reason: str = "menu"):
        if not self.is_playing:
            return
        if not self._pause_reasons:
            self._pause_start = time.perf_counter()
        self._pause_reasons.add(reason)

    def resume(self, reason: str = "menu", run_up: float = 0.0):
        """run_up: start again this many real seconds earlier (played notes stay played)."""
        if reason not in self._pause_reasons:
            return
        self._pause_reasons.discard(reason)
        if not self._pause_reasons:
            self._total_pause += time.perf_counter() - self._pause_start
            if run_up > 0:
                floor = self.song.first_note_sec - LEAD_IN_SEC * self._playback_speed
                now = self.song_time_at(time.perf_counter())
                self._set_clock(max(min(now, floor), now - run_up * self._playback_speed))
                self._run_up_to = now

    def _set_clock(self, song_t: float):
        """Make the song clock read song_t (now, or while it stands still)."""
        wall = self._pause_start if self._pause_reasons else time.perf_counter()
        raw = (song_t + self._time_offset) / self._playback_speed
        self._total_pause = wall - self._start_wall_time - raw
        self.current_time = song_t

    # ── Practice tools (LEARN and WATCH) ──────────────────────────
    def seek(self, t: float):
        """Jump to song time t. Notes from there on can be played again."""
        last = self._starts[-1] if self._starts else 0.0      # (of both hands)
        t = max(self.song.first_note_sec - 1.0, min(last, t))
        if self._waiting:
            self._waiting.clear()
            self.resume("wait")
        self._set_clock(t)
        k = bisect.bisect_left(self._starts, t)
        for i in range(k):
            if self.state[i] == PENDING:
                self.state[i] = SKIPPED
        for i in range(k, len(self.state)):
            self.state[i] = PENDING
        self._play_cursor = self._miss_cursor = self._wait_cursor = k
        self._first_open.clear()
        self._brought.clear()
        self._run_up_to = -math.inf
        self.song_complete = False
        self.used_tools = True

    def set_loop(self, a: Optional[float], b: Optional[float] = None):
        """Repeat the part between a and b until the loop is taken off (set_loop(None))."""
        self.loop = (a, b) if a is not None and b is not None and b - a > 0.5 else None

    def snap(self, t: float) -> float:
        """The start of the bar (or beat) nearest to t, for loop ends."""
        grid = [g for g, bar in self.song.grid if bar] or [g for g, _ in self.song.grid]
        if not grid:
            return t
        i = bisect.bisect_left(grid, t)
        return min(grid[max(0, i - 1):i + 1], key=lambda g: abs(g - t))

    # ── Modes ─────────────────────────────────────────────────────
    def toggle_mode(self):
        modes = [MODE_TESTING, MODE_EASY, MODE_HARD]
        idx = modes.index(self.mode) if self.mode in modes else 0
        self.set_mode(modes[(idx + 1) % len(modes)])

    def set_mode(self, mode: str):
        if mode != self.mode and self.stats.judged:
            self.used_tools = True    # (a song learned note by note is no PERFORM score)
        if mode == MODE_HARD:
            self.loop = None          # PERFORM has no loops, and no key to end one
        if self._waiting and mode != MODE_EASY:
            if mode == MODE_TESTING:  # the game plays the chord it was waiting for
                self._play_cursor = min(self._waiting.values())
            self._waiting.clear()
            self.resume("wait")       # only the wait; a pause-menu pause stays in effect
        self.mode = mode
        if mode == MODE_TESTING:
            self.used_autoplay = True
        # Never replay or wait for notes that are already behind the playhead
        t = self.current_time
        self._play_cursor = max(self._play_cursor, bisect.bisect_left(self._starts, t))
        self._wait_cursor = max(self._wait_cursor,
                                bisect.bisect_left(self._starts, t - HIT_MISS_MS / 1000.0))
        print(f"[Game] Switched to {self.mode}")

    @property
    def is_waiting(self) -> bool:
        return bool(self._waiting)

    def get_waiting_notes(self) -> List[MidiNote]:
        """LEARN: notes still to play before the song continues, lowest first."""
        return [self.song.notes[i] for _, i in sorted(self._waiting.items())]

    # ── Per frame ─────────────────────────────────────────────────
    def update(self, dt: float) -> List[HitResult]:
        """Update game state. Returns list of new HitResults (misses) this frame."""
        if not self.is_playing:
            return []
        self.current_time = self.song_time_at(time.perf_counter())
        if self.is_paused:
            return []
        if self.loop and self.current_time >= self.loop[1]:
            self.seek(self.loop[0])
            self._set_clock(self.loop[0] - 1.0 * self._playback_speed)   # a second to get ready
            if self.on_loop:
                self.on_loop()
        t = self.current_time
        notes, state, n = self.song.notes, self.state, len(self.song.notes)

        # Notes the game plays: all of them (WATCH), or those of the other hand
        watch = self.mode == MODE_TESTING
        while self._play_cursor < n and notes[self._play_cursor].time_sec <= t:
            i = self._play_cursor
            self._play_cursor += 1
            if state[i] == PENDING and (watch or not self._mine[i]):
                state[i] = HIT
                if self.on_auto_note:
                    self.on_auto_note(notes[i], i, self._mine[i])
                if self._mine[i]:
                    self._score(i, "PERFECT", None)
        if self.mode == MODE_EASY:
            self._update_wait(t)
            if self.is_paused:
                return []

        # Notes that passed the hit window without being played
        new_results = []
        cutoff = t - HIT_MISS_MS / 1000.0
        while self._miss_cursor < n and notes[self._miss_cursor].time_sec < cutoff:
            i = self._miss_cursor
            self._miss_cursor += 1
            if state[i] != PENDING:
                continue
            if self.mode == MODE_HARD:
                state[i] = MISSED
                new_results.append(self._register_miss(i))
            else:
                state[i] = SKIPPED     # (dropped by a mode switch: not the player's fault)

        if t >= self._end_sec + FINISH_SEC * self._playback_speed and not self.loop:
            self.song_complete = True
        return new_results

    def _update_wait(self, t: float):
        """LEARN: when the next chord reaches the hit line, stop the clock until it is played."""
        notes, state, n = self.song.notes, self.state, len(self.song.notes)
        while self._wait_cursor < n and (state[self._wait_cursor] != PENDING
                                         or not self._mine[self._wait_cursor]):
            self._wait_cursor += 1
        if self._wait_cursor >= n or notes[self._wait_cursor].time_sec > t:
            return
        first = notes[self._wait_cursor].time_sec
        j = self._wait_cursor
        while j < n and notes[j].time_sec - first <= CHORD_WINDOW_SEC:
            if state[j] == PENDING and self._mine[j]:
                self._waiting[notes[j].pitch] = j
            j += 1
        self.pause("wait")
        self._set_clock(first)   # keep the chord exactly on the hit line

    # ── Input ─────────────────────────────────────────────────────
    def press(self, pitch: int, t_event: Optional[float] = None,
              any_octave: bool = False) -> List[HitResult]:
        """A piano key went down. t_event = time.perf_counter() when it happened (defaults to
        now), so timing is judged from the press itself, not the last frame. any_octave: the
        same key in another octave will do. An empty list means the press hit nothing."""
        if not self._listening():
            return []
        if self._waiting:                        # LEARN: the song is stopped on a chord
            i = self._waiting.get(pitch)
            if i is None and any_octave:
                i = next((j for p, j in self._waiting.items() if p % 12 == pitch % 12), None)
            return self._play_waiting([i]) if i is not None else []
        t = self.song_time_at(time.perf_counter() if t_event is None else t_event)
        queues = [self._by_pitch.get(pitch)]
        i = self._nearest(queues[0], t)
        if any_octave:
            queues = [self._by_class.get((h, pitch % 12)) for h in (RIGHT, LEFT)]
            if i is None:
                found = [j for j in (self._nearest(q, t) for q in queues) if j is not None]
                i = min(found, key=lambda j: abs(self._starts[j] - t), default=None)
        if self._replayed(queues, t, i):
            return []
        if i is not None:
            return [self._hit(i, t)]
        return self._stray(self._by_pitch.get(pitch), pitch, t)

    def press_letter(self, hand: int, pitch_class: int,
                     t_event: Optional[float] = None) -> List[HitResult]:
        """A computer key went down: it stands for a hand and a pitch class, in any octave. It
        plays every note of the chord with that name, and since many keyboards can't send more
        than two or three letters at once, two notes of a hand's chord bring in the rest."""
        if not self._listening() or self.brought_in(hand, pitch_class, t_event):
            return []
        if self._waiting:
            got = [i for i in self._waiting.values()
                   if (self.song.notes[i].hand, self.song.notes[i].pitch % 12) == (hand, pitch_class)]
            return self._play_waiting(self._with_rest(got)) if got else []
        t = self.song_time_at(time.perf_counter() if t_event is None else t_event)
        queue = self._by_class.get((hand, pitch_class))
        i = self._nearest(queue, t)
        if self._replayed([queue], t, i):
            return []
        if i is None:
            pitch = 60 + pitch_class if hand == RIGHT else 48 + pitch_class
            if queue:                            # (feedback goes to the lane it was meant for)
                pitch = self.song.notes[min(queue, key=lambda j: abs(self._starts[j] - t))].pitch
            return self._stray(queue, pitch, t)
        chord = [j for j in self._chord(i) if self.state[j] == PENDING
                 and self.song.notes[j].pitch % 12 == pitch_class]
        return [self._hit(j, t) for j in self._with_rest(chord or [i])]

    def brought_in(self, hand: int, pitch_class: int,
                   t_event: Optional[float] = None) -> List[MidiNote]:
        """The notes a letter stands for, if two other letters of the chord have just played them.
        Whoever presses the whole chord is right as well: this letter is no miss, and it isn't
        the next chord's either. [] when it is a press like any other."""
        got = self._brought.get((hand, pitch_class))
        if not got or not self._listening():
            return []
        t = self.song_time_at(time.perf_counter() if t_event is None else t_event)
        away = abs(self._starts[got[0]] - t)
        i = self._nearest(self._by_class.get((hand, pitch_class)), t)
        if away > self._early_sec() or (i is not None and abs(self._starts[i] - t) < away):
            return []
        del self._brought[(hand, pitch_class)]
        return [self.song.notes[j] for j in got]

    def _replayed(self, queues, t: float, i: Optional[int]) -> bool:
        """In the run-up after a pause the last notes come by once more. Whether a press plays one
        of those along: that is neither a miss nor the next note. i: the unplayed note it would
        hit otherwise (None: none)."""
        near = HIT_MISS_MS / 1000.0
        if t > self._run_up_to + near:
            return False
        if i is not None:
            near = min(near, abs(self._starts[i] - t))
        for queue in queues:
            for j in (queue or ())[bisect.bisect_left(queue or (), t - near,
                                                      key=self._starts.__getitem__):]:
                if self._starts[j] > t + near:
                    break
                if self.state[j] != PENDING:
                    return True
        return False

    def _early_sec(self) -> float:
        """How early a press may be: LEARN takes notes up to a second before they are due."""
        return (HIT_MISS_MS * 5 if self.mode == MODE_EASY else HIT_MISS_MS) / 1000.0

    def _listening(self) -> bool:
        return (self.is_playing and self.mode != MODE_TESTING and "menu" not in self._pause_reasons)

    def _chord(self, i: int) -> List[int]:
        """The notes the same hand plays together with note i (i included)."""
        t, hand = self._starts[i], self.song.notes[i].hand
        lo = bisect.bisect_left(self._starts, t - CHORD_WINDOW_SEC)
        hi = bisect.bisect_right(self._starts, t + CHORD_WINDOW_SEC)
        return [j for j in range(lo, hi) if self._mine[j] and self.song.notes[j].hand == hand]

    def _with_rest(self, hits: List[int]) -> List[int]:
        """hits, plus what is left of a chord of three or more once two of its notes are played."""
        chord = self._chord(hits[0])
        done = [j for j in chord if self.state[j] == HIT or j in hits]
        if len(chord) >= 3 and len(done) >= 2:
            rest = [j for j in chord if self.state[j] == PENDING and j not in hits]
            brought = {}
            for j in rest:
                note = self.song.notes[j]
                brought.setdefault((note.hand, note.pitch % 12), []).append(j)
            self._brought.update(brought)
            return hits + rest
        return hits

    def _play_waiting(self, hits: List[int]) -> List[HitResult]:
        out = []
        for i in hits:
            self._waiting.pop(self.song.notes[i].pitch, None)
            self.state[i] = HIT
            out.append(self._score(i, "GOOD", None))
        if not self._waiting:
            self.resume("wait")
        return out

    def _nearest(self, queue: Optional[List[int]], t: float) -> Optional[int]:
        """The unplayed note of a queue closest to t, inside the hit window."""
        if not queue:
            return None
        early, late = self._early_sec(), HIT_MISS_MS / 1000.0
        k = self._first_open.get(id(queue), 0)
        while k < len(queue) and self.state[queue[k]] != PENDING:
            k += 1
        self._first_open[id(queue)] = k
        best = None
        for i in queue[k:k + 64]:
            ahead = self._starts[i] - t          # > 0: note still coming (early press)
            if ahead > early:
                break
            if self.state[i] != PENDING or ahead < -late:
                continue
            if best is None or abs(ahead) < abs(self._starts[best] - t):
                best = i
        return best

    def _hit(self, i: int, t: float) -> HitResult:
        self.state[i] = HIT
        off = (t - self._starts[i]) * 1000.0
        away = abs(off)
        quality = ("PERFECT" if away <= HIT_PERFECT_MS else
                   "GREAT" if away <= HIT_GREAT_MS else "GOOD")
        # (LEARN takes notes up to a second early: that says nothing about the timing)
        return self._score(i, quality, off if away <= HIT_MISS_MS else None)

    def _stray(self, queue: Optional[List[int]], pitch: int, t: float) -> List[HitResult]:
        """PERFORM: a press with no note in the window is a miss, but only when that key has a
        note coming up (or just gone)."""
        if self.mode != MODE_HARD or not queue:
            return []
        for i in queue[self._first_open.get(id(queue), 0):]:
            if self.state[i] == PENDING:
                if -0.5 < self._starts[i] - t < 2.0:
                    self._break_combo(t, self.song.notes[i].hand)
                    return [HitResult(MidiNote(pitch, t, 0.0, 0, hand=self.song.notes[i].hand),
                                      "MISS")]
                break
        return []

    # ── Scoring ───────────────────────────────────────────────────
    def _score(self, i: int, quality: str, offset_ms: Optional[float]) -> HitResult:
        base, xp = _QUALITY[quality]
        s, note = self.stats, self.song.notes[i]
        score_earned = base * s.multiplier
        s.score += score_earned
        s.combo += 1
        s.max_combo = max(s.max_combo, s.combo)
        s.multiplier = min(COMBO_MULTIPLIER_MAX, 1 + s.combo // 10)
        if not self._paid[i]:                    # (a loop earns its XP once)
            self._paid[i] = 1
            s.xp_earned += xp
        if quality == "PERFECT":
            s.hits_perfect += 1
        elif quality == "GREAT":
            s.hits_great += 1
        else:
            s.hits_good += 1
        s.by_hand[note.hand][0] += 1
        if offset_ms is not None:
            s.offsets.append((note.time_sec, offset_ms))
        return HitResult(note, quality, offset_ms or 0.0, i, score_earned)

    def _break_combo(self, t: float, hand: int):
        s = self.stats
        s.misses += 1
        s.combo = 0
        s.multiplier = 1
        s.by_hand[hand][1] += 1
        s.missed_at.append(t)

    def _register_miss(self, i: int) -> HitResult:
        """A note went by unplayed (PERFORM: also costs points)."""
        note = self.song.notes[i]
        self._break_combo(note.time_sec, note.hand)
        self.stats.score = max(0, self.stats.score - SCORE_PERFECT // 2)
        return HitResult(note, "MISS", 0.0, i)

    def get_song_progress(self) -> float:
        first, end = self.song.first_note_sec, self._end_sec
        return max(0.0, min(1.0, (self.current_time - first) / max(0.1, end - first)))

"""
Tests of the game's logic: no window, no sound, a second or two in all.

    py -3.12 -m unittest discover tests

(The whole game is tested by its self-test, see game/selftest.py.)
"""

import contextlib
import io
import os
import struct
import sys
import tempfile
import unittest

os.environ.update(KEYFALL_SELFTEST="1", KEYFALL_NO_MIDI="1", SDL_VIDEODRIVER="dummy",
                  SDL_AUDIODRIVER="dummy", PYGAME_HIDE_SUPPORT_PROMPT="1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from game import arranger, gameplay, midi_handler, song_library, song_organizer   # noqa: E402
from game.constants import (LEFT, MODE_EASY, MODE_HARD, MODE_TESTING, RIGHT)  # noqa: E402
from game.dynamics import shape                                          # noqa: E402
from game.gameplay import GameplayEngine, GameStats, HIT, LEAD_IN_SEC, XPSystem  # noqa: E402
from game.hands import assign_hands                                      # noqa: E402
from game.midi_file import MidiFileError, read_midi, write_midi          # noqa: E402
from game.midi_handler import MidiInputHandler, MidiNote, MidiParser, SongData   # noqa: E402
from game.save_system import leaderboard_key                             # noqa: E402


def quiet(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args)


def song(*notes, grid=()):
    """notes: (pitch, start, seconds, hand)"""
    s = SongData("t", "", [MidiNote(p, t, d, 80, 0, h, t * 2) for p, t, d, h in notes], grid=list(grid))
    s.measure()
    return s


class Clock:
    """Stands in for time in the engine, so runs are exact."""
    now = 100.0

    @classmethod
    def perf_counter(cls):
        return cls.now


class EngineCase(unittest.TestCase):
    def setUp(self):
        self._time, gameplay.time = gameplay.time, Clock

    def tearDown(self):
        gameplay.time = self._time

    def run_to(self, e, t):
        """Let the song clock reach t in small steps; returns the misses on the way."""
        out = []
        while e.current_time < t and not e.is_waiting:
            Clock.now += 0.01
            out += e.update(0.01)
        return out


class TestClock(EngineCase):
    def test_lead_in_is_the_same_at_every_speed(self):
        for speed in (0.25, 0.5, 1.0):
            e = GameplayEngine(song((60, 7.0, 1, RIGHT)), MODE_HARD)
            e.playback_speed = speed
            e.start()
            self.assertAlmostEqual(e.lead_left, LEAD_IN_SEC)
            Clock.now += LEAD_IN_SEC
            e.update(0.01)
            self.assertAlmostEqual(e.current_time, 7.0)      # silence at the start is skipped

    def test_pause_and_run_up(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (62, 8, 1, RIGHT)), MODE_HARD)
        e.start()
        self.run_to(e, 5.0)
        e.pause()
        Clock.now += 60
        e.update(0.01)
        self.assertAlmostEqual(e.current_time, 5.0, delta=0.02)
        e.resume(run_up=1.5)
        self.assertAlmostEqual(e.current_time, 3.5, delta=0.02)
        self.assertEqual(self.run_to(e, 7.0), [])            # the first note isn't missed twice

    def test_speed_change_keeps_the_place(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (62, 30, 1, RIGHT)), MODE_HARD)
        e.start()
        self.run_to(e, 4.0)
        t = e.song_time_at(Clock.now)
        self.assertTrue(e.scored)
        e.playback_speed = 0.5
        self.assertAlmostEqual(e.song_time_at(Clock.now), t)
        Clock.now += 1
        self.assertAlmostEqual(e.song_time_at(Clock.now), t + 0.5)
        self.assertFalse(e.scored)


class TestJudging(EngineCase):
    def play(self, offset):
        e = GameplayEngine(song((60, 1.0, 1, RIGHT)), MODE_HARD)
        e.start()
        at = Clock.now + LEAD_IN_SEC + offset
        self.run_to(e, 1.0 + offset)
        return e, e.press(60, at)

    def test_windows_and_direction(self):
        for offset, quality in ((0.0, "PERFECT"), (-0.03, "PERFECT"), (0.07, "GREAT"),
                                (-0.15, "GOOD"), (0.19, "GOOD")):
            e, (r,) = self.play(offset)
            self.assertEqual(r.quality, quality, offset)
            self.assertAlmostEqual(r.offset_ms, offset * 1000, places=3)
            self.assertEqual(e.stats.hit_count, 1)

    def test_too_early_is_a_miss_and_the_note_can_still_be_played(self):
        e, (r,) = self.play(-0.5)
        self.assertEqual(r.quality, "MISS")
        self.assertEqual(e.stats.misses, 1)
        self.run_to(e, 1.0)
        self.assertEqual(e.press(60)[0].quality, "PERFECT")

    def test_unplayed_note_is_missed_once(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (62, 2, 1, LEFT)), MODE_HARD)
        e.start()
        misses = self.run_to(e, 5.0)
        self.assertEqual([r.quality for r in misses], ["MISS", "MISS"])
        self.assertEqual(e.stats.by_hand, [[0, 1], [0, 1]])
        self.assertEqual(e.stats.get_grade(), "F")

    def test_any_octave(self):
        for wide, hits in ((False, 0), (True, 1)):
            e = GameplayEngine(song((60, 0, 1, RIGHT)), MODE_HARD)
            e.start()
            self.run_to(e, 0.0)
            self.assertEqual(len(e.press(84, any_octave=wide)), hits)

    def test_letters_play_any_octave_of_their_hand(self):
        e = GameplayEngine(song((48, 0, 1, LEFT), (72, 0, 1, RIGHT), (84, 0, 1, RIGHT)), MODE_HARD)
        e.start()
        self.run_to(e, 0.0)
        self.assertEqual({r.note.pitch for r in e.press_letter(RIGHT, 0)}, {72, 84})
        self.assertEqual({r.note.pitch for r in e.press_letter(LEFT, 0)}, {48})
        self.assertTrue(e.stats.full_combo)

    def test_two_letters_are_enough_for_a_chord(self):
        e = GameplayEngine(song(*[(p, 0, 1, RIGHT) for p in (60, 64, 67, 70)]), MODE_HARD)
        e.start()
        self.run_to(e, 0.0)
        self.assertEqual(len(e.press_letter(RIGHT, 0)), 1)
        self.assertEqual(len(e.press_letter(RIGHT, 4)), 3)
        self.assertEqual(e.stats.hit_count, 4)

    def test_the_third_letter_of_a_chord_is_no_miss(self):
        for mode in (MODE_HARD, MODE_EASY):
            triads = [(p, t, 0.4, RIGHT) for t in (0.0, 0.5) for p in (60, 64, 67)]
            e = GameplayEngine(song(*triads), mode)
            e.start()
            for t in (0.0, 0.5):
                self.run_to(e, t)
                e.press_letter(RIGHT, 0)
                self.assertEqual(len(e.press_letter(RIGHT, 4)), 2)       # brings in the third
                self.assertEqual(e.press_letter(RIGHT, 7), [])
                self.assertEqual(e.stats.hit_count, 3 if t == 0.0 else 6)    # not the next chord's
            self.assertEqual((e.stats.misses, e.stats.combo), (0, 6))

    def test_a_letter_left_out_plays_the_next_chord(self):
        e = GameplayEngine(song(*[(p, t, 0.4, RIGHT) for t in (0.0, 1.0) for p in (60, 64, 67)]),
                           MODE_HARD)
        e.start()
        self.run_to(e, 0.0)
        e.press_letter(RIGHT, 0)
        e.press_letter(RIGHT, 4)
        self.run_to(e, 1.0)
        self.assertEqual([r.note.pitch for r in e.press_letter(RIGHT, 7)], [67])

    def test_playing_along_after_a_pause_is_no_miss(self):
        for press in (lambda e, p: e.press(p), lambda e, p: e.press(p + 12, any_octave=True),
                      lambda e, p: e.press_letter(RIGHT, p % 12)):
            e = GameplayEngine(song(*[(60 + i % 2, i * 0.5, 0.2, RIGHT) for i in range(10)]), MODE_HARD)
            e.start()
            for i in range(5):
                self.run_to(e, i * 0.5)
                press(e, 60 + i % 2)
            self.run_to(e, 2.2)
            e.pause()
            e.resume(run_up=1.6)                             # back to 0.6: 1.0, 1.5 and 2.0 again
            for i in range(2, 10):
                self.run_to(e, i * 0.5)
                press(e, 60 + i % 2)
            self.assertEqual((e.stats.hit_count, e.stats.misses, e.stats.combo), (10, 0, 10))
            self.assertTrue(e.scored)

    def test_a_wrong_key_after_a_pause_still_counts(self):
        e = GameplayEngine(song((60, 0, 0.2, RIGHT), (62, 1.5, 0.2, RIGHT)), MODE_HARD)
        e.start()
        self.run_to(e, 0.0)
        e.press(60)
        self.run_to(e, 0.5)
        e.pause()
        e.resume(run_up=1.6)
        self.run_to(e, 0.0)
        self.assertEqual([r.quality for r in e.press(62)], ["MISS"])

    def test_combo_and_multiplier(self):
        e = GameplayEngine(song(*[(60 + i % 12, i * 0.5, 0.2, RIGHT) for i in range(90)]), MODE_HARD)
        e.start()
        for i in range(90):
            self.run_to(e, i * 0.5)
            e.press(60 + i % 12)
        self.assertEqual((e.stats.combo, e.stats.multiplier), (90, 8))
        self.assertEqual(e.stats.get_grade(), "GODLIKE")


class TestModes(EngineCase):
    def test_learn_waits_for_the_whole_chord(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (64, 0, 1, RIGHT), (67, 2, 1, RIGHT)), MODE_EASY)
        e.start()
        self.run_to(e, 1.0)
        self.assertEqual([n.pitch for n in e.get_waiting_notes()], [60, 64])
        Clock.now += 30
        e.update(0.01)
        self.assertEqual(e.current_time, 0.0)
        self.assertEqual(e.press(61), [])                    # a wrong key changes nothing
        e.press(60)
        self.assertTrue(e.is_waiting)
        e.press(64)
        self.assertFalse(e.is_waiting)
        self.assertEqual(e.stats.misses, 0)

    def test_one_hand_the_game_plays_the_other(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (40, 0, 1, LEFT), (41, 1, 1, LEFT)), MODE_HARD, RIGHT)
        played = []
        e.on_auto_note = lambda n, i, mine: played.append((n.pitch, mine))
        e.start()
        self.run_to(e, 0.0)
        e.press(60)
        self.run_to(e, 3.0)
        self.assertEqual(played, [(40, False), (41, False)])
        self.assertEqual((e.stats.total_notes, e.stats.hit_count, e.stats.misses), (1, 1, 0))
        self.assertTrue(e.scored)

    def test_watch_plays_everything_and_is_not_scored(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (40, 0.5, 1, LEFT)), MODE_TESTING)
        e.start()
        self.run_to(e, 2.0)
        self.assertEqual(bytes(e.state), bytes([HIT, HIT]))
        self.assertFalse(e.scored)

    def test_seek_and_loop(self):
        e = GameplayEngine(song(*[(60, float(i), 0.5, RIGHT) for i in range(20)],
                                grid=[(i * 0.5, i % 4 == 0) for i in range(40)]), MODE_TESTING)
        e.start()
        self.run_to(e, 10.0)
        e.seek(3.2)
        self.assertAlmostEqual(e.current_time, 3.2)
        self.assertEqual(sum(1 for s in e.state if s == HIT), 4)      # 4.0 and later play again
        self.assertEqual(e.snap(3.2), 4.0)
        e.set_loop(4.0, 6.0)
        self.run_to(e, 5.99)
        Clock.now += 0.02
        e.update(0.01)
        self.assertAlmostEqual(e.current_time, 3.0, delta=0.05)       # a second before the loop
        self.assertFalse(e.scored)

    def test_a_loop_past_the_last_note_of_the_hand(self):
        e = GameplayEngine(song((60, 0, 0.2, RIGHT), *[(40, float(i), 0.2, LEFT) for i in range(20)]),
                           MODE_EASY, RIGHT)
        played = []
        e.on_auto_note = lambda n, i, mine: played.append(n.time_sec)
        e.start()
        self.run_to(e, 0.0)
        e.press(60)
        e.seek(15.0)
        self.assertAlmostEqual(e.current_time, 15.0)
        played.clear()
        self.run_to(e, 16.5)
        self.assertEqual(played, [15.0, 16.0])                        # not all since the start

    def test_the_loop_says_when_it_jumps(self):
        e = GameplayEngine(song(*[(60, float(i), 0.5, RIGHT) for i in range(10)]), MODE_TESTING)
        jumps = []
        e.on_loop = lambda: jumps.append(e.current_time)
        e.start()
        e.set_loop(2.0, 4.0)
        for _ in range(1200):
            Clock.now += 0.01
            e.update(0.01)
        self.assertEqual(len(jumps), 2)
        self.assertAlmostEqual(jumps[0], 1.0, delta=0.05)

    def test_perform_has_no_loop(self):
        e = GameplayEngine(song(*[(60, float(i), 0.5, RIGHT) for i in range(10)]), MODE_TESTING)
        e.start()
        e.set_loop(2.0, 4.0)
        e.set_mode(MODE_HARD)
        self.assertIsNone(e.loop)
        self.run_to(e, 15.0)
        self.assertTrue(e.song_complete)

    def test_a_song_learned_note_by_note_is_no_perform_score(self):
        e = GameplayEngine(song((60, 0, 0.2, RIGHT), (62, 1, 0.2, RIGHT)), MODE_EASY)
        e.start()
        e.set_mode(MODE_HARD)
        self.assertTrue(e.scored)                                     # nothing played yet
        e.set_mode(MODE_EASY)
        self.run_to(e, 0.0)
        e.press(60)
        e.set_mode(MODE_HARD)
        self.assertFalse(e.scored)
        self.assertFalse(e.used_autoplay)                             # it still earns XP

    def test_watch_plays_the_chord_that_learn_was_waiting_for(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (64, 0, 1, RIGHT), (67, 1, 1, RIGHT)), MODE_EASY)
        played = []
        e.on_auto_note = lambda n, i, mine: played.append(n.pitch)
        e.start()
        self.run_to(e, 1.0)
        self.assertTrue(e.is_waiting)
        e.press(60)
        e.set_mode(MODE_TESTING)
        self.run_to(e, 1.5)
        self.assertEqual(played, [64, 67])

    def test_a_hand_with_nothing_to_play(self):
        e = GameplayEngine(song((60, 0, 1, RIGHT), (62, 5, 1, RIGHT)), MODE_HARD, LEFT)
        e.start()
        self.assertEqual((e.stats.total_notes, e.last_note_sec), (0, 5))  # it isn't over yet
        e.seek(3.0)
        self.assertAlmostEqual(e.current_time, 3.0)

    def test_the_song_ends(self):
        e = GameplayEngine(song((60, 0, 60, RIGHT)), MODE_TESTING)    # a very long last note
        e.start()
        self.run_to(e, 7.0)
        self.assertTrue(e.song_complete)


class TestStats(unittest.TestCase):
    def test_grades(self):
        for (p, g, o, m), grade in (((5, 0, 0, 0), "GODLIKE"), ((4, 1, 0, 0), "SS"),
                                    ((4, 0, 1, 0), "S"), ((9, 0, 0, 1), "A"), ((8, 0, 0, 2), "B"),
                                    ((7, 0, 0, 3), "C"), ((1, 0, 0, 1), "F")):
            st = GameStats(hits_perfect=p, hits_great=g, hits_good=o, misses=m)
            self.assertEqual(st.get_grade(), grade)

    def test_average_offset_ignores_flukes(self):
        st = GameStats(offsets=[(i, 10.0) for i in range(30)] + [(31, 190.0)])
        self.assertAlmostEqual(st.average_offset, 10.0)

    def test_levels(self):
        for xp, level in ((0, 1), (99, 1), (100, 2), (74999, 19), (75000, 20), (10 ** 6, 20)):
            self.assertEqual(XPSystem(xp).level, level, xp)
        self.assertEqual(XPSystem(0).rank, "Beginner")
        self.assertEqual(XPSystem(75000).rank, "Legend")
        self.assertIsNone(XPSystem(75000).xp_for_next_level)

    def test_old_scores_keep_their_place(self):
        s = song((60, 0, 1, RIGHT))
        s.title, s.difficulty, s.chart = "Song", "HARD", "MEDIUM"
        self.assertEqual(leaderboard_key(s, MODE_HARD, 0.75), "Song | MEDIUM | HARD | 75%")
        self.assertEqual(leaderboard_key(s, MODE_HARD, 1.0, LEFT), "Song | MEDIUM | HARD | 100% | LEFT")


class TestMidiFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "t.mid")

    def tearDown(self):
        self.dir.cleanup()

    def raw(self, *tracks, division=480):
        with open(self.path, "wb") as f:
            f.write(b"MThd" + struct.pack(">IHHH", 6, 1, len(tracks), division))
            for t in tracks:
                f.write(b"MTrk" + struct.pack(">I", len(t)) + t)

    def test_round_trip(self):
        right = [(72, 0, 480, 90), (74, 480, 960, 70)]
        left = [(48, 0, 960, 60)]
        write_midi(self.path, 480, [(0, 500000), (480, 1000000)], [(0, 3, 4)],
                   [("Right hand", 0, right), ("Left hand", 1, left)], "Title", ["credit"])
        s = quiet(MidiParser.parse, self.path)
        self.assertEqual([(n.pitch, round(n.time_sec, 3), round(n.duration_sec, 3), n.velocity, n.hand)
                          for n in s.notes],
                         [(48, 0.0, 1.5, 60, LEFT), (72, 0.0, 0.5, 90, RIGHT), (74, 0.5, 1.0, 70, RIGHT)])
        self.assertEqual(s.meter, (3, 4))

    def test_running_status_and_controller_runs(self):
        body = (b"\x00\xb0\x40\x7f" + b"\x05\x40\x10" * 50 + b"\x00\x90\x3c\x50" + b"\x10\x3c\x00"
                + b"\x00\xff\x2f\x00")
        self.raw(body)
        (n,) = read_midi(self.path).notes
        self.assertEqual(n[:4], (60, 250, 266, 80))

    def test_damaged_file_keeps_the_notes_before_the_damage(self):
        self.raw(b"\x00\x90\x3c\x50\x60\x80\x3c\x00\x00\x90")
        self.assertEqual(len(read_midi(self.path).notes), 1)

    def test_not_midi(self):
        with open(self.path, "wb") as f:
            f.write(b"hello, this is no music at all")
        with self.assertRaises(MidiFileError):
            read_midi(self.path)
        self.assertIsNone(quiet(MidiParser.parse, self.path))

    def test_drums_and_doubled_notes_are_dropped(self):
        write_midi(self.path, 480, [], [], [("a", 0, [(60, 0, 240, 80)]), ("b", 1, [(60, 0, 480, 90)]),
                                            ("drums", 9, [(36, 0, 100, 100)])])
        (n,) = quiet(MidiParser.parse, self.path).notes
        self.assertEqual((n.velocity, n.duration_sec), (90, 0.5))

    def test_upbeat_moves_the_bar_lines(self):
        """Three quarters to the bar, starting with an upbeat of one: bars begin at beat 1."""
        bass = [(36, t * 480, (t + 1) * 480, 90) for t in range(1, 40, 3)]
        tune = [(72 + t % 3, t * 480, (t + 1) * 480, 80) for t in range(0, 40)]
        write_midi(self.path, 480, [], [(0, 3, 4)], [("right", 0, tune), ("left", 1, bass)])
        s = quiet(MidiParser.parse, self.path)
        self.assertEqual([round(t * 2) for t, bar in s.grid if bar][:4], [1, 4, 7, 10])


class TestHands(unittest.TestCase):
    def test_from_track_names(self):
        notes = [MidiNote(50, 0, 1, 80, 0), MidiNote(70, 0, 1, 80, 1)]
        assign_hands(notes, {0: "RH", 1: "LH"})              # crossed hands: the names win
        self.assertEqual([n.hand for n in notes], [RIGHT, LEFT])

    def test_from_reach(self):
        """One track: an oom-pah bass under a melody."""
        notes = []
        for i in range(8):
            notes += [MidiNote(43, i, 0.4, 80), MidiNote(76 + i % 3, i, 0.4, 80),
                      MidiNote(55, i + 0.5, 0.4, 80), MidiNote(59, i + 0.5, 0.4, 80)]
        notes.sort(key=lambda n: (n.time_sec, n.pitch))
        assign_hands(notes)
        for n in notes:
            self.assertEqual(n.hand, RIGHT if n.pitch >= 70 else LEFT, n)


class TestDynamics(unittest.TestCase):
    def notes(self, loud):
        """Chords in both hands under a little tune, four beats to the bar."""
        out = []
        for i in range(32):
            for p, h in ((48, LEFT), (55, LEFT), (64, RIGHT), (72 + i % 5, RIGHT)):
                out.append(MidiNote(p, i * 0.5, 0.5, loud(len(out)), 0, h))
        return out

    def test_flat_files_get_dynamics(self):
        ns = self.notes(lambda i: 90)
        shape(ns, [(i * 0.5, i % 4 == 0) for i in range(33)])
        for c in zip(*[iter(ns)] * 4):                   # the tune is the loudest of its chord
            self.assertEqual(max(c, key=lambda n: n.velocity), c[3])
        self.assertGreater(ns[16 * 4 + 3].velocity, ns[17 * 4 + 3].velocity)     # and beat 1
        self.assertGreater(len({n.velocity for n in ns}), 8)

    def test_shaped_files_are_left_alone(self):
        ns = self.notes(lambda i: 50 + i * 7 % 23)
        before = [n.velocity for n in ns]
        shape(ns, [])
        self.assertEqual([n.velocity for n in ns], before)


class TestArranger(unittest.TestCase):
    def piece(self, step=0.15):
        """A busy piece: running right hand over broken chords, 4/4."""
        notes = []
        for i in range(240):
            t = i * step
            notes.append((72 + (i * 5) % 13, t, step, RIGHT))
            if i % 2 == 0:
                notes.append((40 + (i // 2 * 7) % 17, t, step * 2, LEFT))
        s = song(*notes, grid=[(i * step * 4, i % 4 == 0) for i in range(61)])
        arranger.judge(s)
        s.difficulty = "EXTREME"
        return s

    def test_levels_get_harder(self):
        charts = arranger.fill_levels({"EXTREME": self.piece()})
        self.assertEqual(list(charts), arranger.LEVELS)
        ratings = [c.rating for c in charts.values()]
        self.assertEqual(ratings, sorted(ratings))
        self.assertLessEqual(ratings[0], arranger.SPEC["EASY"].rating)
        self.assertLessEqual(ratings[1], arranger.SPEC["MEDIUM"].rating)

    def test_easy_is_one_note_per_hand_within_61_keys(self):
        easy = arranger.make_level(self.piece(), "EASY")
        for hand in (RIGHT, LEFT):
            ns = [n for n in easy.notes if n.hand == hand]
            self.assertTrue(ns)
            for a, b in zip(ns, ns[1:]):
                self.assertLessEqual(a.time_sec + a.duration_sec, b.time_sec + 1e-6)
        self.assertGreaterEqual(easy.min_pitch, 36)
        self.assertLessEqual(easy.max_pitch, 96)

    def test_added_notes_belong_to_the_harmony(self):
        """Harder levels of C major chords contain nothing but C, E and G."""
        notes = []
        for i in range(24):
            notes += [(48, i * 2.0, 2.0, LEFT), (64 + (i % 2) * 3, i * 2.0, 1.0, RIGHT),
                      (72, i * 2.0 + 1, 1.0, RIGHT), (67, i * 2.0, 2.0, RIGHT)]
        s = song(*sorted(set(notes), key=lambda n: (n[1], n[0])),
                 grid=[(i * 0.5, i % 4 == 0) for i in range(96)])
        arranger.judge(s)
        s.difficulty = "EASY"
        for level in ("MEDIUM", "HARD", "EXTREME"):
            made = arranger.make_level(s, level)
            self.assertGreater(len(made.notes), len(s.notes))
            self.assertLessEqual({n.pitch % 12 for n in made.notes}, {0, 4, 7})
            busy = {}
            for n in made.notes:                             # and no key is struck while it is down
                self.assertLessEqual(busy.get(n.pitch, -1), n.time_sec + 1e-6)
                busy[n.pitch] = n.time_sec + n.duration_sec

    def test_full_chords_are_not_easy(self):
        slow = [(48, LEFT), (72, RIGHT)], [(48, LEFT), (55, LEFT), (64, RIGHT), (67, RIGHT), (72, RIGHT)]
        for chord, level in zip(slow, ("EASY", "MEDIUM")):
            s = song(*[(p, i * 1.0, 0.9, h) for i in range(40) for p, h in chord])
            arranger.judge(s)
            self.assertEqual(s.fits, level)

    def test_easy_does_not_last_forever(self):
        s = self.piece()
        long = song(*[(n.pitch, n.time_sec + s.duration_sec * k, n.duration_sec, n.hand)
                      for k in range(8) for n in s.notes])
        arranger.judge(long)
        self.assertLess(arranger.make_level(long, "EASY").duration_sec, 1.02 * long.duration_sec)

    def test_empty_and_tiny_songs(self):
        self.assertEqual(arranger.rate([]), 1.0)
        s = song((60, 0, 1, RIGHT))
        s.rating, s.difficulty = 1.0, "EASY"
        for level in arranger.LEVELS:
            self.assertTrue(arranger.make_level(s, level).notes)


class TestLibrary(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.keep = song_library.SONGS_DIR, song_library.CACHE_DIR
        song_library.SONGS_DIR = os.path.join(self.dir.name, "songs")
        song_library.CACHE_DIR = os.path.join(self.dir.name, "cache")

    def tearDown(self):
        song_library.close_cache()
        song_library.SONGS_DIR, song_library.CACHE_DIR = self.keep
        self.dir.cleanup()

    def add(self, name, n=40, step=240):
        path = os.path.join(song_library.SONGS_DIR, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_midi(path, 480, [], [], [("right", 0, [(60 + i % 12, i * step, (i + 1) * step, 80) for i in range(n)]),
                                       ("left", 1, [(40 + i % 5, i * step, (i + 1) * step, 80) for i in range(0, n, 4)])])

    def scan(self):
        return {e.title: e for e in quiet(song_library.scan_songs_library)}

    def test_every_song_has_four_levels(self):
        self.add("One/easy.mid")
        self.add("Two/anything.mid", 200, 60)
        self.add("Three/hard/file.mid")
        with open(os.path.join(song_library.SONGS_DIR, "One", "info.txt"), "w", encoding="utf-8") as f:
            f.write("title: Eins\nauthor: Jemand\nwork: Op. 1\ncredit: Me\n")
        lib = self.scan()
        self.assertEqual(sorted(lib), ["Eins", "Three", "Two"])
        for e in lib.values():
            self.assertEqual(e.available_difficulties, song_library.DIFFICULTY_ORDER)
        one = lib["Eins"]
        self.assertEqual((one.author, one.work, one.credit), ("Jemand", "Op. 1", "Me"))
        self.assertFalse(one.difficulties["EASY"].made)
        self.assertTrue(one.difficulties["HARD"].made)
        self.assertEqual(one.difficulties["EASY"].title, "One")          # scores use the folder
        self.assertFalse(lib["Three"].difficulties["HARD"].made)

    def test_a_single_file_takes_the_level_it_fits(self):
        self.add("Fast/x.mid", 400, 40)
        charts = self.scan()["Fast"].difficulties
        real = [d for d, s in charts.items() if not s.made]
        self.assertEqual(real, [charts[real[0]].fits])
        self.assertEqual(charts[real[0]].chart, "MEDIUM")                # as in older versions

    def test_cache_gives_the_same_songs(self):
        self.add("One/medium.mid")
        def shape(lib):
            return {(t, d): [(n.pitch, round(n.time_sec, 3), n.hand) for n in s.notes]
                    for t, e in lib.items() for d, s in e.difficulties.items()}
        def built(*args):
            self.fail("built again")
        first = shape(self.scan())
        parse, song_library.MidiParser.parse = song_library.MidiParser.parse, built
        make, arranger.make_level = arranger.make_level, built
        try:
            self.assertEqual(shape(self.scan()), first)
            song_library.close_cache()                                   # the next start
            self.assertEqual(shape(self.scan()), first)
        finally:
            song_library.MidiParser.parse, arranger.make_level = parse, make

    def test_a_broken_cache_is_replaced(self):
        self.add("One/medium.mid")
        db = os.path.join(song_library.CACHE_DIR, "songs.db")
        self.scan()
        song_library.close_cache()
        with open(db, "wb") as f:
            f.write(b"not a database " * 500)
        self.assertEqual(len(self.scan()["One"].difficulties), 4)
        lib = self.scan()
        song_library._open_cache()._db.execute("DELETE FROM charts")     # notes gone underneath
        self.assertTrue(lib["One"].difficulties["HARD"].notes)

    def test_changed_and_removed_songs(self):
        self.add("One/medium.mid")
        self.add("Two/medium.mid")
        def count():
            return next(len(s.notes) for s in self.scan()["One"].difficulties.values() if not s.made)
        self.assertEqual(count(), 50)
        self.add("One/medium.mid", 80)
        os.remove(os.path.join(song_library.SONGS_DIR, "Two", "medium.mid"))
        self.assertEqual(count(), 100)
        names = song_library._open_cache()._facts
        self.assertTrue(names and all("two" not in os.path.normpath(n).split(os.sep) for n in names))

    def test_empty_folder_offers_the_demo(self):
        (e,) = self.scan().values()
        self.assertEqual(len(e.difficulties), 4)


class TestOrganizer(unittest.TestCase):
    def test_loose_files_get_folders_windows_can_make(self):
        keep = song_organizer.SONGS_DIR
        with tempfile.TemporaryDirectory() as d:
            song_organizer.SONGS_DIR = d
            try:
                for name in ("Plain.mid", "Space .mid", "Etc...mid"):
                    open(os.path.join(d, name), "wb").close()
                self.assertEqual(quiet(song_organizer.organize_flat_midis), ["Etc", "Plain", "Space"])
                self.assertEqual(sorted(os.listdir(d)), ["Etc", "Plain", "Space"])
                self.assertTrue(os.path.exists(os.path.join(d, "Space", "medium", "Space .mid")))
            finally:
                song_organizer.SONGS_DIR = keep


class FakePorts:
    """Stands in for mido: MIDI inputs that can be plugged in and out."""

    def __init__(self):
        self.ports, self.open = [], None

    def Backend(self, name):
        return self

    def get_input_names(self):
        return list(self.ports)

    def open_input(self, name, callback=None):
        self.open = name
        return contextlib.closing(self)               # (anything with a close())

    def close(self):
        self.open = None


class TestMidiInput(unittest.TestCase):
    def test_plugging_in_and_out(self):
        fake = FakePorts()
        keep = midi_handler.mido, midi_handler.MIDO_AVAILABLE, midi_handler._input_count
        midi_handler.mido, midi_handler.MIDO_AVAILABLE = fake, True
        midi_handler._input_count = lambda: len(fake.ports)
        try:
            m = quiet(MidiInputHandler)
            heard = []
            m.on_live = lambda *ev: heard.append(ev)
            look = lambda: quiet(m._look_around)              # noqa: E731
            self.assertFalse(quiet(m.connect))
            self.assertIsNone(look())
            fake.ports = ["loopMIDI 0", "Piano 1"]
            self.assertEqual((look(), m.selected_port), ("found", "Piano 1"))
            self.assertIsNone(look())
            m._pressed_keys.add(60)
            fake.ports = ["loopMIDI 0"]                       # unplugged while a key is down
            self.assertEqual((look(), m.selected_port), ("lost", None))
            self.assertIn(("off", 60, 0), heard)
            self.assertEqual((look(), m.selected_port), ("found", "loopMIDI 0"))
            m.wanted = "Piano"
            fake.ports = ["loopMIDI 0", "Pads 1", "Piano 2"]  # the chosen one is back
            self.assertEqual((look(), m.selected_port), ("found", "Piano 2"))
        finally:
            midi_handler.mido, midi_handler.MIDO_AVAILABLE, midi_handler._input_count = keep

    def test_pick(self):
        m = MidiInputHandler()
        ports = ["loopMIDI Port 0", "Digital Piano 1", "Pads 2"]
        self.assertEqual(m.pick(ports), "Digital Piano 1")
        m.wanted = "Pads 7"                                  # Windows renumbers ports
        self.assertEqual(m.pick(ports), "Pads 2")
        self.assertEqual(m.pick(["loopMIDI Port 0"]), "loopMIDI Port 0")
        self.assertIsNone(m.pick([]))


if __name__ == "__main__":
    unittest.main()

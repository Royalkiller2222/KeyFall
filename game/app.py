"""
KeyFall - App
Owns the window and the main loop and switches between the screens (menus, gameplay, pause,
results, settings, free play). What happens during a song is put together here: keys, MIDI and
mouse go to the engine, and its answers go to the sound and the renderer. The gameplay
overlays (countdown, LEARN's prompt, messages) live here too, drawn with the UI kit in game.ui.
"""

import math
import os
import sys
import time
from typing import Dict, List, Optional

import pygame

from game import selftest, ui
from game.audio import AudioManager
from game.constants import *
from game.freeplay import FreePlay
from game.gameplay import GameplayEngine, RESUME_SEC, XPSystem
from game.menus import MainMenu, MusicStage
from game.midi_handler import MidiInputHandler, SongData
from game.pause_menu import PauseMenu
from game.renderer import GOLD, HAND_COLORS, HighwayRenderer, LETTERS, LETTERS_MORE
from game.results import ResultsScreen
from game.save_system import (add_leaderboard_entry, leaderboard_key, load_save, save_game,
                              set_song_options, song_options)
from game.settings_screen import SettingsScreen
from game.song_library import DIFFICULTY_COLORS, SongEntry, scan_songs_library
from game.song_organizer import organize_flat_midis
from game.song_select import SongSelectMenu
from game.update_check import UpdateChecker
from game.version import VERSION

# The computer keys that play a song: key -> (hand, pitch class). Two rows of the keyboard are
# two octaves of a piano, one for each hand, and a key plays its note in whatever octave the
# song has it, so every song can be played. (Free Play's piano has the same layout.)
SONG_KEYS = {ui.CAP_KEYS[c]: (hand, pc) for hand in (RIGHT, LEFT)
             for pc, c in enumerate(LETTERS[hand])}
SONG_KEYS.update({ui.CAP_KEYS[c]: (RIGHT, pc) for c, pc in LETTERS_MORE.items()})

SPEEDS = [0.25, 0.5, 0.75, 1.0]
SEEK_SEC = 5.0           # one press of ← or → in LEARN and WATCH


class App:
    POINTER_SHOW = 2.5     # s the pointer (and the song's keys) stay up after the mouse moves
    SAVE_DELAY = 0.8       # s after the last change to a song's sound before it's saved
    MIDI_CHECK = 2.0       # s between looks for a MIDI keyboard that was plugged in or out

    def __init__(self):
        # Must come before pygame.init(), which opens the mixer with default settings
        # (allowedchanges=0: always stereo to us, whatever the speakers are)
        pygame.mixer.pre_init(44100, -16, 2, 512, allowedchanges=0)
        pygame.init()
        pygame.display.set_caption(WINDOW_TITLE)
        self._fullscreen = False
        self.screen = pygame.display.set_mode(
            (SCREEN_WIDTH, SCREEN_HEIGHT),
            pygame.DOUBLEBUF | pygame.RESIZABLE)
        self.clock = pygame.time.Clock()

        # Hide system cursor — we draw our own in menus, hide in-game
        pygame.mouse.set_visible(False)
        self._mouse_pos = pygame.mouse.get_pos()
        self._mouse_in = bool(pygame.mouse.get_focused())
        self._cursor_tick = 0.0

        self.save_data = load_save()
        self._save_due = None     # when changes waiting to be saved get written (a time)
        # Settings -> CHECK FOR UPDATES, and a check by itself once a week while the game runs
        self.updates = UpdateChecker(self.save_data, on_change=self._save_soon)
        self._pointer_t = 0.0     # in a song: how much longer the pointer shows
        self.xp_system = XPSystem(self.save_data.get("total_xp", 0))

        self.state = STATE_MENU
        self.audio = AudioManager()
        self._paused_state = STATE_MENU      # where SETTINGS goes back to
        # Menu music starts by itself only in the menus (not in SETTINGS over a paused song)
        self.audio._music_allowed_cb = lambda: self.state == STATE_MENU or (
            self.state == STATE_SETTINGS and self._paused_state == STATE_MENU)
        # Loads the saved soundfont, then renders and starts the menu music - all in one
        # background thread (this used to start the 118 MB soundfont load twice)
        self.audio.apply_settings(self._settings())

        self.midi_input = MidiInputHandler(self._settings().get("midi_in_port", ""))
        self.midi_input.on_live = self._on_live_midi
        self.midi_input.connect()
        self._midi_check = 0.0
        self._sound_change = None            # when a sound device last came or went

        organize_flat_midis()  # auto-organize any flat .mid files
        self.songs: List[SongEntry] = self._load_songs()

        self.current_mode = self._settings().get("default_game_mode", DEFAULT_MODE)
        self.engine: Optional[GameplayEngine] = None
        self.renderer: Optional[HighwayRenderer] = None
        self.current_song: Optional[SongData] = None
        self.pause_menu: Optional[PauseMenu] = None
        self.free_play: Optional[FreePlay] = None
        self.song_select: Optional[SongSelectMenu] = None
        self._speed, self._player = 1.0, None        # what a restart keeps
        self._kb_down: Dict[int, tuple] = {}         # computer key held in a song -> its pitches
        self._mouse_note = None              # the piano key held with the mouse in a song
        self._focus_guard = 0.0              # until then, losing the focus doesn't pause a song
        self._reach = [72, 48]               # where each hand last played (right, left)
        self._toast = ("", ui.TEXT, 0.0)     # (message, colour, seconds left) in a song
        self._resume_t = 0.0                 # the run-up after a pause
        self._loop_from = None               # first end of a practice loop
        self._finale = False
        self._cd_key = self._cd_card = self._cd_ring = self._keys_panel = None
        self._cd_hint_y = 0

        self._build_main_menu()
        self.audio.start_menu_music()

        self._selftest = (selftest.SelfTest(self, os.path.join(BASE_DIR, "keyfall_selftest.txt"))
                          if selftest.ENABLED else None)

    def _W(self): return self.screen.get_width()
    def _H(self): return self.screen.get_height()

    def _settings(self) -> dict:
        return self.save_data.get("settings", {})

    # ── Songs ─────────────────────────────────────────────────────
    def _load_songs(self):
        return scan_songs_library(progress=self._draw_loading)

    def _draw_loading(self, done, total, name):
        """Shown while songs are scanned; new or changed MIDIs are parsed (then cached)."""
        pygame.event.pump()   # keeps Windows from marking the window "Not Responding"
        surf = self.screen
        W, H = surf.get_size()
        s, t = ui.scale_for(W, H), time.perf_counter()
        ui.backdrop(surf, t)
        y = int(H * 0.30)
        y += ui.logo(surf, W // 2, y, int(80 * s), t) + int(34 * s)
        bar = pygame.Rect(0, 0, int(min(W * 0.5, 560 * s)), max(6, int(10 * s)))
        bar.midtop = (W // 2, y)
        frac = (done + 1) / max(1, total)
        ui.glow(surf, (bar.x, bar.y, max(bar.h, int(bar.w * frac)), bar.h), NEON_CYAN,
                bar.h // 2, int(8 * s), 0.5)
        ui.bar(surf, bar, frac, NEON_CYAN, border=ui.EDGE)
        y = ui.draw_text(surf, f"Loading songs  {done + 1}/{total}", int(16 * s), ui.TEXT,
                         (W // 2, bar.bottom + int(16 * s)), bold=True, anchor="midtop").bottom
        ui.draw_text(surf, ui.fit(name, int(14 * s), int(W * 0.7)), int(14 * s), ui.TEXT_MUTED,
                     (W // 2, y + int(6 * s)), anchor="midtop")
        ui.draw_text(surf, VERSION, max(9, int(12 * s)), ui.TEXT_DIM,
                     (W - int(14 * s), H - int(10 * s)), anchor="bottomright")
        pygame.display.flip()

    def _refresh_songs(self):
        """Rescan the songs folder (REFRESH / F5 in song select)."""
        organize_flat_midis()  # organize any newly dropped files
        self.songs = self._load_songs()
        if self.song_select:
            self.song_select.set_entries(self.songs)

    # ── Screens ───────────────────────────────────────────────────
    def _build_main_menu(self):
        self.audio.reset_song_fx()      # a song's own reverb / pedal ends with it
        self.main_menu = MainMenu(self.screen, self.midi_input, self.xp_system, audio=self.audio,
                                  song_count=len(self.songs), updates=self.updates,
                                  stage=MusicStage(self.screen, self.audio, self._settings()))

    def _to_main_menu(self):
        """Back to the main menu from anywhere."""
        self.audio.all_notes_off()
        if self.song_select:               # it opens at this song and level next time
            self.save_data["last_song"] = self.song_select.memory()
            self._save_soon()
        self.engine = self.renderer = self.free_play = None
        self._build_main_menu()
        self.state = STATE_MENU            # (before starting music: it checks the state)
        self.audio.start_menu_music()

    def _open_song_select(self):
        """A fresh song select (from the main menu)."""
        self.song_select = SongSelectMenu(
            self.screen, self.songs, self.current_mode, self.midi_input, audio=self.audio,
            pb_lookup=lambda song, mode, speed, player:
                self._get_personal_best(leaderboard_key(song, mode, speed, player)),
            fx_lookup=lambda title: song_options(self.save_data, title),
            fx_store=self._store_song_fx, last=self.save_data.get("last_song"))
        self.song_select._refresh_cb = self._refresh_songs
        self.audio.stop_menu_music(500)    # so the song preview can be heard
        self.state = STATE_SONG_SELECT

    def _back_to_songs(self):
        """From a song or its results to the song list, as it was left."""
        self.audio.all_notes_off()
        self.engine = self.renderer = None
        if self.song_select:
            self.song_select.reopen(self.current_mode)
            self.state = STATE_SONG_SELECT
        else:
            self._open_song_select()

    def _open_settings(self):
        self.settings_screen = SettingsScreen(
            self.screen, self.audio, self.save_data, updates=self.updates, midi=self.midi_input,
            renderer=self.renderer if self.state == STATE_PAUSE_MENU else None)
        self._paused_state = self.state
        self.state = STATE_SETTINGS

    def _store_song_fx(self, title, reverb, sustain):
        """Song Select changed a song's REVERB / SUSTAIN. Written to disk a moment after the
        last change (a drag along the slider changes it every frame)."""
        set_song_options(self.save_data, title, reverb, sustain)
        self._save_soon()

    def _save_soon(self):
        """Save in a moment (song options, the update check's result). Never mid-song: a save
        that comes due during a song waits for it to end or pause."""
        self._save_due = time.perf_counter() + self.SAVE_DELAY

    def _flush_save(self):
        """Write changes that are still waiting to be saved."""
        if self._save_due is not None:
            self._save_due = None
            save_game(self.save_data)

    def _run_info(self):
        """The current run's details, for the pause menu and the results screen."""
        song, e = self.current_song, self.engine
        first = song.first_note_sec
        return {"title": song.display_name, "composer": song.composer,
                "difficulty": song.difficulty, "rating": song.rating, "mode": e.mode,
                "player": e.player, "speed": e.playback_speed,
                "time": max(0.0, e.current_time - first), "duration": e._end_sec - first,
                "scored": e.scored, "autoplay": e.used_autoplay, "judged": e.stats.judged}

    def _toggle_fullscreen(self):
        self._fullscreen = not self._fullscreen
        if self._fullscreen:
            self.screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN | pygame.DOUBLEBUF)
        else:
            self.screen = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT),
                                                  pygame.DOUBLEBUF | pygame.RESIZABLE)
        if self.renderer:
            self.renderer.on_resize(self._W(), self._H())
        self._focus_guard = time.perf_counter() + 1.0    # (the switch itself drops the focus)

    # ── A run ─────────────────────────────────────────────────────
    @property
    def letters(self) -> bool:
        """Notes show computer keys: there is no MIDI keyboard to read note names on."""
        return not self.midi_input.selected_port

    def _start_song(self, song: SongData, mode: str, speed: float = 1.0, player=None):
        self.audio.play_sfx("song_start")
        self.current_song, self.current_mode = song, mode
        self._speed, self._player = speed, player    # restarts keep them
        self.engine = GameplayEngine(song, mode, player)
        self.engine.on_auto_note = self._on_auto_note
        self.engine.on_loop = self._cut_notes
        self.renderer = HighwayRenderer(self.screen, self._settings(), song.title)
        self.renderer.on_sound = self.audio.play_sfx
        self.audio.all_notes_off(120)   # cut song-preview / previous-run notes
        self._flush_save()              # (not later, mid-song)
        opt = song_options(self.save_data, song.title)    # the song's own reverb and pedal
        self.audio.set_song_fx(opt["reverb"] / 100.0, opt["sustain"])
        self.audio.stop_menu_music(300)
        self._pointer_t = 0.0
        self._kb_down.clear()
        self._mouse_note = None
        self._toast = ("", ui.TEXT, 0.0)
        self._resume_t = 0.0
        self._loop_from = None
        self._finale = False
        for hand in (RIGHT, LEFT):      # where each hand starts, for keys that hit nothing
            self._reach[hand] = next((n.pitch for n in song.notes if n.hand == hand),
                                     72 if hand == RIGHT else 48)
        self.engine.playback_speed = speed
        self.engine.start()
        self.state = STATE_PLAYING

    def _restart_song(self):
        self._start_song(self.current_song, self.engine.mode if self.engine else self.current_mode,
                         self._speed, self._player)

    def _say(self, message, color=ui.TEXT, sec=1.8):
        """A short message under the song's progress bar."""
        self._toast = (message, color, sec)

    def _pause(self, reason=""):
        self.engine.pause()
        self._release_keys()
        self.pause_menu = PauseMenu(self.screen, self.engine.mode, info=self._run_info(),
                                    audio=self.audio, note=reason)
        self.state = STATE_PAUSE_MENU

    def _resume(self):
        """Back into the song, a moment before where it stopped."""
        waiting = self.engine.is_waiting
        self.engine.resume(run_up=RESUME_SEC)
        self._resume_t = 0.0 if waiting or self.engine.lead_left > 0 else RESUME_SEC
        self.state = STATE_PLAYING

    def _release_keys(self):
        """Let go of everything (leaving the song view, or losing the window's focus): the
        key-ups may never arrive here."""
        for pitches in self._kb_down.values():
            for p in pitches:
                self.audio.note_off(p)
        self._kb_down.clear()
        if self._mouse_note is not None:
            self.audio.note_off(self._mouse_note)
            self._mouse_note = None
        for p in self.midi_input._pressed_keys:
            self.audio.note_off(p)
        self.audio.set_sustain(False)
        if self.renderer:
            self.renderer.release_all()

    def _on_auto_note(self, note, index, mine):
        """The engine played a note itself: every note in WATCH, or the other hand's."""
        self.audio.play_note(note.pitch, note.velocity, note.duration_sec / self.engine.playback_speed)
        if self.renderer:
            self.renderer.note_hit(note, index, "PERFECT", mine)

    def _apply_results(self, results):
        """Light and sound for a judged key press."""
        if not results or not self.renderer:
            return
        worst = results[0]
        for r in results:
            if r.quality == "MISS":
                self.renderer.note_missed(r.note)
            else:
                self.renderer.note_hit(r.note, r.index, r.quality)
                self._reach[r.note.hand] = r.note.pitch
        if self.engine.mode == MODE_HARD:
            self.renderer.judge(worst.quality, worst.offset_ms)
            if worst.quality == "MISS" or self._settings().get("hit_sounds", False):
                self.audio.play_sfx(worst.quality.lower())

    # ── Playing: computer keys, mouse, MIDI ───────────────────────
    def _letter_down(self, key):
        """A computer key: every note it hits sounds, as loud as the song wants it. If it hits
        nothing you still hear it, close to where that hand last played."""
        hand, pc = SONG_KEYS[key]
        if self.engine.mode != MODE_TESTING and self.engine.player not in (None, hand):
            hand = self.engine.player           # practising one hand: both rows play it
        chord = self.engine.brought_in(hand, pc)
        if chord:                               # two other letters have played its notes already:
            for n in chord:                     # it only holds them
                if not any(n.pitch in held for held in self._kb_down.values()):
                    self.audio.note_on(n.pitch, max(56, n.velocity))
            self._kb_down[key] = tuple(n.pitch for n in chord)
            return
        results = self.engine.press_letter(hand, pc)
        hits = [r for r in results if r.quality != "MISS"]
        if hits:
            pitches = tuple(r.note.pitch for r in hits)
            for r in hits:
                self.audio.note_on(r.note.pitch, max(56, r.note.velocity))
        else:
            near = self._reach[hand]
            p = near + (pc - near + 6) % 12 - 6
            pitches = (max(21, min(108, p)),)
            self.audio.note_on(pitches[0], 70)
        self._kb_down[key] = pitches
        self._apply_results(results)
        for p in pitches:
            self.renderer.key_down(p, bool(hits))

    def _letter_up(self, key):
        for p in self._kb_down.pop(key, ()):
            if not any(p in held for held in self._kb_down.values()):
                self.audio.note_off(p)
                self.renderer.key_up(p)

    def _piano_down(self, pitch, t_event=None):
        """A real piano key (MIDI or the one under the pointer) went down."""
        results = self.engine.press(pitch, t_event, self._settings().get("any_octave", False))
        self._apply_results(results)
        self.renderer.key_down(pitch, any(r.quality != "MISS" and r.note.pitch == pitch
                                          for r in results))

    def _on_live_midi(self, kind, a, b):
        """MIDI thread: sound right away, without waiting for the next frame. Key-ups always
        go through, so nothing is left ringing after a pause."""
        if kind == "off":
            self.audio.note_off(a)
        elif self.state not in (STATE_PLAYING, STATE_FREEPLAY):
            return
        elif kind == "on":
            self.audio.note_on(a, b)        # always hear what you play
        elif kind == "sustain":
            self.audio.set_sustain(a)

    def _on_midi_event(self, t, kind, a, b):
        """Main thread: the game's reaction to a MIDI event (its sound already played).
        Presses are judged by `t`, the moment the MIDI message arrived."""
        if self.state == STATE_FREEPLAY and self.free_play:
            if kind == "on":
                self.free_play.press(a, b, flash=0.5, sound=False)
            elif kind == "off":
                self.free_play.release(a, sound=False)
            elif kind == "sustain":
                self.free_play.set_sustain(a, sound=False)
        elif self.state == STATE_PLAYING and self.engine:
            if kind == "on":
                self._pointer_t = 0.0               # playing: the pointer hides
                self._piano_down(a, t)
            elif kind == "off":
                self.renderer.key_up(a)

    def _watch_devices(self, dt):
        """Notice MIDI devices that are plugged in or pulled out while the game runs, and move
        the notes along when the sound goes to another device (headphones)."""
        if self._sound_change and time.perf_counter() - self._sound_change > 0.7:
            self._sound_change = None
            self.audio.reopen_output()
        self._midi_check += dt
        if self._midi_check < self.MIDI_CHECK:
            return
        self._midi_check = 0.0
        out, change = self.audio.watch_midi_out(), self.midi_input.watch()
        if self.state == STATE_PLAYING:
            if out == "lost":
                self._say("MIDI output is gone: the soundfont plays", NEON_ORANGE)
            elif out == "found":
                self._say(f"MIDI output: {self.audio.midi_out_name}", NEON_GREEN)
            if change == "lost" and self.engine.mode != MODE_TESTING:
                self._pause("MIDI keyboard disconnected")
            elif change == "found":
                self._say(f"MIDI keyboard connected: {self.midi_input.selected_port}", NEON_GREEN)

    # ── Practice tools (LEARN and WATCH) ──────────────────────────
    def _practice_key(self, key) -> bool:
        """← → jump, [ ] change the speed, L sets a loop. False if it's none of these."""
        if key not in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_LEFTBRACKET,
                       pygame.K_RIGHTBRACKET, pygame.K_l):
            return False
        e = self.engine
        if e.mode == MODE_HARD:
            self._say("Jumps, loops and speed changes work in LEARN and WATCH", ui.TEXT_MUTED)
            return True
        if key in (pygame.K_LEFT, pygame.K_RIGHT):
            d = -SEEK_SEC if key == pygame.K_LEFT else SEEK_SEC
            self._seek(e.current_time + d)
            self._say(f"{'◄◄' if d < 0 else '►►'} {ui.fmt_time(e.current_time - e.song.first_note_sec)}")
        elif key == pygame.K_l:
            self._loop_key()
        else:
            i = min(range(len(SPEEDS)), key=lambda i: abs(SPEEDS[i] - e.playback_speed))
            i = max(0, min(len(SPEEDS) - 1, i + (1 if key == pygame.K_RIGHTBRACKET else -1)))
            e.playback_speed = self._speed = SPEEDS[i]
            self._say(f"Speed {round(SPEEDS[i] * 100)}%", NEON_CYAN)
        return True

    def _seek(self, t):
        self._cut_notes()
        self.engine.seek(t)
        self._finale = False

    def _cut_notes(self):
        """The song jumps: what sounds and glows belongs to the place it left. The player's
        pedal stays down."""
        pedal = self.audio.sustain
        self.audio.all_notes_off(80)
        if pedal:
            self.audio.set_sustain(True)
        self.renderer.release_all()

    def _loop_key(self):
        """L: the loop starts here, L again: it ends here, L once more: no loop."""
        e = self.engine
        if e.loop:
            e.set_loop(None)
            self._say("Loop off", NEON_YELLOW)
        elif self._loop_from is None:
            self._loop_from = e.snap(max(e.song.first_note_sec, e.current_time))
            self._say("Loop starts here. Press L again where it should end", NEON_YELLOW, 4.0)
        else:
            a, b = sorted((self._loop_from, e.snap(e.current_time)))
            self._loop_from = None
            e.set_loop(a, b if b - a > 0.5 else a + 4.0)
            self._say("Looping. Press L to stop", NEON_YELLOW, 2.5)

    # ── The end of a song ─────────────────────────────────────────
    def _get_personal_best(self, key):
        entries = self.save_data.get("leaderboard", {}).get(key, [])
        return max(entries, key=lambda e: e["score"]) if entries else None

    def _play_finale(self):
        """The last note is played: fireworks, bigger for a better run."""
        self._finale = True
        e, st = self.engine, self.engine.stats
        if e.used_autoplay or not st.total_notes:    # (nothing to play for the hand chosen)
            return
        if st.full_combo:
            self.audio.play_sfx("fanfare")
        if e.mode != MODE_HARD:
            self.renderer.fireworks("WELL DONE!", "You played the whole song", NEON_CYAN)
        elif st.judged and st.hits_perfect == st.judged:
            self.renderer.fireworks("ALL PERFECT!", "Not one note out of place", GOLD)
        elif st.full_combo:
            self.renderer.fireworks("FULL COMBO!", "Not a single note missed", GOLD)
        elif st.accuracy >= 90:
            self.renderer.fireworks("BRAVO!", "What a performance", NEON_CYAN)

    def _end_song(self, finished=True):
        """To the results. finished: False when the song was ended early (F10): then the run
        earns its XP, but no grade and no place in the leaderboard."""
        if not self.engine or not self.current_song:
            return
        e, stats = self.engine, self.engine.stats
        info = self._run_info()
        info["finished"] = finished
        self._release_keys()
        pb, before = None, self.xp_system.total_xp
        if not e.used_autoplay:
            key = leaderboard_key(self.current_song, e.mode, e.playback_speed, e.player)
            pb = self._get_personal_best(key)
            if stats.judged:           # a song ended before any note was played saves nothing
                self.xp_system.add_xp(stats.xp_earned)
                self.save_data["total_xp"] = self.xp_system.total_xp
                if finished and e.scored:
                    add_leaderboard_entry(self.save_data, key, stats)
                save_game(self.save_data)
        harder = None
        if self.song_select:
            harder = self.song_select.harder_than(self.current_song)
        self.results_screen = ResultsScreen(self.screen, stats, info, self.xp_system, before, pb,
                                            harder=harder, audio=self.audio)
        self.state = STATE_RESULTS
        self.audio.all_notes_off(400)
        self.audio.play_sfx("song_complete")

    # ── Main loop ─────────────────────────────────────────────────
    def run(self):
        try:
            self._loop()
        finally:                    # also after a crash: no note rings on, nothing gets lost
            self._flush_save()
            self.audio.shutdown()
            self.midi_input.disconnect()
        exit_code = 0 if self._selftest is None or self._selftest.passed else 1
        pygame.quit(); sys.exit(exit_code)

    def _loop(self):
        running = True
        started = time.perf_counter()
        while running:
            dt = min(self.clock.tick(FPS) / 1000.0, 0.05)
            events = pygame.event.get()
            if self._selftest:
                events += self._selftest.events()
            for event in events:
                if event.type == pygame.QUIT: running = False
                if event.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN,
                                  pygame.MOUSEBUTTONUP):
                    self._mouse_pos, self._mouse_in = event.pos, True
                    if event.type == pygame.MOUSEMOTION:
                        self._pointer_t = self.POINTER_SHOW
                elif event.type == pygame.WINDOWLEAVE:
                    self._mouse_in = False
                elif event.type in (pygame.AUDIODEVICEADDED, pygame.AUDIODEVICEREMOVED):
                    # (every device there is gets announced once at the start)
                    if not event.iscapture and time.perf_counter() - started > 3.0:
                        self._sound_change = time.perf_counter()
                event = self._mouse_shortcut(event)
                if event.type == pygame.KEYDOWN and event.key == pygame.K_F11:
                    self._toggle_fullscreen(); continue
                if event.type == pygame.VIDEORESIZE and not self._fullscreen:
                    self.screen = pygame.display.set_mode(
                        (event.w, event.h),
                        pygame.DOUBLEBUF | pygame.RESIZABLE)
                    if self.renderer:
                        self.renderer.on_resize(event.w, event.h)
                before = self.state
                if self._handle_event(event) == "quit": running = False
                if self.state != before:
                    ui.begin_frame()    # the keycaps on screen belonged to the last screen
            for midi_event in self.midi_input.poll():
                self._on_midi_event(*midi_event)
            self._update(dt)
            self.audio.update()
            self._draw(dt)
            self._draw_fps()
            pygame.display.flip()

    @staticmethod
    def _mouse_shortcut(event):
        """The game works with the mouse alone: a click on a keycap hint is that key press,
        and the mouse's back button is ESC."""
        if event.type == pygame.MOUSEBUTTONDOWN:
            if event.button == 1:
                key = ui.hint_key_at(event.pos)
                if key is not None:
                    return ui.key_event(key)
            elif event.button == 6:           # X1, the "back" side button
                return ui.key_event(pygame.K_ESCAPE)
        return event

    def _draw_fps(self):
        """Version + FPS, placed per screen so they never cover anything."""
        surf = self.screen
        W, H = surf.get_size()
        s = ui.scale_for(W, H)
        fps = self.clock.get_fps()
        px = max(9, int(12 * s))
        if self.state in (STATE_PLAYING, STATE_PAUSE_MENU):
            ui.draw_text(surf, f"{fps:.0f} FPS", px, ui.TEXT_DIM,
                         (W - int(8 * s), H - int(4 * s)), anchor="bottomright")
        else:   # menus and free play: right end of the footer bar
            ui.draw_text(surf, f"{VERSION} · {fps:.0f} FPS", px, ui.TEXT_DIM,
                         (W - int(16 * s), ui.footer_rect(W, H, s).centery), anchor="midright")

    # ── Events ────────────────────────────────────────────────────
    def _handle_event(self, event):
        if self.state == STATE_MENU:
            action = self.main_menu.handle_event(event)
            if action == "play":
                self.audio.play_sfx("confirm")
                self._open_song_select()
            elif action == "free play":
                self.audio.play_sfx("confirm")
                self.audio.reset_song_fx()
                self.audio.stop_menu_music(500)
                self.free_play = FreePlay(self.screen, self.audio,
                                          bool(self.midi_input.selected_port))
                self.state = STATE_FREEPLAY
            elif action == "settings":
                self.audio.play_sfx("confirm")
                self._open_settings()
            elif action == "update":           # UPDATE vX.Y.Z: its page, in the browser
                self.audio.play_sfx("confirm")
                self.updates.open_page()
            elif action == "quit":
                return "quit"

        elif self.state == STATE_SONG_SELECT:
            result = self.song_select.handle_event(event)
            if result:
                self.save_data["last_song"] = self.song_select.memory()
            if result and result[0] == "play":
                self.audio.play_sfx("confirm")
                self._start_song(*result[1:])
            elif result:
                self.audio.play_sfx("back")
                self.current_mode = self.song_select.mode
                self.audio.reset_song_fx()      # (pedal up first, so the preview stops)
                self._flush_save()
                self._to_main_menu()

        elif self.state == STATE_PLAYING:
            self._song_event(event)

        elif self.state == STATE_PAUSE_MENU:
            action = self.pause_menu.handle_event(event)
            if action == "resume":
                self.audio.play_sfx("click")
                self._resume()
            elif action == "restart":
                self.audio.play_sfx("confirm")
                self._restart_song()
            elif action == "settings":
                self.audio.play_sfx("confirm")
                self._open_settings()
            elif action == "toggle_mode":
                self.audio.play_sfx("click")
                self.engine.toggle_mode()
                self._loop_from = None
                self.current_mode = self.engine.mode
                self.pause_menu.mode = self.engine.mode
                self.pause_menu.info = self._run_info()
            elif action == "songs":
                self.audio.play_sfx("back")
                self._back_to_songs()
            elif action == "menu":
                self.audio.play_sfx("back")
                self._to_main_menu()

        elif self.state == STATE_RESULTS:
            action = self.results_screen.handle_event(event)
            if action:
                self.audio.stop_sfx("song_complete")
            if action == "retry":
                self.audio.play_sfx("confirm")
                self._restart_song()
            elif action in ("learn", "perform"):
                self.audio.play_sfx("confirm")
                self._start_song(self.current_song, MODE_EASY if action == "learn" else MODE_HARD,
                                 self._speed, self._player)
            elif action == "harder":
                self.audio.play_sfx("confirm")
                song = self.results_screen.harder
                self.song_select.choose(song)
                self._start_song(song, self.engine.mode, self._speed, self._player)
            elif action == "songs":
                self.audio.play_sfx("back")
                self._back_to_songs()
            elif action == "menu":
                self.audio.play_sfx("back")
                self._to_main_menu()

        elif self.state == STATE_FREEPLAY:
            action = self.free_play.handle_event(event)
            if action == "back":
                self.audio.play_sfx("back")
                self._to_main_menu()

        elif self.state == STATE_SETTINGS:
            if self.settings_screen.handle_event(event) == "back":
                # A newly saved default mode applies now; otherwise the mode last picked stays
                if self.settings_screen.default_mode_changed:
                    self.current_mode = self._settings().get("default_game_mode", DEFAULT_MODE)
                if self._paused_state == STATE_PAUSE_MENU:
                    self.state = STATE_PAUSE_MENU      # (the song is still paused)
                else:
                    self._to_main_menu()
        return None

    def _song_event(self, event):
        """Keys, mouse and window events during a song."""
        if event.type == pygame.KEYDOWN:
            key = event.key
            if not getattr(event, "clicked", False):
                self._pointer_t = 0.0       # playing on the keys: the pointer hides
            if key == pygame.K_ESCAPE:
                self._pause()
            elif key == pygame.K_F5:
                self._restart_song()
            elif key == pygame.K_F10:
                self._end_song(finished=False)
            elif key in SONG_KEYS:
                if key not in self._kb_down:
                    self._letter_down(key)
            else:
                self._practice_key(key)
        elif event.type == pygame.KEYUP:
            self._letter_up(event.key)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            pitch = self.renderer.pitch_at(event.pos)
            bar = self.renderer.progress_rect().inflate(0, 22)
            if pitch is not None:
                self._mouse_note = pitch
                self.audio.note_on(pitch, 84)
                self._piano_down(pitch)
            elif bar.collidepoint(event.pos) and self.engine.mode != MODE_HARD:
                e = self.engine                    # a click on the progress bar goes there
                first = e.song.first_note_sec
                self._seek(first + (event.pos[0] - bar.x) / bar.w * (e._end_sec - first))
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            if self._mouse_note is not None:
                self.audio.note_off(self._mouse_note)
                self.renderer.key_up(self._mouse_note)
                self._mouse_note = None
        elif event.type == pygame.WINDOWFOCUSLOST:
            # (WATCH goes on: you may well be doing something else meanwhile)
            if self.engine.mode != MODE_TESTING and time.perf_counter() > self._focus_guard:
                self._pause()

    # ── Update ────────────────────────────────────────────────────
    def _update(self, dt):
        self._cursor_tick += dt
        playing = self.state == STATE_PLAYING
        if self._save_due is not None and time.perf_counter() >= self._save_due and not playing:
            self._flush_save()
        # (the weekly update check starts only outside songs; one already running finishes)
        self.updates.tick(auto_ok=not playing and self.state != STATE_PAUSE_MENU)
        self._watch_devices(dt)
        # The pointer shown in a song stays while it rests on one of the keycaps
        if self._pointer_t > 0 and not (self._mouse_in and ui.hint_key_at(self._mouse_pos)):
            self._pointer_t = max(0.0, self._pointer_t - dt)
        if self.state == STATE_MENU:
            self.main_menu.update(dt)
        elif self.state == STATE_FREEPLAY and self.free_play:
            self.free_play.update(dt)
        elif self.state == STATE_SONG_SELECT:
            self.song_select.update(dt)
        elif playing and self.engine:
            e = self.engine
            self._toast = (*self._toast[:2], max(0.0, self._toast[2] - dt))
            self._resume_t = max(0.0, self._resume_t - dt)
            misses = e.update(dt)
            for r in misses:
                self.renderer.note_missed(r.note)
            if misses:
                self.renderer.judge("MISS", None)
                self.audio.play_sfx("miss")
            if not self._finale and e.current_time > e.last_note_sec + 0.25 and not e.loop:
                self._play_finale()
            if e.song_complete:
                self._end_song()
        elif self.state == STATE_PAUSE_MENU and self.pause_menu:
            self.pause_menu.update(dt)
        elif self.state == STATE_RESULTS:
            self.results_screen.update(dt)
        elif self.state == STATE_SETTINGS:
            self.settings_screen.update(dt)

    # ── Drawing ───────────────────────────────────────────────────
    def _cursor_shown(self):
        """The game's own pointer: always in the menus; in Free Play it hides while you play
        on the keys or MIDI; in a song it shows for a moment after the mouse moves."""
        if self.state == STATE_FREEPLAY:
            return bool(self.free_play) and self.free_play.cursor_visible
        if self.state == STATE_PLAYING:
            return self._pointer_t > 0 or self._mouse_note is not None
        return True

    def _draw(self, dt):
        W, H = self._W(), self._H()
        show_cursor = self._cursor_shown() and self._mouse_in
        # (keycaps light up under the pointer only while it's shown)
        ui.begin_frame(self._mouse_pos if show_cursor else None)

        if self.state == STATE_MENU:
            self.main_menu.screen = self.screen
            self.main_menu.draw()

        elif self.state == STATE_SONG_SELECT:
            self.song_select.screen = self.screen
            self.song_select.draw()

        elif self.state in (STATE_PLAYING, STATE_PAUSE_MENU):
            if self.engine and self.renderer:
                self._draw_song(W, H, dt if self.state == STATE_PLAYING else 0.0)
            if self.state == STATE_PAUSE_MENU and self.pause_menu:
                self.pause_menu.screen = self.screen
                self.pause_menu.draw()

        elif self.state == STATE_FREEPLAY and self.free_play:
            self.free_play.screen = self.screen
            self.free_play.midi_connected = bool(self.midi_input.selected_port)
            self.free_play.draw()

        elif self.state == STATE_RESULTS:
            self.results_screen.screen = self.screen
            self.results_screen.draw()

        elif self.state == STATE_SETTINGS:
            self.settings_screen.screen = self.screen
            self.settings_screen.draw()

        # The game's own cursor (the system one stays hidden)
        pygame.mouse.set_visible(False)
        if show_cursor:
            ui.cursor(self.screen, self._mouse_pos, self._cursor_tick, ui.scale_for(W, H))

    def _draw_song(self, W, H, dt):
        e = self.engine
        pressed = set(self.midi_input._pressed_keys)
        for pitches in self._kb_down.values():
            pressed.update(pitches)
        if self._mouse_note is not None:
            pressed.add(self._mouse_note)
        self.renderer.draw(e, dt, pressed, self.letters)
        self.renderer.draw_hud(e, dt)
        counting = e.lead_left > 0 and not e.used_tools
        if counting:
            self._draw_countdown(W, H)
        elif e.is_waiting and self.state == STATE_PLAYING:
            self._draw_wait_prompt(W, H)
        if self.state != STATE_PLAYING:
            return
        if self._resume_t > 0:
            self._draw_resume(W, H)
        if self._toast[2] > 0:
            self._draw_toast(W, H)
        if self._pointer_t > 0 and not counting:
            self._draw_song_keys(W, H)

    def _song_hints(self):
        """The keys that do something in this song, as clickable keycaps."""
        if self.engine.mode == MODE_HARD:
            return [("ESC", "Pause"), ("F5", "Restart"), ("F10", "End song")]
        return [("ESC", "Pause"), ("F5", "Restart"), (("←", "→"), "Jump"), (("[", "]"), "Speed"),
                ("L", "Loop")]

    def _draw_song_keys(self, W, H):
        """In a song, moving the mouse brings up the pointer and the song's keys as buttons,
        under the score. They fade out with the pointer."""
        s = ui.scale_for(W, H)
        a = min(1.0, self._pointer_t / 0.4)
        x, y = int(18 * s), self.renderer.hud_left_bottom + int(12 * s)
        pad = max(4, int(7 * s))
        items = self._song_hints()
        rows = [items] if len(items) < 4 else [items[:3], items[3:]]
        sizes = [ui.hints_surface(r, s).get_size() for r in rows]
        gap = int(8 * s)
        size = (max(w for w, _ in sizes) + 2 * pad, sum(h for _, h in sizes)
                + gap * (len(rows) - 1) + 2 * pad)
        if self._keys_panel is None or self._keys_panel.get_size() != size:
            self._keys_panel = pygame.Surface(size, pygame.SRCALPHA)
            ui.panel(self._keys_panel, self._keys_panel.get_rect(), alpha=225,
                     radius=max(5, int(9 * s)))
        self._keys_panel.set_alpha(int(255 * a))
        self.screen.blit(self._keys_panel, (x - pad, y - pad))
        for r, (_, h) in zip(rows, sizes):
            ui.hints(self.screen, r, (x, y), s, anchor="topleft", alpha=int(255 * a))
            y += h + gap

    def _draw_toast(self, W, H):
        msg, col, left = self._toast
        s = ui.scale_for(W, H)
        y = self.renderer.HWY_TOP + int(12 * s)
        if self.engine.is_waiting:
            y += int(84 * s)
        elif self._resume_t > 0:
            y += int(70 * s)
        if left > 0.12:
            ui.pill(self.screen, msg, col, (W // 2, y), s, px=max(10, int(15 * s)), anchor="midtop")

    def _draw_resume(self, W, H):
        """After a pause: a ring that drains until the song is back where it stopped."""
        s = ui.scale_for(W, H)
        c = (W // 2, self.renderer.HWY_TOP + int(46 * s))
        pygame.draw.circle(self.screen, (8, 8, 20), c, int(29 * s))
        ui.ring(self.screen, c, int(28 * s), max(3, int(5 * s)), self._resume_t / RESUME_SEC, NEON_GREEN)
        ui.icon_play(self.screen, pygame.Rect(c[0] - int(9 * s), c[1] - int(10 * s), int(20 * s),
                                              int(20 * s)), NEON_GREEN)

    def _draw_countdown(self, W, H):
        """3-2-1 before the first note (a draining ring), over a card with the run's details.
        It all sits in the far half of the highway, and the card fades out during the last
        number, so the first notes are in clear view as they arrive."""
        s = ui.scale_for(W, H)
        left = max(0.0, self.engine.lead_left)
        third = 1.0
        n = max(1, min(3, math.ceil(left / third)))
        frac = max(0.0, min(1.0, (left - (n - 1) * third) / third))   # 1 -> 0 per number
        col = (NEON_GREEN, NEON_YELLOW, NEON_RED)[n - 1]              # 3 red, 2 yellow, 1 green
        R, rw = int(44 * s), max(4, int(7 * s))
        size = 2 * R + 4
        ring = self._cd_ring
        if ring is None or ring.get_width() != size:
            ring = self._cd_ring = pygame.Surface((size, size), pygame.SRCALPHA)
        ring.fill((0, 0, 0, 0))
        c = (size // 2, size // 2)
        pygame.draw.circle(ring, (6, 6, 16, 220), c, R - 1)
        ui.ring(ring, c, R, rw, frac, col)
        px = int(54 * s * (1 + 0.3 * max(0.0, (frac - 0.85) / 0.15))) // 2 * 2   # pop in
        ui.draw_text(ring, str(n), px, col, c, bold=True, anchor="center")
        ring.set_alpha(int(255 * min(1.0, left / 0.25)))
        top = self.renderer.HWY_TOP + int(16 * s)
        self.screen.blit(ring, (W // 2 - size // 2, top))
        card = self._countdown_card(W, H)
        a = 1.0 if n > 1 else max(0.0, (frac - 0.5) / 0.5)
        if a > 0:
            card.set_alpha(int(255 * a))
            cy = top + size + int(12 * s)
            self.screen.blit(card, (W // 2 - card.get_width() // 2, cy))
            # The keys are drawn live, so they can be clicked (and light up under the pointer)
            ui.hints(self.screen, self._song_hints(), (W // 2, cy + self._cd_hint_y), s,
                     anchor="midtop", alpha=int(255 * a))

    def _how_to(self):
        """One line on what to do, for the mode and the keyboard in use."""
        if self.engine.mode == MODE_TESTING:
            return "Sit back: the song plays by itself"
        what = "Press the letter on the key" if self.letters else "Play the key"
        if self.engine.mode == MODE_EASY:
            return what + " that lights up. The song waits for you"
        return what + " when its note reaches the line"

    def _countdown_card(self, W, H):
        """The run's details shown under the countdown (cached; changes only with the run).
        Its last row is left free for the keys (see _draw_countdown)."""
        song, e = self.current_song, self.engine
        key = (W, H, id(song), e.mode, e.playback_speed, e.player, self.letters)
        if self._cd_key == key:
            return self._cd_card
        s = ui.scale_for(W, H)
        pad = int(16 * s)
        cw = min(W - int(40 * s), int(600 * s))
        inner = cw - 2 * pad
        hs = ui.hints_surface(self._song_hints(), s)
        small, title_px, px = max(9, int(14 * s)), int(26 * s), max(10, int(15 * s))
        pill_h = ui.font(max(9, int(13 * s)), True).get_height() + max(3, int(5 * s))
        rows = e.player is None and self.letters and e.mode != MODE_TESTING
        cap_h = ui.hints_surface([("Q", "")], s).get_height()
        ch = (pad + ui.font(title_px, True).get_height()
              + (ui.font(small).get_height() + int(2 * s) if song.composer else 0) + int(9 * s)
              + pill_h + int(11 * s) + ui.font(px, True).get_height() + int(10 * s)
              + (cap_h + int(12 * s) if rows else 0) + hs.get_height() + pad)
        card = pygame.Surface((cw, ch), pygame.SRCALPHA)
        ui.panel(card, card.get_rect(), alpha=228, radius=max(6, int(12 * s)))
        cx = cw // 2
        y = ui.draw_text(card, ui.fit(song.display_name, title_px, inner, True), title_px,
                         ui.TEXT, (cx, pad), bold=True, anchor="midtop").bottom
        if song.composer:
            y = ui.draw_text(card, ui.fit(song.composer, small, inner), small, ui.TEXT_MUTED,
                             (cx, y + int(2 * s)), anchor="midtop").bottom
        y += int(9 * s)
        tags = []
        if song.difficulty:
            tags.append((song.difficulty, DIFFICULTY_COLORS.get(song.difficulty, ui.TEXT_MUTED), False))
        tags.append((ui.mode_name(e.mode), ui.mode_color(e.mode), False))
        if e.player is not None:
            tags.append((ui.HAND_NAME[e.player], HAND_COLORS[e.player][0], False))
        tags.append((f"SPEED {round(e.playback_speed * 100)}%", NEON_CYAN, False))
        ui.pill_row(card, tags, (cx, y + pill_h // 2), s)
        y += pill_h + int(11 * s)
        y = ui.draw_text(card, ui.fit(self._how_to(), px, inner, True), px, ui.TEXT, (cx, y),
                         bold=True, anchor="midtop").bottom + int(10 * s)
        if rows:                           # which row of letters is which hand
            half = inner // 2
            for hand, x in ((LEFT, pad + half // 2), (RIGHT, pad + half + half // 2)):
                lab = "Left hand" if hand == LEFT else "Right hand"
                caps = ("Z", "X", "C") if hand == LEFT else ("Q", "W", "E")
                h = ui.hints_surface([(caps, lab + ", low row" if hand == LEFT else lab + ", top row",
                                       None)], s, HAND_COLORS[hand][0])
                card.blit(h, h.get_rect(midtop=(x, y)))
            y += cap_h + int(12 * s)
        self._cd_key, self._cd_card, self._cd_hint_y = key, card, y
        return card

    def _draw_wait_prompt(self, W, H):
        """LEARN: the song holds until these notes are played."""
        notes = self.engine.get_waiting_notes()
        surf, s, t = self.screen, ui.scale_for(W, H), self._cursor_tick
        if self.letters:
            names = [(LETTERS[n.hand][n.pitch % 12], HAND_COLORS[n.hand][0], True) for n in notes]
            names = list(dict.fromkeys(names))           # (octaves share a letter)
        else:
            names = [(ui.note_name(n.pitch), HAND_COLORS[n.hand][0], True) for n in notes]
        gap, pad = int(8 * s), int(14 * s)
        px = int(22 * s)
        def row_w(px):
            return sum(ui.pill_w(n, s, px) for n, _, _ in names) + gap * (len(names) - 1)
        while px > 10 and row_w(px) > W * 0.7:     # big chords: smaller chips so they fit
            px -= 2
        lab = "PRESS" if self.letters else "PLAY"
        lab_px = int(18 * s)
        lab_w = ui.text_w(lab, lab_px, True) + int(14 * s)
        box = pygame.Rect(0, 0, lab_w + row_w(px) + 2 * pad,
                          ui.font(px, True).get_height() + max(3, int(5 * s)) + int(20 * s))
        box.midtop = (W // 2, self.renderer.HWY_TOP + int(12 * s))
        ui.glow(surf, box, NEON_GREEN, int(12 * s), int(12 * s), 0.35 + 0.3 * math.sin(t * 4))
        ui.panel(surf, box, alpha=232, border=ui.shade(NEON_GREEN, 0.7), radius=int(12 * s))
        x = box.x + pad
        ui.draw_text(surf, lab, lab_px, NEON_GREEN, (x, box.centery), bold=True, anchor="midleft")
        ui.pill_row(surf, names, (x + lab_w + row_w(px) // 2, box.centery), s, px=px, gap=gap)

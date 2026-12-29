"""
KeyFall - automated smoke test, enabled with KEYFALL_SELFTEST=1.

build_release.py --selftest (and the GitHub build) runs the real game headless with SDL's
dummy video/audio drivers and this enabled. It drives the actual game loop by injecting input:
menus -> search and levels -> densest song (WATCH) -> pause -> settings -> PERFORM on the computer
keys and on MIDI -> results -> LEARN with one hand, a jump and a loop -> hardest chart -> free
play -> all pages of the settings + CHECK FOR UPDATES (answered by a canned reply: the test never
goes online) -> the main menu's UPDATE -> quit, and checks the game reached each screen. The game
exits with code 0 only if every check passed; a report is written next to the EXE.
"""

import os
import sys
import time

import pygame

from game.constants import (MODE_EASY, MODE_HARD, MODE_TESTING, RIGHT, STATE_FREEPLAY, STATE_MENU,
                            STATE_PAUSE_MENU, STATE_PLAYING, STATE_RESULTS, STATE_SETTINGS,
                            STATE_SONG_SELECT)

ENABLED = os.environ.get("KEYFALL_SELFTEST") == "1"
TIMEOUT_SEC = 240


def _keys(*keys):
    events = []
    for k in keys:
        events.append(pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode="", scancode=0))
        events.append(pygame.event.Event(pygame.KEYUP, key=k, mod=0, unicode="", scancode=0))
    return events


def _click(pos):
    return [pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos),
            pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos)]


def _wheel():
    return [pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-1, flipped=False)]


class SelfTest:
    def __init__(self, app, report_path: str):
        self.app = app
        self.report_path = report_path
        self.results = []           # (label, ok, detail)
        self.info = []              # free-form measurements for the report
        self.finished = False
        self._started = time.perf_counter()
        self._next_at = 0.0
        self._pending = None
        self._i = 0
        self._mode_before = None
        self._ca_ok = False             # (set by _check_updates)
        app.current_mode = MODE_TESTING    # the script starts out watching
        self._steps = self._script()

    # ── the script ────────────────────────────────────────────────
    def _script(self):
        a, K = self.app, pygame

        def at(state):
            return lambda: a.state == state

        # (seconds to wait before checking, label, make_events, check)
        return [
            (1.0, "main menu shown",            None,                                at(STATE_MENU)),
            (1.0, "open song select",           lambda: _keys(K.K_RETURN),           at(STATE_SONG_SELECT)),
            (0.1, "every song has all levels",  None,                                self._all_levels),
            (0.3, "search finds a song",        self._search,                        self._found),
            (0.3, "search cleared, sorted",     lambda: _keys(K.K_ESCAPE, K.K_ESCAPE, K.K_TAB, K.K_TAB, K.K_TAB, K.K_TAB),
                                                lambda: len(a.song_select.view) == len(a.songs) and not a.song_select.typing),
            (0.5, "select densest song",        self._select_densest,                self._on_target_song),
            (6.5, "song plays (WATCH)",         lambda: _keys(K.K_RETURN),           self._song_advanced),
            (0.0, "notes sound (audio engine)", None,                                self._notes_sounding),
            (0.5, "pause menu",                 lambda: _keys(K.K_ESCAPE),           at(STATE_PAUSE_MENU)),
            (0.5, "settings from pause",        lambda: _keys(K.K_DOWN, K.K_DOWN, K.K_RETURN), at(STATE_SETTINGS)),
            (0.5, "mouse wheel in settings",    _wheel,                              at(STATE_SETTINGS)),
            (0.5, "back to pause menu",         lambda: _keys(K.K_ESCAPE),           at(STATE_PAUSE_MENU)),
            (0.5, "switch mode",                self._toggle_mode,                   lambda: a.engine.mode != self._mode_before),
            (0.3, "switch to PERFORM",          lambda: _keys(K.K_RETURN),           lambda: a.engine.mode == MODE_HARD),
            (0.5, "resume",                     lambda: _keys(K.K_ESCAPE),           at(STATE_PLAYING)),
            (2.0, "computer keys play",         lambda: _keys(K.K_z, K.K_x, K.K_q, K.K_w, K.K_2), at(STATE_PLAYING)),
            (0.3, "MIDI key down",              lambda: self._midi("note_on", 100),  self._midi_key_down),
            (0.3, "MIDI key up + sustain pedal", self._midi_release,                 self._midi_key_up),
            (1.5, "end song -> results",        lambda: _keys(K.K_F10),              at(STATE_RESULTS)),
            (0.0, "an ended song isn't scored", None,                                lambda: not a.save_data["leaderboard"]),
            (0.5, "results -> song select",     lambda: _keys(K.K_ESCAPE),           at(STATE_SONG_SELECT)),
            (4.6, "LEARN waits for a note",     self._learn_one_hand,                lambda: a.engine.is_waiting),
            (0.4, "the right letter goes on",   self._press_waiting,                 lambda: a.engine.stats.hit_count > 0),
            (0.3, "jump ahead",                 lambda: _keys(K.K_RIGHT),            lambda: a.engine.current_time > 4.0 and not a.engine.scored),
            (0.3, "practice loop",              lambda: _keys(K.K_l, K.K_l),         lambda: a.engine.loop is not None),
            (0.5, "leave for the song list",    lambda: _keys(K.K_ESCAPE, K.K_UP, K.K_UP, K.K_RETURN), at(STATE_SONG_SELECT)),
            (0.5, "back to main menu",          lambda: _keys(K.K_ESCAPE),           at(STATE_MENU)),
            (1.0, "song select again",          lambda: _keys(K.K_RETURN),           at(STATE_SONG_SELECT)),
            (0.5, "select hardest chart",       self._select_hardest,                self._on_target_song),
            (6.0, "hardest chart plays",        lambda: _keys(K.K_RETURN),           self._song_advanced),
            (0.7, "end hardest chart",          lambda: _keys(K.K_F10),              at(STATE_RESULTS)),
            (0.5, "back to main menu",          lambda: _keys(K.K_ESCAPE, K.K_ESCAPE), at(STATE_MENU)),
            (1.0, "open free play",             lambda: _keys(K.K_DOWN, K.K_RETURN), at(STATE_FREEPLAY)),
            (1.5, "free play keys + sustain",   self._free_play_input,               at(STATE_FREEPLAY)),
            (0.3, "free play MIDI key",         lambda: self._midi("note_on", 90),
                                                lambda: self._midi_pitch in a.free_play._held),
            (0.3, "free play MIDI release",     lambda: self._midi("note_off", 0),
                                                lambda: self._midi_pitch not in a.free_play._held),
            (0.5, "free play -> main menu",     lambda: _keys(K.K_ESCAPE),           at(STATE_MENU)),
            (0.5, "settings from main menu",    lambda: _keys(K.K_DOWN, K.K_DOWN, K.K_RETURN), at(STATE_SETTINGS)),
            (0.7, "highway page with preview",  lambda: _keys(K.K_TAB, K.K_TAB),     lambda: a.settings_screen._preview is not None),
            (0.5, "mouse wheel in settings",    _wheel,                              at(STATE_SETTINGS)),
            (1.0, "check for updates (offline)", self._check_updates,                self._update_found),
            (0.5, "settings -> main menu",      lambda: _keys(K.K_ESCAPE),           at(STATE_MENU)),
            (0.3, "main menu offers the update", None,
                                                lambda: a.main_menu.update_drawn is not None),
            (0.3, "U opens the release page",   lambda: _keys(K.K_u),
                                                lambda: a.updates.opened_at is not None),
        ]

    # ── step helpers ──────────────────────────────────────────────
    def _all_levels(self):
        """Every song has four levels, each with notes for a real piano."""
        for e in self.app.songs:
            if len(e.available_difficulties) != 4:
                self.info.append(f"missing levels: {e.title} has {e.available_difficulties}")
                return False
            for song in e.difficulties.values():
                if not song.notes or song.min_pitch < 21 or song.max_pitch > 108:
                    self.info.append(f"bad chart: {e.title} {song.difficulty}")
                    return False
        self.info.append(f"library: {len(self.app.songs)} songs, "
                         f"{sum(len(e.difficulties) for e in self.app.songs)} charts")
        return True

    def _search(self):
        """F, then the first word of the last song's title."""
        self._word = self.app.songs[-1].title.split()[0].lower()
        out = _keys(pygame.K_f)
        for c in self._word:
            out.append(pygame.event.Event(pygame.KEYDOWN, key=ord(c) if ord(c) < 128 else 0, mod=0,
                                          unicode=c, scancode=0))
        return out

    def _found(self):
        menu = self.app.song_select
        return (menu.query == self._word and 0 < len(menu.view) <= len(menu.entries)
                and self.app.songs[-1] in [menu.entries[i] for i in menu.view])

    def _go_to(self, entry, level):
        """Keys that select a song and a level in song select."""
        menu = self.app.song_select
        self._target = (entry, level)
        row = next(n for n, i in enumerate(menu.view) if menu.entries[i] is entry)
        have = entry.available_difficulties
        steps = have.index(level) - have.index(menu.level_of(entry))
        return (_keys(pygame.K_HOME) + _keys(*[pygame.K_DOWN] * row)
                + _keys(*[pygame.K_RIGHT] * (steps % len(have))))

    def _select_densest(self):
        """The song whose EASY chart has the most notes."""
        entry = max(self.app.songs, key=lambda e: len(e.get_song("EASY").notes))
        return self._go_to(entry, "EASY")

    def _select_hardest(self):
        """The single chart with the most notes in the whole library."""
        _, _, entry, level = max((len(s.notes), i, e, d) for i, e in enumerate(self.app.songs)
                                 for d, s in e.difficulties.items())
        return self._go_to(entry, level) + _keys(pygame.K_m, pygame.K_m)     # LEARN -> WATCH

    def _on_target_song(self):
        entry, level = self._target
        menu = self.app.song_select
        return menu.entry is entry and menu.level_of(entry) == level

    def _learn_one_hand(self):
        """Song select -> LEARN, right hand only, from the keyboard."""
        menu = self.app.song_select
        menu.mode, menu.player = MODE_EASY, RIGHT
        return _keys(pygame.K_RETURN)

    def _press_waiting(self):
        from game.app import SONG_KEYS
        e = self.app.engine
        want = {(n.hand, n.pitch % 12) for n in e.get_waiting_notes()}
        return _keys(*[k for k, v in SONG_KEYS.items() if v in want])

    def _song_advanced(self):
        a = self.app
        ok = a.engine is not None and a.engine.current_time > 1.0
        if a.engine is not None:
            self.info.append(f"{a.current_song.title} {a.current_song.difficulty}: "
                             f"{len(a.current_song.notes)} notes, "
                             f"t={a.engine.current_time:.1f}s, {a.clock.get_fps():.0f} FPS, "
                             f"{a.engine.stats.hit_count} hits")
        return ok

    def _notes_sounding(self):
        """Autoplay is mid-song, so voices must be sounding. Release builds bundle FluidSynth
        (KEYFALL_EXPECT_FLUIDSYNTH=1), so there it must be the engine playing them."""
        audio = self.app.audio
        voices = audio.active_voices()
        self.info.append(f"audio: {audio.backend} engine, {voices} voices sounding, "
                         f"{audio.soundfont_status()}")
        if os.environ.get("KEYFALL_EXPECT_FLUIDSYNTH") == "1" and audio.backend != "fluidsynth":
            return False
        return voices > 0

    def _midi(self, kind, velocity):
        """Feed a message through the same entry point the MIDI backend calls."""
        import mido
        engine = self.app.engine
        self._midi_pitch = engine.lane_pitch_map[0] if engine and self.app.state != "freeplay" else 60
        self.app.midi_input._on_message(mido.Message(kind, note=self._midi_pitch, velocity=velocity))
        return []

    def _midi_release(self):
        import mido
        self._midi("note_off", 0)
        for value in (127, 0):   # sustain pedal down, up
            self.app.midi_input._on_message(mido.Message("control_change", control=64, value=value))
        return []

    def _midi_key_down(self):
        return self._midi_pitch in self.app.midi_input._pressed_keys

    def _midi_key_up(self):
        return (self._midi_pitch not in self.app.midi_input._pressed_keys
                and not self.app.audio.sustain)

    def _check_updates(self):
        """Settings -> CHECK FOR UPDATES, with GitHub's answer replaced by a canned one (the
        self-test never goes online, and opening the page opens no browser)."""
        from game import update_check as uc
        u = self.app.updates
        ctx = uc.ssl_context()                     # HTTPS is available in this build
        mozilla = uc.certifi is not None and os.path.isfile(uc.certifi.where())
        self.info.append(f"update check: this copy is {u.current}, "
                         f"{len(ctx.get_ca_certs())} CA certificates"
                         + (" (Mozilla's included)" if mozilla else ", certifi MISSING"))
        # a built EXE must carry certifi's list, or checks fail on PCs missing GitHub's root
        self._ca_ok = mozilla or not getattr(sys, "frozen", False)
        if uc.version_key(u.current) is None:      # e.g. a dev-<sha> CI build: no number
            u.current = "v1.0.0"
        u.fetch = lambda: "v999.0.0"
        self.app.settings_screen.show_tab(1)       # the GAME page
        return _click(self.app.settings_screen.btn_update.rect.center)

    def _update_found(self):
        u = self.app.updates
        return (not u.checking and u.latest == "v999.0.0" and u.available == "v999.0.0"
                and self._ca_ok)

    def _toggle_mode(self):
        self._mode_before = self.app.engine.mode
        return _keys(pygame.K_DOWN, pygame.K_RETURN)   # pause menu: SETTINGS -> MODE

    def _free_play_input(self):
        w, h = self.app.screen.get_size()
        sustain_down = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_SPACE, mod=0, unicode=" ", scancode=0)
        sustain_up = pygame.event.Event(pygame.KEYUP, key=pygame.K_SPACE, mod=0, unicode=" ", scancode=0)
        return ([sustain_down] + _keys(pygame.K_z, pygame.K_c, pygame.K_b) + [sustain_up]
                + _click((w // 2, int(h * 0.95))))

    # ── driver (called once per frame by App.run) ─────────────────
    def events(self):
        if self.finished:
            return []
        now = time.perf_counter()
        if now - self._started > TIMEOUT_SEC:
            self.results.append(("finished within time limit", False, f">{TIMEOUT_SEC}s"))
            return self._finish()
        if now < self._next_at:
            return []
        if self._pending:
            label, check = self._pending
            self._pending = None
            try:
                self.results.append((label, bool(check()), ""))
            except Exception as e:  # a broken check is a failure, not a crash
                self.results.append((label, False, repr(e)))
        if self._i >= len(self._steps):
            return self._finish()
        wait, label, make_events, check = self._steps[self._i]
        self._i += 1
        self._next_at = now + wait
        self._pending = (label, check)
        try:
            return make_events() if make_events else []
        except Exception as e:
            self.results.append((label + " (input)", False, repr(e)))
            return []

    @property
    def passed(self) -> bool:
        return self.finished and bool(self.results) and all(ok for _, ok, _ in self.results)

    def _finish(self):
        self.finished = True
        lines = [f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail else "")
                 for label, ok, detail in self.results]
        lines += [f"info  {x}" for x in self.info]
        lines.append(f"RESULT: {'PASSED' if self.passed else 'FAILED'} "
                     f"in {time.perf_counter() - self._started:.0f}s")
        try:
            with open(self.report_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError:
            pass
        return [pygame.event.Event(pygame.QUIT)]

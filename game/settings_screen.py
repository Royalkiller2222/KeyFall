"""
KeyFall - settings screen.

Three pages, each with two panels, drawn with the shared kit in game.ui:
  SOUND    VOLUME sliders, and the INSTRUMENT that plays the notes (soundfont, synth, MIDI out)
  GAME     the DEFAULT MODE, HIT SOUNDS and the MIDI KEYBOARD; the KEYS you use during a song, and
           UPDATES (CHECK FOR UPDATES asks GitHub for a newer KeyFall; see game.update_check)
  HIGHWAY  a live preview, with note speed, perspective, colours, letters and effects

Volumes are heard live while you change them; everything is kept only when you SAVE (ENTER).
BACK / ESC leaves without saving and puts the volumes back the way they were.

Mouse: click, drag the sliders, scroll an open list (or the slider under the pointer).
Keys:  TAB turns the page, up/down pick a row, left/right change it, SPACE opens a list or
       presses a button, ENTER saves, ESC goes back (or closes an open list).
"""

from typing import Optional

import pygame

from game import ui
from game.audio import match_port
from game.constants import (DEFAULT_MODE, LEFT, MODE_TESTING, NEON_CYAN, NEON_GREEN, NEON_ORANGE,
                            NEON_PINK, NEON_PURPLE, NEON_YELLOW, NOTE_LOOKAHEAD_SECS, RIGHT)
from game.gameplay import GameplayEngine
from game.midi_handler import MidiInputHandler, MidiNote, SongData
from game.renderer import BLACK_SEMITONES as BLACK, HighwayRenderer, LETTERS

ENGINES = ["soundfont", "synth", "midi_out"]
ENGINE_LABEL = {"soundfont": "SOUNDFONT", "synth": "SYNTH", "midi_out": "MIDI OUT"}
ENGINE_DESC = {
    "soundfont": "Sampled instruments from .sf2 files. The most realistic sound.",
    "synth":     "The built-in synthesizer. Always works, no files needed.",
    "midi_out":  "Sends the notes to a MIDI device or music app instead.",
}
# How much the highway narrows toward the top (the renderer's vanish_frac)
PERSPECTIVES = [(0.0, "FLAT"), (0.33, "SHALLOW"), (0.67, "DEEP")]
# (saved value, label, description)
HIT_SOUNDS = [(False, "OFF", "You hear only the piano (and a thud for a missed note)."),
              (True, "ON", "A short ping for every note you hit, on top of the piano.")]
OCTAVES = [(False, "EXACT KEYS", "Notes count only on the very key they fall on."),
           (True, "ANY OCTAVE", "The same key in any octave counts. Good for small keyboards.")]
NOTE_COLORS = [("hands", "BY HAND", "Right hand cyan, left hand pink. Black keys a shade darker."),
               ("pitch", "RAINBOW", "Every note of the scale has its own colour."),
               ("classic", "CLASSIC", "White notes for white keys, grey ones for black keys.")]
NOTE_LABELS = [("keys", "ON THE PIANO", "Letters stay on the piano keys. The notes fall without them."),
               ("notes", "ON THE NOTES", "The falling notes carry their letter or name, too."),
               ("off", "OFF", "No computer-key letters at all.")]
EFFECTS = [("full", "FULL", "Beams, rings, flames and fireworks."),
           ("low", "SIMPLE", "Fewer lights. Calmer, and easier on slow computers.")]
FALL_MIN, FALL_MAX = 0.5, 2.5            # NOTE SPEED: how fast notes fall, 1 = as always


def _fall(v):
    """The NOTE SPEED slider's position -> how fast notes fall."""
    return FALL_MIN + v * (FALL_MAX - FALL_MIN)


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _cap(name):
    return name[:1].upper() + name[1:]


def _cat_name(cat):
    return "Other" if cat == "uncategorized" else _cap(cat.replace("_", " "))


def _sf2_name(fname):
    return "No soundfonts found" if fname == "(none)" else _cap(ui.pretty_file(fname))


def _vel_text(v):
    n = int(round(v * 127))
    return "AS PLAYED" if n == 0 else str(n)


# ── Controls ──────────────────────────────────────────────────────
# Each control has .row: its whole area (label included), used for hover and the focus
# highlight. The screen places them in _layout().

class Slider:
    """Label and value on top, a track with a round knob below. Values run 0..1."""

    def __init__(self, label, value, color, fmt=None):
        self.label, self.color = label, color
        self.value = _clamp(float(value), 0.0, 1.0)
        self.fmt = fmt or (lambda v: f"{round(v * 100)}%")
        self.dragging = False
        self.enabled = True              # drawn dimmed when False (still adjustable)
        self.row = self.track = pygame.Rect(0, 0, 0, 0)
        self.knob_r = 8

    def place(self, rect, s):
        self.row = pygame.Rect(rect)
        self.knob_r = max(5, int(9 * s))
        th = max(4, int(6 * s))
        cy = self.row.bottom - self.knob_r - max(1, int(2 * s))
        self.track = pygame.Rect(self.row.x + self.knob_r, cy - th // 2,
                                 self.row.w - 2 * self.knob_r, th)

    def grab_rect(self):
        h = self.knob_r * 2 + 10
        return pygame.Rect(self.row.x, self.track.centery - h // 2, self.row.w, h)

    def press(self, pos):
        if self.grab_rect().collidepoint(pos):
            self.dragging = True
            self.drag(pos)
            return True
        return False

    def drag(self, pos):
        if self.track.w > 0:
            self.value = _clamp((pos[0] - self.track.x) / self.track.w, 0.0, 1.0)

    def step(self, d):
        """Keys and wheel: 5 % at a time, snapped to the 5 % grid. True if it changed."""
        v = _clamp(round(self.value * 20 + d) / 20, 0.0, 1.0)
        changed = abs(v - self.value) > 1e-9
        self.value = v
        return changed

    def draw(self, surf, s, hot):
        px = max(10, int(15 * s))
        col = self.color if self.enabled else ui.TEXT_DIM
        ui.draw_text(surf, self.label, px, ui.TEXT if hot else ui.TEXT_MUTED, self.row.topleft)
        ui.draw_text(surf, self.fmt(self.value), px, col, (self.row.right, self.row.y), bold=True,
                     anchor="topright")
        ui.bar(surf, self.track, self.value, ui.shade(col, 0.75))
        r = self.knob_r
        kx, ky = self.track.x + int(self.track.w * self.value), self.track.centery
        if hot or self.dragging:
            ui.glow(surf, (kx - r, ky - r, 2 * r, 2 * r), col, radius=r, spread=max(4, int(7 * s)),
                    strength=0.9 if self.dragging else 0.55)
        pygame.draw.circle(surf, col, (kx, ky), r)
        pygame.draw.circle(surf, (10, 10, 22), (kx, ky), max(2, int(r * 0.42)))


class Switch:
    """ON / OFF switch (sound effects)."""

    def __init__(self, value, color):
        self.value, self.color = bool(value), color
        self.rect = pygame.Rect(0, 0, 0, 0)

    def press(self, pos):
        if self.rect.inflate(10, 10).collidepoint(pos):
            self.value = not self.value
            return True
        return False

    def draw(self, surf, s, hot):
        r, on = self.rect, self.value
        rad = r.h // 2
        pygame.draw.rect(surf, ui.shade(self.color, 0.28) if on else ui.TRACK, r, border_radius=rad)
        pygame.draw.rect(surf, self.color if on else (ui.EDGE_HI if hot else ui.EDGE), r, 1,
                         border_radius=rad)
        kr = max(3, rad - max(2, int(3 * s)))
        kx = r.right - rad if on else r.x + rad
        pygame.draw.circle(surf, self.color if on else ui.TEXT_DIM, (kx, r.centery), kr)
        px = max(8, int(10 * s))
        if on:
            ui.draw_text(surf, "ON", px, self.color, ((r.x + kx - kr) // 2 + 1, r.centery),
                         bold=True, anchor="center")
        else:
            ui.draw_text(surf, "OFF", px, ui.TEXT_DIM, ((kx + kr + r.right) // 2, r.centery),
                         bold=True, anchor="center")


class SelectBox:
    """A value box that opens a scrollable list below it (or above, when there's no room)."""
    ROWS = 8

    def __init__(self, label, options, idx, color, fmt=str):
        self.label, self.color, self.fmt = label, color, fmt
        self.options = list(options) or ["(none)"]
        self.selected = _clamp(idx, 0, len(self.options) - 1)
        self._open = False
        self._scroll = 0
        self._hot = self.selected        # highlighted row while the list is open
        self.rect = self.row = pygame.Rect(0, 0, 0, 0)
        self._s = 1.0
        self._bounds = (0, 10 ** 6)      # the open list stays between these y values

    @property
    def value(self):
        return self.options[self.selected]

    def place(self, rect, label_h, s, bounds):
        self.rect = pygame.Rect(rect)
        self.row = pygame.Rect(rect.x, rect.y - label_h, rect.w, rect.h + label_h)
        self._s, self._bounds = s, bounds

    @property
    def rh(self):
        return max(18, int(28 * self._s))

    def _pad(self):
        return max(3, int(5 * self._s))

    def geom(self):
        """(rect of the open list, rows it shows)."""
        pad, gap = self._pad(), max(2, int(4 * self._s))
        top, bottom = self._bounds
        n = min(self.ROWS, len(self.options))
        fit_below = (bottom - (self.rect.bottom + gap) - 2 * pad) // self.rh
        fit_above = ((self.rect.y - gap) - top - 2 * pad) // self.rh
        if fit_below >= n or fit_below >= fit_above:
            n = max(1, min(n, fit_below))
            return pygame.Rect(self.rect.x, self.rect.bottom + gap, self.rect.w,
                               n * self.rh + 2 * pad), n
        n = max(1, min(n, fit_above))
        h = n * self.rh + 2 * pad
        return pygame.Rect(self.rect.x, self.rect.y - gap - h, self.rect.w, h), n

    def open(self):
        self._open = True
        self._hot = self.selected
        _, n = self.geom()
        self._scroll = _clamp(self.selected - n // 2, 0, max(0, len(self.options) - n))

    def close(self):
        self._open = False

    def index_at(self, pos):
        lr, n = self.geom()
        if not lr.collidepoint(pos):
            return None
        i = (pos[1] - lr.y - self._pad()) // self.rh
        if 0 <= i < n and self._scroll + i < len(self.options):
            return self._scroll + i
        return None

    def on_mouse_scroll(self, dy):
        if self._open:
            _, n = self.geom()
            self._scroll = _clamp(self._scroll - dy, 0, max(0, len(self.options) - n))

    def move_hot(self, d):
        _, n = self.geom()
        self._hot = _clamp(self._hot + d, 0, len(self.options) - 1)
        if self._hot < self._scroll:
            self._scroll = self._hot
        elif self._hot >= self._scroll + n:
            self._scroll = self._hot - n + 1

    def step(self, d):
        i = _clamp(self.selected + d, 0, len(self.options) - 1)
        changed = i != self.selected
        self.selected = i
        return changed

    def draw(self, surf, s, hot):
        r = self.rect
        ui.draw_text(surf, self.label, max(9, int(13 * s)), ui.TEXT if hot else ui.TEXT_MUTED,
                     (r.x, self.row.y))
        if self._open:
            border = self.color
        elif hot:
            border = ui.mix(self.color, ui.EDGE, 0.45)
        else:
            border = ui.EDGE
        ui.panel(surf, r, fill=ui.shade(self.color, 0.08) if hot else (14, 14, 32), alpha=235,
                 border=border, radius=max(4, int(7 * s)))
        px = max(10, int(15 * s))
        cpx = max(8, int(11 * s))
        caret = ui.text("▲" if self._open else "▼", cpx,
                        self.color if (hot or self._open) else ui.shade(self.color, 0.75))
        cx = r.right - int(12 * s) - caret.get_width()
        surf.blit(caret, (cx, r.centery - caret.get_height() // 2))
        txt = ui.fit(self.fmt(self.value), px, cx - r.x - int(22 * s))
        ui.draw_text(surf, txt, px, ui.TEXT, (r.x + int(12 * s), r.centery), anchor="midleft")

    def draw_list(self, surf, s):
        if not self._open:
            return
        lr, n = self.geom()
        pad = self._pad()
        ui.glow(surf, lr, self.color, radius=max(4, int(8 * s)), spread=int(10 * s), strength=0.35)
        ui.panel(surf, lr, fill=(9, 9, 22), alpha=250, border=self.color, radius=max(4, int(8 * s)))
        scroll = len(self.options) > n
        sbw = max(3, int(4 * s)) if scroll else 0
        px = max(10, int(14 * s))
        isz = max(8, int(11 * s))
        for i in range(n):
            idx = self._scroll + i
            if idx >= len(self.options):
                break
            rr = pygame.Rect(lr.x + pad, lr.y + pad + i * self.rh,
                             lr.w - 2 * pad - (sbw + pad if scroll else 0), self.rh)
            sel, hot = idx == self.selected, idx == self._hot
            if hot:
                ui.panel(surf, rr, fill=ui.shade(self.color, 0.22), alpha=240, border=None,
                         radius=max(3, int(5 * s)), top_hi=False)
            tx = rr.x + int(10 * s)
            label = ui.fit(self.fmt(self.options[idx]), px, rr.right - tx - isz - int(18 * s), sel)
            ui.draw_text(surf, label, px,
                         ui.TEXT if hot else (self.color if sel else ui.TEXT_MUTED),
                         (tx, rr.centery), bold=sel, anchor="midleft")
            if sel:
                ui.icon_check(surf, pygame.Rect(rr.right - int(10 * s) - isz,
                                                rr.centery - isz // 2, isz, isz), self.color)
        if scroll:
            track = pygame.Rect(lr.right - pad - sbw, lr.y + pad, sbw, lr.h - 2 * pad)
            pygame.draw.rect(surf, ui.TRACK, track, border_radius=sbw // 2)
            th = max(int(16 * s), track.h * n // len(self.options))
            ty = track.y + (track.h - th) * self._scroll // max(1, len(self.options) - n)
            pygame.draw.rect(surf, self.color, (track.x, ty, sbw, th), border_radius=sbw // 2)


class Segmented:
    """A row of options, one of them selected."""

    def __init__(self, options, idx, labels, colors):
        self.options, self.labels, self.colors = list(options), list(labels), list(colors)
        self.index = _clamp(idx, 0, len(self.options) - 1)
        self.rect = self.row = pygame.Rect(0, 0, 0, 0)
        self.cells = []

    @property
    def value(self):
        return self.options[self.index]

    def place(self, rect, s):
        self.rect = self.row = pygame.Rect(rect)
        self.cells = ui.split_row(self.rect, len(self.options), max(4, int(8 * s)))

    def cell_at(self, pos):
        for i, c in enumerate(self.cells):
            if c.collidepoint(pos):
                return i
        return None

    def step(self, d, wrap=False):
        n = len(self.options)
        i = (self.index + d) % n if wrap else _clamp(self.index + d, 0, n - 1)
        changed = i != self.index
        self.index = i
        return changed

    def draw(self, surf, s, mouse):
        for i, c in enumerate(self.cells):
            ui.segment(surf, c, self.labels[i], self.colors[i], s, selected=(i == self.index),
                       hovered=mouse is not None and c.collidepoint(mouse))


class Action:
    """A push button (TEST SOUND, CHECK FOR UPDATES, BACK, SAVE)."""

    def __init__(self, label, color, icon=None):
        self.label, self.color, self.icon = label, color, icon
        self.rect = self.row = pygame.Rect(0, 0, 0, 0)

    def place(self, rect):
        self.rect = self.row = pygame.Rect(rect)


# ── Settings screen ───────────────────────────────────────────────
class SettingsScreen:
    TABS = ["SOUND", "GAME", "HIGHWAY"]

    def __init__(self, screen, audio_manager, save_data, renderer=None, updates=None, midi=None):
        self.screen, self.audio, self.save_data = screen, audio_manager, save_data
        self.renderer = renderer          # given when opened from the pause menu
        self.updates = updates            # the app's UpdateChecker (no UPDATES section if None)
        self.midi = midi                  # the app's MidiInputHandler
        self.tab = 0
        self._tick = 0.0
        self._flash = 0.0                 # time left on the SAVED badge
        self._lay_key = None
        self._preview = None              # the small highway on the HIGHWAY tab
        self._mouse = pygame.mouse.get_pos() if pygame.mouse.get_focused() else None
        self._build()

    # ── controls ──────────────────────────────────────────────────
    def _build(self):
        st = self.save_data.get("settings", {})
        a = self.audio
        self.sl_master = Slider("Master", st.get("master_volume", 0.8), NEON_CYAN)
        self.sl_notes = Slider("Notes", st.get("note_volume", 0.9), NEON_GREEN)
        self.sl_music = Slider("Menu music", st.get("music_volume", 0.5), NEON_PURPLE)
        self.sl_sfx = Slider("Sound effects", st.get("sfx_volume", 0.7), NEON_YELLOW)
        self.sfx_switch = Switch(st.get("sfx_enabled", True), NEON_YELLOW)
        self.sliders = [self.sl_master, self.sl_notes, self.sl_music, self.sl_sfx]

        eng = st.get("note_sound_mode", "soundfont")
        self.engine_seg = Segmented(ENGINES, ENGINES.index(eng) if eng in ENGINES else 0,
                                    [ENGINE_LABEL[e] for e in ENGINES], [NEON_CYAN] * 3)

        # Soundfonts: category, then the file in it
        try:
            from game.fluidsynth_engine import list_sf2_categorized
            self._sf2_cats = list_sf2_categorized()
        except Exception:
            self._sf2_cats = {}
        cats = sorted(self._sf2_cats, key=lambda c: (c == "uncategorized", c)) or ["pianos"]
        self._sf2_saved = st.get("sf2_file", "pianos/piano.sf2")
        cat, fname = (self._sf2_saved.split("/", 1) if "/" in self._sf2_saved
                      else ("uncategorized", self._sf2_saved))
        self._sf2_saved_parts = (cat, fname)
        if cat not in cats:               # saved soundfont is gone: offer the default piano
            cat, fname = ("pianos", "piano.sf2") if "pianos" in cats else (cats[0], "")
        ci = cats.index(cat)
        self.sf2_cat_sel = SelectBox("Category", cats, ci, NEON_CYAN, _cat_name)
        files = self._sf2_cats.get(cats[ci]) or ["(none)"]
        self.sf2_file_sel = SelectBox("Instrument", files, files.index(fname) if fname in files
                                      else 0, NEON_YELLOW, _sf2_name)
        self._sf2_cat_shown = cats[ci]

        # MIDI out
        refresh = getattr(a, "_refresh_midi_out", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass
        ports = ["(none)"] + list(a.available_out_ports or [])
        none_label = "No devices found" if len(ports) == 1 else "Auto (first device)"
        port = st.get("midi_out_port", "(none)")
        port = match_port(port, ports) or port         # (its running number may have changed)
        if port not in ports:             # unplugged right now: it stays the chosen one
            ports.append(port)
        self.port_sel = SelectBox("Output device", ports, ports.index(port), NEON_PINK,
                                  lambda p: none_label if p == "(none)" else
                                  p if p in a.available_out_ports else f"{p} (not connected)")
        self.vel_sl = Slider("Velocity sent", st.get("midi_out_velocity", 0) / 127.0, NEON_PINK,
                             _vel_text)
        self.btn_test = Action("TEST SOUND", NEON_CYAN, ui.icon_note)

        def choice(key, default, table, colors=None):
            """A Segmented from a table of (value, label, description)."""
            vals = [v for v, _, _ in table]
            cur = st.get(key, default)
            return Segmented(vals, vals.index(cur) if cur in vals else vals.index(default),
                             [lab for _, lab, _ in table], colors or [NEON_CYAN] * len(vals))

        gm = st.get("default_game_mode", DEFAULT_MODE)
        self.gm_seg = Segmented(ui.MODES, ui.MODES.index(gm) if gm in ui.MODES
                                else ui.MODES.index(DEFAULT_MODE),
                                [ui.mode_name(m) for m in ui.MODES],
                                [ui.mode_color(m) for m in ui.MODES])
        self.ping_seg = choice("hit_sounds", False, HIT_SOUNDS)
        self.oct_seg = choice("any_octave", False, OCTAVES)
        plain = MidiInputHandler.plain            # (names without Windows' running number)
        wanted = plain(st.get("midi_in_port", ""))
        inputs = [""] + sorted({plain(p) for p in (self.midi.available_ports if self.midi else [])}
                               | ({wanted} if wanted else set()))
        self.in_sel = SelectBox("Keyboard", inputs, inputs.index(wanted), NEON_CYAN, self._input_name)
        vf = st.get("vanish_frac", 0.67)
        vals = [v for v, _ in PERSPECTIVES]
        self.vp_seg = Segmented(vals, min(range(len(vals)), key=lambda i: abs(vals[i] - vf)),
                                [lab for _, lab in PERSPECTIVES], [NEON_CYAN] * len(vals))
        self.color_seg = choice("note_colors", "hands", NOTE_COLORS)
        self.label_seg = choice("note_labels", "keys", NOTE_LABELS)
        self.fx_seg = choice("effects", "full", EFFECTS)
        self.fall_sl = Slider("Note speed", (NOTE_LOOKAHEAD_SECS / st.get("lookahead", NOTE_LOOKAHEAD_SECS)
                                             - FALL_MIN) / (FALL_MAX - FALL_MIN),
                              NEON_GREEN, lambda v: f"×{_fall(v):.1f}")

        self.btn_update = Action("CHECK FOR UPDATES", NEON_CYAN, ui.icon_refresh)
        self.btn_back = Action("BACK", NEON_CYAN)
        self.btn_save = Action("SAVE", NEON_GREEN, ui.icon_check)
        self._focus = self._rows()[0]
        self._mode_at_open = gm
        self._clean = self._values()
        self._lay_key = None
        self._layout()

    def _input_name(self, port):
        if port:
            here = self.midi and port in [self.midi.plain(p) for p in self.midi.available_ports]
            return port if here else f"{port} (not connected)"
        using = self.midi.selected_port if self.midi and not self.midi.wanted else None
        return f"Auto: {using}" if using else "Auto (any keyboard you plug in)"

    def _rows(self):
        """The controls of the open tab in keyboard order (the instrument rows depend on the
        engine)."""
        if self.TABS[self.tab] == "SOUND":
            rows = [*self.sliders, self.engine_seg]
            eng = self.engine_seg.value
            if eng == "soundfont":
                rows += [self.sf2_cat_sel, self.sf2_file_sel]
            elif eng == "midi_out":
                rows += [self.port_sel, self.vel_sl]
            rows.append(self.btn_test)
        elif self.TABS[self.tab] == "GAME":
            rows = [self.gm_seg, self.ping_seg, self.oct_seg, self.in_sel]
            if self.updates is not None:
                rows.append(self.btn_update)
        else:
            rows = [self.fall_sl, self.vp_seg, self.color_seg, self.label_seg, self.fx_seg]
        return rows + [self.btn_back, self.btn_save]

    def _boxes(self):
        eng = self.engine_seg.value
        if eng == "soundfont":
            return [self.sf2_cat_sel, self.sf2_file_sel]
        return [self.port_sel] if eng == "midi_out" else []

    def _open_box(self):
        for b in (self.sf2_cat_sel, self.sf2_file_sel, self.port_sel, self.in_sel):
            if b._open:
                return b
        return None

    def _all_sliders(self):
        return (*self.sliders, self.vel_sl, self.fall_sl)

    def show_tab(self, i):
        i %= len(self.TABS)
        if i != self.tab:
            self.tab = i
            self._focus = self._rows()[0]
            self._layout()
            self._sfx("click")

    # ── values ────────────────────────────────────────────────────
    def _sf2_entry(self):
        cat, fname = self.sf2_cat_sel.value, self.sf2_file_sel.value
        if fname == "(none)":
            return self._sf2_saved
        return fname if cat == "uncategorized" else f"{cat}/{fname}"

    def _values(self):
        """The settings this screen edits, as they would be saved."""
        return {
            "master_volume":     round(self.sl_master.value, 3),
            "music_volume":      round(self.sl_music.value, 3),
            "sfx_volume":        round(self.sl_sfx.value, 3),
            "note_volume":       round(self.sl_notes.value, 3),
            "sfx_enabled":       bool(self.sfx_switch.value),
            "note_sound_mode":   self.engine_seg.value,
            "midi_out_port":     self.port_sel.value,
            "midi_out_velocity": int(round(self.vel_sl.value * 127)),
            "sf2_file":          self._sf2_entry(),
            "default_game_mode": self.gm_seg.value,
            "hit_sounds":        self.ping_seg.value,
            "any_octave":        self.oct_seg.value,
            "midi_in_port":      self.in_sel.value,
            "vanish_frac":       self.vp_seg.value,
            "lookahead":         round(NOTE_LOOKAHEAD_SECS / _fall(self.fall_sl.value), 3),
            "note_colors":       self.color_seg.value,
            "note_labels":       self.label_seg.value,
            "effects":           self.fx_seg.value,
        }

    def _dirty(self):
        return self._values() != self._clean

    @property
    def default_mode_changed(self):
        """True once a new default mode has been saved here (the app then switches to it;
        otherwise the mode the player last picked stays)."""
        return self.save_data.get("settings", {}).get("default_game_mode",
                                                      DEFAULT_MODE) != self._mode_at_open

    def _live(self):
        """Volumes are heard right away, and the instrument list follows the category."""
        cat = self.sf2_cat_sel.value
        if cat != self._sf2_cat_shown:
            self._sf2_cat_shown = cat
            files = self._sf2_cats.get(cat) or ["(none)"]
            scat, sfile = self._sf2_saved_parts
            keep = sfile if cat == scat else self.sf2_file_sel.value
            self.sf2_file_sel.options = files
            self.sf2_file_sel.selected = files.index(keep) if keep in files else 0
            self.sf2_file_sel.close()
        a = self.audio
        a.master_volume = self.sl_master.value
        a.music_volume = self.sl_music.value
        a.sfx_volume = self.sl_sfx.value
        a.note_volume = self.sl_notes.value
        a.sfx_enabled = self.sfx_switch.value
        a.update_volumes()

    def _revert_live(self):
        """Leaving without saving: the volumes go back to their saved values."""
        st = self.save_data.get("settings", {})
        a = self.audio
        a.master_volume = st.get("master_volume", 0.8)
        a.music_volume = st.get("music_volume", 0.5)
        a.sfx_volume = st.get("sfx_volume", 0.7)
        a.note_volume = st.get("note_volume", 0.9)
        a.sfx_enabled = st.get("sfx_enabled", True)
        a.update_volumes()

    def _save(self):
        settings = dict(self.save_data.get("settings", {}))   # keep keys this screen doesn't edit
        settings.update(self._values())
        settings.pop("menu_music_file", None)   # menu music always comes from songs/_menu_music
        self.save_data["settings"] = settings
        # Reloads the soundfont (and re-renders the menu music) only if the soundfont changed
        self.audio.apply_settings(settings)
        if self.renderer:                       # opened from the pause menu: applies right away
            self.renderer.apply_settings(settings)
        if self.midi and self.midi.wanted != settings["midi_in_port"]:
            self.midi.wanted = settings["midi_in_port"]
            self.midi.connect()
        from game.save_system import save_game
        save_game(self.save_data)
        self._sf2_saved = settings["sf2_file"]
        self._sf2_saved_parts = (self.sf2_cat_sel.value, self.sf2_file_sel.value)
        self._clean = self._values()
        self._flash = 2.5

    # ── input ─────────────────────────────────────────────────────
    def handle_event(self, event) -> Optional[str]:
        disp = pygame.display.get_surface()
        if disp is not None:
            self.screen = disp
        self._layout()
        et = event.type
        if et in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            self._mouse = event.pos
        elif et == pygame.WINDOWLEAVE:
            self._mouse = None                # no hover highlight while the pointer is away
        result = None
        if et == pygame.MOUSEMOTION:
            self._on_motion(event.pos)
        elif et == pygame.MOUSEBUTTONDOWN and event.button == 1:
            result = self._on_click(event.pos)
        elif et == pygame.MOUSEBUTTONUP and event.button == 1:
            self._on_release()
        elif et == pygame.MOUSEWHEEL:
            self._on_wheel(event.y)
        elif et == pygame.KEYDOWN:
            result = self._on_key(event)
        if result != "back":
            self._live()
        return result

    def _sfx(self, name):
        try:
            self.audio.play_sfx(name)
        except Exception:
            pass

    def _changed(self, sound="click"):
        self._live()          # apply first, so the sound plays at the new volume
        self._sfx(sound)

    def _on_motion(self, pos):
        for sl in self._all_sliders():
            if sl.dragging:
                sl.drag(pos)
                return
        box = self._open_box()
        if box:
            i = box.index_at(pos)
            if i is not None:
                box._hot = i
            return
        for c in self._rows():               # the row under the pointer gets the focus
            if c.row.collidepoint(pos):
                self._focus = c
                return

    def _on_click(self, pos):
        box = self._open_box()
        if box:                               # a click anywhere closes the list
            i = box.index_at(pos)
            box.close()
            if i is not None:
                self._pick(box, i)
            return None
        for i, r in enumerate(self._tab_rects):
            if r.collidepoint(pos):
                self.show_tab(i)
                return None
        if self.TABS[self.tab] == "SOUND" and self.sfx_switch.press(pos):
            self._focus = self.sl_sfx
            self._changed()
            return None
        for c in self._rows():
            if isinstance(c, Slider):
                if c.press(pos):
                    self._focus = c
                    return None
            elif isinstance(c, Segmented):
                i = c.cell_at(pos)
                if i is not None:
                    self._focus = c
                    if i != c.index:
                        c.index = i
                        self._changed()
                    return None
            elif isinstance(c, SelectBox):
                if c.rect.collidepoint(pos):
                    self._focus = c
                    c.open()
                    self._sfx("click")
                    return None
            elif c.rect.collidepoint(pos):    # Action
                self._focus = c
                return self._press(c)
        return None

    def _on_release(self):
        for sl in self._all_sliders():
            if sl.dragging:
                sl.dragging = False
                self._changed("hover")         # a tick at the new volume

    def _on_wheel(self, dy):
        box = self._open_box()
        if box:
            box.on_mouse_scroll(dy)
            return
        if self._mouse is None or not dy:
            return
        for c in self._rows():
            if isinstance(c, Slider) and c.row.collidepoint(self._mouse):
                if c.step(1 if dy > 0 else -1):
                    self._changed("hover")
                return

    def _on_key(self, event):
        key = event.key
        box = self._open_box()
        if box:
            if key == pygame.K_UP:
                box.move_hot(-1)
            elif key == pygame.K_DOWN:
                box.move_hot(1)
            elif key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                box.close()
                self._pick(box, box._hot)
            elif key == pygame.K_ESCAPE:
                box.close()
                self._sfx("back")
            return None
        if key == pygame.K_ESCAPE:
            return self._back()
        if key == pygame.K_TAB:
            self.show_tab(self.tab + (-1 if event.mod & pygame.KMOD_SHIFT else 1))
            return None
        rows = self._rows()
        f = self._focus if self._focus in rows else rows[0]
        if key in (pygame.K_UP, pygame.K_DOWN):
            self._focus = rows[(rows.index(f) + (-1 if key == pygame.K_UP else 1)) % len(rows)]
            self._sfx("hover")
        elif key in (pygame.K_LEFT, pygame.K_RIGHT):
            d = -1 if key == pygame.K_LEFT else 1
            if isinstance(f, Action):
                if f in (self.btn_back, self.btn_save):
                    self._focus = self.btn_save if d > 0 else self.btn_back
                    self._sfx("hover")
            elif f.step(d):
                self._changed("hover" if isinstance(f, Slider) else "click")
        elif key == pygame.K_SPACE:
            if isinstance(f, Action):
                return self._press(f)
            if isinstance(f, SelectBox):
                f.open()
                self._sfx("click")
            elif f is self.sl_sfx:
                self.sfx_switch.value = not self.sfx_switch.value
                self._changed()
            elif isinstance(f, Segmented):
                f.step(1, wrap=True)
                self._changed()
        elif key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            if isinstance(f, Action):
                return self._press(f)
            self._save_now()
        return None

    def _pick(self, box, i):
        changed = i != box.selected
        box.selected = i
        self._changed()                       # refreshes the instrument list on a new category
        if changed and box is self.sf2_cat_sel and len(self.sf2_file_sel.options) > 1:
            self.sf2_file_sel.open()           # next: the instrument in that category
            self._focus = self.sf2_file_sel

    def _press(self, b):
        if b is self.btn_test:
            self.audio.play_note(60, 90, 1.0)
            return None
        if b is self.btn_update:
            self._press_update()
            return None
        if b is self.btn_save:
            self._save_now()
            return None
        return self._back()

    def _press_update(self):
        """CHECK FOR UPDATES asks GitHub (in the background). Once a newer version is known,
        the button opens its download page instead."""
        u = self.updates
        if u is None or u.checking:
            return
        if u.available:
            self._sfx("confirm")
            u.open_page()
        else:
            self._sfx("click")
            u.check()

    def _save_now(self):
        self._live()
        self._save()
        self._sfx("confirm")

    def _back(self):
        if self._dirty():
            self._revert_live()
        self._sfx("back")
        return "back"

    def update(self, dt):
        self._tick += dt
        self._dt = dt
        self._flash = max(0.0, self._flash - dt)

    # ── layout ────────────────────────────────────────────────────
    def _layout(self):
        W, H = self.screen.get_size()
        key = (W, H, self.engine_seg.value, self.tab)
        if key == self._lay_key:
            return
        self._lay_key = key
        self._W, self._H = W, H
        s = self._s = ui.scale_for(W, H)
        m = int(24 * s)
        self.head_h = int(72 * s)
        foot = ui.footer_rect(W, H, s)
        top, bottom = self.head_h + int(14 * s), foot.y - int(14 * s)
        pw = (W - 3 * m) // 2
        L = self.p_left = pygame.Rect(m, top, pw, max(40, bottom - top))
        R = self.p_right = pygame.Rect(2 * m + pw, top, W - 3 * m - pw, L.h)
        pad = self._padding = int(22 * s)
        small = max(9, int(13 * s))
        self._sec_h = ui.font(small, True).get_height()
        self._desc_h = ui.font(small).get_height()
        self._bounds = (self.head_h + 4, foot.y - 4)
        self._pos = {}

        # The tabs, next to the title
        x = m + ui.text_w("SETTINGS", int(30 * s), True) + int(26 * s)
        tw, th = int(118 * s), max(24, int(36 * s))
        self._tab_rects = [pygame.Rect(x + i * (tw + int(8 * s)), self.head_h // 2 + int(2 * s) - th // 2,
                                       tw, th) for i in range(len(self.TABS))]

        # BACK and SAVE stay in the same place on every tab
        x, w = R.x + pad, R.w - 2 * pad
        bh, g = int(44 * s), int(12 * s)
        by = R.bottom - pad - bh
        half = (w - g) // 2
        self.btn_back.place(pygame.Rect(x, by, half, bh))
        self.btn_save.place(pygame.Rect(x + half + g, by, w - half - g, bh))
        self._pos["note"] = (x, by - int(10 * s), w)
        room = by - int(10 * s) - self._desc_h - int(8 * s)       # the right panel ends here

        left = (L.x + pad, L.y + pad, L.w - 2 * pad)
        right = (R.x + pad, R.y + pad, R.w - 2 * pad)
        getattr(self, "_layout_" + self.TABS[self.tab].lower())(left, right, room)

    def _place_choice(self, key, seg, x, y, w, h=None, gap=22):
        """Heading, options and a line of description. Returns the y below them."""
        s = self._s
        self._pos[key] = (x, y, w)
        y += self._sec_h + int(12 * s)
        h = h or int(34 * s)
        seg.place(pygame.Rect(x, y, w, h), s)
        y += h + int(8 * s)
        self._pos[key + "_desc"] = (x, y, w)
        return y + self._desc_h + int(gap * s)

    def _layout_sound(self, left, right, room):
        s, pos = self._s, self._pos
        x, y, w = left
        pos["volume"] = left
        y += self._sec_h + int(16 * s)
        for sl in self.sliders:
            sl.place(pygame.Rect(x, y, w, int(44 * s)), s)
            y += int(62 * s)
        vpx = max(10, int(15 * s))
        sw = self.sfx_switch.rect = pygame.Rect(0, 0, int(50 * s), int(22 * s))
        sw.midright = (x + w - ui.text_w("100%", vpx, True) - int(14 * s),
                       self.sl_sfx.row.y + ui.font(vpx).get_height() // 2)

        x, y, w = right
        y = self._place_choice("instrument", self.engine_seg, x, y, w, gap=18)
        lab_h, box_h = self._desc_h + int(5 * s), int(36 * s)
        eng = self.engine_seg.value
        if eng == "soundfont":
            cw, g = int(w * 0.4), int(12 * s)
            self.sf2_cat_sel.place(pygame.Rect(x, y + lab_h, cw, box_h), lab_h, s, self._bounds)
            self.sf2_file_sel.place(pygame.Rect(x + cw + g, y + lab_h, w - cw - g, box_h), lab_h, s,
                                    self._bounds)
            y += lab_h + box_h + int(18 * s)
        elif eng == "midi_out":
            self.port_sel.place(pygame.Rect(x, y + lab_h, w, box_h), lab_h, s, self._bounds)
            y += lab_h + box_h + int(14 * s)
            self.vel_sl.place(pygame.Rect(x, y, w, int(44 * s)), s)
            y += int(60 * s)
        px = max(9, int(13 * s))
        bh = int(32 * s)
        bw = ui.text_w(self.btn_test.label, px, True) + int(px * 1.4) + int(32 * s)
        self.btn_test.place(pygame.Rect(x + w - bw, y, bw, bh))
        pos["status"] = pygame.Rect(x, y, w - bw - int(12 * s), bh)

    def _layout_game(self, left, right, room):
        s, pos = self._s, self._pos
        x, y, w = left
        y = self._place_choice("mode", self.gm_seg, x, y, w, gap=28)
        y = self._place_choice("pings", self.ping_seg, x, y, w, gap=28)
        y = self._place_choice("midi", self.oct_seg, x, y, w, gap=16)
        lab_h = self._desc_h + int(5 * s)
        self.in_sel.place(pygame.Rect(x, y + lab_h, w, int(36 * s)), lab_h, s, self._bounds)

        x, y, w = right
        pos["keys"] = right
        # UPDATES sits above BACK / SAVE: a heading, the status and its button, a line of text
        ubh = int(32 * s)
        y = room - int(12 * s) - (self._sec_h + int(12 * s) + ubh + int(8 * s) + self._desc_h)
        pos["updates"] = (x, y, w)
        y += self._sec_h + int(12 * s)
        px = max(9, int(13 * s))
        bw = ui.text_w(self.btn_update.label, px, True) + int(px * 1.4) + int(32 * s)
        self.btn_update.place(pygame.Rect(x + w - bw, y, bw, ubh))
        pos["upd_status"] = pygame.Rect(x, y, w - bw - int(12 * s), ubh)
        pos["upd_line"] = (x, y + ubh + int(8 * s), w)

    def _layout_highway(self, left, right, room):
        s, pos = self._s, self._pos
        x, y, w = left
        pos["preview_head"] = left
        y += self._sec_h + int(12 * s)
        slide = int(44 * s) + int(12 * s) + self._desc_h
        bottom = self.p_left.bottom - self._padding - slide - int(18 * s)
        pos["preview"] = pygame.Rect(x, y, w, max(40, bottom - y))
        y = bottom + int(18 * s)
        self.fall_sl.place(pygame.Rect(x, y, w, int(44 * s)), s)
        pos["fall_desc"] = (x, y + int(56 * s), w)

        x, y, w = right
        full = 4 * (self._sec_h + self._desc_h + int(20 * s)) + 3 * int(34 * s) + int(72 * s)
        gap = max(6, min(22, (room - y - full) / 3 / s))      # the four groups share the room
        y = self._place_choice("highway", self.vp_seg, x, y, w, int(72 * s), gap)
        y = self._place_choice("colors", self.color_seg, x, y, w, gap=gap)
        y = self._place_choice("labels", self.label_seg, x, y, w, gap=gap)
        self._place_choice("effects", self.fx_seg, x, y, w)

    # ── drawing ───────────────────────────────────────────────────
    def _hover(self, rect):
        return (self._mouse is not None and rect.collidepoint(self._mouse)
                and self._open_box() is None)

    def draw(self):
        self._layout()
        surf, s = self.screen, self._s
        ui.backdrop(surf, self._tick)
        dirty = self._dirty()
        self._draw_header(dirty)
        rad = max(6, int(12 * s))
        ui.panel(surf, self.p_left, radius=rad)
        ui.panel(surf, self.p_right, radius=rad)
        box = self._open_box()
        rows = self._rows()
        focus = self._focus if self._focus in rows else None
        if focus is not None and not isinstance(focus, Action) and box is None:
            self._draw_focus(focus.row)
        mouse = self._mouse if box is None else None
        getattr(self, "_draw_" + self.TABS[self.tab].lower())(focus, mouse)
        self._draw_buttons(focus, dirty)
        if box:
            box.draw_list(surf, s)              # last, so nothing covers the open list
        ui.footer(surf, s, self._hints(dirty))

    def _draw_header(self, dirty):
        surf, s, W = self.screen, self._s, self._W
        m = int(24 * s)
        cy = self.head_h // 2 + int(2 * s)
        ui.draw_text(surf, "SETTINGS", int(30 * s), NEON_CYAN, (m, cy), bold=True,
                     anchor="midleft", shadow=True)
        for i, (r, label) in enumerate(zip(self._tab_rects, self.TABS)):
            ui.segment(surf, r, label, NEON_CYAN, s, selected=i == self.tab, hovered=self._hover(r),
                       px=max(10, int(15 * s)), idle_text=ui.TEXT_MUTED)
        x = self._tab_rects[-1].right + int(18 * s)
        if dirty:
            x = ui.pill(surf, "UNSAVED CHANGES", NEON_ORANGE, (x, cy), s, anchor="midleft",
                        dot=True).right
        elif self._flash > 0:
            x = ui.pill(surf, "SAVED", NEON_GREEN, (x, cy), s, anchor="midleft", dot=True).right
        status = getattr(self.audio, "music_loading_status", "")
        if status:                              # e.g. the menu music re-rendering after a save
            px = max(9, int(13 * s))
            txt = ui.fit(status.replace("...", "…"), px, max(40, W - m - x - int(40 * s)))
            r = ui.draw_text(surf, txt, px, NEON_CYAN, (W - m, cy), anchor="midright")
            ui.spinner(surf, (r.x - int(12 * s), cy), max(4, int(6 * s)), NEON_CYAN, self._tick)
        pygame.draw.line(surf, ui.EDGE, (m, self.head_h - 1), (W - m, self.head_h - 1))

    def _draw_focus(self, rect):
        s = self._s
        r = rect.inflate(int(28 * s), int(14 * s))
        ui.panel(self.screen, r, fill=ui.shade(NEON_CYAN, 0.07), alpha=200,
                 border=ui.mix(NEON_CYAN, ui.EDGE, 0.6), radius=max(4, int(9 * s)), top_hi=False)
        bw = max(2, int(3 * s))
        pygame.draw.rect(self.screen, NEON_CYAN,
                         (r.x + max(3, int(5 * s)), r.y + int(9 * s), bw, r.h - int(18 * s)),
                         border_radius=bw)

    def _line(self, key, text, color=ui.TEXT_MUTED):
        px = max(9, int(13 * self._s))
        x, y, w = self._pos[key]
        ui.draw_text(self.screen, ui.fit(text, px, w), px, color, (x, y))

    def _draw_choice(self, key, title, seg, mouse, text, right=None):
        ui.section(self.screen, title, *self._pos[key], self._s, right=right)
        seg.draw(self.screen, self._s, mouse)
        self._line(key + "_desc", text)

    def _status(self, rect, kind, text, color):
        """A dot (or a spinner while something is loading) and a line of text."""
        surf, s = self.screen, self._s
        px = max(9, int(13 * s))
        isz = max(8, int(12 * s))
        c = (rect.x + isz // 2, rect.centery)
        if kind == "spin":
            ui.spinner(surf, c, isz // 2, color, self._tick)
        else:
            ui.status_dot(surf, c, color, s)
        tx = rect.x + isz + int(8 * s)
        ui.draw_text(surf, ui.fit(text, px, rect.right - tx), px, color, (tx, rect.centery),
                     anchor="midleft")

    # SOUND
    def _draw_sound(self, focus, mouse):
        surf, s = self.screen, self._s
        ui.section(surf, "VOLUME", *self._pos["volume"], s, right="heard as you change it")
        self.sl_sfx.enabled = self.sfx_switch.value
        for sl in self.sliders:
            sl.draw(surf, s, focus is sl or sl.dragging)
        self.sfx_switch.draw(surf, s, focus is self.sl_sfx)

        eng = self.engine_seg.value
        self._draw_choice("instrument", "INSTRUMENT", self.engine_seg, mouse, ENGINE_DESC[eng],
                          "what plays the notes")
        for b in self._boxes():
            b.draw(surf, s, focus is b or b._open)
        if eng == "midi_out":
            self.vel_sl.draw(surf, s, focus is self.vel_sl or self.vel_sl.dragging)
        self._status(self._pos["status"], *self._instrument_status())
        b = self.btn_test
        ui.button(surf, b.rect, b.label, s, b.color, selected=focus is b, hovered=self._hover(b.rect),
                  t=self._tick, px=max(9, int(13 * s)), icon=b.icon,
                  idle_text=ui.shade(b.color, 0.85))

    # GAME
    def _draw_game(self, focus, mouse):
        self._draw_choice("mode", "DEFAULT MODE", self.gm_seg, mouse,
                          ui.MODE_DESC.get(self.gm_seg.value, ""), "the mode KeyFall starts in")
        self._draw_choice("pings", "HIT SOUNDS", self.ping_seg, mouse,
                          HIT_SOUNDS[self.ping_seg.index][2])
        on = bool(self.midi and self.midi.selected_port)
        self._draw_choice("midi", "MIDI KEYBOARD", self.oct_seg, mouse, OCTAVES[self.oct_seg.index][2],
                          "connected" if on else "none connected")
        self.in_sel.draw(self.screen, self._s, focus is self.in_sel or self.in_sel._open)
        self._draw_keys()
        if self.updates is not None:
            self._draw_updates(focus)

    def _draw_keys(self):
        """The computer keys: a small piano for each hand, and what else works in a song."""
        surf, s = self.screen, self._s
        x, y, w = self._pos["keys"]
        px = max(9, int(13 * s))
        y += ui.section(surf, "KEYS", x, y, w, s, right="without a MIDI keyboard") + int(10 * s)
        g = int(18 * s)
        half = (w - g) // 2
        kh = int(66 * s)
        for i, hand in enumerate((LEFT, RIGHT)):
            hx, col = x + i * (half + g), ui.HAND_TINT[hand]
            ui.draw_text(surf, ui.HAND_NAME[hand], max(9, int(12 * s)), col, (hx, y), bold=True)
            ky = y + int(18 * s)
            whites = [pc for pc in range(12) if pc not in BLACK]
            ww = half / 7
            for j, pc in enumerate(whites):
                r = pygame.Rect(int(hx + j * ww), ky, int(ww) - 1, kh)
                pygame.draw.rect(surf, ui.mix((226, 227, 236), col, 0.18), r, border_radius=3)
                ui.draw_text(surf, LETTERS[hand][pc], px + 1, (14, 16, 32),
                             (r.centerx, r.bottom - int(4 * s)), bold=True, anchor="midbottom")
            for j, pc in ((0, 1), (1, 3), (3, 6), (4, 8), (5, 10)):
                r = pygame.Rect(0, ky, int(ww * 0.72), int(kh * 0.58))
                r.centerx = int(hx + (j + 1) * ww)
                pygame.draw.rect(surf, ui.mix((20, 20, 30), col, 0.12), r, border_radius=3)
                ui.draw_text(surf, LETTERS[hand][pc], px, (226, 230, 246),
                             (r.centerx, r.bottom - int(3 * s)), bold=True, anchor="midbottom")
        y += int(18 * s) + kh + int(8 * s)
        ui.draw_text(surf, ui.fit("They play in the octave of the song, so every song fits.", px, w),
                     px, ui.TEXT_MUTED, (x, y))
        y += self._desc_h + int(10 * s)
        for row in ([("ESC", "Pause"), ("F5", "Restart"), ("F10", "End song"), ("F11", "Fullscreen")],
                    [(("←", "→"), "Jump"), (("[", "]"), "Speed"), ("L", "Loop")]):
            y = ui.hints(surf, row, (x, y), s, anchor="topleft", interactive=False).bottom + int(6 * s)
        ui.draw_text(surf, ui.fit("Jump, speed and loop work in WATCH and LEARN.", px, w), px,
                     ui.TEXT_DIM, (x, y))

    def _draw_updates(self, focus):
        """UPDATES: what the last check found, CHECK FOR UPDATES (DOWNLOAD once there is a
        newer version) and when it last checked."""
        surf, s, t, u = self.screen, self._s, self._tick, self.updates
        px = max(9, int(13 * s))
        x, y, w = self._pos["updates"]
        rpx = max(9, int(12 * s))                 # (ui.section's size for the right text)
        ui.section(surf, "UPDATES", x, y, w, s, right=ui.fit(f"you have {u.current}", rpx, w // 2))
        kind, txt = u.status()
        col = {"busy": NEON_CYAN, "new": NEON_GREEN, "ok": NEON_GREEN,
               "warn": NEON_ORANGE}.get(kind, ui.TEXT_MUTED)
        self._status(self._pos["upd_status"], "spin" if kind == "busy" else "dot", txt, col)
        b, new = self.btn_update, u.available
        if u.checking:
            label, color, icon = "CHECKING…", NEON_CYAN, None
        elif new:
            label, color, icon = f"DOWNLOAD {new}", NEON_GREEN, ui.icon_download
            if ui.text_w(label, px, True) + int(px * 1.4) + int(20 * s) > b.rect.w:
                label = "DOWNLOAD"
        else:
            label, color, icon = b.label, NEON_CYAN, ui.icon_refresh
        ui.button(surf, b.rect, label, s, color, selected=focus is b, hovered=self._hover(b.rect),
                  t=t, px=px, enabled=not u.checking, icon=icon, idle_text=ui.shade(color, 0.85))
        # (the link is brighter: it's to be read)
        self._line("upd_line", u.detail_text(), ui.TEXT_MUTED if u.open_failed else ui.TEXT_DIM)

    # HIGHWAY
    def _draw_highway(self, focus, mouse):
        surf, s = self.screen, self._s
        ui.section(surf, "PREVIEW", *self._pos["preview_head"], s, right="how a song will look")
        r = self._pos["preview"]
        if self._preview is None or self._preview.size != r.size:
            self._preview = Preview(r.size)
        pic = self._preview.draw(self._values(), getattr(self, "_dt", 1 / 60),
                                 not (self.midi and self.midi.selected_port))
        surf.blit(pic, r)
        pygame.draw.rect(surf, ui.EDGE_HI, r, 1, border_radius=2)
        self.fall_sl.draw(surf, s, focus is self.fall_sl or self.fall_sl.dragging)
        self._line("fall_desc", "Faster notes are further apart, slower ones give more time to look.")

        ui.section(surf, "PERSPECTIVE", *self._pos["highway"], s)
        self._draw_perspective(mouse)
        self._line("highway_desc", "How much the highway narrows into the distance.")
        self._draw_choice("colors", "NOTE COLOURS", self.color_seg, mouse,
                          NOTE_COLORS[self.color_seg.index][2])
        self._draw_choice("labels", "LETTERS", self.label_seg, mouse,
                          NOTE_LABELS[self.label_seg.index][2])
        self._draw_choice("effects", "EFFECTS", self.fx_seg, mouse, EFFECTS[self.fx_seg.index][2])

    def _draw_perspective(self, mouse):
        """Three cells, each with a small drawing of the highway at that perspective."""
        surf, s, seg = self.screen, self._s, self.vp_seg
        lab_px = max(9, int(14 * s))
        lab_h = ui.font(lab_px, True).get_height()
        rad = max(4, int(7 * s))
        col = NEON_CYAN
        for i, cell in enumerate(seg.cells):
            sel = i == seg.index
            hov = mouse is not None and cell.collidepoint(mouse)
            if sel:
                ui.panel(surf, cell, fill=ui.shade(col, 0.24), alpha=245, border=col, width=2,
                         radius=rad)
            elif hov:
                ui.panel(surf, cell, fill=ui.shade(col, 0.1), alpha=230,
                         border=ui.mix(col, ui.EDGE, 0.4), radius=rad)
            else:
                ui.panel(surf, cell, alpha=200, border=ui.EDGE, radius=rad)
            y0 = cell.y + int(8 * s)
            y1 = cell.bottom - lab_h - int(10 * s)
            bw = min(int(cell.w * 0.62), int((y1 - y0) * 1.9))
            tw = max(2, int(bw * (1.0 - seg.options[i] * 8.0 / 9.0)))   # as the renderer does
            cx = cell.centerx
            line = col if sel else (ui.TEXT_MUTED if hov else ui.TEXT_DIM)
            pts = [(cx - tw // 2, y0), (cx + tw // 2, y0), (cx + bw // 2, y1), (cx - bw // 2, y1)]
            pygame.draw.polygon(surf, ui.shade(col, 0.16) if sel else (16, 16, 34), pts)
            for k in range(1, 5):
                pygame.draw.line(surf, ui.shade(line, 0.45), (cx - tw // 2 + tw * k // 5, y0),
                                 (cx - bw // 2 + bw * k // 5, y1))
            pygame.draw.polygon(surf, line, pts, 1)
            ui.draw_text(surf, seg.labels[i], lab_px,
                         ui.TEXT if (sel or hov) else ui.shade(col, 0.85),
                         (cx, cell.bottom - int(6 * s)), bold=True, anchor="midbottom")

    # Every tab
    def _draw_buttons(self, focus, dirty):
        surf, s, t = self.screen, self._s, self._tick
        px = max(9, int(13 * s))
        x, yb, w = self._pos["note"]
        if dirty:
            txt, col = ("Unsaved changes: SAVE keeps them, BACK throws them away.",
                        ui.mix(NEON_ORANGE, ui.TEXT_MUTED, 0.35))
        else:
            txt, col = ("Volumes change as you drag. Everything else applies when you save.",
                        ui.TEXT_DIM)
        ui.draw_text(surf, ui.fit(txt, px, w), px, col, (x + w // 2, yb), anchor="midbottom")
        bpx = max(10, int(18 * s))
        b = self.btn_back
        ui.button(surf, b.rect, b.label, s, b.color, selected=focus is b,
                  hovered=self._hover(b.rect), t=t, px=bpx, idle_text=ui.shade(b.color, 0.85))
        b = self.btn_save          # lit up while there is something to save
        ui.button(surf, b.rect, b.label, s, b.color, selected=focus is b,
                  hovered=dirty or self._hover(b.rect), t=t, px=bpx, icon=b.icon,
                  idle_text=ui.shade(b.color, 0.8))

    def _pending(self):
        """What SAVE would switch the notes to, when that's not what plays them now."""
        a, eng = self.audio, self.engine_seg.value
        cur = getattr(a, "note_sound_mode", eng)
        if eng == "soundfont":
            if eng != cur or self._sf2_entry() != getattr(a, "sf2_entry", self._sf2_entry()):
                return f"SAVE to switch to {_sf2_name(self.sf2_file_sel.value)}"
        elif eng == "synth":
            if eng != cur:
                return "SAVE to switch to the built-in synth"
        elif len(self.port_sel.options) > 1:          # MIDI out, with devices to send to
            port = self.port_sel.value
            if port == "(none)":
                if eng != cur:
                    return "SAVE to send notes to the first MIDI device"
            elif eng != cur or port != getattr(a, "midi_out_name", None):
                return f"SAVE to send notes to {port}"
        return ""

    def _instrument_status(self):
        """(kind, text, colour) for the line under the instrument controls."""
        a = self.audio
        if getattr(a, "_loading", False):
            return "spin", "Loading the instrument…", NEON_CYAN
        pending = self._pending()
        if pending:
            return "dot", pending, NEON_ORANGE
        eng = self.engine_seg.value
        if eng == "soundfont":
            try:
                st = a.soundfont_status()
            except Exception:
                st = "Soundfont unavailable"
            if st.startswith("Ready"):
                return "dot", f"Ready: {_cap(ui.soundfont_name(a))}", NEON_GREEN
            return "dot", st, NEON_ORANGE
        if eng == "synth":
            return "dot", "Ready: built-in synth", NEON_GREEN
        if getattr(a, "midi_out_port", None) and getattr(a, "note_sound_mode", "") == "midi_out":
            return "dot", f"Sending notes to {getattr(a, 'midi_out_name', None) or 'MIDI out'}", \
                NEON_GREEN
        if len(self.port_sel.options) == 1:
            return "dot", "No MIDI devices. Plug one in and reopen Settings.", NEON_ORANGE
        return "dot", "No MIDI output connected", NEON_ORANGE

    def _hints(self, dirty):
        if self._open_box():
            return [(("↑", "↓"), "Choose"), ("ENTER", "Pick"), ("ESC", "Close")]
        f = self._focus
        items = [("TAB", "Next page"), (("↑", "↓"), "Select")]
        if isinstance(f, Action):
            items.append(("ENTER", "Press"))
        else:
            items.append((("←", "→"), "Adjust" if isinstance(f, Slider) else "Change"))
            if isinstance(f, SelectBox):
                items.append(("SPACE", "Open list"))
            elif f is self.sl_sfx:
                items.append(("SPACE", "Sounds on/off"))
            items.append(("ENTER", "Save"))
        items.append(("ESC", "Discard & back" if dirty else "Back"))
        return items


class Preview:
    """A small highway that plays a few bars over and over with the settings on screen."""

    def __init__(self, size):
        self.size = tuple(size)
        self.pic = pygame.Surface(size).convert()
        self.renderer, self.key = None, None
        notes = []
        for bar in range(4):                      # broken chords under a little tune
            root = (48, 45, 41, 43)[bar]
            for i, step in enumerate((0, 7, 12, 16, 19, 16, 12, 7)):
                notes.append(MidiNote(root + step - (1 if (bar, step) == (1, 16) else 0),
                                      bar * 2 + i * 0.25, 0.24, 70, 0, LEFT))
            for t, p, d in (((0, 76, 0.7), (0.75, 79, 0.24), (1, 84, 0.95)),
                            ((0, 81, 0.95), (1, 78, 0.45), (1.5, 76, 0.45)),
                            ((0, 77, 0.7), (0.75, 81, 0.24), (1, 84, 0.95)),
                            ((0, 83, 0.45), (0.5, 79, 0.45), (1, 74, 0.95)))[bar]:
                notes.append(MidiNote(p, bar * 2 + t, d, 90, 0, RIGHT))
        notes.sort(key=lambda n: (n.time_sec, n.pitch))
        rounds = [MidiNote(n.pitch, n.time_sec + 8 * k, n.duration_sec, n.velocity, 0, n.hand)
                  for k in range(3) for n in notes]
        self.song = SongData("preview", "", rounds, grid=[(i * 0.5, i % 4 == 0) for i in range(52)])
        self.song.measure()
        self.t = 0.0

    def draw(self, settings, dt, letters):
        key = tuple(settings[k] for k in ("vanish_frac", "lookahead", "note_colors", "note_labels",
                                          "effects"))
        if self.renderer is None:
            self.renderer = HighwayRenderer(self.pic, settings, "preview")
            self.engine = GameplayEngine(self.song, MODE_TESTING)
            self.engine.on_auto_note = lambda n, i, mine: self.renderer.note_hit(n, i, "PERFECT")
        elif key != self.key:
            self.renderer.apply_settings(settings)
        self.key = key
        e = self.engine
        self.t += dt
        if self.t >= 16.0:                        # the third round looks just like the second
            self.t -= 8.0
            for i, n in enumerate(self.song.notes):
                if n.time_sec >= self.t:
                    e.state[i] = 0
            self.renderer.release_all()
        e.current_time = self.t
        for i, n in enumerate(self.song.notes):
            if n.time_sec > self.t:
                break
            if not e.state[i] and n.time_sec > self.t - 0.2:
                e.state[i] = 1
                self.renderer.note_hit(n, i, "PERFECT")
        self.renderer.draw(e, dt, (), letters)
        return self.pic

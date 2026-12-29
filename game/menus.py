"""
KeyFall - menus: what every menu screen shares, and the main menu.

Everything is drawn with the shared kit in game.ui, so all screens share one look:
translucent rounded panels, neon accents, Consolas text and keycap hints.
"""

import math
from typing import Optional

import pygame

from game import fx, ui
from game.constants import (MODE_TESTING, NEON_CYAN, NEON_GREEN, NEON_ORANGE, NEON_PINK, NEON_RED,
                            NEON_YELLOW)
from game.gameplay import GameplayEngine, HIT, PENDING
from game.renderer import HighwayRenderer
from game.update_check import RELEASES_SHORT


def ease_out(x):
    x = max(0.0, min(1.0, x))
    return 1.0 - (1.0 - x) ** 3


def sfx(audio, name):
    if audio:
        audio.play_sfx(name)


class MenuBase:
    def __init__(self, screen):
        self.screen = screen
        self.W, self.H = screen.get_size()
        self._tick = 0.0
        self._mouse = None        # last mouse position this screen saw (for hover)

    @property
    def s(self):
        return ui.scale_for(self.W, self.H)

    def update(self, dt):
        self._tick += dt

    def _sync_size(self):
        self.W, self.H = self.screen.get_size()

    def track_mouse(self, event):
        if event.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            self._mouse = event.pos

    def hovering(self, rect):
        return self._mouse is not None and rect.collidepoint(self._mouse)

    def draw_bg(self):
        self._sync_size()
        ui.backdrop(self.screen, self._tick)


# ── Main menu ─────────────────────────────────────────────────────
class MusicStage:
    """The highway behind the main menu: it plays the menu music, note by note."""
    DIM = (92, 92, 104)

    def __init__(self, screen, audio, settings):
        self.audio, self.settings = audio, settings
        self.renderer = self.engine = None
        self.screen = screen
        self._cursor = 0
        self._last = 0.0

    def draw(self, screen, dt) -> bool:
        """False when there is nothing to show (no music, or effects are set to SIMPLE)."""
        song, pos = self.audio.menu_song, self.audio.music_position()
        if song is None or pos is None or self.settings.get("effects") == "low":
            return False
        if self.engine is None or self.engine.song is not song:
            self.engine = GameplayEngine(song, MODE_TESTING)
            self.renderer = HighwayRenderer(screen, self.settings, "menu music")
            self._cursor, self._last = 0, 0.0
        r, e = self.renderer, self.engine
        if r.screen is not screen or (r.W, r.H) != screen.get_size():
            r.on_resize(*screen.get_size())
        if pos < self._last:                     # the music starts over
            e.state[:] = bytes([PENDING]) * len(e.state)
            self._cursor = 0
            r.release_all()
        self._last = e.current_time = pos
        notes = song.notes
        while self._cursor < len(notes) and notes[self._cursor].time_sec <= pos:
            i = self._cursor
            self._cursor += 1
            e.state[i] = HIT
            if notes[i].time_sec > pos - 0.25:
                r.note_hit(notes[i], i, "PERFECT")
        r.draw(e, dt)
        fx.darken(screen, self.DIM)
        return True


class MainMenu(MenuBase):
    OPTIONS = ["PLAY", "FREE PLAY", "SETTINGS", "QUIT"]
    DESCRIPTIONS = {
        "PLAY":      "Pick a song, then watch it, learn it or perform it",
        "FREE PLAY": "Play the piano freely - nothing is scored",
        "SETTINGS":  "Volume, instrument, game mode, note colours and highway view",
        "QUIT":      "Close KeyFall",
    }

    def __init__(self, screen, midi, xp_system, audio=None, song_count=None, updates=None,
                 stage: Optional[MusicStage] = None):
        super().__init__(screen)
        self.stage = stage
        self._dt = 1 / 120
        self.midi, self.xp = midi, xp_system    # the app's MidiInputHandler and XPSystem
        self.audio = audio
        self.song_count = song_count
        self.updates = updates          # the app's UpdateChecker: UPDATE shows when it found one
        self.update_drawn = None        # where UPDATE was drawn last frame (None: not shown)
        self.selected = 0
        self.options = list(self.OPTIONS)
        self._notes = ui.FallingNotes(18, seed=11)

    def _btn_rect(self, i):
        s = self.s
        bw, bh, step = int(360 * s), max(30, int(56 * s)), max(36, int(70 * s))
        return pygame.Rect(self.W // 2 - bw // 2, int(self.H * 0.40) + i * step, bw, bh)

    def _btn_at(self, pos):
        for i in range(len(self.options)):
            if self._btn_rect(i).collidepoint(pos):
                return i
        return None

    def _move(self, d):
        self.selected = (self.selected + d) % len(self.options)
        sfx(self.audio, "hover")

    def _new_version(self):
        return self.updates.available if self.updates else None

    def _update_rect(self):
        """The UPDATE button in the top right corner, or None while there's no newer version."""
        new = self._new_version()
        if not new:
            return None
        s = self.s
        px = max(9, int(14 * s))
        w = ui.text_w(f"UPDATE {new}", px, True) + int(px * 1.4) + int(30 * s)
        h = max(26, int(36 * s))
        m = int(20 * s)
        return pygame.Rect(self.W - m - w, m, w, h)

    def handle_event(self, event) -> Optional[str]:
        self.track_mouse(event)
        if event.type == pygame.KEYDOWN:
            if event.key in (pygame.K_UP, pygame.K_w):
                self._move(-1)
            elif event.key in (pygame.K_DOWN, pygame.K_s):
                self._move(1)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                return self.options[self.selected].lower()
            elif event.key == pygame.K_u and self._new_version():
                return "update"
        elif event.type == pygame.MOUSEMOTION:
            i = self._btn_at(event.pos)
            if i is not None and i != self.selected:
                self.selected = i
                sfx(self.audio, "hover")
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            i = self._btn_at(event.pos)
            if i is not None:
                self.selected = i
                return self.options[i].lower()
            ur = self._update_rect()
            if ur and ur.collidepoint(event.pos):
                return "update"
        return None

    def update(self, dt):
        super().update(dt)
        self._dt = dt

    def draw(self):
        self._sync_size()
        surf, W, H, s, t = self.screen, self.W, self.H, self.s, self._tick
        if not (self.stage and self.stage.draw(surf, self._dt)):
            self.draw_bg()
            self._notes.draw(surf, t, s)

        y = int(H * 0.10)
        lh = ui.logo(surf, W // 2, y, self._logo_px(), t)
        self._subtitle(W // 2, y + lh + int(4 * s))

        for i, opt in enumerate(self.options):
            r = self._btn_rect(i)
            ui.button(surf, r, opt, s, NEON_RED if opt == "QUIT" else NEON_CYAN,
                      selected=(i == self.selected), hovered=self.hovering(r), t=t,
                      px=int(24 * s), markers=True)
        last = self._btn_rect(len(self.options) - 1)
        ui.draw_text(surf, self.DESCRIPTIONS.get(self.options[self.selected], ""), int(15 * s),
                     ui.TEXT_MUTED, (W // 2, last.bottom + int(20 * s)), anchor="midtop")

        self._draw_player(int(20 * s), int(20 * s))
        hint_items = [(("↑", "↓"), "Select"), ("ENTER", "Open"), ("F11", "Fullscreen")]
        ur = self.update_drawn = self._update_rect()
        if ur:
            self._draw_update(ur)
            hint_items.append(("U", f"Get {self._new_version()}"))
        foot = ui.footer(surf, s, hint_items)
        self._status_row(foot.y - int(24 * s))

    def _draw_update(self, r):
        """UPDATE vX.Y.Z, glowing softly; a click (or U) opens its download page."""
        surf, s, t = self.screen, self.s, self._tick
        hov = self.hovering(r)
        if not hov:
            ui.glow(surf, r, NEON_GREEN, max(4, int(8 * s)), int(10 * s),
                    0.3 + 0.25 * math.sin(t * 2.2))
        ui.button(surf, r, f"UPDATE {self._new_version()}", s, NEON_GREEN, selected=hov, t=t,
                  px=max(9, int(14 * s)), icon=ui.icon_download, idle_text=NEON_GREEN)
        u, col = self.updates, ui.TEXT_MUTED
        if u.open_failed:                       # the link on a line of its own, whole
            lines, col = [f"{u.opened_text()}. Get it from", RELEASES_SHORT], NEON_ORANGE
        else:
            lines = [u.opened_text() or ("Opens its download page in your browser" if hov
                                         else "A new version of KeyFall is out")]
        px = max(9, int(12 * s))
        # as wide as the space right of the title, so the caption never runs into it
        room = r.right - (self.W // 2 + ui.logo_w(self._logo_px()) // 2 + int(16 * s))
        room = max(r.w, min(int(self.W * 0.45), room))
        y = r.bottom + int(6 * s)
        for line in lines:
            y = ui.draw_text(surf, ui.fit(line, px, room), px, col, (r.right, y),
                             anchor="topright").bottom + int(2 * s)

    def _draw_player(self, x, y):
        """The player's level, title and the way to the next level, in the top left corner."""
        surf, s, xp = self.screen, self.s, self.xp
        px, small = max(10, int(15 * s)), max(9, int(12 * s))
        r = int(23 * s)
        c = (x + r, y + r)
        ui.ring(surf, c, r, max(3, int(4 * s)), xp.level_progress, NEON_YELLOW)
        ui.draw_text(surf, str(xp.level), int(20 * s), ui.TEXT, c, bold=True, anchor="center")
        tx = x + 2 * r + int(12 * s)
        room = self.W // 2 - ui.logo_w(self._logo_px()) // 2 - int(16 * s) - tx
        h = ui.font(px, True).get_height() + ui.font(small).get_height() + int(2 * s)
        ty = c[1] - h // 2
        ty = ui.draw_text(surf, ui.fit(xp.rank, px, room, True), px, NEON_YELLOW, (tx, ty),
                          bold=True).bottom + int(2 * s)
        need = xp.xp_for_next_level
        line = (f"{xp.xp_in_level:,} / {need:,} XP" if need else f"{xp.total_xp:,} XP")
        ui.draw_text(surf, ui.fit(line, small, room), small, ui.TEXT_MUTED, (tx, ty))

    def _logo_px(self):
        return int(96 * self.s)

    def _subtitle(self, cx, y):
        surf, s = self.screen, self.s
        px = max(11, int(20 * s))
        words = ["MIDI", "KEYBOARD", "LEARNING", "GAME"]
        sep = ui.text_w("  ", px, True)
        widths = [ui.text_w(w, px, True) for w in words]
        total = sum(widths) + sep * (len(words) - 1)
        band = pygame.Rect(0, 0, total + int(32 * s), ui.font(px, True).get_height() + int(8 * s))
        band.midtop = (cx, y - int(4 * s))
        ui.panel(surf, band, fill=(70, 0, 52), alpha=60, border=None, radius=band.h // 2,
                 top_hi=False)
        x = cx - total // 2
        for i, (word, ww) in enumerate(zip(words, widths)):
            ui.draw_text(surf, word, px, NEON_PINK if i % 2 == 0 else (200, 80, 255), (x, y),
                         bold=True, shadow=True)
            x += ww + sep

    def _status_items(self, px):
        items = []    # (kind, text, colour); kind: dot / spin / note
        s = self.s
        port = self.midi.selected_port if self.midi else None
        if port:
            items.append(("dot", ui.fit(f"MIDI: {port}", px, int(280 * s)), NEON_GREEN))
        else:
            items.append(("dot", "No MIDI keyboard - your computer keys play too", NEON_ORANGE))
        if self.song_count is not None:
            n = self.song_count
            items.append(("note", f"{n} song{'s' if n != 1 else ''}", ui.TEXT_MUTED))
        snd, col, busy = ui.sound_summary(self.audio)
        if snd:
            items.append(("spin" if busy else "dot", snd, col))
        music = self.audio.music_loading_status if self.audio else ""
        if music:
            items.append(("spin", music.replace("...", "…"), NEON_CYAN))
        return items

    def _status_row(self, cy):
        """MIDI, library and sound status in one centred row, split by hairlines."""
        surf, s = self.screen, self.s
        px = max(9, int(13 * s))
        isz = max(8, int(12 * s))
        ig = max(4, int(7 * s))
        sep = max(8, int(16 * s))
        items = self._status_items(px)
        widths = [isz + ig + ui.text_w(txt, px) for _, txt, _ in items]
        x = self.W // 2 - (sum(widths) + sep * 2 * (len(items) - 1)) // 2
        for n, ((kind, txt, col), w) in enumerate(zip(items, widths)):
            if n:
                x += sep
                pygame.draw.line(surf, ui.EDGE, (x, cy - isz // 2 - 2), (x, cy + isz // 2 + 2))
                x += sep
            c = (x + isz // 2, cy)
            if kind == "dot":
                ui.status_dot(surf, c, col, s)
            elif kind == "spin":
                ui.spinner(surf, c, isz // 2, col, self._tick)
            else:
                ui.icon_note(surf, pygame.Rect(x, cy - isz // 2, isz, isz), col)
            ui.draw_text(surf, txt, px, col, (x + isz + ig, cy), anchor="midleft")
            x += w

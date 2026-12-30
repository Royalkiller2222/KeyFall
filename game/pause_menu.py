"""
KeyFall - the in-game pause menu: one panel over the dimmed highway, with the run's details.
"""

from typing import Optional

import pygame

from game import ui
from game.constants import (MODE_TESTING, NEON_CYAN, NEON_GREEN, NEON_ORANGE, NEON_PURPLE)
from game.song_library import DIFFICULTY_COLORS


class PauseMenu:
    OPTIONS = ["RESUME", "RESTART", "SETTINGS", "MODE", "SONG LIST", "MAIN MENU"]
    RETURNS = ["resume", "restart", "settings", "toggle_mode", "songs", "menu"]
    COLORS  = [NEON_GREEN, NEON_CYAN, NEON_CYAN, None, NEON_CYAN, NEON_PURPLE]   # None: the mode's

    def __init__(self, screen: pygame.Surface, current_mode: str, info: Optional[dict] = None,
                 audio=None, note: str = ""):
        self.screen = screen
        self.mode = current_mode
        self.info = info or {}      # title, difficulty, speed, time, duration, scored
        self.audio = audio
        self.note = note            # why the song paused, when it wasn't the player
        self.selected = 0
        self._tick = 0.0
        self._mouse = None
        self._ov = None

    @property
    def s(self):
        return ui.scale_for(*self.screen.get_size())

    def update(self, dt):
        self._tick += dt

    def _geom(self):
        """(panel rect, padding, y of the first button, button height, button step)"""
        W, H = self.screen.get_size()
        s = self.s
        pad = int(20 * s)
        bh, step = max(28, int(42 * s)), max(33, int(50 * s))
        head_h, foot_h = int(146 * s), int(60 * s)
        n = len(self.OPTIONS)
        box = pygame.Rect(0, 0, min(W - int(32 * s), int(440 * s)),
                          pad + head_h + step * (n - 1) + bh + foot_h)
        box.center = (W // 2, H // 2 - int(14 * s))
        return box, pad, box.y + pad + head_h, bh, step

    def _btn_rect(self, i):
        box, pad, top, bh, step = self._geom()
        return pygame.Rect(box.x + pad, top + i * step, box.w - 2 * pad, bh)

    def _btn_at(self, pos):
        for i in range(len(self.OPTIONS)):
            if self._btn_rect(i).collidepoint(pos):
                return i
        return None

    def _next_mode(self):
        modes = ui.MODES
        return modes[(modes.index(self.mode) + 1) % len(modes)] if self.mode in modes else modes[0]

    def handle_event(self, event) -> Optional[str]:
        if event.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN):
            self._mouse = event.pos
        if event.type == pygame.MOUSEMOTION:
            i = self._btn_at(event.pos)
            if i is not None and i != self.selected:
                self.selected = i
                if self.audio:
                    self.audio.play_sfx("hover")
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            i = self._btn_at(event.pos)
            if i is not None:
                self.selected = i
                return self.RETURNS[i]
        elif event.type == pygame.KEYDOWN:
            if event.key in (pygame.K_UP, pygame.K_w):
                self.selected = (self.selected - 1) % len(self.OPTIONS)
                if self.audio:
                    self.audio.play_sfx("hover")
            elif event.key in (pygame.K_DOWN, pygame.K_s):
                self.selected = (self.selected + 1) % len(self.OPTIONS)
                if self.audio:
                    self.audio.play_sfx("hover")
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                return self.RETURNS[self.selected]
            elif event.key == pygame.K_ESCAPE:
                return "resume"
        return None

    def draw(self):
        surf, s, t = self.screen, self.s, self._tick
        W, H = surf.get_size()
        if self._ov is None or self._ov.get_size() != (W, H):   # built once per window size
            self._ov = pygame.Surface((W, H), pygame.SRCALPHA)
            self._ov.fill((3, 3, 12, 185))
        surf.blit(self._ov, (0, 0))

        box, pad, btn_top, bh, step = self._geom()
        rad = max(6, int(14 * s))
        ui.glow(surf, box, NEON_CYAN, rad, int(14 * s), 0.22)
        ui.panel(surf, box, alpha=238, radius=rad)
        cx, inner = box.centerx, box.w - 2 * pad
        info = self.info

        y = ui.draw_text(surf, "PAUSED", int(34 * s), NEON_CYAN, (cx, box.y + pad), bold=True,
                         anchor="midtop", shadow=True).bottom + int(6 * s)
        if self.note:
            ui.pill(surf, self.note, NEON_ORANGE, (W // 2, max(int(4 * s), box.y - int(12 * s))), s,
                    px=max(10, int(15 * s)), anchor="midbottom", dot=True)
        title = info.get("title", "")
        if title:
            y = ui.draw_text(surf, ui.fit(title, int(18 * s), inner, True), int(18 * s), ui.TEXT,
                             (cx, y), bold=True, anchor="midtop").bottom + int(10 * s)
        tags = []
        d = info.get("difficulty")
        if d:
            tags.append((d, DIFFICULTY_COLORS.get(d, ui.TEXT_MUTED), False))
        if info.get("speed"):
            tags.append((f"SPEED {round(info['speed'] * 100)}%", NEON_CYAN, False))
        if info.get("player") is not None:
            tags.append((ui.HAND_NAME[info["player"]], ui.TEXT_MUTED, False))
        if not info.get("scored", True):
            tags.append(("NOT SCORED", NEON_ORANGE, True))
        pill_h = ui.font(max(9, int(13 * s)), True).get_height() + max(3, int(5 * s))
        if tags:
            ui.pill_row(surf, tags, (cx, y + pill_h // 2), s)
        y += pill_h + int(14 * s)

        dur = info.get("duration") or 0.0
        if dur > 0:     # where the song was paused
            cur = max(0.0, min(dur, info.get("time", 0.0)))
            px = max(9, int(12 * s))
            label = f"{ui.fmt_time(cur)} / {ui.fmt_time(dur)}"
            tw = ui.text_w(label, px) + int(10 * s)
            bar = pygame.Rect(box.x + pad, y, inner - tw, max(4, int(6 * s)))
            ui.bar(surf, bar, cur / dur, NEON_CYAN)
            ui.draw_text(surf, label, px, ui.TEXT_MUTED, (box.right - pad, bar.centery),
                         anchor="midright")

        for i, opt in enumerate(self.OPTIONS):
            r = self._btn_rect(i)
            col = self.COLORS[i] or ui.mode_color(self.mode)
            label = f"MODE: {ui.mode_name(self.mode)}" if opt == "MODE" else opt
            hov = self._mouse is not None and r.collidepoint(self._mouse)
            ui.button(surf, r, label, s, col, selected=(i == self.selected), hovered=hov, t=t,
                      px=int(19 * s), markers=True)

        # What the current mode does - and, while MODE is focused, what ENTER switches to
        y = self._btn_rect(len(self.OPTIONS) - 1).bottom + int(14 * s)
        px = max(9, int(13 * s))
        y = ui.draw_text(surf, ui.fit(ui.MODE_DESC.get(self.mode, ""), px, inner), px,
                         ui.TEXT_MUTED, (cx, y), anchor="midtop").bottom + int(5 * s)
        if self.OPTIONS[self.selected] == "MODE":
            nxt = self._next_mode()
            msg = f"ENTER switches to {ui.mode_name(nxt)}"
            ends = info.get("scored", True) and (nxt == MODE_TESTING or info.get("judged"))
            if ends:
                msg += " - no longer scored"
            ui.draw_text(surf, ui.fit(msg, px, inner), px,
                         NEON_ORANGE if ends or nxt == MODE_TESTING else ui.TEXT_DIM, (cx, y),
                         anchor="midtop")

        ui.hints(surf, [(("↑", "↓"), "Select"), ("ENTER", "Confirm"), ("ESC", "Resume")],
                 (cx, min(H - int(8 * s), box.bottom + int(18 * s))), s,
                 anchor="midtop" if box.bottom + int(48 * s) < H else "midbottom")

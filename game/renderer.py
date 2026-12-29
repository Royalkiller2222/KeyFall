"""
KeyFall - Renderer: the falling-note highway, its keyboard, the light show and the HUD.

Every lane lies over the piano key it belongs to: white-key lanes are wider and brighter,
black-key lanes narrower and darker. Notes are coloured by the hand that plays them (right:
cyan, blue on black keys; left: pink, purple on black keys).

Performance notes: the background, the highway and the resting keyboard never change during a
song, so they are drawn once into cached surfaces. A lane's edges are straight lines, so a
note always looks the same at the same height: every lane is painted once as one long note, in
pieces of SEG rows, and drawing a note copies the rows it covers. All notes of a frame go to
the screen in two blits() calls. Labels, painted keys and glows are cached too (see game.fx).
"""

import bisect
import math
import time
import zlib
from collections import deque
from typing import Dict, List

import numpy as np
import pygame

from game import fx, ui
from game.constants import *
from game.fonts import sys_font
from game.gameplay import HIT, MISSED, PENDING

NOTE_NAMES      = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
BLACK_SEMITONES = {1, 3, 6, 8, 10}

# Note colours: ((right natural, right sharp), (left natural, left sharp))
HAND_COLORS = ((ui.HAND_TINT[RIGHT], (72, 118, 255)), (ui.HAND_TINT[LEFT], (178, 78, 255)))
CLASSIC     = (((236, 236, 252), (112, 116, 158)),) * 2
GOLD        = (255, 196, 64)

# The computer keys that play each hand, by pitch class (C ... B). Two rows of the keyboard
# laid out like a piano: the letters are the white keys, the row above them the black ones.
LETTERS = ("Q2W3ER5T6Y7U", "ZSXDCVGBHNJM")                    # RIGHT, LEFT
LETTERS_MORE = {"I": 0, "9": 1, "O": 2, "0": 3, "P": 4}       # (the right row goes on)

DYNAMICS = {1: "p", 2: "mp", 3: "mp", 4: "mf", 5: "mf", 6: "f", 7: "f", 8: "ff"}
MILESTONES = {25: "BENE!", 50: "BRAVO!", 100: "BRAVISSIMO!", 200: "VIRTUOSO!",
              300: "MAESTRO!", 500: "LEGENDARY!"}

APPROACH_SEC = 1.0           # keys and lanes light up this long before their note lands


def pitch_name(p): return NOTE_NAMES[p % 12]
def is_black(p):   return (p % 12) in BLACK_SEMITONES


def lerp(a, b, t): return a + (b - a) * t
def clamp(v, lo, hi): return max(lo, min(hi, v))


def milestone_word(combo):
    """The word shown when a combo reaches this number, or None."""
    if combo in MILESTONES:
        return MILESTONES[combo]
    return "UNSTOPPABLE!" if combo > 500 and combo % 250 == 0 else None


# ── Build full chromatic range C-to-B ────────────────────────────
def build_keyboard_range(pitches: List[int]) -> List[int]:
    lo = min(pitches); hi = max(pitches)
    return list(range(lo - lo % 12, hi + (11 - hi % 12) + 1))


# ─────────────────────────────────────────────────────────────────
# Key layout: white keys have equal width, black keys 60% of that, centred over the boundary
# between their white neighbours. The highway lanes are exactly as wide as the keys.
# ─────────────────────────────────────────────────────────────────
BLACK_KB_FRAC = 0.60   # black key width as fraction of white key width


def compute_key_layout(all_pitches: List[int], x_left: int, total_w: int) -> Dict[int, tuple]:
    """{pitch: (left, right, centre)} of every key."""
    whites = [p for p in all_pitches if not is_black(p)]
    ww = total_w / max(1, len(whites))
    bw = ww * BLACK_KB_FRAC
    kb = {}
    for i, p in enumerate(whites):
        kx = x_left + i * ww
        kb[p] = (int(kx), int(kx + ww) - 1, int(kx + ww / 2))
    for p in all_pitches:
        if is_black(p):                       # (the range starts at a C, so p - 1 exists)
            cx = kb[p - 1][0] + ww
            kb[p] = (int(cx - bw / 2), int(cx + bw / 2), int(cx))
    return kb


# ── Note colours ──────────────────────────────────────────────────
class NoteStyle:
    """How a note looks: glass in its colour with lit edges, a bright head, and the ink of its
    label. dull < 1 darkens it; lit: held down, almost white."""

    def __init__(self, color, dull=1.0, lit=False):
        self.body = ui.mix(color, (255, 255, 255), 0.42) if lit else color
        self.edge = ui.mix(color, (255, 255, 255), 0.85 if lit else 0.55)
        self.head = ui.mix(color, (255, 255, 255), 0.95 if lit else 0.8)
        self.dull, self.lit = dull, lit
        lum = 0.3 * color[0] + 0.59 * color[1] + 0.11 * color[2]
        self.ink = (4, 6, 16) if lum > 105 or lit else (244, 244, 255)


# ── Renderer ──────────────────────────────────────────────────────
class HighwayRenderer:
    PIANO_H    = 95   # at 720p; both grow with the window (see _init_geometry)
    HIT_ZONE_H = 28   # larger gap = highway appears higher up
    INTRO_SEC  = 0.9  # the highway rolls out from the hit line
    SEG        = 48   # rows in one piece of a painted lane (at 720p)

    def __init__(self, screen: pygame.Surface, settings: dict = None, title: str = ""):
        self.screen = screen
        self.stage = ui.stage_for(title)
        self._static = self._static_key = None       # background + highway, drawn once
        self._rest = None                            # the keyboard at rest
        self._edges: Dict[int, tuple] = {}           # pitch -> the lines along its lane
        self._lanes: Dict[tuple, tuple] = {}         # painted lane pieces, see _lane_piece
        self._labels: Dict[tuple, pygame.Surface] = {}
        self._nums: Dict[str, tuple] = {}            # slot -> (key, surface): changing numbers
        self._judge_cache: Dict[tuple, tuple] = {}
        self._pitches: List[int] = []                # the song's pitches
        self._all: List[int] = []                    # every key drawn
        self._keys: Dict[int, tuple] = {}            # pitch -> (left, right, centre)
        self._song = None                            # what the note index below belongs to
        self._todo = None                            # what is still to be painted, see _prepare
        self.sparks, self.rings = fx.Sparks(), fx.Rings()
        self.beams, self.flames = fx.Beams(), fx.Flames()
        self.banner = fx.Banner()
        self.hud_left_bottom = 0                     # bottom of the HUD's score column
        self.on_sound = None                         # fn(name): plays a sound effect
        self.apply_settings(settings or {})
        self._reset_show()
        self._init_geometry()

    def apply_settings(self, st: dict):
        """The view options from Settings (called again when they change mid-song)."""
        def number(key, default, lo, hi):
            try:
                return clamp(float(st.get(key, default)), lo, hi)
            except (TypeError, ValueError):
                return default
        self.vanish = number("vanish_frac", 0.67, 0.0, 1.0)
        self.lookahead = number("lookahead", NOTE_LOOKAHEAD_SECS, LOOKAHEAD_MIN, LOOKAHEAD_MAX)
        self.bend = 0.85 * self.vanish               # how much notes speed up as they come near
        self.note_colors = st.get("note_colors", "hands")
        # Where the letters are: "keys" (on the piano), "notes" (they fall with the notes), "off"
        self.labels = st.get("note_labels", "keys")
        self.full_fx = st.get("effects", "full") != "low"
        self._styles: Dict[tuple, NoteStyle] = {}
        self._lanes.clear()
        self._static_key = None
        self._rest = None
        self.beams.clear()

    def _reset_show(self):
        self._tick = 0.0
        self._age = 0.0                              # since the song appeared (the intro)
        self.energy = 0.0                            # how much is going on, 0..1
        self.glow: Dict[int, list] = {}              # pitch -> [strength, colour, held]
        self.holding: Dict[int, int] = {}            # pitch -> index of the note held down
        self._pulses = deque(maxlen=16)              # (age, colour, side) running up the rails
        self._stray: Dict[int, float] = {}           # pitch -> age of a press that hit nothing
        self._approach: Dict[int, tuple] = {}        # pitch -> (how close 0..1, hand)
        self._line_flash = 0.0
        self._judge = ("", 0.0, 9.0)                 # (quality, ms off, age)
        self._timing = deque(maxlen=14)              # (ms off, quality)
        self._timing_age = 9.0
        self._combo = self._misses = 0
        self._mult = 1
        self._combo_pop = self._combo_break = 9.0

    def _init_geometry(self):
        self.W, self.H = self.screen.get_size()
        k = self.H / 720
        self.PIANO_H    = max(70, int(HighwayRenderer.PIANO_H * k))
        self.HIT_ZONE_H = max(20, int(HighwayRenderer.HIT_ZONE_H * k))
        self.PIANO_Y = self.H - self.PIANO_H
        self.HIT_Y   = self.PIANO_Y - self.HIT_ZONE_H
        self.HWY_BOT = self.HIT_Y
        self.HWY_TOP = int(self.H * 0.13)
        self.SEG     = max(24, int(HighwayRenderer.SEG * k))
        self.HWY_X0  = int(self.W * 0.05)
        self.HWY_X1  = int(self.W * 0.95)
        self.HWY_W   = self.HWY_X1 - self.HWY_X0
        self.s = ui.scale_for(self.W, self.H)

    def on_resize(self, w, h):
        self.screen = pygame.display.get_surface()
        self._init_geometry()
        self._static_key = self._rest = None
        self._labels.clear(); self._nums.clear(); self._judge_cache.clear()
        self.beams.clear()
        fx.clear_sprites()

    # ── Layout ────────────────────────────────────────────────────
    def _ensure_layout(self, e):
        song = e.song
        if self._song is not song:                   # indexes built once per song
            self._song = song
            self._starts = np.array([n.time_sec for n in song.notes])
            self._stops = self._starts + np.array([n.duration_sec for n in song.notes])
            self._longest = float((self._stops - self._starts).max()) if song.notes else 0.0
            self._grid = song.grid or [(i * 2.0, True) for i in range(int(song.duration_sec / 2) + 2)]
            self._grid_t = [t for t, _ in self._grid]
            self._real_grid = bool(song.grid)
            count: Dict[int, list] = {}
            for n in song.notes:
                count.setdefault(n.pitch, [0, 0])[n.hand] += 1
            self._key_hand = {p: LEFT if c[LEFT] > c[RIGHT] else RIGHT for p, c in count.items()}
        key = (tuple(e.lane_pitch_map), self.vanish, self.W, self.H)
        if key != self._static_key:
            self._pitches = list(e.lane_pitch_map)
            self._all = build_keyboard_range(self._pitches)
            self._keys = compute_key_layout(self._all, self.HWY_X0, self.HWY_W)
            self._edges.clear()
            self._lanes.clear()
            self.beams.clear()
            self._sky = self._draw_sky()
            self._static = self._sky.copy()
            self._draw_highway(self._static)
            self._static_key = key
            self._rest = None
            # (in the order the song needs them)
            self._todo = self._prepare(list(dict.fromkeys((n.pitch, n.hand) for n in song.notes)))

    def _prepare(self, used):
        """Paints the lanes and beams a song will need, one per step. draw() takes a few steps
        per frame while the first notes are still far away, so none is missing later on."""
        segs = range((self.HWY_BOT - self.HWY_TOP) // self.SEG + 1)
        for p, hand in used:
            for kind in ("", "lit"):
                for seg in segs:
                    if (p, hand, kind, seg) not in self._lanes:
                        self._lane_piece(p, hand, kind, seg)
                        yield
            for level in range(self.beams.LEVELS, 0, -1):
                self.beams.sprite(p, level, self._note_edges(p), self.HIT_Y, self._beam_height(),
                                  self.note_color(p, hand))
                yield

    def _beam_height(self):
        return int((self.HWY_BOT - self.HWY_TOP) * (0.5 if self.full_fx else 0.3))

    def _project_x(self, x_bot: float, depth: float) -> float:
        """x at the hit line -> x further up. depth 0 = hit line, 1 = the far end. vanish 0.67
        makes the far end a bit over 40% as wide as the hit line, 0 leaves the lanes straight."""
        if self.vanish == 0.0:
            return x_bot
        top_frac = 1.0 - self.vanish * (8.0 / 9.0)
        return lerp(x_bot, self.W / 2 + (x_bot - self.W / 2) * top_frac, depth)

    def _y_at(self, u: float) -> float:
        """Screen y of a moment u: 0 = due now, 1 = just coming into view. Notes speed up
        toward the player, as they would in real perspective."""
        u = clamp(u, 0.0, 1.0)
        return lerp(self.HWY_BOT, self.HWY_TOP, u * (1 + self.bend) / (1 + self.bend * u))

    def _rail(self, side, y):
        """x of the highway's left (0) or right (1) edge at height y."""
        d = (y - self.HWY_BOT) / (self.HWY_TOP - self.HWY_BOT)
        return self._project_x(self.HWY_X0 if side == 0 else self.HWY_X1, d)

    def _far(self, y):
        """0 at the hit line, 1 at the far end."""
        return clamp((self.HWY_BOT - y) / (self.HWY_BOT - self.HWY_TOP), 0.0, 1.0)

    # ── The stage (drawn once) ────────────────────────────────────
    def _draw_sky(self):
        """Night sky with nebula clouds in the song's two colours, and stars."""
        W, H = self.W, self.H
        rng = np.random.default_rng(zlib.crc32(repr(self.stage).encode()))
        gw, gh = 96, 54

        def clouds(n):
            a = (rng.random((n, n * 2, 1)) * 255).repeat(3, axis=2)
            small = pygame.surfarray.make_surface(a.astype(np.uint8).swapaxes(0, 1))
            big = pygame.transform.smoothscale(small, (gw, gh))
            return pygame.surfarray.array3d(big).swapaxes(0, 1)[..., 0] / 255.0

        fog = np.clip((0.55 * clouds(4) + 0.3 * clouds(8) + 0.15 * clouds(16)) * 2.1 - 0.75, 0, 1)
        fog2 = np.clip((0.6 * clouds(5) + 0.4 * clouds(11)) * 2.1 - 0.85, 0, 1)
        y = np.linspace(0, 1, gh)[:, None]
        x = np.abs(np.linspace(-1, 1, gw))[None, :]
        horizon = np.exp(-((y - 0.16) / 0.2) ** 2) * (1 - 0.35 * x)
        low = np.clip(1.15 - y, 0.25, 1)
        c1, c2 = (np.array(c, float) for c in self.stage)
        pic = (np.array((5.0, 5.0, 15.0)) * (1.0 - 0.45 * y[..., None])
               + c1 * (0.10 * horizon + 0.20 * fog * low)[..., None]
               + c2 * (0.05 * horizon + 0.17 * fog2 * low)[..., None])
        small = fx.to_surface(pic)
        mid = pygame.transform.smoothscale(small, (gw * 4, gh * 4))
        surf = pygame.transform.smoothscale(mid, (W, H)).convert()
        grain = rng.integers(0, 4, (H // 2, W // 2, 1)).repeat(3, axis=2)     # hides banding
        surf.blit(pygame.transform.scale(fx.to_surface(grain), (W, H)), (0, 0),
                  special_flags=pygame.BLEND_RGB_ADD)
        for _ in range(int(300 * W * H / 921600) if self.full_fx else 160):
            sx, sy = int(rng.integers(0, W)), int(rng.random() ** 1.4 * H * 0.95)
            b = int(rng.integers(40, 170))
            surf.fill((b * 3 // 4, b * 4 // 5, b), (sx, sy, 1, 1))
            if b > 158:
                fx.blit_add(surf, fx.glow_dot(4 * self.s, (150, 170, 255), 5), (sx, sy))
        return surf

    def _draw_highway(self, surf):
        """Dark glass lanes over the sky, bright rails at the sides."""
        y0, y1 = self.HWY_BOT, self.HWY_TOP
        glass = pygame.Surface((self.W, self.H), pygame.SRCALPHA)

        def quad(xl, xr, color):
            pygame.draw.polygon(glass, color, [
                (int(xl), y0), (int(self._project_x(xl, 1.0)), y1),
                (int(self._project_x(xr, 1.0)), y1), (int(xr), y0)])
        quad(self.HWY_X0, self.HWY_X1, (9, 10, 24, 226))
        for p in self._all:
            if is_black(p):
                lx, rx, _ = self._keys[p]
                quad(lx, rx, (3, 3, 11, 240))
        surf.blit(glass, (0, 0))
        for p in self._all:                          # a line where two white keys meet
            if p % 12 in (0, 5) and p != self._all[0]:
                x = self._keys[p][0]
                a = (int(x), y0), (int(self._project_x(x, 1.0)), y1)
                pygame.draw.aaline(surf, (62, 66, 104) if p % 12 == 0 else (34, 36, 60), *a)
        fade = pygame.Surface((self.W, max(1, (y0 - y1) // 5)), pygame.SRCALPHA)
        for i in range(fade.get_height()):           # the far end sinks into the haze
            k = 1.0 - i / fade.get_height()
            pygame.draw.line(fade, (*ui.shade(self.stage[0], 0.16), int(150 * k * k)),
                             (int(self._rail(0, y1 + i)), i), (int(self._rail(1, y1 + i)), i))
        surf.blit(fade, (0, y1))
        glow = pygame.Surface((self.W, self.H))
        c = self.stage[0]
        for side, out in ((0, -1), (1, 1)):          # rails: a bright core in a soft glow
            xb, xt = self._rail(side, y0), self._rail(side, y1)
            for i in range(int(11 * self.s), 0, -1):
                k = (1 - i / (11 * self.s)) ** 2 * 0.62
                pygame.draw.line(glow, ui.shade(c, k), (xb + out * i, y0), (xt + out * i * 0.5, y1), 2)
        surf.blit(glow, (0, 0), special_flags=pygame.BLEND_RGB_ADD)
        for side in (0, 1):
            pygame.draw.aaline(surf, ui.mix(c, (255, 255, 255), 0.35),
                               (self._rail(side, y0), y0), (self._rail(side, y1), y1))

    # ── Note colours ──────────────────────────────────────────────
    def note_color(self, pitch, hand):
        if self.note_colors == "pitch":
            c = ui.pitch_color(pitch)
            return ui.shade(c, 0.72) if is_black(pitch) else c
        table = CLASSIC if self.note_colors == "classic" else HAND_COLORS
        return table[hand][is_black(pitch)]

    def _style(self, pitch, hand, kind):
        """kind: "" waiting to be played, "lit" held down, "done" let go, "miss", "other" (the
        hand the game plays)."""
        key = (pitch % 12, hand, kind)
        st = self._styles.get(key)
        if st is None:
            if kind == "miss":
                st = NoteStyle((150, 52, 66), 0.6)
            else:
                st = NoteStyle(self.note_color(pitch, hand),
                               {"done": 0.34, "other": 0.45}.get(kind, 1.0), kind == "lit")
            self._styles[key] = st
        return st

    # ── Events from the game ──────────────────────────────────────
    def _light(self, pitch, color, strength, held):
        self.glow[pitch] = [strength, color, held]

    def key_down(self, pitch, hit, hand=None):
        """The player pressed a key. hit: it played a note (its colour is the note's)."""
        if pitch not in self._keys:
            return
        if hit:
            self._stray.pop(pitch, None)
            return                                   # (note_hit lights the lane)
        self._stray[pitch] = 0.0
        self._light(pitch, (120, 120, 150), 0.4, True)

    def key_up(self, pitch):
        self.holding.pop(pitch, None)
        if pitch in self.glow:
            self.glow[pitch][2] = False
        self._stray.pop(pitch, None)

    def release_all(self):
        for p in list(self.glow) + list(self.holding):
            self.key_up(p)

    def note_hit(self, note, index, quality, mine=True):
        """A note was played, by the player or by the game."""
        p = note.pitch
        if p not in self._keys:
            return
        color = self.note_color(p, note.hand)
        x, s = self._keys[p][2], self.s
        self.holding[p] = index
        loud = note.velocity / 127
        self._light(p, color, 1.0 if mine else 0.45, True)
        self._pulses.append([0.0, color, 0 if note.hand == LEFT else 1])
        if not mine:
            self.energy = min(1.0, self.energy + 0.03)
            return
        self.energy = min(1.0, self.energy + 0.05 + 0.08 * loud)
        self._line_flash = 1.0
        full = self.full_fx
        count = {"PERFECT": 16, "GREAT": 10}.get(quality, 6) * (1.4 if self._mult >= 8 else 1.0)
        hot = GOLD if self._mult >= COMBO_MULTIPLIER_MAX else color
        self.sparks.burst(x, self.HIT_Y, color, count * (1.0 if full else 0.4), 330 * s, 0.62, 2,
                          spread=2.2, width=10 * s)
        if full and quality == "PERFECT":
            self.sparks.burst(x, self.HIT_Y, hot, 5, 560 * s, 0.75, 2, spread=0.9)
            self.rings.add(x, self.HIT_Y, color, (64 if self._mult < 8 else 88) * s)

    def note_missed(self, note):
        p = note.pitch
        if p in self._keys:
            self._stray[p] = 0.0
            self.sparks.burst(self._keys[p][2], self.HIT_Y, (190, 30, 44), 5, 130 * self.s, 0.4, 1)

    def judge(self, quality, offset_ms):
        """The word over the highway, and a mark on the timing meter."""
        self._judge = (quality, offset_ms, 0.0)
        if quality != "MISS" and offset_ms is not None:
            self._timing.append((offset_ms, quality))
            self._timing_age = 0.0

    def fireworks(self, word, caption, color, sec=2.2):
        """The finale: a banner, and fountains along the hit line."""
        self.banner.show(word, caption, color, sec)
        for i in range(9):
            x = lerp(self.HWY_X0, self.HWY_X1, (i + 0.5) / 9)
            c = (color, self.stage[0], HAND_COLORS[i % 2][0])[i % 3]
            self.sparks.burst(x, self.HIT_Y, c, 40 if self.full_fx else 14, 780 * self.s, 1.5, 3,
                              spread=0.8)
            self.rings.add(x, self.HIT_Y, c, 120 * self.s, 0.7)

    # ── Main draw ─────────────────────────────────────────────────
    def draw(self, e, dt, pressed=(), letters=False):
        """One frame of the highway. e: the GameplayEngine; pressed: pitches held down;
        letters: the player uses the computer keyboard, so notes show the key to press."""
        self._ensure_layout(e)
        if self._todo is not None:
            stop = time.perf_counter() + 0.0025
            for _ in self._todo:
                if time.perf_counter() > stop:
                    break
            else:
                self._todo = None
        self._tick += dt
        self._age += dt
        self.energy *= math.exp(-dt * 1.5)
        self._line_flash = max(0.0, self._line_flash - dt * 5)
        self._letters = letters and self.labels != "off"
        t = e.current_time
        surf = self.screen
        intro = min(1.0, self._age / self.INTRO_SEC)
        clip = None
        if intro < 1.0:                              # the highway rolls out into the distance
            y = int(lerp(self.HWY_BOT, self.HWY_TOP, 1 - (1 - intro) ** 3))
            surf.blit(self._sky, (0, 0))
            clip = pygame.Rect(0, y, self.W, self.H - y)
            surf.set_clip(clip)
        surf.blit(self._static, (0, 0))
        self._draw_grid(surf, e, t)
        seen = self._visible(e, t)
        self._draw_guides(surf, seen)
        self._draw_notes(surf, e, seen)
        if clip:
            pygame.draw.line(surf, ui.mix(self.stage[0], (255, 255, 255), 0.6),
                             (self._rail(0, clip.y), clip.y), (self._rail(1, clip.y), clip.y), 3)
            surf.set_clip(None)
        self._draw_rails(surf, dt)
        self._draw_hit_zone(surf, dt)
        self.rings.update(dt)
        self.rings.draw(surf)
        self.sparks.update(dt)
        self.sparks.draw(surf)
        self._draw_keyboard(surf, e, pressed)

    # ── Beats ─────────────────────────────────────────────────────
    def _draw_grid(self, surf, e, t):
        """Bar and beat lines travelling with the notes, and lamps at the roadside on every
        bar."""
        i0 = bisect.bisect_left(self._grid_t, t)
        i1 = bisect.bisect_right(self._grid_t, t + self.lookahead)
        dense = i1 - i0 > 40
        c = self.stage[0]
        s = self.s
        for i in range(i1 - 1, i0 - 1, -1):
            gt, bar = self._grid[i]
            if dense and not bar:
                continue
            y = self._y_at((gt - t) / self.lookahead)
            near = 1.0 - self._far(y)
            xl, xr = self._rail(0, y), self._rail(1, y)
            iy = int(y)
            if self._real_grid:
                k = (0.30 if bar else 0.12) * (0.35 + 0.65 * near)
                pygame.draw.line(surf, ui.mix((9, 10, 24), ui.mix(c, (255, 255, 255), 0.45), k),
                                 (int(xl) + 1, iy), (int(xr) - 1, iy), 2 if bar and near > 0.5 else 1)
            if bar and self.full_fx:
                size = (0.32 + 0.68 * near) * s
                for x, out in ((xl, -1), (xr, 1)):
                    x += out * 20 * size
                    top = iy - int(54 * size)
                    pygame.draw.line(surf, ui.shade(c, 0.2 + 0.45 * near), (int(x), iy),
                                     (int(x), top), max(1, int(2.4 * size)))
                    level = 2 + int(6 * near * (0.45 + 0.55 * self.energy))
                    fx.blit_add(surf, fx.glow_dot(int(15 * size) // 2 * 2 + 2,
                                                  ui.mix(c, (255, 255, 255), 0.35), level), (x, top))
        if e.loop:                                   # the ends of a practice loop
            for gt in e.loop:
                if t <= gt <= t + self.lookahead:
                    y = int(self._y_at((gt - t) / self.lookahead))
                    pygame.draw.line(surf, NEON_YELLOW, (int(self._rail(0, y)), y),
                                     (int(self._rail(1, y)), y), 3)

    # ── Notes ─────────────────────────────────────────────────────
    def _visible(self, e, t):
        """[(note, index, y of its tail, y of its head)], nearest last. Also collects which
        keys have a note coming within APPROACH_SEC."""
        notes, state, mine = e.song.notes, e.state, e._mine
        look, bend = self.lookahead, self.bend
        self._approach = near = {}
        i0 = int(np.searchsorted(self._starts, t - self._longest))
        i1 = int(np.searchsorted(self._starts, t + look))
        if i1 <= i0:
            return []
        idx = i0 + np.flatnonzero(self._stops[i0:i1] > t)
        wait = self._starts[idx] - t
        ys = []
        for sec in (self._stops[idx] - t, wait):     # (_y_at, for all notes at once)
            u = np.clip(sec / look, 0.0, 1.0)
            y = self.HWY_BOT + (self.HWY_TOP - self.HWY_BOT) * u * (1 + bend) / (1 + bend * u)
            ys.append(y.astype(int).tolist())
        out = [(notes[i], i, yt, yb) for i, yt, yb in zip(idx.tolist(), *ys)]
        for (note, i, _, _), sec in zip(out, wait.tolist()):
            if sec >= APPROACH_SEC:
                break
            if state[i] == PENDING and mine[i] and note.pitch not in near:
                near[note.pitch] = (1.0 - max(0.0, sec) / APPROACH_SEC, note.hand)
        out.reverse()
        return out

    def _draw_guides(self, surf, seen):
        """The lanes of the next notes are tinted from the note down to its key, so you can see
        early where it will land."""
        top = {}
        for note, _, _, yb in seen:
            if note.pitch in self._approach:
                top[note.pitch] = yb                 # (the nearest note comes last)
        for p, yt in top.items():
            k, hand = self._approach[p]
            y0, y1 = self.HWY_BOT, int(yt)
            if y0 - y1 < 3:
                continue
            a, kl, b, kr = self._note_edges(p)
            ground = (3, 3, 11) if is_black(p) else (9, 10, 24)
            pygame.draw.polygon(surf, ui.mix(ground, self.note_color(p, hand), 0.05 + 0.16 * k), [
                (int(a + kl * y1) + 1, y1), (int(b + kr * y1), y1),
                (int(b + kr * y0), y0), (int(a + kl * y0) + 1, y0)])

    def _note_edges(self, pitch):
        """The sides of a lane's notes as screen lines: x = a + k*y (left), x = b + m*y (right)."""
        e = self._edges.get(pitch)
        if e is None:
            lx, rx, _ = self._keys[pitch]
            mg = 0.5 if is_black(pitch) else 1.5
            y0, span = self.HWY_BOT, self.HWY_TOP - self.HWY_BOT
            k = (self._project_x(lx + mg, 1.0) - (lx + mg)) / span
            m = (self._project_x(rx - mg, 1.0) - (rx - mg)) / span
            e = self._edges[pitch] = (lx + mg - k * y0, k, rx - mg - m * y0, m)
        return e

    def _lane_piece(self, pitch, hand, kind, seg):
        """Rows top + seg*SEG ... of a lane, filled with this kind of note: (picture, x). The
        sides are anti-aliased, and the colour fades into the haze toward the far end."""
        st = self._style(pitch, hand, kind)
        a, k, b, m = self._note_edges(pitch)
        y0 = self.HWY_TOP + seg * self.SEG
        ys = np.arange(y0, min(y0 + self.SEG, self.HWY_BOT + 3))[:, None]
        left, right = a + k * ys, b + m * ys
        x0, x1 = int(left.min()) - 1, int(math.ceil(right.max())) + 2
        xs = np.arange(x0, x1)[None, :] + 0.5
        cover = np.clip(xs - left + 0.5, 0, 1) * np.clip(right - xs + 0.5, 0, 1)
        u = np.clip((xs - left) / np.maximum(1.0, right - left), 0, 1)
        line = max(1.0, 1.25 * self.s)
        rim = np.clip(1.6 - np.minimum(xs - left, right - xs) / line, 0, 1)
        gloss = np.exp(-((u - 0.3) / 0.17) ** 2) * 0.3 + 0.2 * (1 - np.abs(2 * u - 1))
        fog = (1.0 - 0.45 * (self.HWY_BOT - ys) / (self.HWY_BOT - self.HWY_TOP)) * st.dull
        body, edge = np.array(st.body, float), np.array(st.edge, float)
        glass = body * (0.66 + 0.6 * gloss)[..., None] + (255 - body) * (0.3 * gloss ** 2)[..., None]
        if st.lit:
            glass = body * (0.86 + 0.3 * gloss)[..., None]
        rgb = (glass * (1 - rim)[..., None] + edge * rim[..., None]) * fog[..., None]
        pic = pygame.Surface((x1 - x0, len(ys)), pygame.SRCALPHA)
        px = pygame.surfarray.pixels3d(pic)
        px[:] = np.clip(rgb, 0, 255).astype(np.uint8).swapaxes(0, 1)
        del px
        al = pygame.surfarray.pixels_alpha(pic)
        al[:] = (cover * 255).astype(np.uint8).T
        del al
        piece = self._lanes[(pitch, hand, kind, seg)] = (pic.convert_alpha(), x0, pic.get_width())
        return piece

    def _draw_notes(self, surf, e, seen):
        state, mine, holding, lanes = e.state, e._mine, self.holding, self._lanes
        bot, top, seg_h, s = self.HWY_BOT, self.HWY_TOP, self.SEG, self.s
        span = bot - top
        names, letters = self.labels == "notes", self._letters
        waiting = {n.pitch for n in e.get_waiting_notes()} if e.is_waiting else ()
        bodies, caps, labels = [], [], []
        for note, i, yt, yb in seen:
            p, st, hand = note.pitch, state[i], note.hand
            label = None
            if st == PENDING:
                if not mine[i]:
                    kind = "other"
                else:
                    kind = "lit" if p in waiting and yb >= bot - 2 else ""
                    if names:
                        label = LETTERS[hand][p % 12] if letters else NOTE_NAMES[p % 12]
            elif st == HIT:
                kind = "lit" if holding.get(p) == i else "done"
            else:
                kind = "miss" if st == MISSED else "done"

            far = (bot - yb) / span
            least = int((11 - 6 * far) * s) or 4     # even the shortest note can be seen
            yt = max(top, min(yt + 2, yb - least))
            if yb - yt < 2:
                continue
            y = yt
            while y <= yb:                           # the rows of the painted lane it covers
                seg = (y - top) // seg_h
                first = top + seg * seg_h
                end = min(yb + 1, first + seg_h)
                piece = lanes.get((p, hand, kind, seg)) or self._lane_piece(p, hand, kind, seg)
                bodies.append((piece[0], (piece[1], y), (0, y - first, piece[2], end - y)))
                y = end

            a, k, b, m = self._edges[p]
            style = self._style(p, hand, kind)
            fog = (1.0 - 0.45 * far) * style.dull
            xl, xr = int(a + k * yb + 1), int(b + m * yb)
            hh = max(2, int((5 - 3 * far) * s))
            caps.append((ui.shade(style.head, fog), (xl, yb - hh + 1, xr - xl, hh)))
            tl = int(a + k * yt + 1)
            caps.append((ui.shade(style.edge, fog * 0.8), (tl, yt, int(b + m * yt) - tl, 1)))
            if label and far < 0.8:                  # (further away nobody can read it)
                px = int(((17 if len(label) == 1 else 14) - 8 * far) * s)
                lbl = self._label(label, px, style.ink, xr - xl)
                if lbl:
                    lh = lbl.get_height()
                    y = yb - hh - lh
                    if yb - yt < lh + hh + 2:        # a short note: the label sits above it
                        lbl = self._label(label, px, ui.shade(style.edge, fog), xr - xl + 6)
                        y = yt - lh
                    if y >= top:
                        ym = y + lh / 2              # (centred in the lane at that height)
                        labels.append((lbl, (int((a + k * ym + b + m * ym - lbl.get_width()) / 2) + 1, y)))
        surf.blits(bodies, False)
        for color, rect in caps:
            surf.fill(color, rect)
        surf.blits(labels, False)

    def _label(self, text, px, color, room):
        """A cached label no wider than room (None when it can't be read any more)."""
        key = (text, px, color, room)
        lbl = self._labels.get(key, 0)
        if lbl == 0:
            lbl = None
            for size in range(max(9, px), 7, -1):
                f = sys_font("consolas", size, bold=True)
                if f.size(text)[0] <= room + 1:
                    lbl = f.render(text, True, color)
                    break
            if len(self._labels) > 3000:
                self._labels.clear()
            self._labels[key] = lbl
        return lbl

    # ── Rails and horizon ─────────────────────────────────────────
    def _draw_rails(self, surf, dt):
        """Every note sends a pulse up the rail on its side; the horizon glows with the music."""
        if self.full_fx:
            level = 1 + int(6.9 * min(1.0, self.energy * 1.1))
            c = GOLD if self._mult >= COMBO_MULTIPLIER_MAX else self.stage[0]
            fx.blit_add(surf, fx.halo(self.HWY_W * 0.62, self.H * 0.17, c, 0.07 + 0.052 * level),
                        (self.W // 2, self.HWY_TOP))
        for p in self._pulses:
            p[0] += dt
        while self._pulses and self._pulses[0][0] > 0.9:
            self._pulses.popleft()
        span = self.HWY_BOT - self.HWY_TOP
        for age, color, side in self._pulses:
            f = age / 0.9
            y0 = self.HWY_BOT - span * f
            y1 = max(self.HWY_TOP, y0 - span * 0.09)
            out = -1 if side == 0 else 1
            pygame.draw.line(surf, ui.shade(ui.mix(color, (255, 255, 255), 0.3), 1 - f),
                             (self._rail(side, y0) + out * 2, y0),
                             (self._rail(side, y1) + out * 2, y1), max(2, int(4 * self.s * (1 - f))))

    # ── Hit zone ──────────────────────────────────────────────────
    def _draw_hit_zone(self, surf, dt):
        y, s, x0, x1 = self.HIT_Y, self.s, self.HWY_X0, self.HWY_X1
        hot = self._mult >= COMBO_MULTIPLIER_MAX
        base = GOLD if hot else ui.mix(self.stage[0], (120, 240, 255), 0.6)
        if self.full_fx and self._mult >= 4:
            self.flames.draw(surf, x0, y + 2, x1 - x0, int((46 if hot else 26) * s),
                             (255, 120, 30) if hot else self.stage[1], self._tick,
                             1.0 if hot else 0.55)

        # Light rising from the keys that are down
        height = self._beam_height()
        for p in list(self.glow):
            g = self.glow[p]
            if g[2]:
                g[0] = max(min(g[0], 0.42), g[0] - dt * 2.6)      # held: settles to a steady glow
            else:
                g[0] -= dt * 4.5
            if g[0] <= 0:
                del self.glow[p]
                continue
            self.beams.draw(surf, p, g[0], self._note_edges(p), y, height, g[1])
            lx, rx, cx = self._keys[p]
            fx.blit_add(surf, fx.glow_dot(int((rx - lx) * 0.9 + 14 * s) // 4 * 4, g[1],
                                          int(8 * min(1.0, g[0] + 0.1))), (cx, y))

        # The line: brighter with every hit, gold at the top multiplier
        k = 0.5 + 0.5 * self._line_flash
        for off in range(1, 5):
            c = ui.shade(base, 0.42 * k * (1 - off / 5))
            pygame.draw.line(surf, c, (x0, y + off), (x1, y + off))
            pygame.draw.line(surf, c, (x0, y - off), (x1, y - off))
        pygame.draw.line(surf, ui.mix(base, (255, 255, 255), 0.25 + 0.6 * self._line_flash),
                         (x0, y), (x1, y), 2)
        for p, (k, hand) in self._approach.items():  # where the next notes will land
            lx, rx, _ = self._keys[p]
            c = self.note_color(p, hand)
            w = max(2, rx - lx - 3)
            surf.fill(ui.shade(c, 0.05 + 0.3 * k * k), (lx + 2, y + 3, w, self.PIANO_Y - y - 4))
            surf.fill(ui.mix((70, 74, 110), c, 0.3 + 0.7 * k), (lx + 2, y - 2, w, 5))
        for p in list(self._stray):                  # a press that hit nothing, a missed note
            self._stray[p] += dt
            age = self._stray[p]
            if age > 0.3:
                if p not in self.glow or not self.glow[p][2]:
                    del self._stray[p]
                continue
            lx, rx, cx = self._keys[p]
            fx.blit_add(surf, fx.glow_dot(int((rx - lx) + 12 * s) // 4 * 4, (220, 24, 40),
                                          int(8 * (1 - age / 0.3))), (cx, y))

    # ── Piano keyboard ────────────────────────────────────────────
    def _key_rect(self, p):
        lx, rx, _ = self._keys[p]
        h = int(self.PIANO_H * 0.62) if is_black(p) else self.PIANO_H
        return pygame.Rect(lx, self.PIANO_Y, max(2, rx - lx), h)

    def _put_key(self, surf, p, tint=None, k=0.0, down=False, letter=None):
        """_paint_key, from a picture kept for the next time."""
        r = self._key_rect(p)
        key = ("key", r.w, p, tint, int(k * 16), down, letter)
        pic = self._labels.get(key)
        if pic is None:
            pic = pygame.Surface(r.size, pygame.SRCALPHA)
            self._paint_key(pic, p, tint, int(k * 16) / 16, down, letter, pygame.Rect((0, 0), r.size))
            pic = self._labels[key] = pic.convert_alpha()
        surf.blit(pic, r)

    def _paint_key(self, surf, p, tint=None, k=0.0, down=False, letter=None, rect=None):
        """One key: at rest, or tinted (k: how much) and pressed down."""
        r = rect or self._key_rect(p)
        blk = is_black(p)
        rad = max(2, int((3 if blk else 4) * self.s))
        base = (24, 24, 32) if blk else (226, 227, 236)
        fill = ui.mix(base, tint, k) if tint else base
        if blk:
            pygame.draw.rect(surf, (2, 2, 8), r, border_bottom_left_radius=rad,
                             border_bottom_right_radius=rad)
            top = r.inflate(-2, 0)
            top.h -= 1 if down else max(3, int(6 * self.s))
            pygame.draw.rect(surf, fill, top, border_bottom_left_radius=rad,
                             border_bottom_right_radius=rad)
            if not down:
                pygame.draw.line(surf, ui.mix(fill, (255, 255, 255), 0.18),
                                 (top.x + 2, top.y), (top.x + 2, top.bottom - rad))
        else:
            pygame.draw.rect(surf, ui.shade(fill, 0.62), r, border_bottom_left_radius=rad,
                             border_bottom_right_radius=rad)
            top = pygame.Rect(r.x, r.y, r.w - 1, r.h - (1 if down else max(3, int(5 * self.s))))
            pygame.draw.rect(surf, fill, top, border_bottom_left_radius=rad,
                             border_bottom_right_radius=rad)
            for i, a in enumerate((0.55, 0.72, 0.86, 0.95)):       # shadow under the lid
                pygame.draw.line(surf, ui.shade(fill, a), (top.x, r.y + i), (top.right - 1, r.y + i))
        y = top.bottom - int((3 if blk else 2) * self.s)
        if not blk:                                   # its name, with the octave on every C
            name = f"{pitch_name(p)}{p // 12 - 1}" if (p % 12 == 0 or down) else pitch_name(p)
            ink = (34, 36, 58) if p % 12 == 0 or tint else (120, 122, 146)
            lbl = (self._label(name, int(11 * self.s), ink, r.w - 2)
                   or self._label(pitch_name(p), int(11 * self.s), ink, r.w))
            if lbl:
                y = surf.blit(lbl, lbl.get_rect(midbottom=(r.centerx, y))).y + int(self.s)
        if letter:                                    # the computer key that plays it
            lum = 0.3 * fill[0] + 0.59 * fill[1] + 0.11 * fill[2]
            lbl = self._label(letter, int((13 if blk else 15) * self.s),
                              (12, 14, 30) if lum > 120 else (225, 228, 245), r.w - 2)
            if lbl:
                surf.blit(lbl, lbl.get_rect(midbottom=(r.centerx, y)))

    def _letter(self, p):
        return LETTERS[self._key_hand[p]][p % 12] if self._letters and p in self._key_hand else None

    def _draw_keyboard(self, surf, e, pressed):
        """The resting keyboard, with the keys that are down or about to be needed on top."""
        if self._rest is None or self._rest[1] != self._letters:
            box = pygame.Surface((self.W, self.PIANO_H)).convert()
            box.fill((5, 5, 14))
            keep, self.PIANO_Y = self.PIANO_Y, 0
            for blk in (False, True):
                for p in self._all:
                    if is_black(p) == blk:
                        self._paint_key(box, p, letter=self._letter(p))
            self.PIANO_Y = keep
            self._rest = (box, self._letters)
        surf.blit(self._rest[0], (0, self.PIANO_Y))

        pulse = 0.5 + 0.5 * math.sin(self._tick * 7.0)
        paint = {}                                    # pitch -> (tint, how much, down, letter)
        for p, (k, hand) in self._approach.items():
            letter = LETTERS[hand][p % 12] if self._letters else None
            paint[p] = (self.note_color(p, hand), 0.12 + 0.6 * k ** 1.6, False, letter)
        for n in e.get_waiting_notes():               # LEARN waits for these
            letter = LETTERS[n.hand][n.pitch % 12] if self._letters else None
            paint[n.pitch] = (NEON_GREEN, 0.55 + 0.4 * pulse, False, letter)
        for p, i in list(self.holding.items()):       # played by the game: until the note ends
            n = e.song.notes[i]
            if e.current_time > n.time_sec + n.duration_sec and p not in pressed:
                self.key_up(p)
                continue
            paint[p] = (self.note_color(p, n.hand), 0.92, True,
                        LETTERS[n.hand][p % 12] if self._letters else None)
        for p in pressed:
            if p in self._keys and p not in self.holding:
                wrong = self._stray.get(p, 9.0) < 0.3 and e.mode != MODE_TESTING
                paint[p] = ((255, 60, 70) if wrong else (150, 156, 190), 0.8, True, self._letter(p))
        whites = [p for p in paint if not is_black(p)]
        for p in whites:
            self._put_key(surf, p, *paint[p])
        for p in {q for w in whites for q in (w - 1, w + 1)
                  if q in self._keys and is_black(q) and q not in paint}:
            self._put_key(surf, p, letter=self._letter(p))
        for p in paint:
            if is_black(p):
                self._put_key(surf, p, *paint[p])
        pygame.draw.line(surf, ui.shade(self.stage[0], 0.9), (self.HWY_X0, self.PIANO_Y),
                         (self.HWY_X1, self.PIANO_Y), 2)

    def pitch_at(self, pos):
        """The on-screen piano key under the pointer (to play it with the mouse)."""
        if pos[1] < self.PIANO_Y:
            return None
        hits = [p for p in self._all if self._key_rect(p).collidepoint(pos)]
        return next((p for p in hits if is_black(p)), hits[0] if hits else None)

    # ── HUD ───────────────────────────────────────────────────────
    @staticmethod
    def _mult_color(m):
        if m >= COMBO_MULTIPLIER_MAX: return GOLD
        if m >= 6: return NEON_ORANGE
        if m >= 4: return NEON_PINK
        if m >= 2: return NEON_CYAN
        return ui.TEXT

    def _num(self, slot, text, px, color):
        """Text that changes often (score, combo, time): one cached surface per slot, so the
        numbers don't flood the shared text cache."""
        key = (text, px, color)
        c = self._nums.get(slot)
        if c is None or c[0] != key:
            c = self._nums[slot] = (key, ui.font(px, True).render(text, True, color))
        return c[1]

    def _judge_surfs(self, quality, px):
        """The judgment word and its shadow (private copies: their alpha is animated)."""
        c = self._judge_cache.get((quality, px))
        if c is None:
            f = ui.font(px, True)
            c = self._judge_cache[(quality, px)] = (
                f.render(quality, True, ui.JUDGE_COLOR.get(quality, ui.TEXT)),
                f.render(quality, True, (0, 0, 0)))
        return c

    def _follow(self, e, dt):
        """What changed since the last frame starts the animations and banners."""
        st = e.stats
        if st.combo > self._combo:
            self._combo_pop = 0.0
            for n in range(self._combo + 1, st.combo + 1):
                word = milestone_word(n)
                if word and not e.used_autoplay and e.mode == MODE_HARD:
                    self.banner.show(word, f"{n} notes in a row", GOLD)
                    if self.on_sound:
                        self.on_sound("milestone")
                    for side in (0, 1):
                        x = self._rail(side, self.HIT_Y)
                        self.sparks.burst(x, self.HIT_Y, GOLD, 50 if self.full_fx else 16,
                                          720 * self.s, 1.1, 3, spread=0.7)
        if st.misses > self._misses:
            self._combo_break = 0.0
        if (st.multiplier > self._mult and st.multiplier == COMBO_MULTIPLIER_MAX
                and not e.used_autoplay and e.mode == MODE_HARD):
            self.banner.show("FORTISSIMO", "Top multiplier: every note counts ×8", GOLD)
        self._combo, self._misses, self._mult = st.combo, st.misses, st.multiplier
        self._combo_pop += dt
        self._combo_break += dt
        self._timing_age += dt

    def draw_hud(self, e, dt=0.0):
        """Score (left), combo and multiplier (centre), accuracy and live grade (right), the
        song's progress along the far edge of the highway, the judgment of the last note and
        the banners. A run that is not scored has dimmed numbers."""
        self._follow(e, dt)
        stats, mode, autoplay, speed = e.stats, e.mode, e.used_autoplay, e.playback_speed
        surf, W, s = self.screen, self.W, self.s
        m, top = int(18 * s), int(8 * s)
        lab_px, val_px, pill_px = max(9, int(12 * s)), max(16, int(30 * s)), max(9, int(12 * s))
        lab_h = ui.font(lab_px, True).get_height()
        val_h = ui.font(val_px, True).get_height()
        vy = top + lab_h              # top of the value row
        vcy = vy + val_h // 2         # and its centre
        dim = not e.scored

        # ── Score + run tags (left)
        ui.draw_text(surf, "SCORE", lab_px, ui.TEXT_MUTED, (m, top), bold=True)
        surf.blit(self._num("score", f"{stats.score:,}", val_px,
                            ui.TEXT_DIM if dim else NEON_CYAN), (m, vy))
        tags = [(ui.mode_name(mode), ui.mode_color(mode), False)]
        if e.player is not None:
            tags.append((ui.HAND_NAME[e.player], HAND_COLORS[e.player][0], False))
        if abs(speed - 1.0) > 1e-3:
            tags.append((f"SPEED {round(speed * 100)}%", NEON_CYAN, False))
        if e.loop:
            tags.append(("LOOP", NEON_YELLOW, True))
        if not e.scored:
            tags.append(("NOT SCORED", NEON_ORANGE, True))
        x, bottom = m, vy + val_h
        limit = W * 0.36
        ty = vy + val_h + int(3 * s)
        for lab, col, filled in tags:
            if x > m and x + ui.pill_w(lab, s, pill_px) > limit:
                x, ty = m, bottom + int(4 * s)
            r = ui.pill(surf, lab, col, (x, ty), s, px=pill_px, filled=filled)
            x, bottom = r.right + int(6 * s), max(bottom, r.bottom)
        self.hud_left_bottom = bottom     # (the app shows the song's keys under it)

        # ── Combo + multiplier (centre), with the multiplier as a dynamics mark (p ... ff). The
        #    meter fills up with every hit; ten in a row raise the multiplier (up to ×8, when it
        #    stays full).
        cx = W // 2
        mult = stats.multiplier
        mc = self._mult_color(mult)
        ui.draw_text(surf, "COMBO", lab_px, ui.TEXT_MUTED, (cx, top), bold=True, anchor="midtop")
        combo_txt = str(stats.combo)
        if self._combo_break < 0.35:
            ccol = NEON_RED
        elif dim or stats.combo == 0:
            ccol = ui.TEXT_DIM
        else:
            ccol = mc
        pop = max(0.0, 1.0 - self._combo_pop / 0.14)
        cs = self._num("combo", combo_txt, val_px + int(val_px * 0.22 * pop) // 2 * 2, ccol)
        surf.blit(cs, cs.get_rect(center=(cx, vcy)))
        half = ui.font(val_px, True).size(combo_txt)[0] // 2 + int(14 * s)
        live = mult > 1 and not dim
        ui.pill(surf, f"×{mult}", mc if live else ui.TEXT_DIM, (cx + half, vcy), s,
                px=pill_px, anchor="midleft", filled=live)
        mark = self._labels.get(("dyn", mult, live, val_px))
        if mark is None:
            f = pygame.font.SysFont("georgia,timesnewroman,times", val_px, bold=True, italic=True)
            mark = self._labels[("dyn", mult, live, val_px)] = f.render(
                DYNAMICS.get(mult, "ff"), True, mc if live else ui.TEXT_DIM)
        surf.blit(mark, mark.get_rect(midright=(cx - half, vcy - int(3 * s))))
        lit = 10 if mult >= COMBO_MULTIPLIER_MAX else stats.combo % 10
        sw, sh, sg = max(5, int(9 * s)), max(3, int(4 * s)), max(2, int(3 * s))
        sx, sy = cx - (10 * sw + 9 * sg) // 2, vy + val_h + int(5 * s)
        on = ui.TEXT_DIM if dim else mc
        for i in range(10):
            pygame.draw.rect(surf, on if i < lit else (38, 38, 62),
                             (sx + i * (sw + sg), sy, sw, sh), border_radius=sh // 2)

        # ── Accuracy + live grade (right)
        rx = W - m
        ui.draw_text(surf, "ACCURACY", lab_px, ui.TEXT_MUTED, (rx, top), bold=True,
                     anchor="topright")
        acc = stats.accuracy
        if stats.judged == 0:
            atxt, acol = "–", ui.TEXT_DIM
        else:
            atxt = f"{acc:.1f}%"
            acol = (ui.TEXT_DIM if dim else NEON_GREEN if acc >= 90 else
                    NEON_YELLOW if acc >= 78 else NEON_ORANGE if acc >= 62 else NEON_RED)
        a_s = self._num("acc", atxt, val_px, acol)
        ar = surf.blit(a_s, a_s.get_rect(topright=(rx, vy)))
        if stats.judged and not autoplay:
            g = stats.get_grade()
            ui.pill(surf, g, ui.GRADE_COLOR.get(g, ui.TEXT), (ar.x - int(10 * s), vcy), s,
                    px=pill_px + 2, anchor="midright")

        self._draw_progress(surf, e)
        self._draw_judgment(surf, e, dt)
        mid = self.HWY_TOP + (self.HIT_Y - self.HWY_TOP) * 0.44
        self.banner.draw(surf, (W // 2, mid), ui.font(int(62 * s), True), ui.font(int(18 * s), True),
                         dt)

    def progress_rect(self):
        """The song's progress bar, along the far edge of the highway."""
        hw = int(clamp(self._rail(1, self.HWY_TOP) - self._rail(0, self.HWY_TOP), self.W * 0.2,
                       self.W * 0.5))
        bh = max(3, int(4 * self.s))
        return pygame.Rect(self.W // 2 - hw // 2, self.HWY_TOP - max(6, int(9 * self.s)) - bh // 2,
                           hw, bh)

    def _draw_progress(self, surf, e):
        s = self.s
        r = self.progress_rect()
        first, end = e.song.first_note_sec, e._end_sec
        prog = e.get_song_progress()
        ui.bar(surf, r, prog, ui.shade(NEON_CYAN, 0.7))
        if e.loop:
            a, b = (r.x + int(r.w * clamp((t - first) / max(0.1, end - first), 0, 1))
                    for t in e.loop)
            pygame.draw.rect(surf, NEON_YELLOW, (a, r.y - 2, max(3, b - a), r.h + 4), 1,
                             border_radius=2)
        hx = r.x + int(r.w * prog)
        pygame.draw.circle(surf, NEON_CYAN, (hx, r.centery), max(3, int(5 * s)))
        pygame.draw.circle(surf, ui.TEXT, (hx, r.centery), max(1, int(2 * s)))
        tpx = max(9, int(12 * s))
        t_s = self._num("time", ui.fmt_time(max(0.0, min(e.current_time, end) - first)), tpx,
                        ui.TEXT_MUTED)
        surf.blit(t_s, t_s.get_rect(midright=(r.x - int(10 * s), r.centery)))
        ui.draw_text(surf, ui.fmt_time(end - first), tpx, ui.TEXT_DIM,
                     (r.right + int(10 * s), r.centery), anchor="midleft")

    def _draw_judgment(self, surf, e, dt):
        """The last judgment pops up a quarter of the way down the highway, clear of the hit
        line, with EARLY or LATE when the note was off; under it a meter collects the last
        hits: left of the middle is early, right is late."""
        q, off, age = self._judge
        s, W = self.s, self.W
        life = 0.6
        cy = self.HWY_TOP + int((self.HIT_Y - self.HWY_TOP) * 0.25)
        if q and age < life:
            age += dt
            self._judge = (q, off, age)
            k = min(1.0, age / 0.08)
            jpx = int(30 * s * (1.25 - 0.25 * k)) // 2 * 2
            a = 1.0 if age < life * 0.5 else max(0.0, 1.0 - (age - life * 0.5) / (life * 0.5))
            t, sh = self._judge_surfs(q, jpx)
            jr = t.get_rect(center=(W // 2, cy - int(8 * s * age / life)))
            sh.set_alpha(int(150 * a))
            t.set_alpha(int(255 * a))
            surf.blit(sh, (jr.x + 2, jr.y + 3))
            surf.blit(t, jr)
            if q in ("GREAT", "GOOD") and off is not None:
                w = self._judge_surfs("EARLY" if off < 0 else "LATE", int(14 * s))[0]
                w.set_alpha(int(230 * a))
                wr = w.get_rect(midright=(jr.x - int(12 * s), jr.centery)) if off < 0 else \
                    w.get_rect(midleft=(jr.right + int(12 * s), jr.centery))
                surf.blit(w, wr)
        if self._timing and self._timing_age < 2.0 and e.mode == MODE_HARD:
            fade = min(1.0, (2.0 - self._timing_age) / 0.5)
            half, h = int(86 * s), max(8, int(12 * s))
            x, y = W // 2, cy + int(28 * s)
            ground = (9, 10, 24)
            for ms, q in ((HIT_MISS_MS, "GOOD"), (HIT_GREAT_MS, "GREAT"), (HIT_PERFECT_MS, "PERFECT")):
                w = int(half * ms / HIT_MISS_MS)
                pygame.draw.rect(surf, ui.mix(ground, ui.JUDGE_COLOR[q], 0.42 * fade),
                                 (x - w, y - 1, 2 * w, 3))
            pygame.draw.line(surf, ui.mix(ground, ui.TEXT, 0.7 * fade), (x, y - h // 2), (x, y + h // 2))
            n = len(self._timing)
            for i, (ms, q) in enumerate(self._timing):
                mx = x + int(half * clamp(ms / HIT_MISS_MS, -1, 1))
                k = (0.25 + 0.75 * (i + 1) / n) * fade
                pygame.draw.line(surf, ui.mix(ground, ui.JUDGE_COLOR[q], k), (mx, y - h // 2),
                                 (mx, y + h // 2), 3 if i == n - 1 else 2)

"""
KeyFall - light effects for the highway: sparks, beams, shock rings, flames and banners.

Everything glows by being added to the picture (BLEND_RGB_ADD). An additive blit of a plain
RGB surface is about five times faster in pygame than one with alpha, so every effect is a
small pre-drawn sprite with its brightness baked in: a few brightness steps are drawn once with
numpy, cached, and only blitted from then on.
"""

import math

import numpy as np
import pygame

ADD = pygame.BLEND_RGB_ADD
_rng = np.random.default_rng(7)


def to_surface(a):
    """(h, w, 3) floats 0..255 -> a surface in the display's format."""
    s = pygame.surfarray.make_surface(np.clip(a, 0, 255).astype(np.uint8).swapaxes(0, 1))
    return s.convert() if pygame.display.get_surface() else s


_greys = {}


def darken(surf, color):
    """Multiply a surface by a colour (255 leaves a channel as it is). Blitting a plain surface
    does it about 25 times faster than fill() with the same flag."""
    g = _greys.get(color)
    if g is None or g.get_width() < surf.get_width() or g.get_height() < surf.get_height():
        if len(_greys) > 12:
            _greys.clear()
        g = _greys[color] = pygame.Surface(surf.get_size()).convert()
        g.fill(color)
    surf.blit(g, (0, 0), special_flags=pygame.BLEND_RGB_MULT)


class SpriteCache:
    """Sprites by key, forgotten all at once when there are too many (or the window changes)."""

    def __init__(self, limit=900):
        self.items, self.limit = {}, limit

    def get(self, key, make):
        s = self.items.get(key)
        if s is None:
            if len(self.items) >= self.limit:
                self.items.clear()
            s = self.items[key] = make()
        return s

    def clear(self):
        self.items.clear()


_sprites = SpriteCache()


def _soft_disc(rad, power):
    y, x = np.mgrid[-rad:rad + 1, -rad:rad + 1]
    return np.clip(1.0 - np.hypot(x, y) / (rad + 0.5), 0.0, 1.0) ** power


def glow_dot(rad, color, level=8, power=2.0):
    """A round glow, brightness level / 8."""
    rad, level = max(1, int(rad)), max(0, min(8, int(level)))
    return _sprites.get(("dot", rad, color, level, power), lambda: to_surface(
        _soft_disc(rad, power)[..., None] * np.array(color, float) * (level / 8)))


def halo(w, h, color, strength):
    """A wide soft oval of light (strength 0..1), for backgrounds."""
    w, h, strength = int(w) // 8 * 8, int(h) // 8 * 8, round(strength, 2)

    def make():
        y, x = np.mgrid[-1:1:h * 1j, -1:1:w * 1j]
        d = np.clip(1 - np.hypot(x, y), 0, 1) ** 1.7
        return to_surface(d[..., None] * np.array(color, float) * strength)
    return _sprites.get(("halo", w, h, color, strength), make)


def spark(size, color, level):
    """A spark: a hot white core in a coloured glow."""
    def make():
        d = _soft_disc(size * 2, 1.6)[..., None]
        return to_surface((d * np.array(color, float) * 0.9
                           + _soft_disc(size * 2, 6.0)[..., None] * 190.0) * (level / 4))
    return _sprites.get(("spark", size, color, level), make)


def blit_add(surf, sprite, center):
    surf.blit(sprite, (int(center[0]) - sprite.get_width() // 2,
                       int(center[1]) - sprite.get_height() // 2), special_flags=ADD)


def clear_sprites():
    _sprites.clear()


# ── Sparks ────────────────────────────────────────────────────────
class Sparks:
    """Up to MAX sparks, moved all together with numpy and drawn with a single blits() call."""
    MAX = 700

    def __init__(self):
        n = self.MAX
        self.n = 0
        self.pos, self.vel = np.zeros((n, 2)), np.zeros((n, 2))
        self.life, self.full = np.zeros(n), np.ones(n)
        self.size, self.color = np.zeros(n, int), np.zeros(n, int)
        self.gravity = 420.0
        self.palette = []                         # colour index -> rgb

    def _color(self, color):
        if color not in self.palette:
            self.palette.append(color)
        return self.palette.index(color)

    def burst(self, x, y, color, count, speed, life=0.6, size=2, spread=math.pi, angle=-math.pi / 2,
              width=0.0):
        """count sparks from (x, y): `spread` radians around `angle` (up)."""
        count = min(int(count), self.MAX - self.n)
        if count <= 0:
            return
        i = slice(self.n, self.n + count)
        a = angle + _rng.uniform(-spread / 2, spread / 2, count)
        v = speed * _rng.uniform(0.25, 1.0, count)
        self.pos[i, 0] = x + _rng.uniform(-width / 2, width / 2, count)
        self.pos[i, 1] = y
        self.vel[i, 0], self.vel[i, 1] = np.cos(a) * v, np.sin(a) * v
        self.life[i] = self.full[i] = life * _rng.uniform(0.45, 1.0, count)
        self.size[i] = np.maximum(1, _rng.integers(max(1, size - 1), size + 2, count))
        self.color[i] = self._color(color)
        self.n += count

    def update(self, dt):
        n = self.n
        if not n:
            return
        self.life[:n] -= dt
        keep = np.flatnonzero(self.life[:n] > 0)
        k = len(keep)
        if k < n:                                 # close the gaps
            for a in (self.pos, self.vel, self.life, self.full, self.size, self.color):
                a[:k] = a[keep]
            self.n = n = k
        self.vel[:n] *= 0.985 ** (dt * 120)
        self.vel[:n, 1] += self.gravity * dt
        self.pos[:n] += self.vel[:n] * dt

    def draw(self, surf):
        n = self.n
        if not n:
            return
        frac = self.life[:n] / self.full[:n]
        size = np.maximum(1, np.ceil(self.size[:n] * (0.4 + 0.6 * frac))).astype(int)
        level = np.clip(np.ceil(frac * 5), 1, 4).astype(int)
        xy = self.pos[:n].astype(int) - 2 * size[:, None]
        pal = self.palette
        surf.blits([(spark(sz, pal[c], lv), p, None, ADD) for sz, c, lv, p in
                    zip(size.tolist(), self.color[:n].tolist(), level.tolist(), xy.tolist())], False)


# ── Shock rings ───────────────────────────────────────────────────
class Rings:
    """Flat rings that race outward over the hit line."""
    FRAMES = 14

    def __init__(self):
        self.live = []                            # [x, y, age, seconds, radius, colour]

    def add(self, x, y, color, radius, sec=0.42):
        if len(self.live) > 40:
            self.live.pop(0)
        self.live.append([x, y, 0.0, sec, max(8, int(radius) // 4 * 4), color])

    @staticmethod
    def _sprite(radius, color, k, frames):
        def make():
            f = (k + 0.5) / frames
            rx, ry = radius, max(4, int(radius * 0.34))
            y, x = np.mgrid[-ry - 3:ry + 4, -rx - 3:rx + 4]
            d = np.hypot(x / rx, y / ry)
            r = 0.25 + 0.72 * (1 - (1 - f) ** 2)
            band = np.exp(-((d - r) / (0.05 + 0.05 * f)) ** 2)
            return to_surface(band[..., None] * np.array(color, float) * (1 - f) ** 1.3)
        return _sprites.get(("ring", radius, color, k), make)

    def update(self, dt):
        for r in self.live:
            r[2] += dt
        self.live = [r for r in self.live if r[2] < r[3]]

    def draw(self, surf):
        for x, y, age, sec, radius, color in self.live:
            k = min(self.FRAMES - 1, int(age / sec * self.FRAMES))
            blit_add(surf, self._sprite(radius, color, k, self.FRAMES), (x, y))


# ── Beams ─────────────────────────────────────────────────────────
class Beams:
    """Light rising from a key along its lane. The shape follows the lane's perspective, so
    each lane has its own sprite, in LEVELS steps of brightness."""
    LEVELS = 6

    def __init__(self):
        self.sprites = {}

    def clear(self):
        self.sprites.clear()

    def sprite(self, key, level, edges, y_bot, height, color):
        """edges: (a, k, b, m) with the lane's sides at x = a + k*y and x = b + m*y."""
        s = self.sprites.get((key, color, level))
        if s is None:
            full = self.sprites.get((key, color, self.LEVELS))
            if full is None:
                a, k, b, m = edges
                ys = np.arange(y_bot - height, y_bot)[:, None]
                left, right = a + k * ys, b + m * ys
                x0, x1 = int(left.min()) - 2, int(right.max()) + 3
                xs = np.arange(x0, x1)[None, :]
                mid, half = (left + right) / 2, np.maximum(1.0, (right - left) / 2)
                across = np.clip(1.15 - ((xs - mid) / half) ** 2, 0, 1)
                up = ((ys - ys[0]) / max(1, height - 1)) ** 1.8
                pic = to_surface((across * up)[..., None] * np.array(color, float) * 0.62)
                full = self.sprites[(key, color, self.LEVELS)] = (pic, (x0, y_bot - height))
            s = full
            if level < self.LEVELS:                  # the darker steps are cheap copies
                pic = full[0].copy()
                f = 255 * level // self.LEVELS
                darken(pic, (f, f, f))
                s = self.sprites[(key, color, level)] = (pic, full[1])
        return s

    def draw(self, surf, key, strength, edges, y_bot, height, color):
        level = int(math.ceil(min(1.0, strength) * self.LEVELS))
        if level > 0:
            s, pos = self.sprite(key, level, edges, y_bot, height, color)
            surf.blit(s, pos, special_flags=ADD)


# ── Flames ────────────────────────────────────────────────────────
class Flames:
    """A strip of fire along the hit line, looped from a few frames of moving noise."""
    FRAMES = 16

    def __init__(self):
        self.key, self.frames = None, []

    def draw(self, surf, x, y, w, h, color, t, strength):
        level = int(math.ceil(max(0.0, min(1.0, strength)) * 3))
        if level <= 0 or w < 8:
            return
        if self.key != (w, h, color):
            self.key, self.frames = (w, h, color), {}
            rng = np.random.default_rng(3)
            self._noise = [rng.random((8, n)) for n in (28, 60)]
        k = int(t * 24) % self.FRAMES
        s = self.frames.get((k, level))
        if s is None:
            s = self.frames[(k, level)] = self._make(k, level, w, h, color)
        surf.blit(s, (x, y - h), special_flags=ADD)

    def _make(self, k, level, w, h, color):
        cols = np.linspace(0, 1, max(2, w // 3), endpoint=False)
        tall = np.zeros(len(cols))
        for noise, amount in zip(self._noise, (0.62, 0.38)):
            row = noise.shape[0] * k / self.FRAMES       # noise rows blend into each other
            a = noise[int(row) % noise.shape[0]]
            b = noise[(int(row) + 1) % noise.shape[0]]
            f = row % 1.0
            wave = a * (1 - f) + b * f
            tall += amount * np.interp(cols * len(wave), np.arange(len(wave) + 1),
                                       np.append(wave, wave[0]))
        ys = (np.arange(h)[::-1] / h)[:, None]
        body = np.clip(1.0 - ys / np.maximum(0.12, tall[None, :]), 0, 1) ** 1.5
        hot = np.clip(body * 1.7 - 0.9, 0, 1)
        pic = (body[..., None] * np.array(color, float) * 0.75
               + hot[..., None] * np.array((110.0, 100.0, 70.0))) * (level / 3)
        small = to_surface(pic)
        return pygame.transform.smoothscale(small, (w, h)).convert()


# ── Glowing words ─────────────────────────────────────────────────
_words = SpriteCache(60)


def glow_word(font, label, color, blur=9):
    """(text surface, blurred copy to add behind it)."""
    def make():
        t = font.render(label, True, color)
        pad = t.get_height() // 2
        canvas = pygame.Surface((t.get_width() + 2 * pad, t.get_height() + 2 * pad))
        canvas.blit(t, (pad, pad))
        w, h = canvas.get_size()
        small = pygame.transform.smoothscale(canvas, (max(1, w // blur), max(1, h // blur)))
        return t, pygame.transform.smoothscale(small, (w, h)).convert()
    return _words.get((id(font), label, color), make)


class Banner:
    """A big word that slams in over the highway, stays a moment and fades."""

    def __init__(self):
        self.queue = []                           # [label, caption, colour, age, seconds]

    def show(self, label, caption, color, sec=1.3):
        if self.queue and self.queue[0][3] > 0.35:
            self.queue[0][4] = min(self.queue[0][4], self.queue[0][3] + 0.15)   # make room
        self.queue = self.queue[:1] + [[label, caption, color, 0.0, sec]]

    def clear(self):
        self.queue = []

    def draw(self, surf, center, big, small, dt):
        """big / small: fonts for the word and the line under it."""
        if not self.queue:
            return
        b = self.queue[0]
        b[3] += dt
        label, caption, color, age, sec = b
        if age >= sec:
            self.queue.pop(0)
            return
        t, glow = glow_word(big, label, color)
        grow = 1.0 + 0.9 * max(0.0, 1.0 - age / 0.12) ** 2       # slams in from close up
        fade = min(1.0, (sec - age) / 0.3)
        cx, cy = int(center[0]), int(center[1] - 14 * (1 - fade))
        if grow > 1.02:
            size = (int(t.get_width() * grow), int(t.get_height() * grow))
            word = pygame.transform.smoothscale(t, size)
        else:
            word = t
            if fade > 0.6:
                surf.blit(glow, (cx - glow.get_width() // 2, cy - glow.get_height() // 2),
                          special_flags=ADD)
        word.set_alpha(int(255 * fade))
        surf.blit(word, word.get_rect(center=(cx, cy)))
        t.set_alpha(255)
        if caption and age > 0.1:
            c, _ = glow_word(small, caption, (232, 232, 245))
            c.set_alpha(int(255 * fade))
            surf.blit(c, c.get_rect(midtop=(cx, cy + t.get_height() // 2)))
            c.set_alpha(255)

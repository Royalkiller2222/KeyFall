"""
KeyFall - results: the grade, the numbers behind it, how your timing was, and the XP you won.
"""

import math
from typing import Optional

import pygame

from game import fx, ui
from game.constants import (HIT_GREAT_MS, HIT_MISS_MS, HIT_PERFECT_MS, LEFT, MODE_EASY, MODE_HARD,
                            MODE_TESTING, NEON_CYAN, NEON_GREEN, NEON_ORANGE, NEON_PINK,
                            NEON_PURPLE, NEON_RED, NEON_YELLOW, RIGHT)
from game.gameplay import XPSystem
from game.menus import MenuBase, ease_out, sfx
from game.song_library import DIFFICULTY_COLORS

_soft = {}


def _soft_glow(label, px, color, level):
    """Blurred copy of big text for an additive neon glow; `level` 0..5 sets its strength."""
    key = (label, px, color, level)
    g = _soft.get(key)
    if g is None:
        base = _soft.get((label, px, color, -1))
        if base is None:
            t = ui.font(px, True).render(label, True, color)
            pad = px // 3
            canvas = pygame.Surface((t.get_width() + pad * 2, t.get_height() + pad * 2))
            canvas.blit(t, (pad, pad))
            small = pygame.transform.smoothscale(
                canvas, (max(1, canvas.get_width() // 9), max(1, canvas.get_height() // 9)))
            base = _soft[(label, px, color, -1)] = pygame.transform.smoothscale(small,
                                                                                canvas.get_size())
        if len(_soft) > 60:
            _soft.clear()
            _soft[(label, px, color, -1)] = base
        g = base.copy()
        f = int(255 * level / 5)
        g.fill((f, f, f), special_flags=pygame.BLEND_RGB_MULT)
        _soft[key] = g
    return g


class ResultsScreen(MenuBase):
    LADDER = ["F", "C", "B", "A", "S", "SS", "GODLIKE"]
    NEXT = {
        "F":  "Next: C needs 62% of notes hit",
        "C":  "Next: B needs 78% of notes hit",
        "B":  "Next: A needs 90% of notes hit",
        "A":  "Next: S needs no missed notes",
        "S":  "Next: SS needs only PERFECT and GREAT hits",
        "SS": "Next: GODLIKE needs every note PERFECT",
        "GODLIKE": "Top grade!",
    }
    KEY_DELAY = 0.5     # ignore keys at first, so notes played as the song ends don't click
    STAMP = 0.55        # when the grade lands
    XP_FROM, XP_SEC = 0.9, 1.3

    def __init__(self, screen, stats, info: dict, xp_system, xp_before: int,
                 personal_best: Optional[dict], harder=None, audio=None):
        """info: the app's _run_info() plus "finished"; harder: the song's next level, if any."""
        super().__init__(screen)
        self.stats, self.info = stats, info
        self.audio = audio
        self.autoplay = info.get("autoplay", False)
        self.finished = info.get("finished", True)
        self.scored = info.get("scored", True) and self.finished   # went into the leaderboard
        self.pb = personal_best
        self.judged = stats.judged
        self.graded = bool(self.judged) and self.finished and not self.autoplay
        self.grade = stats.get_grade() if self.graded else "–"
        self.new_best = (self.scored and self.judged > 0
                         and stats.score > (personal_best or {}).get("score", 0))
        self.xp, self.xp_before = xp_system, xp_before
        self.leveled = xp_system.level > XPSystem(xp_before).level
        # The next step: from watching to learning to performing, then to a harder level
        mode = info.get("mode")
        self.harder = harder if self.graded and mode == MODE_HARD and stats.accuracy >= 85 else None
        again = {MODE_TESTING: "WATCH AGAIN", MODE_EASY: "LEARN AGAIN"}.get(mode, "RETRY")
        self.buttons = [(again, "retry", NEON_GREEN), ("SONG LIST", "songs", NEON_CYAN),
                        ("MAIN MENU", "menu", NEON_PURPLE)]
        self.next = None                          # the action N stands for
        if mode in (MODE_TESTING, MODE_EASY):
            to = MODE_EASY if mode == MODE_TESTING else MODE_HARD
            self.next = "learn" if to == MODE_EASY else "perform"
            self.buttons.insert(0, (f"{ui.mode_name(to)} IT", self.next, ui.mode_color(to)))
        elif self.harder:
            self.next = "harder"
            self.buttons.insert(1, (f"TRY {self.harder.difficulty}", "harder",
                                    DIFFICULTY_COLORS[self.harder.difficulty]))
        self.selected = 0
        self._show_timer = 0.0
        self._landed = self._level_shown = False
        self._sparks = fx.Sparks()
        self._sparks.gravity = 260.0

    def update(self, dt):
        super().update(dt)
        self._show_timer += dt
        self._sparks.update(dt)
        t = self._show_timer
        if not self._landed and t >= self.STAMP:
            self._landed = True
            if self.graded and self.grade in ("S", "SS", "GODLIKE", "A"):
                col = ui.GRADE_COLOR[self.grade]
                n = {"A": 60, "S": 160}.get(self.grade, 260)
                c = self._grade_center()
                self._sparks.burst(*c, col, n, 620 * self.s, 1.3, 3, spread=2 * math.pi)
                self._sparks.burst(*c, (255, 255, 255), n // 4, 420 * self.s, 0.9, 2,
                                   spread=2 * math.pi)
        if self.leveled and not self._level_shown and t >= self.XP_FROM + self.XP_SEC * 0.8:
            self._level_shown = True
            sfx(self.audio, "fanfare")
            r = self._xp_rect
            for i in range(5):
                self._sparks.burst(r.x + r.w * (i + 0.5) / 5, r.centery, NEON_YELLOW, 24,
                                   360 * self.s, 1.0, 2, spread=1.4)

    # ── Input ─────────────────────────────────────────────────────
    def _btn_rects(self):
        s = self.s
        n = len(self.buttons)
        gap = int(16 * s)
        bw = min(int(200 * s), (self.W - int(48 * s) - gap * (n - 1)) // n)
        bh = max(30, int(48 * s))
        x0 = self.W // 2 - (n * bw + (n - 1) * gap) // 2
        y = ui.footer_rect(self.W, self.H, s).y - int(14 * s) - bh
        return [pygame.Rect(x0 + i * (bw + gap), y, bw, bh) for i in range(n)]

    def handle_event(self, event) -> Optional[str]:
        self.track_mouse(event)
        # (a click on a footer keycap is meant, so it skips the delay)
        if event.type == pygame.KEYDOWN and (self._show_timer >= self.KEY_DELAY
                                             or getattr(event, "clicked", False)):
            k = event.key
            if k in (pygame.K_LEFT, pygame.K_a):
                self.selected = (self.selected - 1) % len(self.buttons)
                sfx(self.audio, "hover")
            elif k in (pygame.K_RIGHT, pygame.K_d):
                self.selected = (self.selected + 1) % len(self.buttons)
                sfx(self.audio, "hover")
            elif k in (pygame.K_RETURN, pygame.K_KP_ENTER):
                return self.buttons[self.selected][1]
            elif k == pygame.K_r:
                return "retry"
            elif k == pygame.K_n and self.next:
                return self.next
            elif k == pygame.K_ESCAPE:
                return "songs"
        elif event.type == pygame.MOUSEMOTION:
            for i, r in enumerate(self._btn_rects()):
                if r.collidepoint(event.pos) and i != self.selected:
                    self.selected = i
                    sfx(self.audio, "hover")
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for i, r in enumerate(self._btn_rects()):
                if r.collidepoint(event.pos):
                    return self.buttons[i][1]
        return None

    # ── Drawing ───────────────────────────────────────────────────
    def draw(self):
        self.draw_bg()
        surf, W, s, t = self.screen, self.W, self.s, self._tick
        m = int(24 * s)
        info = self.info

        y = int(12 * s)
        y = ui.draw_text(surf, ui.fit(info.get("title", ""), int(28 * s), W - 2 * m, True),
                         int(28 * s), ui.TEXT, (W // 2, y), bold=True, anchor="midtop",
                         shadow=True).bottom
        if info.get("composer"):
            y = ui.draw_text(surf, info["composer"], max(9, int(14 * s)), ui.TEXT_MUTED,
                             (W // 2, y + int(1 * s)), anchor="midtop").bottom
        tags = []
        d = info.get("difficulty")
        if d:
            tags.append((d, DIFFICULTY_COLORS.get(d, ui.TEXT_MUTED), False))
        md = info.get("mode")
        if md:
            tags.append((ui.mode_name(md), ui.mode_color(md), False))
        if info.get("player") is not None:
            tags.append((ui.HAND_NAME[info["player"]], ui.HAND_TINT[info["player"]], False))
        tags.append((f"SPEED {round(info.get('speed', 1.0) * 100)}%", NEON_CYAN, False))
        if not self.finished:
            tags.append(("ENDED EARLY", NEON_ORANGE, True))
        elif not self.scored:
            tags.append(("NOT SCORED", NEON_ORANGE, True))
        pill_h = ui.font(max(9, int(13 * s)), True).get_height() + max(3, int(5 * s))
        ui.pill_row(surf, tags, (W // 2, y + int(8 * s) + pill_h // 2), s)
        top = y + int(8 * s) + pill_h + int(14 * s)

        btns = self._btn_rects()
        area = pygame.Rect(m, top, W - 2 * m, btns[0].y - int(14 * s) - top)
        gap = max(5, int(10 * s))
        gw = int((W - 3 * m) * 0.34)
        self._grade_rect = pygame.Rect(m, area.y, gw, area.h)
        rx = m + gw + m
        rw = W - m - rx

        # Right column: numbers, hit breakdown, timing, XP. Heights share the room there is.
        weights = [84, 96, 128, 74, 40]
        total = area.h - gap * (len(weights) - 1)
        heights = [int(total * w / sum(weights)) for w in weights]
        rects, yy = [], area.y
        for h in heights:
            rects.append(pygame.Rect(rx, yy, rw, h))
            yy += h + gap
        self._xp_rect = rects[3]
        self._draw_grade(self._grade_rect)
        self._draw_cards(ui.split_row(rects[0], 4, gap))
        self._draw_breakdown(rects[1])
        self._draw_timing(rects[2])
        self._draw_xp(rects[3])
        self._draw_info(rects[4])

        for i, ((label, _, col), r) in enumerate(zip(self.buttons, btns)):
            ui.button(surf, r, label, s, col, selected=(i == self.selected),
                      hovered=self.hovering(r), t=t, px=int(18 * s))
        items = [(("←", "→"), "Select"), ("ENTER", "Confirm"), ("R", "Again")]
        if self.next:
            items.append(("N", {"learn": "Learn it", "perform": "Perform it"}.get(self.next,
                                                                                "Next level")))
        ui.footer(surf, s, items + [("ESC", "Song list")])
        self._sparks.draw(surf)

    _grade_rect = _xp_rect = pygame.Rect(0, 0, 0, 0)

    def _grade_center(self):
        r = self._grade_rect
        return (r.centerx, r.y + int(r.h * 0.44)) if r.w else (self.W // 4, self.H // 2)

    def _draw_grade(self, r):
        surf, s, t = self.screen, self.s, self._tick
        ui.panel(surf, r, alpha=205)
        g = self.grade
        col = ui.GRADE_COLOR.get(g, ui.TEXT_DIM)
        pad = int(18 * s)
        sec_h = ui.section(surf, "GRADE", r.x + pad, r.y + pad, r.w - 2 * pad, s)

        px = max(24, min(int(150 * s), int((r.w - 2 * pad) / (0.56 * max(1, len(g))))))
        fh = ui.font(px, True).get_height()
        lad_px = max(8, int(12 * s))
        lad_h = ui.font(lad_px, True).get_height() + max(3, int(5 * s))
        desc_px, hint_px = max(9, int(15 * s)), max(9, int(13 * s))
        block = (fh - int(px * 0.2) + int(6 * s) + ui.font(desc_px).get_height() + int(18 * s)
                 + lad_h + int(12 * s) + ui.font(hint_px).get_height())
        area_top = r.y + pad + sec_h
        y = area_top + max(0, (r.bottom - pad - area_top - block) // 2)
        tr = ui.text(g, px, col, True).get_rect(midtop=(r.centerx, y))
        k = (self._show_timer - self.STAMP + 0.22) / 0.22         # the grade slams in like a stamp
        if k >= 1.0:
            if self.graded:
                pulse = 0.5 + 0.5 * math.sin(t * 2.6)
                glow = _soft_glow(g, px, col, 2 + int(round(pulse * 3)))      # 2..5
                surf.blit(glow, (tr.x - px // 3, tr.y - px // 3), special_flags=pygame.BLEND_RGB_ADD)
            ui.draw_text(surf, g, px, col, tr.topleft, bold=True, shadow=True)
        elif k > 0:
            f = 1.0 + 1.6 * (1.0 - k) ** 2
            big = pygame.transform.smoothscale(ui.text(g, px, col, True),
                                               (int(tr.w * f), int(tr.h * f)))
            big.set_alpha(int(255 * k))
            surf.blit(big, big.get_rect(center=tr.center))
        y = tr.bottom - int(px * 0.2) + int(6 * s)
        if self.autoplay:
            desc = "You watched this one"
        elif not self.judged:
            desc = "No notes were played"
        elif not self.finished:
            desc = "Play to the end for a grade"
        else:
            desc = ui.GRADE_DESC.get(g, "")
        y = ui.draw_text(surf, ui.fit(desc, desc_px, r.w - 2 * pad), desc_px, ui.TEXT_MUTED,
                         (r.centerx, y), anchor="midtop").bottom + int(18 * s)
        items = [(x, ui.GRADE_COLOR[x] if x == g else ui.shade(ui.GRADE_COLOR[x], 0.5), x == g)
                 for x in self.LADDER]
        ui.pill_row(surf, items, (r.centerx, y + lad_h // 2), s, px=lad_px, gap=max(2, int(5 * s)))
        y += lad_h + int(12 * s)
        hint = self.NEXT.get(g)
        if hint:
            ui.draw_text(surf, ui.fit(hint, hint_px, r.w - 2 * pad), hint_px,
                         NEON_YELLOW if g == "GODLIKE" else ui.TEXT_DIM, (r.centerx, y),
                         anchor="midtop")

    def _delta(self, cur, best, fmt, tol):
        if best is None or not self.scored:
            return None
        diff = cur - best
        if diff > tol:
            return "▲ " + fmt.format(diff), NEON_GREEN
        if diff < -tol:
            return "▼ " + fmt.format(-diff), NEON_RED
        return "= same", ui.TEXT_DIM

    def _draw_cards(self, cards):
        surf, s = self.screen, self.s
        st, pb = self.stats, self.pb or {}
        shown = int(round(st.score * ease_out(self._show_timer / 0.9)))
        total = max(st.total_notes, self.judged)
        items = [
            ("SCORE", f"{shown:,}", NEON_CYAN,
             self._delta(st.score, pb.get("score"), "{:,.0f}", 0.5)),
            ("ACCURACY", f"{st.accuracy:.1f}%" if self.judged else "–", NEON_GREEN,
             self._delta(st.accuracy, pb.get("accuracy"), "{:.1f}%", 0.05) if self.judged else None),
            ("MAX COMBO", f"{st.max_combo:,}", NEON_YELLOW,
             self._delta(st.max_combo, pb.get("combo"), "{:,.0f}", 0.5)),
            ("NOTES HIT", f"{st.hit_count:,}/{total:,}", NEON_PINK, None),
        ]
        for i, (r, (label, value, col, delta)) in enumerate(zip(cards, items)):
            k = ease_out((self._show_timer - 0.08 * i) / 0.35)
            if k <= 0:
                continue
            r = r.move(0, int((1 - k) * 16 * s))
            pad = int(13 * s)
            ui.panel(surf, r, alpha=205)
            pygame.draw.rect(surf, col, (r.x + 1, r.y + int(11 * s), max(2, int(3 * s)),
                                         r.h - int(22 * s)), border_radius=2)
            lr = ui.draw_text(surf, label, max(8, int(12 * s)), ui.TEXT_MUTED,
                              (r.x + pad, r.y + int(9 * s)), bold=True)
            if i == 0 and self.new_best:
                ui.pill(surf, "BEST", NEON_YELLOW, (r.right - int(8 * s), lr.centery), s,
                        px=max(8, int(10 * s)), anchor="midright", filled=True)
            px = int(27 * s)
            while px > 10 and ui.text_w(value, px, True) > r.w - pad - int(8 * s):
                px -= 1
            vr = ui.draw_text(surf, value, px, col, (r.x + pad, lr.bottom + int(2 * s)), bold=True)
            if delta and vr.bottom + int(10 * s) < r.bottom:
                ui.draw_text(surf, ui.fit(delta[0], max(8, int(12 * s)), r.w - pad - 4, True),
                             max(8, int(12 * s)), delta[1], (r.x + pad, r.bottom - int(5 * s)),
                             bold=True, anchor="bottomleft")

    def _draw_breakdown(self, r):
        surf, s = self.screen, self.s
        st = self.stats
        ui.panel(surf, r, alpha=205)
        pad = int(16 * s)
        ui.section(surf, "HITS", r.x + pad, r.y + int(10 * s), r.w - 2 * pad, s,
                   right=self._by_hand())
        parts = [("PERFECT", st.hits_perfect), ("GREAT", st.hits_great),
                 ("GOOD", st.hits_good), ("MISS", st.misses)]
        total = max(1, self.judged)
        bh = max(7, int(14 * s))
        bar = pygame.Rect(r.x + pad, r.centery - bh // 2 + int(2 * s), r.w - 2 * pad, bh)
        rad = bar.h // 2
        pygame.draw.rect(surf, ui.TRACK, bar, border_radius=rad)
        full = bar.w * ease_out((self._show_timer - 0.25) / 0.6)
        drawn = [(name, n) for name, n in parts if n > 0]
        acc = 0
        for j, (name, n) in enumerate(drawn):
            x0 = bar.x + int(full * acc / total)
            acc += n
            x1 = bar.x + int(full * acc / total)
            if x1 > x0:
                left, right = rad if j == 0 else 0, rad if j == len(drawn) - 1 else 0
                pygame.draw.rect(surf, ui.JUDGE_COLOR[name], (x0, bar.y, x1 - x0, bar.h),
                                 border_top_left_radius=left, border_bottom_left_radius=left,
                                 border_top_right_radius=right, border_bottom_right_radius=right)
        cells = ui.split_row((bar.x, r.bottom - int(27 * s), bar.w, int(20 * s)), 4, int(8 * s))
        for cell, (name, n) in zip(cells, parts):
            c = ui.JUDGE_COLOR[name]
            pygame.draw.circle(surf, c, (cell.x + int(5 * s), cell.centery), max(3, int(5 * s)))
            lr = ui.draw_text(surf, name, max(8, int(12 * s)), ui.TEXT_MUTED,
                              (cell.x + int(16 * s), cell.centery), bold=True, anchor="midleft")
            nr = ui.draw_text(surf, f"{n:,}", max(9, int(15 * s)), ui.TEXT,
                              (lr.right + int(8 * s), cell.centery), bold=True, anchor="midleft")
            if self.judged:
                ui.draw_text(surf, f"{n * 100 / total:.0f}%", max(8, int(12 * s)), ui.TEXT_DIM,
                             (nr.right + int(6 * s), cell.centery), anchor="midleft")

    def _by_hand(self):
        """'Left hand 88% · right hand 96%', when both were played."""
        pct = {}
        for hand in (LEFT, RIGHT):
            hit, missed = self.stats.by_hand[hand]
            if hit + missed >= 4:
                pct[hand] = f"{100 * hit / (hit + missed):.0f}%"
        if len(pct) == 2 and not self.autoplay:
            return f"left hand {pct[LEFT]} · right hand {pct[RIGHT]}"
        return f"{self.judged:,} notes judged"

    def _draw_timing(self, r):
        """A histogram of when the notes were hit: early on the left, late on the right."""
        surf, s = self.screen, self.s
        ui.panel(surf, r, alpha=205)
        pad = int(16 * s)
        avg = self.stats.average_offset
        if avg is None:
            right = None
        elif abs(avg) < 8:
            right = "right on the beat"
        else:
            right = f"{abs(avg):.0f} ms {'early' if avg < 0 else 'late'} on average"
        h = ui.section(surf, "TIMING", r.x + pad, r.y + int(10 * s), r.w - 2 * pad, s, right=right)
        area = pygame.Rect(r.x + pad, r.y + int(10 * s) + h + int(6 * s), r.w - 2 * pad, 0)
        lab_h = ui.font(max(8, int(11 * s))).get_height()
        area.h = r.bottom - int(6 * s) - lab_h - area.y
        offs = [o for _, o in self.stats.offsets]
        px = max(9, int(14 * s))
        if len(offs) < 8 or area.h < 12:
            msg = ("The game played, so there is no timing to show" if self.autoplay else
                   "LEARN waits for you, so there is no timing to show"
                   if self.info.get("mode") == MODE_EASY else "Too few notes to say much")
            ui.draw_text(surf, ui.fit(msg, px, area.w), px, ui.TEXT_DIM, (r.centerx, area.centery),
                         anchor="center")
            return
        n = 41                                        # bins of about 10 ms
        bins = [0] * n
        for o in offs:
            bins[max(0, min(n - 1, int((o + HIT_MISS_MS) / (2 * HIT_MISS_MS) * n)))] += 1
        peak = max(bins)
        grow = ease_out((self._show_timer - 0.4) / 0.7)
        bw = area.w / n
        for i, c in enumerate(bins):
            ms = abs((i + 0.5) / n * 2 - 1) * HIT_MISS_MS
            q = "PERFECT" if ms <= HIT_PERFECT_MS else "GREAT" if ms <= HIT_GREAT_MS else "GOOD"
            x0, x1 = area.x + int(i * bw), area.x + int((i + 1) * bw) - 1
            pygame.draw.rect(surf, ui.TRACK, (x0, area.bottom - 2, max(1, x1 - x0), 2))
            bh = int((area.h - 2) * (c / peak) ** 0.8 * grow)
            if c:
                pygame.draw.rect(surf, ui.shade(ui.JUDGE_COLOR[q], 0.85),
                                 (x0, area.bottom - max(2, bh), max(1, x1 - x0), max(2, bh)))
        x = area.centerx
        pygame.draw.line(surf, ui.TEXT_MUTED, (x, area.y), (x, area.bottom))
        if avg is not None:
            ax = int(x + avg / HIT_MISS_MS * area.w / 2)
            pygame.draw.polygon(surf, NEON_YELLOW, [(ax, area.y + int(8 * s)),
                                (ax - int(5 * s), area.y), (ax + int(5 * s), area.y)])
        small = max(8, int(11 * s))
        for txt, pos, anchor in (("EARLY", area.x, "topleft"), ("ON TIME", x, "midtop"),
                                 ("LATE", area.right, "topright")):
            ui.draw_text(surf, txt, small, ui.TEXT_DIM, (pos, area.bottom + int(2 * s)), anchor=anchor)

    def _draw_xp(self, r):
        """The XP bar fills up from where it was before the song."""
        surf, s = self.screen, self.s
        ui.panel(surf, r, alpha=205)
        pad = int(16 * s)
        f = ease_out((self._show_timer - self.XP_FROM) / self.XP_SEC)
        gained = self.xp.total_xp - self.xp_before
        now = XPSystem(self.xp_before + int(gained * f))
        rad = min(int(24 * s), r.h // 2 - int(6 * s))
        c = (r.x + pad + rad, r.centery)
        up = self.leveled and self._level_shown
        if up:
            ui.glow(surf, (c[0] - rad, c[1] - rad, 2 * rad, 2 * rad), NEON_YELLOW, rad, int(10 * s),
                    0.5 + 0.4 * math.sin(self._tick * 5))
        ui.ring(surf, c, rad, max(3, int(4 * s)), now.level_progress, NEON_YELLOW)
        ui.draw_text(surf, str(now.level), int(20 * s), ui.TEXT, c, bold=True, anchor="center")
        x = c[0] + rad + int(14 * s)
        w = r.right - pad - x
        px, small = max(10, int(16 * s)), max(9, int(13 * s))
        title = f"LEVEL UP!  {now.rank}" if up else now.rank
        lr = ui.draw_text(surf, ui.fit(title, px, int(w * 0.62), True), px, NEON_YELLOW,
                          (x, r.centery - int(5 * s)), bold=True, anchor="bottomleft")
        need = now.xp_for_next_level
        txt = f"{now.xp_in_level:,} / {need:,} XP" if need else f"{now.total_xp:,} XP"
        ui.draw_text(surf, txt, small, ui.TEXT_MUTED, (r.right - pad, lr.centery), anchor="midright")
        if gained:
            ui.draw_text(surf, f"+{int(gained * f):,}", small, NEON_GREEN,
                         (r.right - pad - ui.text_w(txt, small) - int(12 * s), lr.centery),
                         bold=True, anchor="midright")
        ui.bar(surf, (x, r.centery + int(5 * s), w, max(6, int(9 * s))), now.level_progress,
               NEON_YELLOW)

    def _advice(self):
        """(line, colour): what to do next."""
        st, pb, info = self.stats, self.pb, self.info
        if info.get("mode") == MODE_TESTING:
            return "Your turn! In LEARN the song waits for you at every note", NEON_CYAN
        if self.autoplay:
            return "The game played part of this run, so it was not scored", NEON_ORANGE
        if not self.judged:
            return "No notes were played, so nothing was saved", ui.TEXT_DIM
        if not self.finished:
            return "Ended early: you keep the XP, but the score is not saved", NEON_ORANGE
        if not self.scored:
            return "Practice run: you keep the XP, but the score is not saved", NEON_ORANGE
        if self.new_best and pb:
            return f"New personal best! The old one was {pb.get('score', 0):,}", NEON_GREEN
        if info.get("mode") == MODE_EASY:
            return "You know the notes. Try them in PERFORM next", NEON_CYAN
        if info.get("mode") == MODE_HARD and st.accuracy < 62:
            if info.get("speed", 1.0) > 0.5:
                return "Tip: play it slower first, or practise one hand at a time", NEON_CYAN
            return "Tip: LEARN mode waits for you until you know the notes", NEON_CYAN
        avg = st.average_offset
        if avg is not None and abs(avg) > 25:
            return (f"Tip: you play {abs(avg):.0f} ms {'early' if avg < 0 else 'late'}, so aim a "
                    f"touch {'later' if avg < 0 else 'earlier'}", NEON_CYAN)
        if self.harder:
            return f"Ready for {self.harder.difficulty}? Press N to try it", NEON_CYAN
        if pb:
            return (f"Personal best: {pb.get('score', 0):,} · {pb.get('accuracy', 0):.1f}% · "
                    f"{pb.get('grade', '-')}", ui.TEXT_MUTED)
        return "First score on this level, saved!", NEON_GREEN

    def _draw_info(self, r):
        surf, s = self.screen, self.s
        ui.panel(surf, r, alpha=190)
        pad = int(16 * s)
        px = max(9, int(14 * s))
        txt, col = self._advice()
        ui.status_dot(surf, (r.x + pad + int(4 * s), r.centery), col, s)
        ui.draw_text(surf, ui.fit(txt, px, r.w - 2 * pad - int(16 * s)), px, col,
                     (r.x + pad + int(16 * s), r.centery), anchor="midleft")

"""
KeyFall - song select: the library on the left, the chosen song and how to play it on the right.

The list can be searched (F, then type), sorted (TAB) and scrolled. Every song has four levels;
the level picked last stays picked while you browse, and a click on one of the four cells of a
card goes straight to that level. A song that is resting on the screen plays as a preview.
"""

import math
import os
import subprocess
import sys
import unicodedata
from typing import List, Optional

import pygame

from game import fx, ui
from game.constants import (DEFAULT_REVERB, LEFT, MODE_HARD, MODE_TESTING, NEON_CYAN, NEON_GREEN,
                            NEON_ORANGE, NEON_PURPLE, NEON_YELLOW, RIGHT, SONGS_DIR)
from game.menus import MenuBase, sfx
from game.song_library import DIFFICULTY_COLORS, DIFFICULTY_ORDER, SongEntry

COVER_NAMES = ("cover.png", "cover.jpg", "cover.jpeg", "art.png", "art.jpg")
SORTS = ["TITLE", "COMPOSER", "EASIEST", "SHORTEST"]
HAND_LABEL = {None: "BOTH", RIGHT: "RIGHT", LEFT: "LEFT"}


def _plain(text):
    """Lower case without accents, so "fur" finds "Für Elise"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower())
                   if not unicodedata.combining(c))


def _last_name(author):
    words = _plain(author).split()
    while len(words) > 1 and words[-1].strip(".") in ("ii", "iii", "jr", "sr"):
        words.pop()
    return words[-1:]


class SongSelectMenu(MenuBase):
    PREVIEW_DELAY = 0.5
    BLINK = 1.06

    def __init__(self, screen, entries: List[SongEntry], current_mode: str, midi, audio=None,
                 pb_lookup=None, fx_lookup=None, fx_store=None, last: Optional[dict] = None):
        """last: what memory() returned the last time, to open where the player left off."""
        super().__init__(screen)
        self.entries = entries
        self.view = []                    # indexes of the entries listed, in this order
        self.selected = 0                 # place in the view
        self.level = DIFFICULTY_ORDER[0]  # the level wanted, for every song
        self.mode = current_mode
        self.player = None                # None: both hands, or RIGHT / LEFT
        self.midi = midi                  # the app's MidiInputHandler
        self.audio = audio
        self.pb_lookup = pb_lookup        # (song, mode, speed, player) -> best entry or None
        self.fx_lookup = fx_lookup        # song key -> {"reverb": %, "sustain": bool}
        self.fx_store = fx_store          # (song key, reverb %, sustain): keeps a song's sound
        self.query, self.typing = "", False
        self.sort = SORTS.index("EASIEST")        # (a beginner's first look at the list)
        self._fx_drag = False             # dragging the REVERB knob
        self._reverb_box = None           # REVERB slider and its track, from the last draw
        self._reverb_track = None
        self._fit = (None, None)          # (key, sizes) of the details column
        self.VISIBLE = 7                  # cards that fit; recomputed from the window size
        self.scroll_offset = 0
        self._speeds = [0.25, 0.5, 0.75, 1.0]
        self._speed_idx = 3
        # song preview
        self._prev_song = None
        self._prev_timer = 0.0
        self._prev_note_i = 0
        self._prev_t = 0.0
        # drawing state
        self._cover_cache = {}
        self._roll_cache = {}
        self._grades = {}                 # song -> best grade, looked up once per visit
        self._hl_y = None                 # animated y of the selection frame
        self._dt = 1 / 120
        self._hits = []                   # (rect, action, arg) clickable areas from the last draw
        self._head_free = (0, 0)          # free x-range in the header (for the toast)
        self._refresh_cb = None           # set by the app: rescans the songs folder
        self._notif = ""
        self._notif_timer = 0.0
        last = last if isinstance(last, dict) else {}
        if last.get("level") in DIFFICULTY_ORDER:
            self.level = last["level"]
        if last.get("sort") in SORTS:
            self.sort = SORTS.index(last["sort"])
        self._arrange(next((e for e in entries if last.get("song") in (e.folder and
                            os.path.basename(e.folder), e.title)), None))

    # ── What is chosen ────────────────────────────────────────────
    @property
    def entry(self) -> Optional[SongEntry]:
        return self.entries[self.view[self.selected]] if self.view else None

    @property
    def speed(self):
        return self._speeds[self._speed_idx]

    def level_of(self, entry: SongEntry) -> str:
        """The level a song would be played at: the one picked, or the nearest it has."""
        have = entry.available_difficulties
        if self.level in have or not have:
            return self.level
        want = DIFFICULTY_ORDER.index(self.level)
        return min(have, key=lambda d: abs(DIFFICULTY_ORDER.index(d) - want))

    def chart(self, entry=None):
        entry = entry or self.entry
        return entry.get_song(self.level_of(entry)) if entry else None

    def memory(self) -> dict:
        """What to remember for the next time: the song, its level and the sort order."""
        e = self.entry
        return {"song": (os.path.basename(e.folder) if e.folder else e.title) if e else "",
                "level": self.level, "sort": SORTS[self.sort]}

    def _arrange(self, keep: Optional[SongEntry] = None):
        """Rebuild the list for the search text and the sort order, keeping a song selected."""
        keep = keep or self.entry
        words = _plain(self.query).split()
        view = [i for i, e in enumerate(self.entries)
                if all(w in _plain(f"{e.title} {e.author} {e.work}") for w in words)]
        by = SORTS[self.sort]
        if by == "COMPOSER":          # by last name, songs without a composer at the end
            view.sort(key=lambda i: (not self.entries[i].author,
                                     _last_name(self.entries[i].author),
                                     _plain(self.entries[i].title)))
        elif by == "EASIEST":
            view.sort(key=lambda i: self.chart(self.entries[i]).rating)
        elif by == "SHORTEST":
            view.sort(key=lambda i: self.chart(self.entries[i]).duration_sec)
        else:
            view.sort(key=lambda i: _plain(self.entries[i].title))
        self.view = view
        self.selected = next((n for n, i in enumerate(view) if self.entries[i] is keep), 0)
        self._ensure_visible()
        self._hl_y = None

    def set_entries(self, entries: List[SongEntry]):
        """New library after a rescan: keep the selected song when it is still there."""
        cur = self.entry
        self.entries = entries
        self._cover_cache.clear()
        self._roll_cache.clear()
        self._grades.clear()
        self.view, self.selected = [], 0
        same = next((e for e in entries if cur and (e.folder, e.title) == (cur.folder, cur.title)),
                    None)
        self._arrange(same)
        self._prev_song = None            # restarts the preview

    def reopen(self, mode):
        """Back from a song: the grades may have changed, and the preview starts again."""
        self.mode = mode
        self._grades.clear()
        self._prev_song = None

    def choose(self, song):
        """Select a chart (the next level, picked on the results screen)."""
        for e in self.entries:
            for d, s in e.difficulties.items():
                if s is song:
                    self.level = d
                    if not any(self.entries[i] is e for i in self.view):
                        self.query = ""
                    self._arrange(e)
                    return

    def harder_than(self, song):
        """The same song's next level, if there is one."""
        for e in self.entries:
            have = e.available_difficulties
            for d, nxt in zip(have, have[1:]):
                if e.difficulties[d] is song:
                    return e.difficulties[nxt]
        return None

    def best_grade(self, song):
        """The best PERFORM grade of a chart at full speed, for its card."""
        key = id(song)
        if key not in self._grades:
            pb = self.pb_lookup(song, MODE_HARD, 1.0, None) if self.pb_lookup else None
            self._grades[key] = pb.get("grade") if pb else None
        return self._grades[key]

    # ── Changing it ───────────────────────────────────────────────
    def _ensure_visible(self):
        vis = max(1, self.VISIBLE)
        if self.selected < self.scroll_offset:
            self.scroll_offset = self.selected
        elif self.selected >= self.scroll_offset + vis:
            self.scroll_offset = self.selected - vis + 1
        self.scroll_offset = max(0, min(self.scroll_offset, max(0, len(self.view) - vis)))

    def _select(self, idx):
        if not self.view:
            return
        idx = max(0, min(len(self.view) - 1, idx))
        if idx != self.selected:
            self.selected = idx
            sfx(self.audio, "hover")
        self._ensure_visible()

    def _set_level(self, level):
        if level != self.level:
            self.level = level
            sfx(self.audio, "click")

    def _step_diff(self, d):
        if not self.entry:
            return
        have = self.entry.available_difficulties
        i = have.index(self.level_of(self.entry))
        self._set_level(have[(i + d) % len(have)])

    def _step(self, options, current, d):
        i = options.index(current) if current in options else 0
        sfx(self.audio, "click")
        return options[(i + d) % len(options)]

    def _step_speed(self, d):
        i = max(0, min(len(self._speeds) - 1, self._speed_idx + d))
        if i != self._speed_idx:
            self._speed_idx = i
            sfx(self.audio, "click")

    def _set_query(self, query):
        self.query = query
        self._arrange()

    def _find(self):
        self.typing = True
        sfx(self.audio, "click")

    # ── The song's sound: reverb and sustain, saved per song ──────
    def _fx_key(self):
        """Every difficulty of a song shares its options. They are kept under the title its
        charts carry (the folder name), like the leaderboard."""
        song = next(iter(self.entry.difficulties.values()), None)
        return song.title if song else self.entry.title

    def _fx(self):
        if self.view and self.fx_lookup:
            return self.fx_lookup(self._fx_key())
        return {"reverb": DEFAULT_REVERB, "sustain": False}

    def _set_fx(self, reverb=None, sustain=None, sound=True):
        if not self.view:
            return
        cur = self._fx()
        r = cur["reverb"] if reverb is None else max(0, min(100, int(round(reverb))))
        su = cur["sustain"] if sustain is None else bool(sustain)
        if (r, su) == (cur["reverb"], cur["sustain"]):
            return
        if self.fx_store:
            self.fx_store(self._fx_key(), r, su)
        if self.audio:
            self.audio.set_song_fx(r / 100, su)   # the preview plays with it right away
        if sound:
            sfx(self.audio, "click")

    def _step_reverb(self, d):
        """Keys and wheel: to the next 5 % mark that way."""
        r = self._fx()["reverb"]
        self._set_fx(reverb=(r // 5 + 1) * 5 if d > 0 else (r - 1) // 5 * 5)

    def _drag_reverb(self, pos):
        tr = self._reverb_track
        if tr and tr.w > 0:
            self._set_fx(reverb=(pos[0] - tr.x) / tr.w * 100, sound=False)

    def _reverb_note(self):
        """Why the reverb isn't heard with the instrument in use (None when it is)."""
        a = self.audio
        if a is None or a.has_reverb:
            return None
        if a.note_sound_mode == "midi_out":
            return "no output device"
        return "needs FluidSynth" if a.note_sound_mode == "soundfont" else "needs SOUNDFONT"

    # ── Actions ───────────────────────────────────────────────────
    def _play(self):
        song = self.chart()
        return ("play", song, self.mode, self.speed, self.player) if song else None

    def _toast(self, msg):
        self._notif, self._notif_timer = msg, 2.5

    def _refresh(self):
        if self._refresh_cb:
            self._refresh_cb()            # the app rescans and calls set_entries()
        n = len(self.entries)
        self._toast(f"Library refreshed - {n} song{'s' if n != 1 else ''}")
        sfx(self.audio, "confirm")

    def _open_folder(self):
        try:
            os.makedirs(SONGS_DIR, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(SONGS_DIR)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", SONGS_DIR])
            self._toast("Songs folder opened - add songs, then press REFRESH")
        except Exception:
            self._toast("Songs folder: " + SONGS_DIR)
        sfx(self.audio, "click")

    # ── Input ─────────────────────────────────────────────────────
    def handle_event(self, event) -> Optional[tuple]:
        """None, ("back",) or ("play", song, mode, speed, player)."""
        self.track_mouse(event)
        if event.type == pygame.KEYDOWN:
            if self.typing and self._type(event):
                return None
            return self._key(event.key)
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.typing = False
            for rect, action, arg in reversed(self._hits):
                if rect.collidepoint(event.pos):
                    if action == "reverb":
                        self._fx_drag = True
                        self._drag_reverb(event.pos)
                        return None
                    return self._click(action, arg)
        elif event.type == pygame.MOUSEMOTION and self._fx_drag:
            self._drag_reverb(event.pos)
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1 and self._fx_drag:
            self._fx_drag = False
            sfx(self.audio, "click")
        elif event.type == pygame.MOUSEWHEEL and self.view:
            if self._reverb_box and self.hovering(self._reverb_box):
                self._step_reverb(1 if event.y > 0 else -1)
            else:
                self.scroll_offset = max(0, min(max(0, len(self.view) - self.VISIBLE),
                                                self.scroll_offset - event.y))
        return None

    def _type(self, event) -> bool:
        """A key while the search box is open. False: it isn't for the box."""
        k = event.key
        if k == pygame.K_ESCAPE:                  # first the text goes, then the box
            if self.query:
                self._set_query("")
            else:
                self.typing = False
        elif k in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.typing = False
        elif k == pygame.K_BACKSPACE:
            self._set_query("" if event.mod & pygame.KMOD_CTRL else self.query[:-1])
        elif event.unicode and event.unicode.isprintable() and len(self.query) < 40:
            self._set_query(self.query + event.unicode)
        else:
            return False                          # arrows and F keys work as always
        return True

    def _key(self, k):
        if k == pygame.K_ESCAPE:
            if self.query:                        # ESC first shows the whole list again
                self._set_query("")
                return None
            return ("back",)
        if k == pygame.K_F5:
            self._refresh()
        elif k in (pygame.K_f, pygame.K_SLASH):
            self._find()
        elif k == pygame.K_TAB:
            self.sort = (self.sort + 1) % len(SORTS)
            self._arrange()
            sfx(self.audio, "click")
        elif not self.view:
            return None
        elif k in (pygame.K_UP, pygame.K_w):
            self._select(self.selected - 1)
        elif k in (pygame.K_DOWN, pygame.K_s):
            self._select(self.selected + 1)
        elif k == pygame.K_PAGEUP:
            self._select(self.selected - self.VISIBLE)
        elif k == pygame.K_PAGEDOWN:
            self._select(self.selected + self.VISIBLE)
        elif k == pygame.K_HOME:
            self._select(0)
        elif k == pygame.K_END:
            self._select(len(self.view) - 1)
        elif k in (pygame.K_LEFT, pygame.K_a):
            self._step_diff(-1)
        elif k in (pygame.K_RIGHT, pygame.K_d):
            self._step_diff(1)
        elif k == pygame.K_m:
            self.mode = self._step(ui.MODES, self.mode, 1)
        elif k == pygame.K_h:
            self.player = self._step(ui.HANDS, self.player, 1)
        elif k == pygame.K_LEFTBRACKET:
            self._step_speed(-1)
        elif k == pygame.K_RIGHTBRACKET:
            self._step_speed(1)
        elif k in (pygame.K_MINUS, pygame.K_KP_MINUS):
            self._step_reverb(-1)
        elif k in (pygame.K_EQUALS, pygame.K_PLUS, pygame.K_KP_PLUS):
            self._step_reverb(1)
        elif k == pygame.K_p:
            self._set_fx(sustain=not self._fx()["sustain"])
        elif k in (pygame.K_RETURN, pygame.K_KP_ENTER):
            return self._play()
        return None

    def _click(self, action, arg):
        if action == "card":
            if arg == self.selected:
                return self._play()        # second click on the selected song plays it
            self._select(arg)
        elif action == "cell":             # a level on a card: that song, at that level
            self._set_level(arg[1])
            self._select(arg[0])
        elif action == "diff":
            self._set_level(arg)
        elif action in ("mode", "player"):
            if arg != getattr(self, action):
                setattr(self, action, arg)
                sfx(self.audio, "click")
        elif action == "speed":
            self._step_speed(arg - self._speed_idx)
        elif action == "sustain":
            self._set_fx(sustain=arg)
        elif action == "play":
            return self._play()
        elif action == "folder":
            self._open_folder()
        elif action == "refresh":
            self._refresh()
        elif action == "find":
            self._find()
        elif action == "clear":
            self._set_query("")
            sfx(self.audio, "click")
        elif action == "sort":
            self._key(pygame.K_TAB)
        return None

    # ── Update: the song preview ──────────────────────────────────
    def update(self, dt: float):
        super().update(dt)
        self._dt = dt
        self._notif_timer = max(0.0, self._notif_timer - dt)
        song = self.chart()
        self._prev_timer += dt
        if song is not self._prev_song:
            self._prev_song = song
            self._prev_timer = 0.0
            self._rewind_preview()
            if self.audio:
                self.audio.all_notes_off(150)   # stop the previous song's preview
        if self._fx_drag and not pygame.mouse.get_pressed()[0]:
            self._fx_drag = False               # (button released outside the window)
        if not self.audio or not song:
            return
        fx = self._fx()                         # the preview plays with the song's sound
        self.audio.set_song_fx(fx["reverb"] / 100, fx["sustain"])
        if self._prev_timer < self.PREVIEW_DELAY:
            return
        self._prev_t += dt
        while self._prev_note_i < len(song.notes):
            note = song.notes[self._prev_note_i]
            if note.time_sec > self._prev_t:
                break
            self.audio.play_note(note.pitch, min(80, note.velocity), note.duration_sec,
                                 volume_scale=0.45)
            self._prev_note_i += 1
        if song.notes and self._prev_t > song.notes[-1].time_sec + 2.0:
            self._rewind_preview()

    def _rewind_preview(self):
        self._prev_note_i = 0
        self._prev_t = self._prev_song.first_note_sec if self._prev_song else 0.0

    # ── Layout ────────────────────────────────────────────────────
    def _layout(self):
        W, H, s = self.W, self.H, self.s
        m = int(24 * s)
        head_h = int(72 * s)
        foot = ui.footer_rect(W, H, s)
        top, bottom = head_h + int(6 * s), foot.y - int(14 * s)
        list_w = int((W - 3 * m) * 0.57)
        bar_h = max(24, int(34 * s))
        lst = pygame.Rect(m, top + bar_h + int(8 * s), list_w,
                          max(20, bottom - top - bar_h - int(8 * s)))
        det = pygame.Rect(lst.right + m, top, max(20, W - m - lst.right - m), bottom - top)
        card_h, gap = max(36, int(56 * s)), max(4, int(6 * s))
        self.VISIBLE = max(1, (lst.h + gap) // (card_h + gap))
        return m, head_h, pygame.Rect(m, top, list_w, bar_h), lst, det, card_h, gap

    # ── Drawing ───────────────────────────────────────────────────
    def draw(self):
        self.draw_bg()
        s = self.s
        m, head_h, bar, lst, det, card_h, gap = self._layout()
        if self.view:                             # the stage light of the chosen song
            a, b = ui.stage_for(self._fx_key())
            fx.blit_add(self.screen, fx.halo(self.W * 0.8, self.H * 1.1, a, 0.2), (det.x, det.y))
            fx.blit_add(self.screen, fx.halo(self.W * 0.7, self.H * 0.9, b, 0.16), det.bottomright)
        self._hits = []
        self._draw_header(m, head_h)
        self._draw_find(bar)
        if self.view:
            self.selected = max(0, min(self.selected, len(self.view) - 1))
            self.scroll_offset = max(0, min(self.scroll_offset,
                                            max(0, len(self.view) - self.VISIBLE)))
            self._draw_list(lst, card_h, gap)
            self._draw_details(det)
        elif self.query:
            self._draw_note(lst.union(det), "No song matches", f"“{self.query}”",
                            "Press ESC to see the whole list again.")
        else:
            self._draw_note(lst.union(det), "No songs found",
                            "Put .mid files or song folders into the songs folder,",
                            "then press REFRESH (F5).")
        if self.typing:
            items = [("ENTER", "Done"), ("ESC", "Clear" if self.query else "Close"),
                     (("↑", "↓"), "Song")]
        else:
            items = [(("↑", "↓"), "Song"), (("←", "→"), "Level"), ("M", "Mode"), ("H", "Hands"),
                     (("[", "]"), "Speed"), ("F", "Find"), ("TAB", "Sort"), ("ENTER", "Play"),
                     ("ESC", "Back")]
        ui.footer(self.screen, s, items)
        if self._notif_timer > 0:
            self._draw_toast(head_h)

    def _draw_header(self, m, head_h):
        surf, s = self.screen, self.s
        cy = head_h // 2 + int(2 * s)
        tr = ui.draw_text(surf, "SELECT SONG", int(30 * s), NEON_CYAN, (m, cy), bold=True,
                          anchor="midleft", shadow=True)
        n, shown = len(self.entries), len(self.view)
        label = f"{n} SONG{'S' if n != 1 else ''}" if shown == n else f"{shown} OF {n}"
        pr = ui.pill(surf, label, ui.TEXT_MUTED, (tr.right + int(14 * s), cy), s, anchor="midleft")
        px = max(9, int(13 * s))
        bh = max(22, int(34 * s))
        x = self.W - m
        for label, icon, action in (("REFRESH", ui.icon_refresh, "refresh"),
                                    ("SONGS FOLDER", ui.icon_folder, "folder")):
            bw = ui.text_w(label, px, True) + int(px * 1.4) + int(30 * s)
            r = pygame.Rect(x - bw, cy - bh // 2, bw, bh)
            ui.button(surf, r, label, s, NEON_CYAN, hovered=self.hovering(r), px=px, icon=icon)
            self._hits.append((r, action, None))
            x = r.x - int(10 * s)
        on = bool(self.midi and self.midi.selected_port)
        mr = ui.pill(surf, "MIDI CONNECTED" if on else "COMPUTER KEYS",
                     NEON_GREEN if on else NEON_ORANGE, (x - int(6 * s), cy), s,
                     anchor="midright", dot=True)
        self._head_free = (pr.right + int(16 * s), mr.x - int(16 * s))
        pygame.draw.line(surf, ui.EDGE, (m, head_h - 1), (self.W - m, head_h - 1))

    def _draw_find(self, bar):
        """Above the list: the search box, and the button for the sort order."""
        surf, s = self.screen, self.s
        px = max(9, int(14 * s))
        rad = max(4, int(8 * s))
        sw = ui.text_w("SORT: COMPOSER", px, True) + int(28 * s)
        sort = pygame.Rect(bar.right - sw, bar.y, sw, bar.h)
        ui.button(surf, sort, f"SORT: {SORTS[self.sort]}", s, NEON_CYAN,
                  hovered=self.hovering(sort), px=px)
        self._hits.append((sort, "sort", None))
        box = pygame.Rect(bar.x, bar.y, bar.w - sw - int(8 * s), bar.h)
        hot = self.typing or self.hovering(box)
        ui.panel(surf, box, fill=ui.shade(NEON_CYAN, 0.1) if self.typing else ui.PANEL, alpha=225,
                 border=NEON_CYAN if self.typing else ui.EDGE_HI if hot else ui.EDGE, radius=rad)
        self._hits.append((box, "find", None))
        isz = int(14 * s)
        ui.icon_search(surf, pygame.Rect(box.x + int(12 * s), box.centery - isz // 2, isz, isz),
                       NEON_CYAN if hot else ui.TEXT_MUTED)
        x = box.x + int(12 * s) + isz + int(10 * s)
        room = box.right - x - int(34 * s)
        if self.query:
            shown = self.query
            while ui.text_w(shown, px, True) > room:
                shown = shown[1:]
            r = ui.draw_text(surf, shown, px, ui.TEXT, (x, box.centery), bold=True, anchor="midleft")
            x = r.right + 2
            c = pygame.Rect(0, 0, box.h, box.h)
            c.midright = box.midright
            ui.icon_cross(surf, c.inflate(-int(22 * s), -int(22 * s)),
                          ui.TEXT if self.hovering(c) else ui.TEXT_MUTED)
            self._hits.append((c, "clear", None))
        elif not self.typing:
            ui.draw_text(surf, ui.fit("Find a song or composer", px, room), px, ui.TEXT_DIM,
                         (x, box.centery), anchor="midleft")
        if self.typing and self._tick % self.BLINK < self.BLINK * 0.55:
            pygame.draw.line(surf, NEON_CYAN, (x + 1, box.centery - px // 2 - 1),
                             (x + 1, box.centery + px // 2 + 1), 2)

    def _draw_toast(self, head_h):
        s = self.s
        x0, x1 = self._head_free
        w = ui.pill_w(self._notif, s, dot=True)
        if x1 - x0 >= w:
            pos, anchor = ((x0 + x1) // 2, head_h // 2 + int(2 * s)), "center"
        else:
            pos, anchor = (self.W // 2, head_h + int(10 * s)), "midtop"
        ui.pill(self.screen, self._notif, NEON_GREEN, pos, s, anchor=anchor, dot=True)

    def _draw_note(self, area, title, *lines):
        """A message in place of the list."""
        surf, s = self.screen, self.s
        box = pygame.Rect(0, 0, min(area.w, int(660 * s)), int(210 * s))
        box.center = area.center
        ui.panel(surf, box)
        isz = int(30 * s)
        ui.icon_note(surf, pygame.Rect(box.centerx - isz // 2, box.y + int(26 * s), isz, isz),
                     NEON_CYAN)
        ui.draw_text(surf, title, int(24 * s), ui.TEXT, (box.centerx, box.y + int(72 * s)),
                     bold=True, anchor="midtop")
        for i, line in enumerate(lines):
            ui.draw_text(surf, ui.fit(line, int(15 * s), box.w - int(30 * s)), int(15 * s),
                         ui.TEXT_MUTED, (box.centerx, box.y + int((116 + 24 * i) * s)),
                         anchor="midtop")

    # ── The list ──────────────────────────────────────────────────
    def _draw_list(self, lst, card_h, gap):
        surf, s, t = self.screen, self.s, self._tick
        n = len(self.view)
        step = card_h + gap
        rad = max(4, int(10 * s))
        target = lst.y + (self.selected - self.scroll_offset) * step
        if self._hl_y is None:
            self._hl_y = float(target)
        self._hl_y += (target - self._hl_y) * min(1.0, self._dt * 18)
        if abs(target - self._hl_y) < 0.5:
            self._hl_y = float(target)

        cards = []
        for i in range(self.VISIBLE):
            idx = self.scroll_offset + i
            if idx >= n:
                break
            r = pygame.Rect(lst.x, lst.y + i * step, lst.w, card_h)
            cards.append((r, idx))
            self._hits.append((r, "card", idx))

        old_clip = surf.get_clip()
        surf.set_clip(pygame.Rect(lst.x - int(14 * s), lst.y - int(3 * s),
                                  lst.w + int(28 * s), lst.h + int(6 * s)))
        for r, idx in cards:
            hov = idx != self.selected and self.hovering(r)
            ui.panel(surf, r, alpha=175, border=ui.EDGE_HI if hov else ui.EDGE, radius=rad)
        fr = pygame.Rect(lst.x, int(self._hl_y), lst.w, card_h)
        ui.glow(surf, fr, NEON_CYAN, rad, int(10 * s), 0.45 + 0.3 * math.sin(t * 3.2))
        ui.panel(surf, fr, fill=ui.shade(NEON_CYAN, 0.13), alpha=235, border=NEON_CYAN, width=2,
                 radius=rad)
        for r, idx in cards:
            self._draw_card(r, idx)
        surf.set_clip(old_clip)

        if n > self.VISIBLE:          # scrollbar in the gutter between list and details
            track = pygame.Rect(lst.right + int(9 * s), lst.y, max(3, int(4 * s)), lst.h)
            pygame.draw.rect(surf, ui.TRACK, track, border_radius=track.w // 2)
            th = max(int(24 * s), int(track.h * self.VISIBLE / n))
            ty = track.y + int((track.h - th) * self.scroll_offset / max(1, n - self.VISIBLE))
            pygame.draw.rect(surf, ui.EDGE_HI, (track.x, ty, track.w, th),
                             border_radius=track.w // 2)

    def _draw_card(self, r, idx):
        """Cover, title and composer, and a cell per level: how hard it is, and the best grade."""
        surf, s = self.screen, self.s
        entry = self.entries[self.view[idx]]
        sel = idx == self.selected
        level = self.level_of(entry)
        song = entry.get_song(level)

        th = int(r.h * 0.76)
        thumb = pygame.Rect(r.x + int(7 * s), r.centery - th // 2, th, th)
        self._draw_thumb(entry, thumb)

        cw, ch, cg = int(42 * s), int(40 * s), max(2, int(4 * s))
        x0 = r.right - int(9 * s) - 4 * cw - 3 * cg
        npx, gpx = max(9, int(13 * s)), max(8, int(11 * s))
        for j, d in enumerate(DIFFICULTY_ORDER):
            c = pygame.Rect(x0 + j * (cw + cg), r.centery - ch // 2, cw, ch)
            chart = entry.difficulties.get(d)
            col = DIFFICULTY_COLORS[d]
            if not chart:
                continue
            on = d == level
            hov = self.hovering(c)
            if on or hov:
                ui.panel(surf, c, fill=ui.shade(col, 0.2 if on else 0.1), alpha=235,
                         border=col if on and sel else ui.shade(col, 0.55),
                         radius=max(3, int(6 * s)), top_hi=False)
            grade = self.best_grade(chart)
            y = c.centery - (int(7 * s) if grade else 0)
            ui.draw_text(surf, f"{chart.rating:.1f}", npx, col if on or hov else ui.shade(col, 0.7),
                         (c.centerx, y), bold=True, anchor="center")
            gc = (c.centerx, c.centery + int(9 * s))
            if grade == "GODLIKE":
                ui.icon_star(surf, gc, max(4, int(7 * s)), ui.GRADE_COLOR[grade])
            elif grade:
                ui.draw_text(surf, grade, gpx, ui.GRADE_COLOR.get(grade, ui.TEXT), gc, bold=True,
                             anchor="center")
            self._hits.append((c, "cell", (idx, d)))

        tx = thumb.right + int(12 * s)
        tw = x0 - int(12 * s) - tx
        p1, p2 = int(17 * s), int(13 * s)
        h1, h2 = ui.font(p1, True).get_height(), ui.font(p2).get_height()
        y = r.y + (r.h - h1 - h2 - int(2 * s)) // 2
        ui.draw_text(surf, ui.fit(entry.title, p1, tw, True), p1,
                     ui.TEXT if sel else (196, 196, 218), (tx, y), bold=True)
        dur = ui.fmt_time(song.duration_sec - song.first_note_sec) if song else "-"
        sub = f"{entry.author} · {dur}" if entry.author else f"{dur} · {song.note_count:,} notes"
        ui.draw_text(surf, ui.fit(sub, p2, tw), p2, ui.TEXT_MUTED if sel else ui.TEXT_DIM,
                     (tx, y + h1 + int(2 * s)))

    def _cover(self, entry, size):
        """The song's cover picture, or one drawn from its notes and its stage colours."""
        key = (entry.folder, entry.title, size)
        if key in self._cover_cache:
            return self._cover_cache[key]
        img = None
        if entry.folder:
            for name in COVER_NAMES:
                path = os.path.join(entry.folder, name)
                if os.path.exists(path):
                    try:
                        raw = pygame.image.load(path)
                        raw = raw.convert_alpha() if raw.get_alpha() is not None else raw.convert()
                        w, h = raw.get_size()
                        side = min(w, h)
                        raw = raw.subsurface(((w - side) // 2, (h - side) // 2, side, side))
                        img = pygame.transform.smoothscale(raw, (size, size))
                    except Exception:
                        img = None
                    break
        img = img or self._drawn_cover(entry, size)
        if len(self._cover_cache) > 200:
            self._cover_cache.clear()
        img = self._cover_cache[key] = ui.rounded(img, max(3, size // 10))
        return img

    def _drawn_cover(self, entry, size):
        song = entry.get_song()
        a, b = ui.stage_for(song.title if song else entry.title)
        big = 4 * 48                                  # drawn large, then scaled down smoothly
        img = pygame.Surface((big, big))
        for y in range(big):
            pygame.draw.line(img, ui.mix(ui.shade(a, 0.42), ui.shade(b, 0.2), y / big), (0, y), (big, y))
        if song and song.notes:
            t0 = song.first_note_sec
            notes = [n for n in song.notes[:160] if n.time_sec - t0 < 9.0]
            lo, hi = min(n.pitch for n in notes), max(n.pitch for n in notes)
            span = max(16, hi - lo)
            for n in notes:
                x = int((n.time_sec - t0) / 9.0 * big)
                y = int(big * 0.88 - (n.pitch - lo) / span * big * 0.76)
                w = max(7, int(min(n.duration_sec, 1.6) / 9.0 * big))
                c = ui.mix(b if n.hand == LEFT else a, (255, 255, 255), 0.45)
                pygame.draw.rect(img, c, (x, y, w, 7), border_radius=3)
        return pygame.transform.smoothscale(img, (size, size))

    def _draw_thumb(self, entry, rect):
        self.screen.blit(self._cover(entry, rect.w), rect)
        pygame.draw.rect(self.screen, ui.EDGE_HI, rect, 1, border_radius=max(3, rect.w // 10))

    # ── The chosen song ───────────────────────────────────────────
    def _roll_img(self, song, w, h):
        """The whole song as a tiny piano roll (cached per song and size)."""
        key = (id(song), w, h)
        img = self._roll_cache.get(key)
        if img is None:
            img = pygame.Surface((max(1, w), max(1, h)), pygame.SRCALPHA)
            t0 = song.first_note_sec
            dur = max(0.1, song.duration_sec - t0)
            lo, hi = song.min_pitch, song.max_pitch
            span = max(12, hi - lo)
            lo = (lo + hi) / 2 - span / 2
            nh = max(2, min(4, h // 14))
            colors = {RIGHT: ui.shade(ui.HAND_TINT[RIGHT], 0.9), LEFT: ui.shade(ui.HAND_TINT[LEFT], 0.9)}
            for n in song.notes:
                x = int((n.time_sec - t0) / dur * (w - 1))
                nw = max(1, int(n.duration_sec / dur * w))
                y = int((1 - (n.pitch - lo) / span) * (h - nh))
                img.fill(colors[n.hand], (x, y, nw, nh))
            if len(self._roll_cache) > 24:
                self._roll_cache.clear()
            self._roll_cache[key] = img
        return img

    def _draw_roll(self, song, r):
        surf, s = self.screen, self.s
        ui.panel(surf, r, fill=(6, 6, 16), alpha=235, radius=max(3, int(6 * s)), top_hi=False)
        if not song or not song.notes:
            return
        inner = r.inflate(-int(12 * s), -int(10 * s))
        surf.blit(self._roll_img(song, inner.w, inner.h), inner)
        if self._prev_song is song and self._prev_timer >= self.PREVIEW_DELAY:
            t0 = song.first_note_sec
            f = (self._prev_t - t0) / max(0.1, song.duration_sec - t0)
            x = inner.x + int(max(0.0, min(1.0, f)) * inner.w)
            pygame.draw.line(surf, ui.TEXT, (x, r.y + 3), (x, r.bottom - 4), 2)

    def _facts(self, entry, song):
        """The lines under the title: [(text, colour)]."""
        if not song:
            return []
        lines = [(f"♪ {song.bpm:.0f} BPM · {ui.fmt_time(song.duration_sec - song.first_note_sec)} · "
                  f"{song.note_count:,} notes", (196, 160, 255)),
                 (f"Keys {ui.note_name(song.min_pitch)} – {ui.note_name(song.max_pitch)}"
                  + (" · level arranged by KeyFall" if song.made else ""), ui.TEXT_DIM)]
        if entry.credit:
            lines.append((f"MIDI: {entry.credit}", ui.TEXT_DIM))
        return lines

    def _fit_details(self, det, entry, song):
        """Sizes for the details column: the natural ones when there is room, otherwise the
        cover, roll, gaps and PLAY button shrink just enough to fit (and in a very short
        window the roll goes)."""
        s = self.s
        key = (det.size, s, entry.title, entry.author, id(song))
        if self._fit[0] == key:
            return self._fit[1]
        pad = int(18 * s)
        sec_h = ui.font(max(9, int(13 * s)), True).get_height()
        seg_h, head_gap = max(20, int(32 * s)), int(8 * s)
        desc_h = ui.font(int(13 * s)).get_height()
        pb_h = ui.font(max(9, int(13 * s)), True).get_height() + max(3, int(5 * s))

        def text_h(cover):
            tw = det.w - 2 * pad - cover - int(16 * s)
            h = (len(ui.wrap(entry.title, int(22 * s), tw, True, 2))
                 * ui.font(int(22 * s), True).get_height() + int(8 * s))
            if entry.author:
                h += int(2 * s) + ui.font(int(15 * s)).get_height()
            n = len(self._facts(entry, song))
            return h + n * ui.font(int(13 * s)).get_height() + max(0, n - 1) * int(3 * s)

        def lerp(a, b, f):
            return int(round((a + (b - a) * f) * s))

        for roll in (True, False):
            for i in range(11):
                f = i / 10
                z = {"cover": lerp(120, 84, f), "cover_gap": lerp(14, 10, f),
                     "roll": lerp(46, 30, f) if roll else 0, "gap": lerp(16, 11, f),
                     "desc_gap": lerp(14, 10, f), "play": max(30, lerp(50, 42, f))}
                z["head"] = max(z["cover"], text_h(z["cover"]))
                total = (2 * pad + z["head"] + z["cover_gap"]
                         + (z["roll"] + z["gap"] if roll else 0)
                         + 3 * (sec_h + head_gap + seg_h + z["gap"])    # level, speed, sound
                         + sec_h + head_gap + seg_h + int(6 * s) + desc_h + z["desc_gap"]  # mode
                         + sec_h + head_gap + pb_h + int(10 * s) + z["play"])
                if total <= det.h:
                    self._fit = (key, z)
                    return z
        self._fit = (key, z)
        return z

    def _draw_cells(self, rect, cells, action, gap, px):
        """A segmented control: cells = [(label, colour, selected, argument)]."""
        surf, s = self.screen, self.s
        for r, (label, col, on, arg) in zip(ui.split_row(rect, len(cells), gap), cells):
            ui.segment(surf, r, label, col, s, selected=on, hovered=self.hovering(r), px=px)
            self._hits.append((r, action, arg))

    def _draw_details(self, det):
        surf, s, t = self.screen, self.s, self._tick
        ui.panel(surf, det, alpha=200)
        entry = self.entry
        level = self.level_of(entry)
        song = entry.get_song(level)
        z = self._fit_details(det, entry, song)
        pad = int(18 * s)
        x, y, w = det.x + pad, det.y + pad, det.w - 2 * pad

        # cover, title, facts
        cover = pygame.Rect(x, y, z["cover"], z["cover"])
        self._draw_thumb(entry, cover)
        tx = cover.right + int(16 * s)
        tw = det.right - pad - tx
        ty = cover.y - int(2 * s)
        for line in ui.wrap(entry.title, int(22 * s), tw, True, 2):
            ty = ui.draw_text(surf, line, int(22 * s), ui.TEXT, (tx, ty), bold=True).bottom
        if entry.author:
            by = f"{entry.author} · {entry.work}" if entry.work else entry.author
            ty = ui.draw_text(surf, ui.fit(by, int(15 * s), tw), int(15 * s),
                              ui.TEXT_MUTED, (tx, ty + int(2 * s))).bottom
        ty += int(8 * s)
        for line, col in self._facts(entry, song):
            ty = ui.draw_text(surf, ui.fit(line, int(13 * s), tw), int(13 * s), col,
                              (tx, ty)).bottom + int(3 * s)

        y += z["head"] + z["cover_gap"]
        if z["roll"]:
            roll = pygame.Rect(x, y, w, z["roll"])
            self._draw_roll(song, roll)
            y = roll.bottom + z["gap"]

        seg_h = max(20, int(32 * s))
        px = max(9, int(13 * s))
        gap = max(3, int(6 * s))
        head_gap = int(8 * s)
        col_gap = int(16 * s)

        y += ui.section(surf, "LEVEL", x, y, w, s, right="← →") + head_gap
        have = entry.available_difficulties
        self._draw_cells((x, y, w, seg_h), [
            (f"{d} {entry.difficulties[d].rating:.1f}", DIFFICULTY_COLORS[d], d == level, d)
            for d in have], "diff", gap, px)
        y += seg_h + z["gap"]

        y += ui.section(surf, "MODE", x, y, w, s, right="M") + head_gap
        self._draw_cells((x, y, w, seg_h), [
            (ui.mode_name(m), ui.mode_color(m), m == self.mode, m) for m in ui.MODES], "mode", gap, px)
        y += seg_h + int(6 * s)
        y = ui.draw_text(surf, ui.fit(ui.MODE_DESC.get(self.mode, ""), px, w), px, ui.TEXT_MUTED,
                         (x, y)).bottom + z["desc_gap"]

        # Which hands you play (the game plays the other one), and how fast
        hw = int((w - col_gap) * 0.46)
        sx, sw = x + hw + col_gap, w - hw - col_gap
        h = ui.section(surf, "HANDS", x, y, hw, s, right="H")
        ui.section(surf, "SPEED", sx, y, sw, s, right="[ ]")
        y += h + head_gap
        self._draw_cells((x, y, hw, seg_h), [
            (HAND_LABEL[p], NEON_CYAN if p is None else ui.HAND_TINT[p], p == self.player, p)
            for p in ui.HANDS], "player", gap, px)
        self._draw_cells((sx, y, sw, seg_h), [
            (f"{int(sp * 100)}%", NEON_CYAN, i == self._speed_idx, i)
            for i, sp in enumerate(self._speeds)], "speed", gap, px)
        y += seg_h + z["gap"]

        # The song's sound (saved per song): REVERB slider, SUSTAIN pedal held for the song
        fx = self._fx()
        rw = int((w - col_gap) * 0.6)
        sx, sw = x + rw + col_gap, w - rw - col_gap
        note = self._reverb_note()
        h = ui.section(surf, "REVERB", x, y, rw, s, right=note or "- +")
        ui.section(surf, "SUSTAIN", sx, y, sw, s, right="P")
        y += h + head_gap
        box = pygame.Rect(x, y, rw, seg_h)
        self._draw_reverb(box, fx["reverb"], note is None)
        self._hits.append((box, "reverb", None))
        self._draw_cells((sx, y, sw, seg_h), [
            ("ON" if on else "OFF", NEON_YELLOW if on else ui.TEXT_MUTED, fx["sustain"] == on, on)
            for on in (False, True)], "sustain", gap, px)
        y += seg_h + z["gap"]

        y += ui.section(surf, "PERSONAL BEST", x, y, w, s) + head_gap
        self._draw_pb(song, x, y, w)

        play = pygame.Rect(x, det.bottom - pad - z["play"], w, z["play"])
        ui.button(surf, play, {MODE_TESTING: "WATCH", MODE_HARD: "PERFORM"}.get(self.mode, "LEARN"),
                  s, NEON_GREEN, selected=True, hovered=self.hovering(play), t=t, px=int(22 * s),
                  icon=ui.icon_play)
        self._hits.append((play, "play", None))

    def _draw_reverb(self, box, value, live):
        """REVERB: a slider with its value at the right end. When the instrument in use has no
        reverb it is drawn dimmed, but it can still be set (it is saved with the song)."""
        surf, s = self.screen, self.s
        col = NEON_PURPLE if live else ui.TEXT_DIM
        hot = self._fx_drag or self.hovering(box)
        rad = max(4, int(7 * s))
        if hot:
            ui.panel(surf, box, fill=ui.shade(col, 0.1), alpha=230,
                     border=ui.mix(col, ui.EDGE, 0.4), radius=rad)
        else:
            ui.panel(surf, box, alpha=200, border=ui.EDGE, radius=rad)
        px = max(9, int(13 * s))
        inset = int(12 * s)
        ui.draw_text(surf, f"{value}%", px, ui.TEXT if live else ui.TEXT_DIM,
                     (box.right - inset, box.centery), bold=True, anchor="midright")
        kr = max(5, int(9 * s))
        th = max(4, int(6 * s))
        x0 = box.x + inset + kr
        x1 = box.right - inset - ui.text_w("100%", px, True) - inset - kr
        track = pygame.Rect(x0, box.centery - th // 2, max(1, x1 - x0), th)
        self._reverb_box, self._reverb_track = box, track
        ui.bar(surf, track, value / 100, ui.shade(col, 0.75))
        kx, ky = track.x + int(track.w * value / 100), track.centery
        if hot and live:
            ui.glow(surf, (kx - kr, ky - kr, 2 * kr, 2 * kr), col, radius=kr,
                    spread=max(4, int(7 * s)), strength=0.9 if self._fx_drag else 0.55)
        pygame.draw.circle(surf, col, (kx, ky), kr)
        pygame.draw.circle(surf, (10, 10, 22), (kx, ky), max(2, int(kr * 0.42)))

    def _draw_pb(self, song, x, y, w):
        surf, s = self.screen, self.s
        px = max(9, int(14 * s))
        if self.mode == MODE_TESTING:
            ui.draw_text(surf, ui.fit("Watching is not scored", px, w), px, ui.TEXT_DIM, (x, y))
            return
        pb = (self.pb_lookup(song, self.mode, self.speed, self.player)
              if self.pb_lookup and song else None)
        if pb:
            g = pb.get("grade", "-")
            pr = ui.pill(surf, g, ui.GRADE_COLOR.get(g, ui.TEXT_MUTED), (x, y), s,
                         px=max(9, int(13 * s)), filled=True)
            txt = f"{pb.get('score', 0):,} pts · {pb.get('accuracy', 0):.1f}% accuracy"
            ui.draw_text(surf, ui.fit(txt, px, w - pr.w - int(10 * s)), px, ui.TEXT,
                         (pr.right + int(10 * s), pr.centery), anchor="midleft")
        else:
            ui.draw_text(surf, ui.fit("Not played like this yet", px, w), px, ui.TEXT_DIM, (x, y))

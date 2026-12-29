"""
KeyFall - Song Library
Folder-based song organisation with difficulty levels.

Expected structure:
  songs/
    Song Title/
      easy.mid  medium.mid  hard.mid  extreme.mid     (any of them, one is enough)
      cover.png          (optional)
      info.txt           (optional: title, author, work, credit, source, licence)
    Another Song/
      medium/anything.mid                             (a folder per level works too)
    Third Song/
      whatever.mid                                    (one unnamed file)

A song always gets all four levels: game.arranger makes the ones that have no file. When there
is a single file and nothing says how hard it is, it takes the level that fits its notes.

Parsed songs and made levels are cached (see game.song_cache) for as long as the file's size and
modification time stay the same, so the work is not done on every launch and every Refresh.
"""

import os
import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from game import arranger
from game.constants import BASE_DIR, SONGS_DIR
from game.midi_handler import (PARSER_VERSION, MidiNote, MidiParser, SongData, create_demo_song)
from game.song_cache import SongCache

CACHE_DIR = os.path.join(BASE_DIR, "cache")

DIFFICULTY_FILES = {
    "EASY":    ["easy.mid",    "easy.midi"],
    "MEDIUM":  ["medium.mid",  "medium.midi", "normal.mid", "normal.midi"],
    "HARD":    ["hard.mid",    "hard.midi",   "expert.mid", "expert.midi"],
    "EXTREME": ["extreme.mid", "extreme.midi", "insane.mid", "insane.midi"],
}

DIFFICULTY_ORDER = ["EASY", "MEDIUM", "HARD", "EXTREME"]

DIFFICULTY_COLORS = {
    "EASY":    (0,  255, 120),   # bright lime green
    "MEDIUM":  (255, 220, 0),    # bright yellow
    "HARD":    (255,  40, 40),   # bright red
    "EXTREME": (220,  0, 255),   # bright purple/magenta
}

MIDI_EXT = (".mid", ".midi")


@dataclass
class SongEntry:
    """A song with its difficulty levels."""
    title: str                           # shown in the menus (info.txt, or the folder's name)
    folder: str                          # absolute path to the folder ("" for flat files)
    difficulties: Dict[str, SongData]    # level -> chart
    author: str = ""                     # the composer
    work: str = ""                       # its opus or catalogue number
    credit: str = ""                     # who made the MIDI file

    def __post_init__(self):
        for diff, song in self.difficulties.items():
            song.difficulty = diff       # lets results/leaderboards tell charts apart
            song.name, song.composer = self.title, self.author

    @property
    def available_difficulties(self) -> List[str]:
        return [d for d in DIFFICULTY_ORDER if d in self.difficulties]

    def get_song(self, difficulty: str = None) -> Optional[SongData]:
        """The chart for a level, or the easiest one there is."""
        if difficulty in self.difficulties:
            return self.difficulties[difficulty]
        return next((self.difficulties[d] for d in self.available_difficulties), None)


# ── Cache ─────────────────────────────────────────────────────────
FACTS = ("bpm", "meter", "rating", "fits", "made", "note_count", "first_note_sec",
         "duration_sec", "min_pitch", "max_pitch")
_cache: Optional[SongCache] = None


def _open_cache() -> SongCache:
    global _cache
    path = os.path.join(CACHE_DIR, "songs.db")
    if _cache is None or _cache.path != path:
        close_cache()
        _cache = SongCache(path)
        _remove_old_cache()
    return _cache


def close_cache():
    global _cache
    if _cache is not None:
        _cache.close()
        _cache = None


def _remove_old_cache():
    """Up to version 1.3 there was a .json file per chart in cache/songs/."""
    old = os.path.join(CACHE_DIR, "songs")
    try:
        for name in os.listdir(old):
            if re.fullmatch(r"[0-9a-f]{16}.*\.json(\.tmp)?", name):
                os.remove(os.path.join(old, name))
        os.rmdir(old)
    except OSError:
        pass                                     # (there is none, or something else is in it)


class CachedSong(SongData):
    """A chart from the cache. Its notes and beat lines are read when something first asks for
    them: starting the game would take seconds if it read every note of every song."""

    def __init__(self, path: str, facts: dict, read: Callable[[], tuple]):
        super().__init__(title=os.path.splitext(os.path.basename(path))[0], filename=path,
                         **{k: facts[k] for k in FACTS})
        self.meter = tuple(self.meter)
        self._read = read
        del self.notes, self.grid

    def __getattr__(self, name):                 # (only called for what isn't there yet)
        if name not in ("notes", "grid") or "_read" not in self.__dict__:
            raise AttributeError(name)
        self.notes, self.grid = self._read()
        return self.__dict__[name]


def _cached(path: str, tag: str, key: str, build: Callable[[], Optional[SongData]]):
    """The chart stored for this file (and tag), or what build() makes, which is then stored."""
    cache = _open_cache()
    name = os.path.abspath(path).lower() + tag

    def read():
        data = cache.notes(name, key)
        if data:
            return [MidiNote(*row) for row in data["notes"]], [tuple(g) for g in data["grid"]]
        song = build()                           # (someone deleted the cache)
        return (song.notes, song.grid) if song else ([], [])

    facts = cache.facts(name, key)
    if facts and all(k in facts for k in FACTS):
        return CachedSong(path, facts, read)
    song = build()
    if song and song.notes:
        cache.store(name, key, {k: getattr(song, k) for k in FACTS}, {
            "grid": [[round(t, 4), int(bar)] for t, bar in song.grid],
            "notes": [[n.pitch, round(n.time_sec, 5), round(n.duration_sec, 5), n.velocity,
                       n.track, n.hand, round(n.beat, 4)] for n in song.notes]})
    return song


def _file_key(path: str) -> str:
    """Changes when the file does, or when the game would read or arrange it differently."""
    st = os.stat(path)
    return f"{PARSER_VERSION} {arranger.ARRANGER_VERSION} {st.st_size} {st.st_mtime_ns}"


def load_song(path: str) -> Optional[SongData]:
    """Parse a MIDI file, reusing the cached result while the file is unchanged."""
    def build():
        song = MidiParser.parse(path)
        if song:
            arranger.judge(song)
        return song
    try:
        return _cached(path, "", _file_key(path), build)
    except OSError:
        return None


def _make_level(source: SongData, level: str) -> Optional[SongData]:
    """A level arranged from another chart (cached with that chart's file)."""
    path = source.filename
    if not os.path.isfile(path):                 # the built-in demo song
        return arranger.make_level(source, level)
    return _cached(path, "|" + level.lower(), f"{_file_key(path)} {source.difficulty}",
                   lambda: arranger.make_level(source, level))


# ── Song folders ──────────────────────────────────────────────────
def _parse_info(folder: str) -> Dict[str, str]:
    """Parse optional info.txt in song folder."""
    result = {}
    try:
        with open(os.path.join(folder, "info.txt"), "r", encoding="utf-8-sig",
                  errors="replace") as f:
            for line in f:
                key, colon, val = line.strip().partition(":")
                if colon:
                    result[key.strip().lower()] = val.strip()
    except OSError:
        pass
    return result


def _midis(folder: str) -> List[str]:
    try:
        return [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                if f.lower().endswith(MIDI_EXT)]
    except OSError:
        return []


def _find_charts(folder: str) -> Dict[str, SongData]:
    """The charts a song folder has files for: easy.mid ... extreme.mid, or a file in a folder
    called easy ... extreme. Otherwise its first MIDI file, as MEDIUM."""
    charts: Dict[str, SongData] = {}
    for diff, names in DIFFICULTY_FILES.items():
        paths = [os.path.join(folder, n) for n in names] + _midis(os.path.join(folder, diff.lower()))
        for path in paths:
            song = load_song(path) if os.path.isfile(path) else None
            if song and song.note_count:
                charts[diff] = song
                break
    if not charts:
        for path in _midis(folder):
            song = load_song(path)
            if song and song.note_count:
                charts["MEDIUM"] = song
                break
    return charts


def make_entry(title: str, folder: str, charts: Dict[str, SongData], key: str,
               author: str = "", work: str = "", credit: str = "") -> SongEntry:
    """A song entry with every level: missing ones are arranged from the charts there are."""
    for diff, song in charts.items():
        song.title = key                          # scores and options belong to the folder
        song.chart = diff
        song.difficulty = diff
    if list(charts) == ["MEDIUM"]:                # one file: MEDIUM is only a guess
        song = charts["MEDIUM"]
        song.difficulty = song.fits
        charts = {song.difficulty: song}
    charts = arranger.fill_levels(charts, _make_level)
    for diff, song in charts.items():
        if song.made:
            song.title, song.chart = key, f"{diff} arranged"
    return SongEntry(title=title, folder=folder, difficulties=charts, author=author, work=work,
                     credit=credit)


def scan_songs_library(progress: Optional[Callable[[int, int, str], None]] = None) -> List[SongEntry]:
    """
    Scan the songs/ directory and return SongEntry list.
    Supports both flat .mid files and subfolder-based organisation.
    progress(done, total, name) is called before each item (e.g. to draw a loading screen).
    """
    entries: List[SongEntry] = []
    os.makedirs(SONGS_DIR, exist_ok=True)
    items = [i for i in sorted(os.listdir(SONGS_DIR)) if not i.startswith("_")]  # skip system folders

    for n_done, item in enumerate(items):
        if progress:
            progress(n_done, len(items), item)
        path = os.path.join(SONGS_DIR, item)
        if os.path.isdir(path):
            charts = _find_charts(path)
            if charts:
                info = _parse_info(path)
                entries.append(make_entry(info.get("title") or item, path, charts, item,
                                          info.get("author") or info.get("composer") or "",
                                          info.get("work") or "", info.get("credit") or ""))
        elif item.lower().endswith(MIDI_EXT):     # a flat file (the organizer moves these)
            song = load_song(path)
            if song and song.note_count:
                name = os.path.splitext(item)[0]
                entries.append(make_entry(name, "", {"MEDIUM": song}, name))

    _open_cache().tidy()

    if not entries:
        demo = create_demo_song()
        arranger.judge(demo)
        entries.append(make_entry(demo.title, "", {"MEDIUM": demo}, demo.title))
    return entries

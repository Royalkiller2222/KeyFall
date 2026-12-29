"""
KeyFall - MIDI Handler
Parses MIDI files and handles live piano input
"""

import bisect
import ctypes
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional, Callable

from game.beats import find_beats
from game.constants import LEFT, RIGHT
from game.dynamics import shape
from game.hands import assign_hands
from game.midi_file import read_midi

try:
    import mido
    MIDO_AVAILABLE = True
except ImportError:
    mido = None
    MIDO_AVAILABLE = False
    print("[MIDI] mido not installed - MIDI keyboards disabled")

# Automated/headless runs (self-test, CI) must not grab the player's MIDI devices
if os.environ.get("KEYFALL_NO_MIDI") == "1":
    MIDO_AVAILABLE = False


@dataclass(slots=True)
class MidiNote:
    """A single note event parsed from a MIDI file."""
    pitch: int          # MIDI pitch (21-108 for piano)
    time_sec: float     # when note starts (seconds from song start)
    duration_sec: float # how long note is held
    velocity: int       # 0-127
    track: int = 0      # the part (track + channel) it comes from
    hand: int = RIGHT   # RIGHT or LEFT, see game.hands
    beat: float = 0.0   # where it starts, in quarter notes from the start of the file


@dataclass(eq=False)
class SongData:
    """Parsed song ready for gameplay."""
    title: str               # the song's key: its folder name (scores and options use it)
    filename: str
    notes: List[MidiNote] = field(default_factory=list)
    bpm: float = 120.0
    note_count: int = 0      # these five come from measure()
    first_note_sec: float = 0.0
    duration_sec: float = 0.0
    min_pitch: int = 60
    max_pitch: int = 72
    difficulty: str = ""     # EASY / MEDIUM / HARD / EXTREME, set by the song library
    grid: List[tuple] = field(default_factory=list)   # (seconds, starts a bar) for every beat;
                                                      # empty when the notes don't follow it
    meter: tuple = (4, 4)
    name: str = ""           # what the menus call it (info.txt), "" = title
    composer: str = ""
    rating: float = 0.0      # how hard it is, 1..10, and the level that would be: both from
    fits: str = ""           # game.arranger.judge()
    made: bool = False       # True: the game arranged this level from another one
    chart: str = ""          # the chart's name in the leaderboard, "" = difficulty

    @property
    def display_name(self) -> str:
        return self.name or self.title

    def measure(self):
        """Counts the notes, and finds the song's length and range."""
        self.note_count = len(self.notes)
        if self.notes:
            self.first_note_sec = self.notes[0].time_sec
            self.duration_sec = max(n.time_sec + n.duration_sec for n in self.notes)
            self.min_pitch = min(n.pitch for n in self.notes)
            self.max_pitch = max(n.pitch for n in self.notes)


PIANO_LOW, PIANO_HIGH = 21, 108   # notes outside an 88-key piano are skipped
MERGE_WINDOW_SEC = 0.03           # the same key struck twice this close together = one press
MIN_NOTE_SEC = 0.05
PARSER_VERSION = 6                # bump when parsing changes (invalidates the song cache)


def _typical_bpm(mid, ticks, tempos) -> float:
    """The tempo most of the song is played at (expressive files change it all the time)."""
    if len(ticks) < 3 or not mid.notes:
        return 60e6 / tempos[0]
    spans = [(tempo, end - tick) for tick, tempo, end in
             zip(ticks, tempos, ticks[1:] + [max(ticks[-1], max(n[2] for n in mid.notes))])]
    spans.sort()
    half = sum(n for _, n in spans) / 2
    for tempo, n in spans:
        half -= n
        if half <= 0:
            return 60e6 / tempo
    return 60e6 / tempos[0]


class MidiParser:
    """Parses MIDI files into SongData."""

    @staticmethod
    def parse(filepath: str) -> Optional[SongData]:
        if not os.path.exists(filepath):
            print(f"[MIDI] File not found: {filepath}")
            return None

        try:
            mid = read_midi(filepath)
            title = os.path.splitext(os.path.basename(filepath))[0]
            song = SongData(title=title, filename=filepath)
            tpb = mid.ticks_per_beat

            # Tempo map (the changes of every track)
            seg_ticks, seg_secs, seg_tempos = [0], [0.0], [500000]   # default 120 BPM
            for tick, tempo in mid.tempos:
                if tick == seg_ticks[-1]:
                    seg_tempos[-1] = tempo
                    continue
                seg_secs.append(seg_secs[-1] + (tick - seg_ticks[-1]) * seg_tempos[-1] / (tpb * 1e6))
                seg_ticks.append(tick)
                seg_tempos.append(tempo)
            song.bpm = _typical_bpm(mid, seg_ticks, seg_tempos)

            def ticks_to_sec(tick):
                k = bisect.bisect_right(seg_ticks, tick) - 1
                return seg_secs[k] + (tick - seg_ticks[k]) * seg_tempos[k] / (tpb * 1e6)

            struck = {}  # (pitch, start_tick) -> [end_tick, velocity, part]
            parts = {}   # (track, channel) -> part index
            for pitch, start, end, vel, track, chan in mid.notes:
                if chan == 9 or not PIANO_LOW <= pitch <= PIANO_HIGH:
                    continue              # MIDI channel 10 is percussion, not piano
                part = parts.setdefault((track, chan), len(parts))
                old = struck.get((pitch, start))
                if old is None:
                    struck[(pitch, start)] = [end, vel, part]
                else:                     # (one song came with 50 copies of every note)
                    old[0], old[1] = max(old[0], end), max(old[1], vel)

            # One key can only sound once at a time: merge doubled parts (same key within
            # 30 ms) and let a re-strike end the previous note.
            by_pitch = {}
            for (pitch, start), (end, vel, part) in struck.items():
                by_pitch.setdefault(pitch, []).append(
                    [ticks_to_sec(start), ticks_to_sec(end), vel, part, start / tpb])
            notes = []
            for pitch, spans in by_pitch.items():
                spans.sort()
                merged = []
                for s, e, vel, part, beat in spans:
                    if merged and s - merged[-1][0] < MERGE_WINDOW_SEC:
                        merged[-1][1] = max(merged[-1][1], e)
                        merged[-1][2] = max(merged[-1][2], vel)
                        continue
                    if merged and merged[-1][1] > s:
                        merged[-1][1] = s
                    merged.append([s, e, vel, part, beat])
                notes.extend(MidiNote(pitch=pitch, time_sec=s, duration_sec=max(MIN_NOTE_SEC, e - s),
                                      velocity=vel, track=part, beat=beat)
                             for s, e, vel, part, beat in merged)

            # Sort by time
            notes.sort(key=lambda n: (n.time_sec, n.pitch))
            song.notes = notes
            song.measure()
            assign_hands(notes, {i: mid.names.get(trk, "") for (trk, _), i in parts.items()})

            # The beats, for the lines that travel down the highway
            if mid.meters:
                song.meter = mid.meters[0][1:]
            if notes:
                last = max(end for end, _, _ in struck.values())
                song.grid = [(ticks_to_sec(pos * tpb), bar) for pos, bar in find_beats(
                    notes, [(tick / tpb, num, den) for tick, num, den in mid.meters], last / tpb)]
            shape(notes, song.grid)

            print(f"[MIDI] Parsed '{title}': {len(notes)} notes, {song.duration_sec:.1f}s, {song.bpm:.1f} BPM")
            return song

        except Exception as e:
            print(f"[MIDI] Parse error: {e}")
            return None


def _input_count() -> Optional[int]:
    """How many MIDI inputs Windows has, without listing them. None if it can't be asked."""
    try:
        return ctypes.windll.winmm.midiInGetNumDevs()
    except (AttributeError, OSError):
        return None


class MidiInputHandler:
    """
    Handles live MIDI input from a connected piano.

    Messages arrive on the MIDI backend's thread (no polling). Each one is timestamped there
    and queued for the game loop, which drains it on the main thread with poll() - so game
    state is only ever touched by one thread. on_live(kind, a, b) is also called right away
    on the MIDI thread, so the note can sound without waiting for the next frame.
    Event kinds: ("on", pitch, velocity), ("off", pitch, 0), ("sustain", is_down, value).
    """

    RETRY_SEC = 20.0        # a keyboard that can't be opened (in use elsewhere) is tried again
    NOT_A_PIANO = ("loopmidi", "through", "virtual", "microsoft", "iac driver", "loopbe")

    def __init__(self, wanted: str = ""):
        self.wanted = wanted                   # the keyboard to use, "" = the first real one
        self.available_ports = []
        self.selected_port = None
        self.port = None
        self._port_lock = threading.RLock()    # held to connect or disconnect
        self._look: Optional[threading.Event] = None     # wakes _watcher
        self._count = None                     # MIDI inputs there were when it last looked
        self._retry = 0.0                      # when a keyboard that can't be opened is tried again
        self._news = queue.SimpleQueue()       # what watch() reports next
        self.events = queue.SimpleQueue()      # (perf_counter time, kind, a, b)
        self.on_live: Optional[Callable] = None
        self._pressed_keys = set()             # keys held down (updated by poll())

        self.refresh_ports()

    def refresh_ports(self):
        """Refresh the list of MIDI input ports."""
        if not MIDO_AVAILABLE:
            return
        try:
            self.available_ports = mido.get_input_names()
            if self.available_ports:
                print(f"[MIDI] {len(self.available_ports)} port(s): {self.available_ports}")
        except Exception as e:
            print(f"[MIDI] Could not list MIDI inputs: {e}")
            self.available_ports = []

    @staticmethod
    def plain(port: str) -> str:
        """A port's name without the running number Windows puts at its end."""
        return (port or "").rstrip("0123456789 ")

    def pick(self, ports: List[str]) -> Optional[str]:
        """The port to use: the wanted one, else the first that isn't a software cable."""
        for p in ports:
            if self.wanted and self.plain(p) == self.plain(self.wanted):
                return p
        real = [p for p in ports if not any(w in p.lower() for w in self.NOT_A_PIANO)]
        return (real or ports or [None])[0]

    def connect(self) -> bool:
        """Connect to a MIDI input port (rtmidi, falling back to pygame's MIDI backend)."""
        if not MIDO_AVAILABLE:
            return False
        with self._port_lock:
            self.disconnect()
            self._retry = time.perf_counter() + self.RETRY_SEC
            for backend in (mido, mido.Backend("mido.backends.pygame")):
                try:
                    ports = backend.get_input_names()
                    if backend is mido:
                        self.available_ports = ports
                    target = self.pick(ports)
                    if target is None:
                        return False
                    self._open(backend, target)
                    print(f"[MIDI Input] Connected: {target}")
                    return True
                except Exception as e:
                    print(f"[MIDI Input] {'rtmidi' if backend is mido else 'pygame'} failed: {e}")
            return False

    def watch(self) -> Optional[str]:
        """Call this every couple of seconds. "found": a keyboard was plugged in (or the wanted
        one came back) and is now connected; "lost": the one in use is gone.
        Listing the ports can take longer than a frame, so a thread does that and acts on it;
        what it found is reported by the call after that."""
        if not MIDO_AVAILABLE:
            return None
        if self._look is None:
            self._look = threading.Event()
            threading.Thread(target=self._watcher, daemon=True).start()
        self._look.set()
        try:
            return self._news.get_nowait()
        except queue.Empty:
            return None

    def _watcher(self):
        while True:
            self._look.wait()
            self._look.clear()
            try:
                news = self._look_around()
            except Exception as e:
                print(f"[MIDI Input] Could not look for keyboards: {e}")
                continue
            if news:
                self._news.put(news)

    def _look_around(self) -> Optional[str]:
        count = _input_count()
        if count is not None and count == self._count and (
                self.selected_port or not count or time.perf_counter() < self._retry):
            return None
        with self._port_lock:
            self._count = count
            ports = self.available_ports = mido.get_input_names()
            names = [self.plain(p) for p in ports]
            using, wanted = self.plain(self.selected_port), self.plain(self.wanted)
            if using and using not in names:
                print(f"[MIDI Input] Disconnected: {self.selected_port}")
                self.disconnect()
                self._count = None               # (look again at once: another may be there)
                return "lost"
            if using and (not wanted or using == wanted or wanted not in names):
                return None
            return "found" if ports and self.connect() else None

    def _open(self, backend, target: str):
        try:
            self.port = backend.open_input(target, callback=self._on_message)
        except ValueError:
            # Backend without callback support (pygame): poll it on a small thread instead
            self.port = backend.open_input(target)
            threading.Thread(target=self._poll_port, args=(self.port,), daemon=True).start()
        self.selected_port = target

    def _poll_port(self, port):
        while self.port is port:
            try:
                for msg in port.iter_pending():
                    self._on_message(msg)
            except Exception as e:
                print(f"[MIDI Input] Error: {e}")
                return
            time.sleep(0.001)

    def disconnect(self):
        with self._port_lock:
            port, self.port, self.selected_port = self.port, None, None
            if port:
                try:
                    port.close()
                except Exception:
                    pass
            # Keys held at that moment will never report their release: let go of them here
            now = time.perf_counter()
            for ev in [("off", p, 0) for p in list(self._pressed_keys)] + [("sustain", False, 0)]:
                if self.on_live:
                    self.on_live(*ev)
                self.events.put((now,) + ev)

    def _on_message(self, msg):
        """MIDI thread: timestamp, sound immediately (on_live), queue for the game loop."""
        t = time.perf_counter()
        try:
            if msg.type == 'note_on' and msg.velocity > 0:
                ev = ("on", msg.note, msg.velocity)
            elif msg.type in ('note_on', 'note_off'):
                ev = ("off", msg.note, 0)
            elif msg.type == 'control_change' and msg.control == 64:   # sustain pedal
                ev = ("sustain", msg.value >= 64, msg.value)
            else:
                return
            if self.on_live:
                self.on_live(*ev)
            self.events.put((t,) + ev)
        except Exception as e:
            print(f"[MIDI Input] Error: {e}")

    def poll(self) -> List[tuple]:
        """Main thread: everything received since the last call, oldest first."""
        out = []
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                return out
            if ev[1] == "on":
                self._pressed_keys.add(ev[2])
            elif ev[1] == "off":
                self._pressed_keys.discard(ev[2])
            out.append(ev)


def create_demo_song() -> SongData:
    """A C major scale over chords, for when there are no songs at all."""
    scale = (60, 62, 64, 65, 67, 69, 71, 72, 72, 71, 69, 67, 65, 64, 62, 60)
    chords = ((48, 52, 55), (47, 50, 55), (45, 48, 52), (43, 47, 50), (48, 52, 55))
    notes = [MidiNote(p, 1 + i * 0.5, 0.45, 90, 0, RIGHT, i) for i, p in enumerate(scale)]
    notes += [MidiNote(p, 1 + bar * 2, 1.9, 75, 1, LEFT, bar * 4)
              for bar, chord in enumerate(chords) for p in chord]
    notes += [MidiNote(p, 9, 1.9, 90, 0, RIGHT, 16) for p in (64, 67, 72)]
    notes.sort(key=lambda n: (n.time_sec, n.pitch))
    song = SongData("Demo Song (C Major Scale)", "demo", notes,
                    grid=[(1 + i * 0.5, i % 4 == 0) for i in range(20)])
    song.measure()
    return song

"""
KeyFall - Audio Engine
Piano notes (soundfont or synthesized), MIDI output routing, menu music and SFX.

Soundfont notes play through real FluidSynth (game/fluidsynth_native.py) when its DLLs are
installed. Without them, the built-in sample player below is used: notes play on their own pool of mixer channels, handed out least-recently-used, so a dense
passage takes over the oldest voice instead of silently dropping the new note (the old
32-channel setup dropped 16 of 48 simultaneous notes). SFX and music use the remaining
channels. A released key fades out (or keeps ringing while the sustain pedal is down) and
re-striking a key damps its previous note. Nothing is built, and no thread is started,
when a note plays: all key sounds are rendered once in a background thread.

With MIDI OUT the notes go to a MIDI device instead. While that isn't there, the soundfont
plays them.
"""

import ctypes
import heapq
import math
import os
import threading
import time
from collections import deque
from typing import Dict, Optional

import numpy as np
import pygame
from game.constants import *

try:
    import mido
    MIDO_AVAILABLE = os.environ.get("KEYFALL_NO_MIDI") != "1"   # headless runs skip MIDI out
except ImportError:
    MIDO_AVAILABLE = False

# Soundfont engine (never crashes on import)
try:
    from game import fluidsynth_engine as _fluid_eng
    FLUID_ENGINE_AVAILABLE = True
except Exception:
    _fluid_eng = None
    FLUID_ENGINE_AVAILABLE = False

from game import fluidsynth_native as _fsn

# Selftest/CI machines have no sound card: FluidSynth then runs without an audio driver
_HEADLESS_AUDIO = os.environ.get("SDL_AUDIODRIVER") == "dummy"
FS_GAIN = 0.9               # FluidSynth gain at full note + master volume (~the old engine's level)
FS_RENDER_GAIN = 0.25       # offline menu-music render (normalized afterwards)

NOTE_VOICES = 88            # mixer channels reserved for piano notes
FX_CHANNELS = 16            # channels left for SFX and menu music
RETRIGGER_FADE_MS = 40      # re-striking a key damps the previous note this fast
RELEASE_FADE_MS = 220       # key-up release, like a piano damper
STREAM_SFX_BYTES = 5_000_000  # longer SFX files stream from disk (song_complete.wav is 30 MB)
OUT_CHAN = -1               # the MIDI output, next to FluidSynth's channels (see _shots)
OUT_RETRY = 20.0            # s until a MIDI output that couldn't be opened is tried again
GS_SYNTH = "Microsoft GS"   # the synth built into Windows, always listed as a MIDI output


# ─────────────────────────────────────────────────────────────────
# Tone Synthesis
# ─────────────────────────────────────────────────────────────────

def midi_to_freq(pitch: int) -> float:
    return 440.0 * (2.0 ** ((pitch - 69) / 12.0))


def synthesize_piano_tone(pitch: int, duration_sec: float = 1.5,
                           sample_rate: int = 44100, velocity: int = 90) -> np.ndarray:
    """
    Synthesize a realistic piano-like tone using additive synthesis
    with velocity-sensitive amplitude and natural decay envelope.
    """
    freq = midi_to_freq(pitch)
    t = np.linspace(0, duration_sec, int(sample_rate * duration_sec), False)
    vol = (velocity / 127.0) ** 1.2

    # Additive harmonics (piano-like overtone series)
    # Each tuple: (harmonic_multiple, amplitude, decay_rate)
    harmonics = [
        (1.0,   1.00, 3.5),
        (2.0,   0.50, 5.0),
        (3.0,   0.25, 7.0),
        (4.0,   0.15, 9.0),
        (5.0,   0.08, 12.0),
        (6.0,   0.05, 15.0),
        (7.0,   0.03, 18.0),
        (8.0,   0.015, 22.0),
    ]

    signal = np.zeros_like(t)
    for mult, amp, decay in harmonics:
        h_freq = freq * mult
        if h_freq < sample_rate / 2:  # below Nyquist
            envelope = np.exp(-decay * t)
            signal += amp * envelope * np.sin(2 * np.pi * h_freq * t)

    # Overall ADSR envelope
    attack = min(0.01, duration_sec * 0.05)
    decay_t = min(0.08, duration_sec * 0.15)
    sustain_level = 0.6
    release = min(0.3, duration_sec * 0.4)

    envelope = np.ones_like(t)
    a_samples = int(attack * sample_rate)
    d_samples = int(decay_t * sample_rate)
    r_start = max(a_samples + d_samples, len(t) - int(release * sample_rate))

    if a_samples > 0:
        envelope[:a_samples] = np.linspace(0, 1, a_samples)
    if d_samples > 0 and a_samples + d_samples < len(t):
        envelope[a_samples:a_samples + d_samples] = np.linspace(1, sustain_level, d_samples)
    if a_samples + d_samples < len(t):
        envelope[a_samples + d_samples:r_start] = sustain_level
    if r_start < len(t):
        r_len = len(t) - r_start
        envelope[r_start:] = np.linspace(sustain_level, 0, r_len)

    signal *= envelope * vol * 0.35
    signal = np.clip(signal, -1.0, 1.0)

    # Stereo with slight pitch-based panning
    pan = (pitch - 60) / 48.0  # -1 (low) to +1 (high)
    pan = max(-0.8, min(0.8, pan))
    left  = signal * (1.0 - max(0, pan) * 0.4)
    right = signal * (1.0 + min(0, pan) * 0.4)
    stereo = np.stack([left, right], axis=1)

    return (stereo * 32767).astype(np.int16)


def synthesize_menu_click() -> np.ndarray:
    """Short click sound for menu navigation."""
    sr = 44100
    dur = 0.06
    t = np.linspace(0, dur, int(sr * dur), False)
    freq = 880.0
    env = np.exp(-30 * t)
    sig = env * np.sin(2 * np.pi * freq * t) * 0.4
    stereo = np.stack([sig, sig], axis=1)
    return (stereo * 32767).astype(np.int16)


def synthesize_menu_confirm() -> np.ndarray:
    """Two-note confirm sound."""
    sr = 44100
    dur = 0.18
    t = np.linspace(0, dur, int(sr * dur), False)
    mid = len(t) // 2
    sig = np.zeros(len(t))
    env1 = np.exp(-20 * t[:mid])
    env2 = np.exp(-20 * t[:mid])
    sig[:mid] = env1 * np.sin(2 * np.pi * 880 * t[:mid]) * 0.4
    sig[mid:] = env2 * np.sin(2 * np.pi * 1320 * t[:mid]) * 0.4
    stereo = np.stack([sig, sig], axis=1)
    return (stereo * 32767).astype(np.int16)


def synthesize_menu_back() -> np.ndarray:
    """Descending back sound."""
    sr = 44100
    dur = 0.12
    t = np.linspace(0, dur, int(sr * dur), False)
    env = np.exp(-15 * t)
    sig = env * np.sin(2 * np.pi * 440 * t) * 0.35
    stereo = np.stack([sig, sig], axis=1)
    return (stereo * 32767).astype(np.int16)


def synthesize_hit_sfx(quality: str) -> np.ndarray:
    """Hit feedback sound."""
    sr = 44100
    if quality == "MISS":
        # Tinny, detuned clunk — low volume, unpleasant but not piercing
        dur = 0.18
        t = np.linspace(0, dur, int(sr * dur), False)
        env = np.exp(-18 * t)
        # Two slightly detuned sawtooth partials for a harsh tinny texture
        saw1 = np.sign(np.sin(2 * np.pi * 185 * t))   # buzzy low tone
        saw2 = np.sign(np.sin(2 * np.pi * 277 * t))   # slightly detuned
        noise = np.random.RandomState(42).uniform(-1, 1, len(t)) * 0.15
        sig = env * (saw1 * 0.35 + saw2 * 0.25 + noise) * 0.22
        stereo = np.stack([sig, sig], axis=1)
        return (stereo * 32767).astype(np.int16)
    freqs = {"PERFECT": 1760, "GREAT": 1320, "GOOD": 880}
    freq = freqs.get(quality, 880)
    dur = 0.08
    t = np.linspace(0, dur, int(sr * dur), False)
    env = np.exp(-25 * t)
    sig = env * np.sin(2 * np.pi * freq * t) * 0.3
    stereo = np.stack([sig, sig], axis=1)
    return (stereo * 32767).astype(np.int16)


# Overtones of a small bell: (times the note's frequency, loudness, how much faster it dies).
# The upper ones are a little sharp, which makes it ring instead of beep.
_BELL = ((1.0, 1.0, 1.0), (2.0, 0.42, 1.7), (3.01, 0.20, 2.6), (4.24, 0.09, 3.8))


def _strike_bells(notes, dur: float, peak: float, shimmer: float = 0.0) -> np.ndarray:
    """Bells struck one after another: notes = [(start, pitch, loudness, decay)]. Each comes in
    over 4 ms and everything fades to nothing at the end, so there is no click.
    shimmer: how much the ringing sways between left and right."""
    sr = 44100
    t = np.linspace(0, dur, int(sr * dur), False)
    out = np.zeros((len(t), 2))
    for start, pitch, amp, decay in notes:
        at = int(start * sr)
        u = t[:len(t) - at]
        tone = np.zeros(len(u))
        for mult, loud, dies in _BELL:
            v = u[:int(sr * 7 / (decay * dies))]         # (inaudible from there on)
            tone[:len(v)] += (loud * np.exp(-decay * dies * v)
                              * np.sin(2 * np.pi * midi_to_freq(pitch) * mult * v))
        tone *= amp * np.minimum(1.0, u / 0.004)
        sway = shimmer * np.minimum(1.0, u / 0.2) * np.sin(2 * np.pi * 6.5 * u + pitch)
        out[at:, 0] += tone * (1.0 + sway)
        out[at:, 1] += tone * (1.0 - sway)
    fade = int(len(t) * 0.35)
    out[-fade:] *= (0.5 + 0.5 * np.cos(np.linspace(0, np.pi, fade)))[:, None]
    out *= peak / np.max(np.abs(out))
    return (out * 32767).astype(np.int16)


def synthesize_milestone() -> np.ndarray:
    """A combo milestone: a quick, bright C major chord running up, soft enough for a song."""
    return _strike_bells([(0.00, 84, 0.75, 9.0), (0.06, 88, 0.80, 9.0), (0.12, 91, 0.85, 8.5),
                          (0.18, 96, 1.00, 8.0)], dur=0.5, peak=0.34)


def synthesize_fanfare() -> np.ndarray:
    """A full combo or a new level: a wide C major chord running up into a shimmering tail."""
    chord = [(0.00, 60, 0.55, 2.6), (0.00, 72, 0.80, 2.8), (0.07, 76, 0.80, 2.8),
             (0.14, 79, 0.85, 2.8), (0.21, 84, 1.00, 2.6), (0.28, 88, 0.70, 2.8),
             (0.35, 91, 0.60, 3.0)]
    sparkle = [(0.48, 96, 0.32, 3.4), (0.58, 100, 0.24, 3.6), (0.68, 103, 0.20, 3.8),
               (0.78, 108, 0.14, 4.0)]
    return _strike_bells(chord + sparkle, dur=1.4, peak=0.42, shimmer=0.35)


def generate_menu_music(duration_sec: float = 30.0, sample_rate: int = 44100) -> np.ndarray:
    """
    Upbeat looping menu theme — inspired by public domain ragtime/stride style.
    Bouncy melody over walking bass, C major.
    """
    bpm = 108
    beat = 60.0 / bpm

    # Catchy 8-bar melody pattern (pitches, durations in beats)
    melody = [
        (72,0.5),(74,0.5),(72,0.5),(69,0.5),  # bar 1
        (67,1.0),(64,0.5),(65,0.5),             # bar 2
        (67,0.5),(69,0.5),(67,0.5),(65,0.5),   # bar 3
        (64,1.5),(60,0.5),                      # bar 4
        (65,0.5),(67,0.5),(69,0.5),(71,0.5),   # bar 5
        (72,0.5),(71,0.5),(69,0.5),(67,0.5),   # bar 6
        (65,0.5),(64,0.5),(62,0.5),(60,0.5),   # bar 7
        (60,2.0),                               # bar 8
    ]

    # Walking bass: alternating root and fifth
    bass_pattern = [
        (48,60),(52,55),(48,60),(52,55),  # C chord
        (53,60),(57,55),(53,60),(57,55),  # F chord
        (55,60),(59,55),(55,60),(59,55),  # G chord
        (48,60),(52,55),(48,60),(52,55),  # C chord
    ]

    total_samples = int(sample_rate * duration_sec)
    output = np.zeros((total_samples, 2), dtype=np.float32)

    def place(pitch, vel, start_beat, dur_beats):
        tone = synthesize_piano_tone(pitch, dur_beats * beat * 0.9, sample_rate, vel)
        s = int(start_beat * beat * sample_rate)
        e = min(s + len(tone), total_samples)
        if s < total_samples:
            chunk = tone[:e-s].astype(np.float32) / 32767.0
            output[s:e] += chunk

    t_pos = 0.0
    while t_pos < duration_sec / beat - 16:
        # Melody
        t = t_pos
        for pitch, dur in melody:
            place(pitch + 12, 68, t, dur)
            t += dur
        # Bass
        for i, (root, fifth) in enumerate(bass_pattern):
            place(root, 52, t_pos + i * 0.5, 0.45)
            place(fifth, 48, t_pos + i * 0.5 + 0.25, 0.2)
        t_pos += 16  # 8 bars of 2 beats each

    # Normalize and fade ends
    peak = np.max(np.abs(output))
    if peak > 0:
        output = output / peak * 0.7

    # Fade in/out
    fade = int(sample_rate * 1.5)
    output[:fade] *= np.linspace(0, 1, fade).reshape(-1, 1)
    output[-fade:] *= np.linspace(1, 0, fade).reshape(-1, 1)

    return (output * 32767).astype(np.int16)


# ─────────────────────────────────────────────────────────────────
# MIDI output ports
# ─────────────────────────────────────────────────────────────────

def _port_base(name: str) -> str:
    """A port's name without its running number. Windows' ports are numbered through, so the
    same device gets another number when one is plugged in or out ahead of it."""
    head, _, tail = name.rpartition(" ")
    return head if head and tail.isdigit() else name


def match_port(wanted: Optional[str], names) -> Optional[str]:
    """Which of these ports is the one that was saved as `wanted` (None: it isn't there)."""
    if not wanted or wanted in names:
        return wanted or None
    return next((n for n in names if _port_base(n) == _port_base(wanted)), None)


def _out_port_count() -> Optional[int]:
    """How many MIDI outputs Windows has, without listing them. None if it can't be asked."""
    try:
        return ctypes.windll.winmm.midiOutGetNumDevs()
    except (AttributeError, OSError):
        return None


# ─────────────────────────────────────────────────────────────────
# Audio Manager
# ─────────────────────────────────────────────────────────────────

class AudioManager:
    """
    Central audio manager.
    - Piano notes: pre-rendered soundfont keys, or synthesized tones as a fallback
    - MIDI output routing (external piano/VST)
    - Menu music (rendered once from songs/_menu_music, or generated)
    - SFX (click, confirm, back, hit feedback; custom files from sfx/)

    note_on / note_off / set_sustain are safe to call from the MIDI input thread.
    """

    def __init__(self):
        try:
            have = pygame.mixer.get_init()
            if not have or have[2] != 2:
                # Every built-in sound is stereo, so SDL has to convert them for a surround or
                # mono device (allowedchanges=0) instead of opening it with its own channels
                pygame.mixer.quit()
                pygame.mixer.init(44100, -16, 2, 512, allowedchanges=0)
            pygame.mixer.set_num_channels(NOTE_VOICES + FX_CHANNELS)
            pygame.mixer.set_reserved(NOTE_VOICES)   # Sound.play() (SFX/music) never takes a note voice
            self._voices = [pygame.mixer.Channel(i) for i in range(NOTE_VOICES)]
            self._mixer_ok = True
        except Exception as e:
            print(f"[Audio] Mixer init failed: {e}")
            self._voices = []
            self._mixer_ok = False
        self._rate = pygame.mixer.get_init()[0] if self._mixer_ok else 44100

        # Settings (loaded from save by apply_settings)
        self.master_volume: float = 0.8
        self.music_volume: float = 0.5
        self.sfx_volume: float = 0.7
        self.note_volume: float = 0.9
        self.sfx_enabled: bool = True
        self.note_sound_mode: str = "soundfont"  # soundfont default, synth backup
        self.sf2_entry: str = "pianos/piano.sf2"
        self.midi_out_velocity: int = 0     # MIDI out only: 0=use played velocity, 1-127=override

        # Voices (shared between the MIDI thread and the main thread)
        self._lock = threading.RLock()
        self._next_voice = 0
        self._held: Dict[int, pygame.mixer.Channel] = {}   # key -> channel sounding it
        self.sustain = False          # the player's pedal (MIDI CC 64, or Space in Free Play)
        self._sustained = set()       # keys released while the sustain pedal is down
        self._recent = deque()        # start times of recent notes (dense-passage gain)
        # One-shots on FluidSynth and the MIDI output, which sound until their note-off. A note
        # often ends at the very moment its key is struck again: counting the strikes that are
        # still running keeps the first one's end from silencing the second.
        self._offs = []               # heap of (due time, channel, key)
        self._shots: Dict[tuple, int] = {}       # (channel, key) -> strikes still running

        # FluidSynth (when installed): one live synth, swapped when the soundfont changes
        self._fs: Optional[_fsn.Synth] = None
        self._fs_held: Dict[int, set] = {}       # key -> pitches the player holds on it (two
                                                 # can share a key, see fluidsynth_native)

        # The song's sound (Song Select REVERB / SUSTAIN), kept across synth and port changes
        self._fx_reverb: float = DEFAULT_REVERB / 100.0
        self._fx_sustain: bool = False   # the pedal held down for the whole song

        # Instrument loading (background thread)
        self._fluid_ready: bool = False
        self._loading: bool = False
        self._load_gen = 0
        self._loaded_once = False
        self._loaded_sf2: Optional[str] = None   # the soundfont it was last asked to load
        self._music_status: str = ""

        # MIDI output. The port is None while its device isn't there: the soundfont plays then
        self.midi_out_port = None
        self.midi_out_name: Optional[str] = None
        self._available_out_ports = []
        self._out_wanted: Optional[str] = None   # the port in the settings (None: Auto)
        self._out_held = set()        # keys the player holds on it
        self._out_lock = threading.RLock()       # held to open or close it (before self._lock)
        self._out_dead = None         # a port that stopped working, still to be closed
        self._out_look: Optional[threading.Event] = None     # wakes _out_worker
        self._out_count: Optional[int] = None    # MIDI outputs there were when it last looked
        self._out_retry = 0.0         # when it looks again even if there are as many as before
        self._out_news: Optional[str] = None     # what watch_midi_out() reports next

        # Synth tone fallback (pitch -> Sound / mono samples)
        self._tone_cache: Dict[int, pygame.mixer.Sound] = {}
        self._tone_pcm: Dict[int, np.ndarray] = {}
        self._sfx: Dict[str, pygame.mixer.Sound] = {}
        self._sfx_stream: Dict[str, str] = {}
        self._streaming: Optional[str] = None
        self._menu_music: Optional[pygame.mixer.Sound] = None
        self.menu_song = None         # the SongData it was rendered from (None: built-in theme)
        self._music_channel: Optional[pygame.mixer.Channel] = None
        self._music_started = 0.0
        self._music_fading = False
        self._music_allowed_cb = None

        # Pre-generate SFX immediately (fast)
        self._prebuild_sfx()

    # ── MIDI output ───────────────────────────────────────────────
    def _refresh_midi_out(self):
        if not MIDO_AVAILABLE:
            return
        try:
            self._available_out_ports = mido.get_output_names()
        except Exception:
            self._available_out_ports = []

    def _pick_out_port(self) -> Optional[str]:
        """The port the settings ask for, or None if it isn't there. Auto takes the first one
        that isn't Windows' own synth, which answers a key press audibly late."""
        ports = self._available_out_ports
        if self._out_wanted:
            return match_port(self._out_wanted, ports)
        devices = [p for p in ports if not p.startswith(GS_SYNTH)]
        return (devices or ports or [None])[0]

    def connect_midi_out(self, port_name: str = None) -> bool:
        """Open a MIDI output (None: Auto) in place of the one in use. False if it isn't there
        or can't be opened: the soundfont plays the notes and watch_midi_out() waits for it."""
        if not MIDO_AVAILABLE:
            return False
        with self._out_lock:
            self._disconnect_midi_out()
            self._out_wanted = port_name
            self._out_retry = time.perf_counter() + OUT_RETRY
            self._refresh_midi_out()
            target = self._pick_out_port()
            if target is None:
                print("[Audio] MIDI out not there")
                return False
            try:
                port = mido.open_output(target)
            except Exception as e:
                print(f"[Audio] MIDI out failed: {e}")
                return False
            self.all_notes_off()    # played in its place until now: their key-ups go to the port
            with self._lock:
                self.midi_out_port, self.midi_out_name = port, target
            self._out_retry, self._out_news = math.inf, None
            self._apply_fx()
            print(f"[Audio] MIDI out connected: {target}")
            return True

    def _disconnect_midi_out(self):
        with self._out_lock:
            with self._lock:
                port, self.midi_out_port, self.midi_out_name = self.midi_out_port, None, None
                dead, self._out_dead = self._out_dead, None
                notes = self._out_notes()
                self._out_held.clear()
                self._apply_fs_fx()      # the soundfont takes over, with the pedal as it is
            if port is not None:
                try:
                    # Pedal up, then all notes off (a held pedal would keep them ringing). Not
                    # every device knows "all notes off", so also each note that is on
                    for key in notes:
                        port.send(mido.Message('note_off', note=key, velocity=0))
                    for ch in range(16):
                        port.send(mido.Message('control_change', channel=ch, control=64, value=0))
                        port.send(mido.Message('control_change', channel=ch, control=123, value=0))
                except Exception:
                    pass
            for p in (port, dead):
                if p is not None:
                    try:
                        p.close()
                    except Exception:
                        pass

    def watch_midi_out(self) -> Optional[str]:
        """Call this every couple of seconds (main thread). "lost": the MIDI output in use is
        gone and the soundfont plays the notes until it is back. "found": the notes go to
        midi_out_name from now on. Otherwise None.
        Asking Windows for its devices can take many milliseconds on a busy PC, so a thread
        does it and acts on it; what it found is reported by the call after that."""
        if self.note_sound_mode != "midi_out" or not MIDO_AVAILABLE:
            return None
        if self._out_look is None:
            self._out_look = threading.Event()
            threading.Thread(target=self._out_worker, daemon=True).start()
        self._out_look.set()
        with self._lock:
            news, self._out_news = self._out_news, None
        return news

    def _out_worker(self):
        while True:
            self._out_look.wait()
            self._out_look.clear()
            try:
                self._look_for_out()
            except Exception as e:
                print(f"[Audio] MIDI out check failed: {e}")

    def _look_for_out(self):
        """Is the MIDI output still there, or is it (on Auto: a better one) back? The ports are
        listed only when their number has changed, or now and then while none is open."""
        count = _out_port_count()
        if (count is not None and count == self._out_count
                and time.perf_counter() < self._out_retry):
            return
        with self._out_lock:
            if self.note_sound_mode != "midi_out":
                return
            self._out_count = count
            self._refresh_midi_out()
            best = self._pick_out_port()
            with self._lock:
                name = self.midi_out_name
                here = match_port(name, self._available_out_ports)
                if here and (here == best or not here.startswith(GS_SYNTH)):
                    self.midi_out_name = here      # still there (its number may be another)
                    return
            news = "lost" if name else None
            if best and self.connect_midi_out(self._out_wanted):
                news = "found"
            else:
                self._disconnect_midi_out()
                self._out_retry = time.perf_counter() + OUT_RETRY
            if news:
                with self._lock:
                    self._out_news = news

    @property
    def available_out_ports(self):
        return self._available_out_ports

    def _midi_out_active(self) -> bool:
        return self.note_sound_mode == "midi_out" and self.midi_out_port is not None

    def _midi_send(self, kind: str, **fields) -> bool:
        """Send a message to the MIDI output. False if there is none. A port that fails is given
        up at once, so the next notes are heard, and closed by the thread that looks for it."""
        with self._lock:
            port = self.midi_out_port
            if port is None:
                return False
            try:
                port.send(mido.Message(kind, channel=0, **fields))
                return True
            except Exception as e:
                print(f"[Audio] MIDI out lost: {e}")
                self._out_dead, self.midi_out_port, self.midi_out_name = port, None, None
                self._out_held.clear()
                self._out_count, self._out_news = None, "lost"
                self._apply_fs_fx()
                return False

    def _out_notes(self) -> set:
        """(caller holds self._lock) The keys that are down on the MIDI output."""
        return self._out_held | {key for chan, key in self._shots if chan == OUT_CHAN}

    def _out_velocity(self, velocity: int, volume_scale: float = 1.0) -> int:
        v = self.midi_out_velocity if self.midi_out_velocity > 0 else velocity
        if volume_scale < 1.0:      # loudness goes with the square of the velocity
            v *= math.sqrt(max(0.0, volume_scale))
        return max(1, min(127, round(v)))

    # ── SFX ───────────────────────────────────────────────────────
    def _find_sfx_file(self, name: str) -> Optional[str]:
        """Custom SFX file in the sfx/ folder next to the game, if any."""
        for ext in [".wav", ".WAV", ".ogg", ".mp3"]:
            path = os.path.join(SFX_DIR, name + ext)
            if os.path.exists(path):
                return path
        return None

    def _prebuild_sfx(self):
        if not self._mixer_ok:
            return
        sfx_map = {
            "click":         synthesize_menu_click,
            "confirm":       synthesize_menu_confirm,
            "back":          synthesize_menu_back,
            "perfect":       lambda: synthesize_hit_sfx("PERFECT"),
            "great":         lambda: synthesize_hit_sfx("GREAT"),
            "good":          lambda: synthesize_hit_sfx("GOOD"),
            "miss":          lambda: synthesize_hit_sfx("MISS"),
            "hover":         synthesize_menu_click,   # synth fallback
            "song_start":    synthesize_menu_confirm, # synth fallback
            "song_complete": synthesize_menu_confirm, # synth fallback
            "milestone":     synthesize_milestone,
            "fanfare":       synthesize_fanfare,
        }
        for name, fn in sfx_map.items():
            snd = None
            path = self._find_sfx_file(name)
            if path and os.path.getsize(path) > STREAM_SFX_BYTES:
                self._sfx_stream[name] = path     # a whole music track: stream, don't load
                print(f"[SFX] Streaming custom: {os.path.basename(path)}")
                continue
            if path:
                try:
                    snd = pygame.mixer.Sound(path)
                    print(f"[SFX] Loaded custom: {os.path.basename(path)}")
                except Exception as e:
                    print(f"[SFX] Failed to load {path}: {e}")
            try:
                self._sfx[name] = snd or pygame.sndarray.make_sound(fn())
            except Exception as e:
                print(f"[Audio] SFX build failed ({name}): {e}")

    def play_sfx(self, name: str):
        """Play a UI sound effect. One instance per effect, so rapid repeats (menu
        scrolling, a 10-note chord of hits) don't stack up and clip."""
        if not self.sfx_enabled or not self._mixer_ok:
            return
        vol = self.sfx_volume * self.master_volume
        path = self._sfx_stream.get(name)
        if path:
            try:
                pygame.mixer.music.load(path)
                pygame.mixer.music.set_volume(vol)
                pygame.mixer.music.play()
                self._streaming = name
            except Exception as e:
                print(f"[SFX] Could not stream {path}: {e}")
            return
        snd = self._sfx.get(name)
        if snd:
            snd.stop()
            snd.set_volume(vol)
            snd.play()

    def stop_sfx(self, name: str):
        """Stop a named SFX if it is currently playing."""
        if not self._mixer_ok:
            return
        if name in self._sfx_stream:
            if self._streaming == name:
                pygame.mixer.music.stop()
                self._streaming = None
            return
        snd = self._sfx.get(name)
        if snd:
            snd.stop()

    # ── Instrument loading ────────────────────────────────────────
    def _resolve_sf2(self) -> Optional[str]:
        """Path of the selected soundfont, or the first installed one if it is missing."""
        path = _fluid_eng.resolve_sf2_path(self.sf2_entry)
        if not os.path.exists(path):
            fallback = _fluid_eng.find_fallback_sf2()
            if not fallback:
                return None
            print(f"[Audio] {self.sf2_entry} not found - using {fallback}")
            path = _fluid_eng.resolve_sf2_path(fallback)
        _fluid_eng.set_sf2_path(os.path.relpath(path, _fluid_eng.FLUID_DIR).replace(os.sep, "/"))
        return path

    def reload_instrument(self):
        """(Re)load the note instrument and re-render the menu music in one background
        thread. A newer call supersedes an older one that is still running."""
        self._load_gen += 1
        self._loaded_once = True
        self._loaded_sf2 = self.sf2_entry if self.note_sound_mode != "synth" else None
        self._loading = True
        threading.Thread(target=self._load_worker, args=(self._load_gen,), daemon=True).start()

    def _open_fluidsynth(self, path: str) -> Optional["_fsn.Synth"]:
        if not _fsn.available():
            print(f"[Audio] {_fsn.load_error()} - using the built-in sample player")
            return None
        try:
            return _fsn.Synth(path, audio=not _HEADLESS_AUDIO, gain=self._fs_gain())
        except Exception as e:
            print(f"[Audio] FluidSynth failed ({e}) - using the built-in sample player")
            return None

    def _set_fs(self, syn: Optional["_fsn.Synth"]):
        """Swap the live synth. Note calls hold self._lock, so once it is swapped out the old
        one is no longer in use and can be closed."""
        with self._lock:
            old, self._fs = self._fs, syn
            self._fs_held.clear()
            if syn is not None:
                syn.set_gain(self._fs_gain())    # (the volumes may have changed while it loaded)
            self._apply_fs_fx()
        if old is not None:
            old.close()

    def _load_worker(self, gen: int):
        try:
            ready = False
            syn = None
            # (the SYNTH plays without a soundfont: it is loaded when it's first needed)
            if self._loaded_sf2 is not None and FLUID_ENGINE_AVAILABLE and self._mixer_ok:
                path = self._resolve_sf2()
                if path:
                    self._music_status = f"Loading {os.path.basename(path)}..."
                    syn = self._open_fluidsynth(path)
                    # the sample player is only needed when FluidSynth is not
                    ready = syn is not None or _fluid_eng.init_fluidsynth(path)
            if gen != self._load_gen:
                if syn is not None:
                    syn.close()
                return
            self._set_fs(syn)
            if syn is not None:
                _fluid_eng.shutdown_fluidsynth()     # free the sample player's renders
            self._fluid_ready = ready
            if not ready:
                self._music_status = "Preparing piano tones..."
                self._build_tones()
            if gen == self._load_gen:
                self._render_menu_music(gen)
        except Exception as e:
            print(f"[Audio] Instrument load failed: {e}")
        finally:
            if gen == self._load_gen:
                self._loading = False
                self._music_status = ""

    def _build_tones(self):
        """Render the synth's 88 keys (background thread), so that no first press is late."""
        for p in range(21, 109):
            self.get_tone(p)

    def get_tone(self, pitch: int) -> Optional[pygame.mixer.Sound]:
        """Get (or generate and cache) a synthesized tone for a pitch."""
        if not self._mixer_ok:
            return None
        snd = self._tone_cache.get(pitch)
        if snd is None:
            try:
                arr = synthesize_piano_tone(pitch, duration_sec=1.8, sample_rate=self._rate, velocity=90)
                snd = pygame.sndarray.make_sound(arr)
                self._tone_pcm[pitch] = arr[:, 0].copy()
                snd = self._tone_cache.setdefault(pitch, snd)    # (two threads may build it)
            except Exception as e:
                print(f"[Audio] Tone gen failed pitch={pitch}: {e}")
                return None
        return snd

    def _note_sound(self, pitch: int) -> Optional[pygame.mixer.Sound]:
        if self.note_sound_mode != "synth" and self._fluid_ready:
            snd = _fluid_eng.get_sound(pitch)
            if snd is not None:
                return snd
        return self.get_tone(pitch)

    def _note_pcm(self, pitch: int) -> Optional[np.ndarray]:
        if self._fluid_ready:
            pcm = _fluid_eng.get_pcm(pitch)
            if pcm is not None:
                return pcm
        if self.get_tone(pitch) is not None:
            return self._tone_pcm.get(pitch)
        return None

    @property
    def backend(self) -> str:
        """Which engine plays notes: fluidsynth, sampler, synth or midi_out."""
        if self._midi_out_active():
            return "midi_out"
        if self._use_fs():
            return "fluidsynth"
        if self.note_sound_mode != "synth" and self._fluid_ready:
            return "sampler"
        return "synth"

    def active_voices(self) -> int:
        """Notes currently sounding (FluidSynth voices, or busy mixer voices)."""
        with self._lock:
            if self._use_fs():
                return self._fs.active_voices()
        return sum(1 for ch in self._voices if ch.get_busy())

    def soundfont_status(self) -> str:
        """Human-readable soundfont status string for UI."""
        if not FLUID_ENGINE_AVAILABLE:
            return "Module unavailable"
        if self._loading:
            return "Loading..."
        if self._fs is not None:
            return f"Ready ({os.path.basename(_fluid_eng.SF2_PATH)}, FluidSynth)"
        if self._fluid_ready:
            return f"Ready ({os.path.basename(_fluid_eng.SF2_PATH)})"
        path = _fluid_eng.resolve_sf2_path(self.sf2_entry)
        if not os.path.exists(path):
            return f"{os.path.basename(path)} not found"
        if os.path.getsize(path) < 100_000:
            return f"{os.path.basename(path)} is corrupt (too small)"
        return "Could not load - using built-in synth"

    @property
    def music_loading_status(self) -> str:
        """Status string for menu music loading — for UI display."""
        return self._music_status

    # ── Notes ─────────────────────────────────────────────────────
    def _use_fs(self) -> bool:
        """FluidSynth plays the notes (those the MIDI output doesn't take)."""
        return self._fs is not None and self.note_sound_mode != "synth"

    def _fs_gain(self) -> float:
        return FS_GAIN * self.note_volume * self.master_volume

    def _add_shot(self, chan: int, key: int, duration: Optional[float]):
        """(caller holds self._lock) update() ends this one-shot when it's due."""
        self._shots[(chan, key)] = self._shots.get((chan, key), 0) + 1
        heapq.heappush(self._offs, (time.perf_counter() + max(0.1, duration or 1.0), chan, key))

    def _start_voice(self, pitch: int, velocity: int, volume_scale: float, held: bool):
        snd = self._note_sound(pitch)
        if snd is None or not self._voices:
            return
        with self._lock:
            now = time.perf_counter()
            self._recent.append(now)
            while now - self._recent[0] > 1.5:
                self._recent.popleft()
            # Many overlapping notes add up and clip: ease off in very dense passages
            gain = 1.0 if len(self._recent) <= 8 else math.sqrt(8 / len(self._recent))
            vol = (self.note_volume * self.master_volume * volume_scale * gain
                   * (max(1, min(127, velocity)) / 127.0) ** 0.8)
            old = self._held.get(pitch)
            if old is not None and old.get_sound() is snd:
                old.fadeout(RETRIGGER_FADE_MS)   # re-striking a key damps its previous note
            ch = self._voices[self._next_voice]  # least recently used voice
            self._next_voice = (self._next_voice + 1) % len(self._voices)
            ch.set_volume(min(1.0, vol))          # per voice: never changes other notes
            ch.play(snd)
            if held:
                self._held[pitch] = ch
                self._sustained.discard(pitch)
            elif old is not None:
                # the held note was just damped by this one-shot; its key-up must not cut it
                self._held.pop(pitch, None)
                self._sustained.discard(pitch)

    def note_on(self, pitch: int, velocity: int = 90, volume_scale: float = 1.0):
        """A key went down (MIDI keyboard, QWERTY, mouse). note_off() should follow."""
        with self._lock:
            if self._midi_out_active() and self._midi_send(
                    'note_on', note=pitch, velocity=self._out_velocity(velocity)):
                self._out_held.add(pitch)
                return
            if self._use_fs():
                key = self._fs.key(pitch)
                self._fs_held.setdefault(key, set()).add(pitch)
                self._fs.noteon(_fsn.PLAYER_CHAN, key, velocity)
                return
        self._start_voice(pitch, velocity, volume_scale, held=True)

    def note_off(self, pitch: int):
        """A key came up: fade the note, or keep it ringing while the sustain pedal is down.
        Does nothing for a key that isn't sounding."""
        with self._lock:
            if self._midi_out_active():
                if pitch in self._out_held:
                    self._out_held.discard(pitch)
                    if (OUT_CHAN, pitch) not in self._shots:     # (else the one-shot ends it)
                        self._midi_send('note_off', note=pitch, velocity=0)
                return
            if self._use_fs():           # FluidSynth keeps it ringing while the pedal is down
                key = self._fs.key(pitch)
                others = self._fs_held.get(key)
                if others:
                    others.discard(pitch)
                if not others:
                    self._fs.noteoff(_fsn.PLAYER_CHAN, key)
                return
            if self.sustain or self._fx_sustain:
                if pitch in self._held:
                    self._sustained.add(pitch)
                return
            self._release(pitch)

    def _release(self, pitch: int):
        ch = self._held.pop(pitch, None)
        if ch is not None and ch.get_sound() is self._note_sound(pitch):
            ch.fadeout(RELEASE_FADE_MS)   # (skipped if that voice now plays another note)

    def set_sustain(self, down: bool):
        """Sustain pedal (MIDI CC 64, or Space in Free Play). While the song's SUSTAIN
        option is on, the pedal stays down whatever the player does."""
        with self._lock:
            self.sustain = down
            pedal = down or self._fx_sustain
            if self._midi_out_active():
                self._midi_send('control_change', control=64, value=127 if pedal else 0)
                return
            if self._use_fs():
                self._fs.cc(_fsn.PLAYER_CHAN, 64, 127 if pedal else 0)
                return
            if not pedal:
                self._release_sustained()

    def _release_sustained(self):
        for p in list(self._sustained):
            self._release(p)
        self._sustained.clear()

    def play_note(self, pitch: int, velocity: int = 90, duration: Optional[float] = None,
                  volume_scale: float = 1.0):
        """A one-shot note (autoplay, song previews, test note): rings out naturally."""
        with self._lock:
            if self._midi_out_active():
                if (OUT_CHAN, pitch) in self._shots:     # struck again: let go of the key first
                    self._midi_send('note_off', note=pitch, velocity=0)
                if self._midi_send('note_on', note=pitch,
                                   velocity=self._out_velocity(velocity, volume_scale)):
                    self._add_shot(OUT_CHAN, pitch, duration)
                    return
            if self._use_fs():
                # FluidSynth notes ring until note-off (strings/pads never stop): schedule it
                chan = _fsn.AUTO_CHAN if volume_scale >= 0.999 else _fsn.QUIET_CHAN
                if chan == _fsn.QUIET_CHAN:   # CC7 is a squared curve: sqrt gives a linear scale
                    self._fs.cc(chan, 7, round(127 * math.sqrt(max(0.0, volume_scale))))
                key = self._fs.key(pitch)
                self._fs.noteon(chan, key, velocity)
                self._add_shot(chan, key, duration)
                return
        self._start_voice(pitch, velocity, volume_scale, held=False)

    def all_notes_off(self, fade_ms: int = 150):
        """Silence every note (leaving a song, changing the previewed song)."""
        with self._lock:
            for ch in self._voices:
                ch.fadeout(fade_ms)
            self._held.clear()
            self._sustained.clear()
            self.sustain = False
            out = self._out_notes()
            self._out_held.clear()
            self._offs = []
            self._shots.clear()
            self._fs_held.clear()
            if self._fs is not None:
                self._fs.all_notes_off(immediate=fade_ms <= 0)
            if self.midi_out_port is not None:
                for key in out:
                    self._midi_send('note_off', note=key, velocity=0)
                self._midi_send('control_change', control=64, value=0)
                self._midi_send('control_change', control=123, value=0)
        self._apply_fx()   # the song's pedal goes back down (released notes stay released)

    # ── The song's sound (Song Select: REVERB / SUSTAIN) ──────────
    @property
    def has_reverb(self) -> bool:
        """Whether the reverb is heard: FluidSynth and MIDI out have one, the SYNTH and the
        built-in sample player don't."""
        if self._midi_out_active():
            return True
        return self.note_sound_mode != "synth" and (self._fs is not None or self._loading)

    def set_song_fx(self, reverb: float, sustain: bool):
        """The song's reverb (0..1) and whether the sustain pedal is held for all of it."""
        reverb, sustain = max(0.0, min(1.0, float(reverb))), bool(sustain)
        if (reverb, sustain) != (self._fx_reverb, self._fx_sustain):
            self._fx_reverb, self._fx_sustain = reverb, sustain
            self._apply_fx()

    def reset_song_fx(self):
        """Outside a song (menus, Free Play): the default reverb, no held pedal."""
        self.set_song_fx(DEFAULT_REVERB / 100.0, False)

    def _apply_fx(self):
        """Send the song's reverb and pedal to whatever plays the notes."""
        with self._lock:
            self._apply_fs_fx()
            pedal = self.sustain or self._fx_sustain
            if self._midi_out_active():
                self._midi_send('control_change', control=91, value=round(127 * self._fx_reverb))
                self._midi_send('control_change', control=64, value=127 if pedal else 0)
            elif not pedal and self._sustained:
                self._release_sustained()

    def _apply_fs_fx(self):
        """(caller holds self._lock) The live synth's reverb and pedals: the player's channel
        follows the player's pedal too, one-shots (autoplay, previews) only the song's."""
        if self._fs is None:
            return
        self._fs.set_reverb(self._fx_reverb)
        song = 127 if self._fx_sustain else 0
        self._fs.cc(_fsn.AUTO_CHAN, 64, song)
        self._fs.cc(_fsn.QUIET_CHAN, 64, song)
        self._fs.cc(_fsn.PLAYER_CHAN, 64, 127 if (self.sustain or self._fx_sustain) else 0)

    def update(self):
        """Per-frame housekeeping (main thread): due one-shot note-offs."""
        now = time.perf_counter()
        with self._lock:
            while self._offs and self._offs[0][0] <= now:
                _, chan, key = heapq.heappop(self._offs)
                left = self._shots.pop((chan, key), 1) - 1
                if left > 0:
                    self._shots[(chan, key)] = left      # struck again since: that one goes on
                elif chan != OUT_CHAN:
                    if self._fs is not None:
                        self._fs.noteoff(chan, key)
                elif key not in self._out_held:          # (the player may hold it as well)
                    self._midi_send('note_off', note=key, velocity=0)

    # ── Menu music ────────────────────────────────────────────────
    def _menu_midi_path(self) -> Optional[str]:
        """First MIDI in songs/_menu_music, if any."""
        folder = os.path.join(SONGS_DIR, "_menu_music")
        if os.path.isdir(folder):
            for f in sorted(os.listdir(folder)):
                if f.lower().endswith((".mid", ".midi")):
                    return os.path.join(folder, f)
        return None

    def _render_menu_music(self, gen: int):
        if not self._mixer_ok:
            return
        path = self._menu_midi_path()
        song = arr = None
        if path:
            self._music_status = f"Loading: {os.path.basename(path)}..."
            from game.midi_handler import MidiParser
            song = MidiParser.parse(path)
            if song and song.notes:
                if self._use_fs():
                    arr = self._render_song_fs(song, gen)
                if arr is None and gen == self._load_gen:
                    arr = self._render_song(song)
        if arr is None and gen == self._load_gen:
            self._music_status = "Generating music..."
            song, arr = None, generate_menu_music(32.0, self._rate)
        if gen != self._load_gen:
            return                  # a newer load has taken over and makes its own
        self._menu_music = pygame.sndarray.make_sound(arr)
        self.menu_song = song
        print("[Audio] Menu music ready.")
        self._do_start_music()

    def _render_song_fs(self, song, gen: int) -> Optional[np.ndarray]:
        """Menu music rendered offline by FluidSynth, normalized like _render_song."""
        try:
            arr = _fsn.render_song(_fluid_eng.SF2_PATH, song, self._rate, gain=FS_RENDER_GAIN,
                                   cancelled=lambda: gen != self._load_gen)
        except Exception as e:
            print(f"[Audio] FluidSynth menu-music render failed: {e}")
            return None
        if arr is None:
            return None
        out = arr.astype(np.float32)
        peak = float(np.max(np.abs(out)))
        if peak <= 0:
            return None
        out *= 0.72 * 32767.0 / peak
        fade = min(len(out) // 4, int(self._rate * 1.5))
        ramp = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
        out[:fade] *= ramp
        out[-fade:] *= ramp[::-1]
        out = out.astype(np.int16)
        if pygame.mixer.get_init()[2] == 2:
            return out
        return out.mean(axis=1).astype(np.int16)

    def _render_song(self, song, max_sec: float = 300.0) -> Optional[np.ndarray]:
        """Mix a parsed song from the per-key samples (each key is rendered once, not per note)."""
        sr = self._rate
        dur = min(song.duration_sec + 2.0, max_sec)
        total = int(sr * dur)
        out = np.zeros(total, dtype=np.float32)
        for note in song.notes:
            if note.time_sec >= dur:
                break
            pcm = self._note_pcm(note.pitch)
            if pcm is None:
                continue
            s = int(note.time_sec * sr)
            n = min(len(pcm), int((note.duration_sec + 1.0) * sr), total - s)
            if n <= 0:
                continue
            seg = pcm[:n].astype(np.float32) * (note.velocity / 127.0)
            fade = min(n, int(0.3 * sr))
            seg[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)   # damper release
            out[s:s + n] += seg
        peak = float(np.max(np.abs(out)))
        if peak <= 0:
            return None
        out *= 0.72 * 32767.0 / peak
        fade = min(total // 4, int(sr * 1.5))
        out[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
        out[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        mono = out.astype(np.int16)
        channels = pygame.mixer.get_init()[2]
        return np.repeat(mono[:, None], channels, axis=1) if channels > 1 else mono

    def start_menu_music(self):
        """Start looping menu music (if it is still loading, it starts when ready)."""
        if not self._mixer_ok or self._menu_music is None:
            return
        ch = self._music_channel
        if (ch is not None and not self._music_fading and ch.get_busy()
                and ch.get_sound() is self._menu_music):
            return   # already playing (e.g. coming back from Settings): don't restart it
        self._do_start_music()

    def _do_start_music(self):
        # Don't auto-play if the game says we're not in a menu state
        if callable(self._music_allowed_cb) and not self._music_allowed_cb():
            return
        try:
            if not self._menu_music:
                return
            if self._music_channel:
                try: self._music_channel.stop()
                except Exception: pass
            vol = self.music_volume * self.master_volume
            self._menu_music.set_volume(vol)
            ch = self._menu_music.play(loops=-1, fade_ms=800)
            self._music_started = time.perf_counter()
            self._music_channel = ch
            self._music_fading = False
        except Exception as e:
            print(f"[Audio] Music play failed: {e}")

    def stop_menu_music(self, fade_ms: int = 800):
        if self._music_channel:
            try:
                self._music_channel.fadeout(fade_ms)
                self._music_fading = True
            except Exception:
                pass

    def music_position(self) -> Optional[float]:
        """Seconds into the menu music that is playing (menu_song, from its start each time it
        loops), or None when it isn't playing or is fading out."""
        ch, snd = self._music_channel, self._menu_music
        if (ch is None or snd is None or self._music_fading or not ch.get_busy()
                or ch.get_sound() is not snd):
            return None
        return (time.perf_counter() - self._music_started) % snd.get_length()

    # ── Settings ──────────────────────────────────────────────────
    def update_volumes(self):
        """Apply current volume settings to music and all SFX sounds."""
        if self._menu_music:
            self._menu_music.set_volume(self.music_volume * self.master_volume)
        # Update volume on all pre-loaded SFX so slider takes effect immediately
        sfx_vol = self.sfx_volume * self.master_volume
        for snd in self._sfx.values():
            try:
                snd.set_volume(sfx_vol)
            except Exception:
                pass
        if self._streaming and self._mixer_ok:
            pygame.mixer.music.set_volume(sfx_vol)
        with self._lock:
            if self._fs is not None:
                self._fs.set_gain(self._fs_gain())

    def apply_settings(self, settings: dict):
        """Apply saved settings. Reloads the instrument only when another soundfont is needed
        (or on first call), so pressing SAVE no longer re-renders everything."""
        self.master_volume = settings.get("master_volume", 0.8)
        self.music_volume  = settings.get("music_volume", 0.5)
        self.sfx_volume    = settings.get("sfx_volume", 0.7)
        self.note_volume   = settings.get("note_volume", 0.9)
        self.sfx_enabled   = settings.get("sfx_enabled", True)
        self.midi_out_velocity = int(settings.get("midi_out_velocity", 0))
        mode = settings.get("note_sound_mode", "soundfont")
        sf2 = settings.get("sf2_file", "pianos/piano.sf2")

        if mode != self.note_sound_mode:
            self.all_notes_off()          # nothing would end what the old engine is playing
        with self._out_lock:              # (in one go: _look_for_out goes by the mode)
            self.note_sound_mode = mode
            if mode == "midi_out":
                # Opened again on every save: a port whose device was unplugged stays silent,
                # even once the device is back
                port = settings.get("midi_out_port")
                self.connect_midi_out(None if port in (None, "(none)") else port)
            else:
                self._disconnect_midi_out()      # leaving MIDI-out mode frees the port
        self.sf2_entry = sf2
        self.update_volumes()
        self._apply_fx()
        if not self._loaded_once or (mode != "synth" and sf2 != self._loaded_sf2):
            self.reload_instrument()
        elif mode == "synth" and len(self._tone_cache) < 88:
            threading.Thread(target=self._build_tones, daemon=True).start()

    def reopen_output(self):
        """Call this when the sound devices have changed (headphones plugged in or out).
        FluidSynth stays with the device it was opened on, and falls silent if that is gone,
        while SDL's mixer (music and SFX) follows Windows' choice by itself. Works in the
        background and never raises; the notes that are sounding go on."""
        fs = self._fs
        if fs is None or _HEADLESS_AUDIO:
            return
        try:
            threading.Thread(target=fs.reopen_driver, daemon=True).start()
        except RuntimeError as e:                 # (no thread to be had)
            print(f"[Audio] Output not reopened: {e}")

    def shutdown(self):
        self._fx_sustain = False
        self.all_notes_off(0)
        with self._out_lock:
            self.note_sound_mode = "synth"       # a look for the MIDI output must not reopen it
            self._disconnect_midi_out()
        self._load_gen += 1            # a load still running must not install a new synth
        self._set_fs(None)
        if FLUID_ENGINE_AVAILABLE:
            try: _fluid_eng.shutdown_fluidsynth()
            except Exception: pass
        if self._mixer_ok:
            pygame.mixer.stop()

"""
KeyFall - Constants & Configuration
"""

# Window
WINDOW_TITLE = "KEYFALL"
SCREEN_WIDTH = 1280
SCREEN_HEIGHT = 720
FPS = 120   # frame cap; leaves CPU for the audio and MIDI threads

# Colors (neon on dark)
DARK_BG     = (5, 5, 15)
NEON_CYAN   = (0, 255, 255)
NEON_PINK   = (255, 0, 180)
NEON_YELLOW = (255, 230, 0)
NEON_GREEN  = (0, 255, 80)
NEON_ORANGE = (255, 120, 0)
NEON_PURPLE = (180, 0, 255)
NEON_RED    = (255, 30, 30)

# Accent colors for menu decorations
LANE_COLORS = [
    (0, 220, 255),    # cyan
    (255, 0, 180),    # pink
    (255, 220, 0),    # yellow
    (0, 255, 80),     # green
    (255, 80, 0),     # orange
    (180, 0, 255),    # purple
    (0, 180, 255),    # light blue
    (255, 0, 80),     # red-pink
]

# How far ahead the highway shows notes, in seconds of the song (Settings: NOTE SPEED)
NOTE_LOOKAHEAD_SECS = 3.0
LOOKAHEAD_MIN, LOOKAHEAD_MAX = 1.2, 6.0

# Hit timing windows (milliseconds). Up to HIT_MISS_MS a press is GOOD, beyond it a miss
HIT_PERFECT_MS = 40
HIT_GREAT_MS = 80
HIT_MISS_MS = 200

# Scoring
SCORE_PERFECT = 100
SCORE_GREAT = 70
SCORE_GOOD = 40
COMBO_MULTIPLIER_MAX = 8

# XP
XP_PER_PERFECT = 10
XP_PER_GREAT = 7
XP_PER_GOOD = 3

# Levels (XP thresholds)
LEVEL_THRESHOLDS = [
    0, 100, 250, 500, 900, 1400, 2000, 2800, 3800, 5000,
    6500, 8500, 11000, 14000, 18000, 23000, 30000, 40000, 55000, 75000
]
# A title for every two levels
RANKS = ["Beginner", "Student", "Accompanist", "Performer", "Soloist", "Concert Pianist",
         "Virtuoso", "Maestro", "Grand Maestro", "Legend"]

# Hands (MidiNote.hand)
RIGHT, LEFT = 0, 1

# Game modes. The names are kept in save files (scores, settings); the menus call them
# WATCH, LEARN and PERFORM (ui.MODE_NAME), so they can't be mistaken for difficulty levels
MODE_TESTING = "TESTING"  # WATCH: notes play automatically
MODE_EASY = "EASY"        # LEARN: the song waits for the right notes
MODE_HARD = "HARD"        # PERFORM: the song keeps going, missed notes count
DEFAULT_MODE = MODE_EASY  # until the player saves another one in Settings

# A song's sound (Song Select, saved per song)
DEFAULT_REVERB = 25       # reverb, in %

# States
STATE_MENU = "menu"
STATE_SONG_SELECT = "song_select"
STATE_PLAYING = "playing"
STATE_RESULTS = "results"
STATE_SETTINGS = "settings"
STATE_PAUSE_MENU = "pause_menu"
STATE_FREEPLAY = "freeplay"

# Paths — resolved relative to EXE or script location
import os as _os, sys as _sys
_BASE = (_os.path.dirname(_sys.executable)
         if getattr(_sys, "frozen", False)
         else _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
BASE_DIR  = _BASE   # folder holding the EXE (or main.py) and the player-editable data
SONGS_DIR = _os.path.join(_BASE, "songs")
SFX_DIR   = _os.path.join(_BASE, "sfx")
SAVE_FILE  = _os.path.join(_BASE, "savegame.json")

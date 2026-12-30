# 🎹 KEYFALL

A piano game with a 3D highway of falling notes: watch a song, learn it, then perform it. Play it
on a MIDI keyboard, on the computer keyboard or with the mouse.

---

## 🚀 Quick Start

### Option A: Download the game (no Python needed)
Get the latest `KeyFall-…-windows.zip` from the
[Releases page](https://github.com/Royalkiller2222/KeyFall/releases), unzip it anywhere and
run **KeyFall.exe**. Windows may show a SmartScreen warning because the EXE isn't signed:
click **More info → Run anyway**.

### Option B: Run from source
1. Install Python 3.12 from https://python.org
2. Double-click **PLAY_KEYFALL.bat**. The first launch installs the packages from
   `requirements.txt` and downloads the piano soundfont (about 35 MB) and FluidSynth
   (about 3 MB, checksum-verified), once.

Or by hand: `pip install -r requirements.txt`, `python setup_audio.py`, `python main.py`.

### Your keyboard
- **MIDI piano:** plug it in at any time, the game finds it within a few seconds. Velocity (how hard
  you play) and the sustain pedal are supported. With more than one device, pick yours under
  Settings → GAME → *Keyboard*. On a small keyboard, set **ANY OCTAVE** there: then the same key in
  another octave counts.
- **Computer keyboard:** two rows of letters are two octaves of a piano, one per hand. They play in
  whatever octave the song has the note, so every song can be played. The letters are shown on the
  piano on screen, and light up as their notes come near.

| Hand | White keys (C D E F G A B) | Black keys |
|------|----------------------------|------------|
| Right | `Q W E R T Y U` | `2 3` `5 6 7` |
| Left | `Z X C V B N M` | `S D` `G H J` |

  Many keyboards can't send more than two or three letters at once, so two notes of a hand's chord
  are enough: the game adds the rest.

---

## 🎮 Controls

### Menus
| Key | Action |
|-----|--------|
| ↑ / ↓ or mouse | Navigate |
| ENTER | Select |
| ESC | Back |
| PgUp / PgDn, Home / End | Jump through the song list |
| F, then type | Find a song or composer (ESC clears the search) |
| TAB | Sort the songs by title, composer, difficulty or length; turn the page in Settings |
| ← / → | Change the level |
| M | Change the mode: Watch → Learn → Perform |
| H | Play both hands, only the right or only the left (the game plays the other one) |
| [ / ] | Speed 25 / 50 / 75 / 100 % |
| - / + | Reverb for the selected song |
| P | Sustain on / off for the selected song |
| F5 | Refresh the song list |
| F11 | Fullscreen |
| U | Open the new version's download page (main menu, when an update is out) |
| Mouse back button | Back (same as ESC) |

The menus work with the mouse alone. The bar at the bottom of each menu lists the keys it
uses, and each key in it is a button: click **ESC Back** to go back, **ENTER Play** to play,
and so on. In the song list, each song shows how hard its four levels are, from 1 to 10, and your
best grade on each. Click one of those cells to go straight to that level.

**Song sound:** Song Select also sets each song's **REVERB** (0–100 %, default 25 %: drag
the slider, scroll over it or press - / +) and **SUSTAIN** (holds the sustain pedal down
for the whole song, default OFF; press P). Both are saved with the song and apply whenever
you play it. The reverb is heard with the SOUNDFONT instrument and through MIDI OUT; with
SYNTH it's still saved, and the slider says what it needs.

### In a song
| Key | Action |
|-----|--------|
| ESC | Pause menu: Resume · Restart · Settings · Mode · Song List · Main Menu |
| F5 | Restart |
| F10 | End the song (you keep the XP, but it isn't graded or scored) |
| ← / → | Jump back / ahead 5 seconds (Watch and Learn) |
| [ / ] | Slower / faster (Watch and Learn) |
| L | Loop: press it where the loop starts, again where it ends, once more to stop (Watch and Learn) |

Notes are coloured by hand: **cyan** for the right, **pink** for the left, and a deeper blue or purple
on black keys. A note's lane and its piano key light up before it lands. Lines across the highway mark
the beats and bars.

The top of the screen shows your score, your combo with its multiplier, and your accuracy with the
grade you're on track for. Every note is judged PERFECT, GREAT, GOOD or MISS, with EARLY or LATE when
you were off, and the little meter under it shows your last hits: left of the middle is early, right is
late. Move the mouse for the pointer and the song's keys as buttons; you can also click the piano to
play it, and in Watch and Learn the progress bar to jump.

### Free Play
An 88-key piano with nothing scored: click or drag across the keys, type the letters shown on
them, or play a MIDI keyboard. Every note rises from its key as a neon bar, and the notes you
play are named at the top with the chord or interval they make (C MAJOR, G7, PERFECT 5TH…).
The header shows the octave the letters play, the sustain pedal, the instrument, and whether
a MIDI keyboard is connected.

| Key | Action |
|-----|--------|
| Z … M (and S D G H J) | C4 – B4 |
| Q … P (and 2 3 5 6 7 9 0) | C5 – E6 |
| ← / → | Octave down / up (up to 3 each way) |
| SPACE | Sustain pedal (hold it; clicking SPACE in the bottom bar turns it on / off) |
| Mouse | Click or drag across keys |
| ESC | Back to the main menu |

---

## 🎯 Game Modes

### WATCH 🟠
The song plays by itself, so you can watch and listen. Nothing is scored.

### LEARN 🔵
The song stops when a note or chord reaches the hit line and goes on once you've played every note of
it. Wrong keys are ignored, nothing counts as a miss, and notes up to a second early are accepted.
This is where a new player starts (another mode: Settings → GAME → DEFAULT MODE).
Jumps, loops and speed changes make a run practice: it still earns XP, but no score. So does
switching to another mode once you've played a note.

### PERFORM 🩷
The song keeps going. A note you don't play in time is a miss: it costs 50 points and breaks your
combo. Pressing a key too early for its next note breaks the combo, too.

(Older versions called these modes Autoplay, Easy and Hard. Your scores carried over.)

---

## ⭐ Scoring

| Hit Quality | Timing | Score | XP |
|-------------|--------|-------|----|
| PERFECT | within 40 ms | 100 × multiplier | 10 |
| GREAT | within 80 ms | 70 × multiplier | 7 |
| GOOD | within 200 ms (LEARN waits: always GOOD) | 40 × multiplier | 3 |
| MISS | — | −50 | 0 |

**Combo multiplier:** +1 every 10 notes in a row, up to 8×. It is shown as a dynamics mark, from *p*
to *ff*, and the stage lights up with it.

XP raises your level, from Beginner to Legend. Personal bests are kept per song, level, mode, speed
and hand.

## 🏆 Grades
| Grade | Requirement |
|-------|-------------|
| GODLIKE | Every note PERFECT |
| SS | Only PERFECT and GREAT, no misses |
| S | No misses |
| A | 90%+ accuracy |
| B | 78%+ |
| C | 62%+ |
| F | Below 62% |

---

## 🔊 Sound

Settings → SOUND → **INSTRUMENT** picks what plays the notes:
- **SOUNDFONT** (default): plays the `.sf2` picked under *Category* and *Instrument* through
  the [FluidSynth](https://www.fluidsynth.org/) synthesizer, with the soundfont's velocity
  layers, loops, release and reverb. Drop extra soundfonts into `fluidsynth/<category>/`.
  If the FluidSynth DLLs in `lib/fluidsynth/` are missing, a simpler built-in sample player
  is used.
- **SYNTH**: the built-in synthesized piano, no soundfont needed.
- **MIDI OUT**: sends the notes to an external synth, digital piano or music app (*Output
  device*). *Velocity sent* overrides the velocity (AS PLAYED sends it as you played it).

The status line under it says what is playing the notes (*Ready: …*) or, after you pick
another, what SAVE will switch to. **TEST SOUND** plays a note on the instrument in use. The
volumes (Master, Notes, Menu music, Sound effects) are on the same page and change as you
move them. Nothing is kept until you press **SAVE**; BACK or ESC puts the volumes back and
drops the other changes.

## 👁️ Highway

Settings → **HIGHWAY** shows a live preview while you change the note speed, the perspective, the
note colours (by hand, rainbow, or the classic white and grey), where the letters are (on the piano,
on the falling notes too, or off) and the effects (SIMPLE is easier on slow computers).

**Menu music:** put one MIDI file in `songs/_menu_music/`.
**Custom sound effects:** replace the WAV files in `sfx/` (see `sfx/README.txt`).

---

## 🔄 Updates

Settings → GAME → **UPDATES** shows the version you have. **CHECK FOR UPDATES** asks GitHub right
away whether a newer KeyFall is out, and while the game is open it also checks by itself once
a week (never during a song). When there is one, the button becomes **DOWNLOAD vX.Y.Z** and
the main menu shows **UPDATE vX.Y.Z** in its top-right corner (or press **U**): both open that
release's page in your browser. Unzip the new version into a new folder and copy your
`savegame.json` and any songs you added into it.

The check is a single request to GitHub's public releases API. It sends nothing about you or
your computer, and it never downloads or installs anything by itself.

---

## 🎵 Songs

KeyFall comes with 59 classical piano pieces, from *Twinkle, Twinkle* and *Ode to Joy* over *Für Elise*,
*Clair de Lune* and the *Moonlight* and *Pathétique* sonatas to Chopin's études and Liszt's *Hungarian
Rhapsody*. Their MIDI files are free to share: `songs/CREDITS.txt` lists who made them and under which
licence.

**Every song has four levels.** EASY is the tune and a simple bass, one note per hand, and slower where
the tune would get lost otherwise. MEDIUM and HARD come closer to the original, and in a piece that
isn't hard by itself, the higher levels add octaves and broken chords. Levels that have no file are
arranged by the game from the ones that do. The number on each level says how hard it is, from 1 (first
lesson) to 10 (concert pianist).

Many MIDI files play every note equally loud. The game gives those the dynamics a pianist would: the
tune above its accompaniment, the beats a little stronger, and swells where the music climbs.

**Your own songs:** drop `.mid` files into `songs/`, one is enough. See `songs/HOW_TO_ADD_SONGS.txt` for
levels, titles and covers. `tools/make_levels.py` writes the arranged levels out as MIDI files, if you
want to improve them by hand.

---

## 📦 Build Windows EXE

Double-click **BUILD_EXE.bat** (or run `python build_release.py`). It installs the pinned
build tools, builds with PyInstaller and updates `dist/KeyFall/`. Your savegame and any songs
you added there are kept. `python build_release.py --zip --selftest` also writes the release
zip and runs the automated smoke test against the built EXE.

## 🚀 Publishing a Release

Double-click **RELEASE.bat** and enter a version (e.g. `1.1.0`). It pushes your commits and a
`v1.1.0` tag. GitHub Actions then builds the EXE on a clean Windows machine, runs the
self-test, and publishes `KeyFall-v1.1.0-windows.zip` on the
[Releases page](https://github.com/Royalkiller2222/KeyFall/releases).
Versions with a hyphen (`1.1.0-beta.1`) are published as pre-releases.

Without the .bat: `git tag v1.1.0` then `git push origin v1.1.0`.

Every push that changes the game also runs the tests and the same build + self-test (the **Build**
workflow); the zip can be downloaded from that run for 7 days. The tests of the game's logic take a
second or two: `python -m unittest discover tests`.

---

## 🔧 Troubleshooting

**MIDI piano not detected?**
- Settings → GAME → *Keyboard* shows what the game sees, and lets you pick another device
- Close other music software: Windows lets only one program use a MIDI device
- Install your piano's USB driver if required
- Check Device Manager to confirm it's recognized as a MIDI device

**No sound, or the wrong instrument?**
Settings → SOUND → INSTRUMENT = **SOUNDFONT** (press SAVE if you changed it), then check the status
line under it and press TEST SOUND. If the selected soundfont is missing, KeyFall falls back
to another installed one (pianos first).

**The game closed unexpectedly?**
Details are saved in `keyfall_crash.txt` next to the game. Please include it when
reporting a bug.

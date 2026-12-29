# 🎹 KEYFALL — Quick Start

## Easiest — download the game
Get the latest KeyFall-...-windows.zip from
**https://github.com/Royalkiller2222/KeyFall/releases**, unzip it and run **KeyFall.exe**.
No Python needed. (If Windows SmartScreen warns you: More info → Run anyway.)

---

## Or run from source

### Step 1 — Install Python 3.12 (one time only)
Download and install Python from: **https://www.python.org/downloads/**

> ⚠️ During install, check the box that says **"Add Python to PATH"**

### Step 2 — Double-click to play
Double-click **`PLAY_KEYFALL.bat`**

The first launch installs everything automatically (~1 minute) and downloads the piano
sound (~35 MB). Every launch after that starts instantly.

---

## Your keyboard
A MIDI piano works as soon as you plug it in. Without one, play on the computer keyboard:

    Right hand:   2 3   5 6 7        Left hand:   S D   G H J
                 Q W E R T Y U                   Z X C V B N M

The letters are shown on the piano on screen and light up when their notes come near. They play
in whatever octave the song needs. You can also click the piano with the mouse.

---

## 🎯 Modes
- **WATCH** 🟠 — The song plays itself: watch and listen (not scored)
- **LEARN** 🔵 — The song waits until you play the notes at the hit line
- **PERFORM** — The song keeps going; misses cost points and break your combo

Every song has four levels, from EASY (just the tune and a simple bass) to EXTREME. You can also
play one hand while the game plays the other, and slow a song down.

---

## 🎮 Controls

| Key | Action |
|-----|--------|
| ↑ ↓ | Navigate menus |
| ENTER | Select |
| ESC | Back / pause a song |
| F | Find a song (then type) |
| TAB | Sort the songs |
| ← → | Level (in the song list) |
| M / H / [ ] | Mode / hands / speed (in the song list) |
| - + / P | Reverb / sustain of the song (saved per song) |
| F5 / F10 | Restart / end the song |
| ← → / [ ] / L | In WATCH and LEARN: jump 5 seconds / slower, faster / loop a part |
| F11 | Fullscreen |
| U | Get the new version (main menu, when one is out) |

The bar at the bottom of each menu shows the keys it uses. Click them, too: the whole game
works with just the mouse, and the mouse's back button works as ESC. During a song, move
the mouse to get its keys as buttons.

**Free Play** (main menu) is a piano to play freely: use your MIDI piano, click the keys,
or type the letters shown on them. ← → change the octave, SPACE is the sustain pedal.

---

## Add your songs
Drop any `.mid` or `.midi` files into the **`songs\`** folder. One file is enough: the game
arranges the other levels from it. See `songs\HOW_TO_ADD_SONGS.txt`.

---

## 🔄 Updates
While it's open, KeyFall checks GitHub for a new version once a week. To check right away:
Settings → GAME → **CHECK FOR UPDATES**. When one is out, click **UPDATE** at the top
right of the main menu (or press U) to open its download page. Unzip it into a new folder
and copy your `savegame.json` and your songs into it. Nothing personal is sent, and nothing
is downloaded or installed by itself.

---

## ❓ Troubleshooting
- **MIDI piano not detected** → Settings → GAME → Keyboard shows what the game sees. Close other
  music programs: Windows lets only one of them use the piano
- **No sound** → Settings → SOUND → INSTRUMENT: check the status line and press TEST SOUND
- **"Python not found"** → Reinstall Python and check "Add to PATH"
- **Game closed by itself** → Open `keyfall_crash.txt` next to the game for details

KeyFall - Custom Sound Effects
==============================

Drop replacement WAV files here to customize sounds.
The game loads these at startup — replace any file and relaunch.

Files:
  click.wav         — plays when you change a choice (Settings, pause menu)
  hover.wav         — plays when you move through a menu
  confirm.wav       — plays when you pick something in a menu
  back.wav          — plays when you leave a menu
  song_start.wav    — plays when a song starts (before the countdown)
  miss.wav          — plays when you press a wrong key or miss a note
  perfect.wav, great.wav, good.wav
                    — play for the notes you hit (with Settings → HIT SOUNDS on)
  milestone.wav     — plays when your combo reaches a milestone
  fanfare.wav       — plays for a full combo and for a new level
  song_complete.wav — plays when you finish a song

Requirements:
  - WAV format (.wav)
  - Stereo or mono (both work)
  - Any sample rate (resampled automatically by pygame)
  - Keep volumes reasonable — the game respects your SFX volume setting

If a file is missing or corrupt, the game uses its built-in synthesized
version instead.

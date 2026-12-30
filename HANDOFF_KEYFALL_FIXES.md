# KeyFall: handoff note for the Claude Code session on the PC

Read this first. It says what was changed in KeyFall away from this PC, and why.
This note is not part of the game. It is the last commit of the branch and holds nothing else, so
that it can be left out: merge the commit before it, `10a3b62`, as shown below.

- **Start commit:** `5b1bd9d` ("Add 58 classical piano pieces, each with four levels"), `main` on
  Dec 30, 2026. GitHub's Build #16 for that commit passed.
- **Branch on GitHub with these changes:** `claude/keyfall-review-fixes-8sgnn3`. It has two
  commits on top of the start commit: `10a3b62` with all the fixes and tests, then this note.
  `main` was not touched, and there is no pull request, tag or release.
- **What was asked for:** finish the two reviews of everything that changed since v1.3.0
  (`5708d72`) that were cut off on Dec 28, and fix the real bugs. No new features, no release.

## Getting the changes

1. Run `git status` first. Commit or set aside any changes of the PC's own before merging.
2. Fetch the branch, and read this note without checking anything out:

   ```
   git fetch origin
   git show origin/claude/keyfall-review-fixes-8sgnn3:HANDOFF_KEYFALL_FIXES.md
   ```

3. Merge the fixes without this note:

   ```
   git switch main
   git merge 10a3b62
   ```

   If the PC's `main` is still at `5b1bd9d`, this just moves it forward. If it has moved on, git
   makes a normal merge, and any conflicts can only be in the six files listed below.
4. Run `py -3.12 -m unittest discover tests`. It should say 54 tests, OK.

If the whole branch was merged by mistake, drop the note again:
`git rm HANDOFF_KEYFALL_FIXES.md`, then commit.

There is also a `keyfall-fixes.zip` with the same changes. Use the branch or the zip, not both.

GitHub has not built this branch: the Build workflow runs on pushes to `main` that touch the game,
on pull requests and by hand. The Windows EXE is first built and self-tested when the fixes are
pushed to `main`. This note doesn't ask for that push: when to do it is the owner's choice.

## Files changed

| File | Why |
|------|-----|
| `game/gameplay.py` | Bugs 1 to 8: which presses count, pausing, loops, jumps, switching mode |
| `game/app.py` | The app's side of bugs 1, 3, 5 and 7: holding a chord's third letter, clearing keys at a jump |
| `game/pause_menu.py` | The MODE row says when switching means the run is no longer scored (bug 4); that text used to be cut off |
| `game/song_organizer.py` | Bug 9 |
| `tests/test_game.py` | 11 new tests (43 before, 54 now) |
| `README.md` | One sentence: switching mode after playing a note makes a run practice |

## Bugs fixed

Bugs 1 to 8 were reproduced by running the original code, and are gone when the same steps run on the
fixed code. Each of the 9 also has a new test that fails on the original code and passes now.

1. **Letter keys, chords:** two letters of a chord of three or more bring in the rest. Pressing the
   third letter as well was a MISS in PERFORM (combo lost, miss sound) and played the next chord's
   note early in LEARN. A perfect run of eight triads got 7 misses and grade C. Now it gets none.
   `brought_in()` in `gameplay.py` remembers the notes that were brought in; `_letter_down` in
   `app.py` lets the letter hold them.
2. **Pausing PERFORM:** after RESUME the last 1.6 seconds come by again. Playing along with them was
   counted as misses. Now such a press is ignored (`_replayed()`). A wrong key still counts.
3. **Practice loop, then PERFORM:** a loop set in LEARN or WATCH kept running after a switch to
   PERFORM, and L can't end it there, so the song never ended. Switching to PERFORM now ends it.
4. **LEARN, then PERFORM at the end:** a song learned note by note and switched to PERFORM for its last
   notes was saved as a PERFORM score and personal best. Now any switch after the first judged note
   makes the run practice: XP yes, score no.
5. **Loop jumping back:** keys lit and long notes sounding at the end of the loop stayed on through
   the next round. They are now cut (`on_loop` in the engine, `_cut_notes()` in the app). The same
   happens for the 5 second jumps, and the sustain pedal stays down if it is held.
6. **Loop or jump past the chosen hand's last note:** jumps stopped at that hand's last note, so all
   notes of the other hand in between sounded at once (15 in the test). Now the jump goes where it should.
7. **Choosing a hand with no notes** (own songs with one line): "WELL DONE!" came up at the start,
   and every jump went to the start. Both are gone.
8. **LEARN waiting for a chord, then WATCH:** that chord was skipped in silence. Now the game plays it.
9. **Song file with a space or dot before `.mid`** (`My song .mid`) dropped loose into `songs/`:
   Windows can't make a folder with such a name, and the error would have stopped the game at start.
   This one was traced through the code and Windows' naming rules, not seen on Windows. The folder name
   is now trimmed, and an error there can no longer stop the start. It is older than v1.3.0.

## Tests run (Linux, Python 3.12, the pinned packages, no screen, no sound)

- Unit tests: 54 of 54 pass, run again on the commit in the branch. On the original game code the
  43 old ones pass and 9 of the 11 new ones fail, as they should; the other 2 guard against the
  fixes going too far.
- The game's self-test (`game/selftest.py`): RESULT PASSED, 44 checks, 62 songs, 248 charts, about
  123 to 125 FPS. The same as before the changes. Also run again on the branch's files.
- Random keys and clicks through all screens: 3 runs on the fixed code, about 34,500 frames, no crash.
- All 62 songs: every song's four levels rise in difficulty, none is empty or broken.
- 87 random or damaged MIDI files: no crash.

## Not tested, needs this PC

- Real sound, and FluidSynth (the tests used the built-in sampler).
- A real MIDI keyboard or MIDI output, its pedal, unplugging it.
- The Windows EXE made from these changes, and the .bat files.

## Found and left alone

- Timing windows are measured in song time, so at 50% speed they are twice as wide in real time.
  The same in v1.3.0, and each speed keeps its own best scores.
- A sustain pedal held through a pause has to be pressed again.
- With ANY OCTAVE on, the exact key's note wins over a nearer note in another octave.
- Gymnopédie No. 1 has chords on EASY, because its EASY level is the original file.
- With two MIDI keyboards of the same name, unplugging one isn't noticed.
- A damaged MIDI file can hold velocities over 127. The sound code limits them, so nothing breaks.

## Try by hand

1. PERFORM with the letter keys: press all three letters of the chords. No miss, combo keeps going.
2. Pause PERFORM mid-song, resume, and play along with the notes that come by again.
3. LEARN: set a loop with L, L over long notes and listen when it jumps back. Then switch to PERFORM.
4. A MIDI keyboard with its pedal: hold the pedal through a loop jump, then unplug and replug it.
5. The same with the FluidSynth sound engine.

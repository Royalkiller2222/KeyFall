"""
Turns one MIDI file into a KeyFall song folder with all four levels.

    py -3.12 tools/make_levels.py SOURCE.mid "songs/Folder Name" --title "Für Elise"
        --author "Ludwig van Beethoven" --work "WoO 59" --credit "Who made the file"
        --source "https://where.it/came/from" --licence "CC BY 4.0"

The source is copied unchanged as the level it is about as hard as (or --level), and the other
three are arranged from it by game/arranger.py. The game does the same for songs that lack a
level; having the files means you can open and improve them in any MIDI editor.
"""

import argparse
import bisect
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from game import arranger                                        # noqa: E402
from game.constants import LEFT, RIGHT                           # noqa: E402
from game.midi_file import read_midi, write_midi                 # noqa: E402
from game.midi_handler import MidiParser                         # noqa: E402


def tick_map(mid):
    """Function: seconds -> tick, from the file's tempo changes."""
    ticks, secs, tempos = [0], [0.0], [500000]
    for tick, tempo in mid.tempos:
        if tick == ticks[-1]:
            tempos[-1] = tempo
            continue
        secs.append(secs[-1] + (tick - ticks[-1]) * tempos[-1] / (mid.ticks_per_beat * 1e6))
        ticks.append(tick)
        tempos.append(tempo)

    def to_tick(sec):
        k = max(0, bisect.bisect_right(secs, sec) - 1)
        return round(ticks[k] + (sec - secs[k]) * mid.ticks_per_beat * 1e6 / tempos[k])
    return to_tick


def write_level(path, source, song, title, texts):
    """Write an arranged level with the source's own ticks, tempos and meters."""
    mid = read_midi(source.filename)
    slow = source.bpm / song.bpm
    to_tick = tick_map(mid)
    parts = []
    for name, chan, hand in (("Right hand", 0, RIGHT), ("Left hand", 1, LEFT)):
        parts.append((name, chan, [(n.pitch, to_tick(n.time_sec / slow),
                                    to_tick((n.time_sec + n.duration_sec) / slow), n.velocity)
                                   for n in song.notes if n.hand == hand]))
    tempos = [(tick, min(0xFFFFFF, round(tempo * slow))) for tick, tempo in mid.tempos]
    if not tempos or tempos[0][0] > 0:
        tempos.insert(0, (0, round(500000 * slow)))
    write_midi(path, mid.ticks_per_beat, tempos, mid.meters, parts, title, texts)


INFO = ("title", "author", "work", "credit", "source", "licence")


def make_song(source_path, folder, level=None, **info):
    """info: what goes into info.txt (see INFO). Returns {level: rating}."""
    source = MidiParser.parse(source_path)
    if source is None or not source.notes:
        raise SystemExit(f"no notes in {source_path}")
    arranger.judge(source)
    source.difficulty = level or source.fits
    os.makedirs(folder, exist_ok=True)
    out = {}
    for lv, song in arranger.fill_levels({source.difficulty: source}).items():
        path = os.path.join(folder, lv.lower() + ".mid")
        if song is source:
            shutil.copyfile(source_path, path)
        else:
            texts = [f"{lv} level, arranged with KeyFall"
                     + (f" from the file by {info['credit']}" if info.get("credit") else "")]
            texts += [info[key] for key in ("source", "licence") if info.get(key)]
            write_level(path, source, song, f"{info['title']} ({lv.lower()})", texts)
        out[lv] = song.rating
    with open(os.path.join(folder, "info.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.writelines(f"{key}: {info[key]}\n" for key in INFO if info.get(key))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source_file")
    ap.add_argument("folder")
    for key in INFO:
        ap.add_argument(f"--{key}", default="")
    ap.add_argument("--level", choices=arranger.LEVELS)
    args = vars(ap.parse_args())
    args["title"] = args["title"] or os.path.basename(args["folder"])
    print(make_song(args.pop("source_file"), args.pop("folder"), args.pop("level"), **args))

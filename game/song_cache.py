"""
KeyFall - the song cache: parsed songs and arranged levels, so that the work is done once and
not on every start.

It is one database file. (With a file per chart, Windows' virus scanner took longer to look at
them all than the game took to read them.) What the menus show is read at the start, the notes of
a chart when it is opened. Everything in here can be made again, so when the file is damaged it
is started afresh, and when the folder can't be written the game does without.
"""

import json
import os
import sqlite3
import time
import zlib


class SongCache:
    SAVE_SEC = 2.0                       # during a long scan, so that quitting it loses little

    def __init__(self, path: str):
        self.path = path
        self._db = None
        self._facts = {}                 # name -> (key, facts), for every chart in the file
        self._used = set()               # names asked for since the last tidy()
        self._saved = time.perf_counter()
        for _ in range(2):
            try:
                self._open()
                return
            except (sqlite3.Error, OSError, ValueError) as e:
                print(f"[Songs] Cache unusable, starting a new one: {e}")
                self.close()
                try:
                    os.remove(path)
                except OSError:
                    pass

    def _open(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._db = sqlite3.connect(self.path, timeout=1.0, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode = MEMORY")     # quick rather than safe: see above
        self._db.execute("PRAGMA synchronous = OFF")
        self._db.execute("CREATE TABLE IF NOT EXISTS charts"
                         " (name TEXT PRIMARY KEY, key TEXT, facts TEXT, notes BLOB)")
        self._facts = {name: (key, json.loads(facts)) for name, key, facts in
                       self._db.execute("SELECT name, key, facts FROM charts")}

    def _try(self, sql, *args):
        """Run a statement; None when the file can't be used."""
        try:
            return self._db.execute(sql, args) if self._db else None
        except sqlite3.Error as e:
            print(f"[Songs] Cache: {e}")
            return None

    def facts(self, name: str, key: str):
        """What was stored about a chart, or None if it isn't there or its file has changed."""
        self._used.add(name)
        have = self._facts.get(name)
        return have[1] if have and have[0] == key else None

    def notes(self, name: str, key: str):
        """A chart's notes as they were stored, or None."""
        row = self._try("SELECT notes FROM charts WHERE name = ? AND key = ?", name, key)
        row = row.fetchone() if row else None
        try:
            return json.loads(zlib.decompress(row[0])) if row else None
        except (zlib.error, ValueError):
            return None

    def store(self, name: str, key: str, facts: dict, notes):
        self._facts[name] = (key, facts)
        packed = zlib.compress(json.dumps(notes, separators=(",", ":")).encode(), 1)
        self._try("INSERT OR REPLACE INTO charts VALUES (?, ?, ?, ?)",
                  name, key, json.dumps(facts), packed)
        if time.perf_counter() - self._saved > self.SAVE_SEC:
            self._commit()

    def tidy(self):
        """After a scan: forget the charts that are gone, and save."""
        for name in set(self._facts) - self._used:
            del self._facts[name]
            self._try("DELETE FROM charts WHERE name = ?", name)
        self._used.clear()
        self._commit()

    def _commit(self):
        self._saved = time.perf_counter()
        try:
            if self._db:
                self._db.commit()
        except sqlite3.Error as e:
            print(f"[Songs] Cache: {e}")

    def close(self):
        if self._db:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
        self._db = None

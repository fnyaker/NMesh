"""
Which settings this process runs with, beside the ones its file names.

The file is what the *next* start will read. Comparing a save with the file
alone answered "what did this save change?", and nothing answered "what is
still waiting?": reload the page, and a port that moved an hour ago looked in
force. So the values the process started with are kept here, moved when
something puts a new one into force, and compared with the file on demand.

A flag wins over the file, so a setting given on the command line is not
waiting for anything and cannot be set from here (``fixed``).

It lives as long as the process: a restart empties it because a restart reads
the file.
"""
from __future__ import annotations

import os
import threading

from .. import config as node_config


class InForce:
    def __init__(self, path: str | None, started=None, fixed=()) -> None:
        self._path = path or ""
        self.fixed = frozenset(name for name in fixed
                               if name in node_config.SETTINGS)
        if started is None:         # nobody said: the file, as it is now
            started, _problems = (node_config.load(self._path) if self._path
                                  else ({}, []))
        self._values = node_config.defaults()
        for name in node_config.SETTINGS:
            if name in started:
                self._values[name] = self._as_filed(name, started[name])
        self._lock = threading.Lock()
        self._read = None           # (what the file was, what waited then)

    @staticmethod
    def _as_filed(name: str, value):
        """A flag as the file's parser would have read it."""
        try:
            return node_config.validate(name, value)
        except Exception:           # noqa: BLE001 — shown as it was given
            return value

    def value(self, name: str):
        with self._lock:
            return self._values.get(name)

    def took(self, updates: dict) -> None:
        """The running node has just been given these."""
        with self._lock:
            self._values.update((name, value) for name, value in updates.items()
                                if name in node_config.SETTINGS)
            self._read = None

    def waiting(self) -> list:
        """The settings the file changes and this process does not follow:
        what a restart is needed for. Sorted, empty on a node with no file."""
        if not self._path:
            return []
        try:
            stat = os.stat(self._path)
            seen = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        except OSError:
            seen = None
        with self._lock:
            if self._read is not None and self._read[0] == seen:
                return list(self._read[1])
        stored, problems = node_config.load(self._path)
        filed = {**node_config.defaults(), **stored}
        with self._lock:
            if problems and not stored and self._read is not None:
                return list(self._read[1])      # unreadable says nothing
            names = sorted(
                name for name in node_config.SETTINGS
                if name not in node_config.LIVE and name not in self.fixed
                and filed[name] != self._values[name])
            self._read = (seen, names)
            return list(names)

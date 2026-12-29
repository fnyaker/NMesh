"""
What a page had in front of it when it changed a setting.

Two tabs open the settings; one saves; the other, still showing what it read an
hour ago, saves too. If both touched the same setting, or the second sends back
its whole form, the first change is undone and nobody is told.

A **revision** goes out with the settings and comes back with an edit. It is a
digest of each value rather than a counter, so it says *which* settings moved
in between, needs nothing remembered here, and still holds after a restart. A
page treats it as opaque.

Pages from before it existed send no revision and, up to 0.4.123, every field
of the form. Those are read by :class:`Replaced`: a whole form that carries a
value this node has since replaced is an old page speaking from memory. A
caller naming one setting (``nmeshctl``, a script) means it, and is taken at
its word.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import json
import threading

from .. import config as node_config

_VERSION = "1."
_NAME, _VALUE = 2, 3        # bytes of digest kept for a name, for a value
MAX_LENGTH = 1024           # what a `line` parameter carries


def _digest(text: str, size: int) -> bytes:
    return hashlib.sha256(text.encode("utf-8", "replace")).digest()[:size]


def _value_digest(value) -> bytes:
    return _digest(json.dumps(value, sort_keys=True, default=str), _VALUE)


def of(values: dict) -> str:
    """The revision of these settings, for a page to hand back."""
    packed = b"".join(_digest(name, _NAME) + _value_digest(values.get(name))
                      for name in node_config.SETTINGS)
    return _VERSION + base64.urlsafe_b64encode(packed).decode("ascii")


def _read(revision: str) -> dict:
    """``{name digest: value digest}``. ``ValueError`` when it is not one."""
    if not revision.startswith(_VERSION):
        raise ValueError("not a revision this node gave out")
    try:
        packed = base64.b64decode(revision[len(_VERSION):], altchars=b"-_",
                                  validate=True)
    except ValueError:
        raise ValueError("not a revision this node gave out") from None
    size = _NAME + _VALUE
    if len(packed) % size:
        raise ValueError("not a revision this node gave out")
    return {packed[at:at + _NAME]: packed[at + _NAME:at + size]
            for at in range(0, len(packed), size)}


def moved_since(revision: str, values: dict, names) -> list:
    """Which of ``names`` no longer hold what they did at ``revision``. One the
    revision does not mention was never shown, and counts as moved."""
    then = _read(revision)
    return [name for name in names
            if then.get(_digest(name, _NAME)) != _value_digest(values.get(name))]


class Replaced:
    """The values each setting has had since this process started, bounded."""

    PER_SETTING = 16

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict | None = None
        self._gone: dict = {}

    def see(self, values: dict) -> None:
        """The settings as the file has them now, whoever changed them."""
        with self._lock:
            before, self._last = self._last, dict(values)
            if before is None:
                return
            for name in node_config.SETTINGS:
                if before.get(name) != values.get(name):
                    self._gone.setdefault(name, collections.deque(
                        maxlen=self.PER_SETTING)).append(before.get(name))

    def put_back(self, sent, before: dict, merged: dict) -> list:
        """The settings a form without a revision would put back. Empty unless
        ``sent`` names most of what a form shows."""
        whole = sum(1 for spec in node_config.SETTINGS.values() if spec[2])
        if len(sent) * 2 < whole:
            return []
        with self._lock:
            return [name for name in node_config.SETTINGS
                    if merged.get(name) != before.get(name)
                    and merged.get(name) in self._gone.get(name, ())]

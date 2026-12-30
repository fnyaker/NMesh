"""
The running version, and how to compare two of them.

Kept as a plain constant rather than read from ``pyproject.toml``: a node may
run from a zipapp or from a tree that never carried the packaging metadata, and
"which version am I?" must always have an answer. ``tests/test_updater.py``
checks that ``pyproject.toml`` agrees with this file, so the two cannot drift.
"""
from __future__ import annotations

import re

__version__ = "0.6.0"

# Releases are tagged ``vX.Y.Z`` (see .github/workflows/release.yml). Anything
# after the numbers (``-rc1``, ``+build``) is kept but only used to break ties
# against an otherwise identical version.
_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)$")


def parse(text) -> tuple | None:
    """``"v1.2.3"`` → ``(1, 2, 3, "")``. ``None`` for anything unparseable.

    Refusing to guess matters: an unreadable tag must never look *newer* than
    what is running, or a node would happily "upgrade" to something it cannot
    identify."""
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.match(text.strip())
    if match is None:
        return None
    major, minor, patch, suffix = match.groups()
    try:
        return (int(major), int(minor or 0), int(patch or 0), suffix or "")
    except ValueError:
        return None

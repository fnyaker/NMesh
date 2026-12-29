"""
A state file that is never overwritten by somebody who could not read it.

:mod:`src.safe_file` writes one file whole and tells *absent* from
*unreadable*. This is the memory between the two: a store reads its file once
at start and writes it for the rest of its life, so what the read said has to
still be known when the write comes.

  - **Absent**: an empty state. Writes go ahead.
  - **Unreadable** (no descriptors left, a disk error): somebody's data. The
    node runs without it, and every write is refused until a read succeeds.
  - **Damaged** (it reads, and it is not what this store writes): moved aside,
    never deleted, and the store starts again. If it cannot be moved, it is
    treated like the unreadable one.

Either way it is said once in the log, by name.
"""
from __future__ import annotations

import errno
import json
import os
import time

from . import faults, safe_file

# A transient failure is usually over by the time it is asked again.
READ_ATTEMPTS = 3
READ_PAUSE = 0.05


class StateFile:
    """One path, its size ceiling, and whether it may be written over."""

    def __init__(self, path: str, max_bytes: int) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.blocked = False

    def _note(self, message: str, cause: BaseException | None = None) -> None:
        text = f"{self.path}: {message}"
        faults.note(f"state file {os.path.basename(self.path)}",
                    OSError(f"{text} ({cause})" if cause else text))

    def read(self) -> bytes | None:
        """The content; ``None`` when there is none to use. ``OSError`` when
        it is there and cannot be read."""
        for attempt in range(READ_ATTEMPTS):
            size = 0
            try:
                # Sized first: a read asked for the ceiling allocates it.
                size = os.stat(self.path).st_size
                data = safe_file.read(self.path, min(size, self.max_bytes))
            except FileNotFoundError:
                data = None
            except (OSError, ValueError) as exc:
                if size > self.max_bytes:
                    self.set_aside(f"larger than {self.max_bytes} bytes")
                    if self.blocked:
                        raise OSError(errno.EFBIG, "too large to read",
                                      self.path) from None
                    return None
                if attempt + 1 < READ_ATTEMPTS:
                    time.sleep(READ_PAUSE)
                    continue
                self.blocked = True
                self._note("cannot be read; it will not be written over", exc)
                if isinstance(exc, ValueError):     # replaced while we looked
                    raise OSError(errno.EIO, str(exc), self.path) from None
                raise
            self.blocked = False
            return data

    def set_aside(self, why: str) -> None:
        """What was read is damaged: keep it under another name."""
        kept = safe_file.set_aside(self.path)
        self.blocked = kept is None
        self._note(f"damaged ({why}); " + (
            f"kept as {os.path.basename(kept)}, starting again without it"
            if kept else "it could not be moved and will not be written over"))

    def write(self, data) -> None:
        """Replace the file, or raise ``OSError`` and leave it as it was."""
        if self.blocked:
            raise OSError(errno.EIO, "not written: the file there could not "
                                     "be read", self.path)
        if isinstance(data, str):
            data = data.encode("utf-8")
        if len(data) > self.max_bytes:
            # It would be refused at the next read, which is losing it all.
            raise OSError(errno.EFBIG, "too large to be read back", self.path)
        safe_file.write_atomic(self.path, data)

    def read_json(self) -> dict | None:
        """The JSON object in the file, or ``None``. Never raises."""
        try:
            data = self.read()
        except OSError:
            return None
        if data is None:
            return None
        try:
            document = json.loads(data)
        except (ValueError, RecursionError):
            document = None
        if not isinstance(document, dict):
            self.set_aside("not a JSON object")
            return None
        return document

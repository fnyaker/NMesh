"""
Writing a file so that it is either the old one or the new one — never half.

Every piece of state this node keeps (its identity, its certificates, its
sessions, an app's drawer, the settings) goes to disk through here. There used
to be a copy of this dance in each module, and each copy had a different hole:
one ignored a short ``write``, which on a nearly full disk is how a truncated
file replaced a good one with success reported; another shared one temporary
name between two writers; another never reached the platter before the rename.

The other half is reading. **Absent and unreadable are not the same answer.**
A file that is not there is an empty state; a file that is there and cannot be
read is somebody's data, and treating it as empty means the next save destroys
it. :func:`read` returns ``None`` for the first and raises for the second.

Standard library only, and nothing of the project: the identity is written
before anything else of the node exists.
"""
from __future__ import annotations

import os
import re
import tempfile
import time

try:
    import fcntl
except ImportError:                       # no POSIX locks on this platform
    fcntl = None

# Copies of a damaged file kept beside the original, oldest dropped first.
MAX_DAMAGED_COPIES = 3
_DAMAGED = ".damaged-"
_UNFINISHED = re.compile(r"\..+\.[a-z0-9_]{8}\.tmp")     # as `mkstemp` names them
LOCK_FILE = ".nmesh-instance.lock"


def write_all(descriptor: int, data) -> None:
    """Write every byte or raise. ``os.write`` may legally write fewer than
    asked — a nearly full disk does — and says so only in its return value."""
    view = memoryview(data).cast("B")
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("the disk accepted no more data")
        view = view[written:]


def sync_directory(directory: str) -> None:
    """Make a rename in ``directory`` survive a power cut, where possible."""
    try:
        descriptor = os.open(directory or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass                              # some filesystems refuse; not fatal
    finally:
        os.close(descriptor)


def write_atomic(path: str, data, mode: int = 0o600) -> None:
    """Replace ``path`` with ``data``, or raise and leave ``path`` untouched.

    A unique temporary name in the same directory: two writers never share
    one, and the rename never crosses a filesystem. A symlink is followed, so
    a file an operator keeps elsewhere is updated there, not replaced here."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    path = os.path.realpath(path)
    directory = os.path.dirname(path)
    descriptor, tmp = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=directory)
    try:
        try:
            write_all(descriptor, data)
            os.fchmod(descriptor, mode)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    sync_directory(directory)


def clear_unfinished(directory: str) -> None:
    """Remove what a write cut by a power failure left behind. Only for whoever
    holds the directory (:func:`lock_instance`): these are somebody's bytes on
    their way otherwise. Not litter alone — one may hold a private key."""
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if _UNFINISHED.fullmatch(name):
            try:
                os.unlink(os.path.join(directory, name))
            except OSError:
                pass


def read(path: str, max_bytes: int) -> bytes | None:
    """The file's content, or ``None`` when there is no such file.

    Raises ``OSError`` when it exists and cannot be read, and ``ValueError``
    when it is larger than ``max_bytes`` — neither is an empty state."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(max_bytes + 1)
    except FileNotFoundError:
        return None
    if len(data) > max_bytes:
        raise ValueError(f"{path} is larger than {max_bytes} bytes")
    return data


def set_aside(path: str) -> str | None:
    """Move a file whose *content* is damaged out of the way, and return where.

    Never deletes the evidence of the last few times: what is unreadable to
    this version may be recoverable by hand. ``None`` when it could not be
    moved, and then the caller must not write over it either."""
    directory, name = os.path.split(os.path.abspath(path))
    prefix = name + _DAMAGED
    target = os.path.join(directory, f"{prefix}{time.time_ns()}")
    try:
        os.replace(path, target)
    except OSError:
        return None
    try:
        older = sorted(entry for entry in os.listdir(directory)
                       if entry.startswith(prefix)
                       and entry[len(prefix):].isdigit())
        for entry in older[:-MAX_DAMAGED_COPIES]:
            os.unlink(os.path.join(directory, entry))
    except OSError:
        pass
    sync_directory(directory)
    return target


class AlreadyLocked(OSError):
    """Another live process holds this lock."""


class FileLock:
    """An advisory lock held for as long as this object (or process) lives.

    The kernel drops it when the process dies, however it dies, so there is no
    stale lock to clean up and no pid to guess about. The file itself is left
    behind on purpose: unlinking a lock file is how two holders happen. The
    descriptor is close-on-exec, so a node that re-executes itself takes the
    lock again rather than finding its own."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._descriptor: int | None = None

    def acquire(self) -> "FileLock":
        if self._descriptor is not None:
            raise AlreadyLocked(f"{self.path} is already held here")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.path, flags, 0o600)
        if fcntl is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(descriptor)
                raise AlreadyLocked(
                    f"{self.path} is held by another process") from None
            except OSError:
                pass          # a filesystem without locks: run, unprotected
        self._descriptor = descriptor
        return self

    def release(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None

    def __enter__(self) -> "FileLock":
        return self if self._descriptor is not None else self.acquire()

    def __exit__(self, *_exc) -> None:
        self.release()


def lock_instance(state_dir: str) -> FileLock:
    """One node per identity: the lock on the directory that holds it."""
    return FileLock(os.path.join(state_dir, LOCK_FILE)).acquire()

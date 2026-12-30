"""
Which version runs: installing one, proving it, going back.

The design is ``Docs/Architecture/updates.md`` ("On disk", "The step"). This
file is copied to ``<prefix>/boot.py`` and run **by path**, before every start,
by whatever Python the machine has. So: standard library only, Python 3.9
syntax, nothing of the project imported. The node and ``install.sh`` use the
same :class:`Versions`.

In a system install the step is root and everything under ``<data>`` belongs to
an account that may be hostile: it is read by :func:`_read_at` and
:func:`_copy_file` and nothing else, and checked only once it is a copy the
node cannot reach.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

try:
    import fcntl
except ImportError:
    fcntl = None

FORMAT = 1
MAX_TRIAL_BOOTS = 3          # starts a version gets to prove itself
HEALTHY_AFTER = 120.0        # up this long is proven, if it needs no link
LINK_WITHIN = 1800.0         # a node that was on the mesh has this long to be back
MAX_REFUSED = 16
MAX_REASON = 300
MAX_ACCEPTED = 16
MAX_STATE = 64 * 1024
BY_A_PERSON = "a person went back"
MAX_NOTE = 4 * 1024
MAX_ENVELOPE = 48 * 1024
MAX_ARTIFACT = 64 * 1024 * 1024
MAX_TREE = 256 * 1024 * 1024
MAX_FILES = 16384
MAX_DEPTH = 32
LOCK_WAIT = 10.0             # what a start waits for an installation under way
CHECK_TIMEOUT = 120.0
TRY_TIMEOUT = 120.0
ROOM = 256 * 1024            # kept on the disk for the day it is full
BUILD_TIMEOUT = 3600.0       # liboqs compiled on a small machine

# What `boot.py step` exits with. Anything else is a step that failed, and the
# start goes on all the same.
PROVEN, ON_TRIAL, WENT_BACK = 0, 10, 11
# What a node under `start.sh` as its parent exits with to be started again.
RESTART_STATUS = 85

_VERSION = re.compile(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(?:[A-Za-z.+-][0-9A-Za-z.+-]{0,31})?")
_ID = re.compile(r"(" + _VERSION.pattern + r")-(?:[0-9a-f]{12}|legacy)")
_VERSION_LINE = re.compile(rb"^__version__\s*=\s*[\"']([^\"'\r\n]{1,64})[\"']", re.M)
_RELEASE_ID = re.compile(r"[0-9a-f]{64}")
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]+")

# What a tree must hold to be started, tried and followed by another.
_NEEDED = ("src/version.py", "src/boot.py", "scripts/nmesh_node.py",
           "scripts/entry.sh", "start.sh")
# In a checkout or an old install, not the program (as src/release_package.py).
_LEFT_OUT_TOP = frozenset({
    "data", "versions", "envs", "current", "previous", "keys.json", "policy.json",
    "state.json", "nmesh.conf", "nmesh.conf.lock", "nmesh.conf.env", "lock",
    "boot.py", "tests", "todo"})
_LEFT_OUT_NAMES = frozenset({"__pycache__", "node_modules", "_oqs", "venv"})
_LEFT_OUT_SUFFIXES = (".pyc", ".pyo", ".pyd", ".egg-info", ".pyz", ".nmpkg",
                      ".key", ".certs", ".sessions", ".id")
# What an install of the layout before had directly in its prefix.
_LEGACY = ("src", "scripts", "start.sh", "install.sh", "requirements.txt",
           "pyproject.toml", "Docs", "docker", "README.md", "AGENTS.md",
           "CLAUDE.md", "LICENSE")
_LEGACY_LEFTOVERS = (".venv", "_oqs", ".nmesh-previous", ".nmesh-failed",
                     ".nmesh-trial.json", ".nmesh-rolledback.json",
                     ".nmesh-update.lock", ".nmesh-boot-guard.py")
_ENTRY_MARK = b"nmesh-entry"            # in scripts/entry.sh and nowhere older


class UpdateError(Exception):
    """This installation cannot be done. The text is for a person.

    ``refuse`` is the id of a version that was good to install and did not
    work: only a person installs that one again."""

    def __init__(self, text: str, refuse: str = "") -> None:
        super().__init__(text)
        self.refuse = refuse


class StateError(ValueError):
    """These bytes are not a state, a request or a note."""


# -- documents, read as hostile ------------------------------------------------

def _clean(value, limit: int = MAX_REASON) -> str:
    return _CONTROL.sub(" ", value).strip()[:limit] if isinstance(value, str) else ""


def _is_id(value) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _version_in(version_id: str) -> str:
    match = _ID.fullmatch(version_id)
    return match.group(1) if match else ""


def _when(value) -> int:
    return value if type(value) is int and 0 <= value < 1 << 53 else 0


def _document(raw: bytes, limit: int) -> dict:
    if len(raw) > limit:
        raise StateError("too large")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise StateError("not JSON") from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise StateError("not a format this version knows")
    return doc


def empty_state() -> dict:
    return {"format": FORMAT, "trial": None, "refused": [], "last": None,
            "switch": None}


def parse_state(raw: bytes) -> dict:
    """``state.json``, every field checked. One that makes no sense makes the
    whole file unreadable: half a decision is not one."""
    doc, state = _document(raw, MAX_STATE), empty_state()
    trial, last, switch = doc.get("trial"), doc.get("last"), doc.get("switch")
    refused = doc.get("refused")
    if trial is not None:
        if (not isinstance(trial, dict) or not _is_id(trial.get("id"))
                or not _is_id(trial.get("from")) or type(trial.get("boots")) is not int
                or not 0 <= trial["boots"] <= 1000):
            raise StateError("bad trial")
        state["trial"] = {"id": trial["id"], "version": _version_in(trial["id"]),
                          "from": trial["from"], "boots": trial["boots"],
                          "needs_link": trial.get("needs_link") is True,
                          "at": _when(trial.get("at"))}
    if switch is not None:
        if (not isinstance(switch, dict) or not _is_id(switch.get("current"))
                or not (switch.get("previous") is None or _is_id(switch["previous"]))):
            raise StateError("bad switch")
        state["switch"] = {"current": switch["current"],
                           "previous": switch.get("previous")}
    if last is not None:
        if (not isinstance(last, dict) or last.get("action") not in ("install", "rollback")
                or last.get("outcome") not in ("trial", "proven", "rolled_back", "failed")):
            raise StateError("bad last")
        state["last"] = {"action": last["action"], "outcome": last["outcome"],
                         "version": _clean(last.get("version"), 64),
                         "reason": _clean(last.get("reason")), "at": _when(last.get("at"))}
    if not isinstance(refused, list) or len(refused) > MAX_REFUSED:
        raise StateError("bad refused")
    for entry in refused:
        if not isinstance(entry, dict) or not _is_id(entry.get("id")):
            raise StateError("bad refused")
        state["refused"].append({
            "id": entry["id"], "version": _version_in(entry["id"]),
            "reason": _clean(entry.get("reason")), "at": _when(entry.get("at"))})
    return state


def parse_request(raw: bytes) -> dict:
    """``request.json``: what the node asks the step to do."""
    doc = _document(raw, MAX_NOTE)
    if doc.get("action") not in ("install", "rollback"):
        raise StateError("unknown action")
    version = doc.get("version")
    return {"action": doc["action"],
            "version": version if isinstance(version, str)
            and _VERSION.fullmatch(version) else "",
            "person": doc.get("person") is True,
            "accept": _release_id(doc.get("accept")),
            "signatures": 1 if doc.get("signatures") == 1 else 2,
            "needs_link": doc.get("needs_link") is True}


def _release_id(value) -> str:
    return value if isinstance(value, str) and _RELEASE_ID.fullmatch(value) else ""


def parse_policy(raw: bytes) -> dict:
    """``policy.json``, which root writes where root owns the program: the releases
    root accepted by name, and whether what a person accepts in the console counts."""
    doc = _document(raw, MAX_NOTE)
    listed = doc.get("releases")
    return {"console": doc.get("console") is True,
            "releases": [each for each in (listed if isinstance(listed, list) else [])
                         if _release_id(each)][-MAX_ACCEPTED:]}


def parse_note(raw: bytes) -> dict:
    """``confirmed``, ``stopped`` or ``gave_up``: which version says so, and why."""
    doc = _document(raw, MAX_NOTE)
    if not _is_id(doc.get("id")):
        raise StateError("no version named")
    return {"id": doc["id"], "reason": _clean(doc.get("reason"))}


# -- files -------------------------------------------------------------------

_READ = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
         | getattr(os, "O_CLOEXEC", 0))
_DIRECTORY = _READ | getattr(os, "O_DIRECTORY", 0)


def _sync_directory(path: str) -> None:
    with contextlib.suppress(OSError):
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _write(path: str, data: bytes, mode: int) -> None:
    """The old file or the new one, never half; the caller holds the lock."""
    directory, name = os.path.split(path)
    tmp = os.path.join(directory, f".{name}.new")
    descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                         | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _sync_directory(directory)


def _open_regular(name, dir_fd=None) -> int | None:
    """A regular file that is not a link, or None. Never waits on a pipe."""
    try:
        descriptor = os.open(name, _READ, dir_fd=dir_fd)
    except OSError:
        return None
    if stat.S_ISREG(os.fstat(descriptor).st_mode):
        return descriptor
    os.close(descriptor)
    return None


def _read_at(dir_fd, name: str, limit: int) -> bytes | None:
    descriptor = _open_regular(name, dir_fd)
    if descriptor is None:
        return None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


def _copy_file(descriptor: int, target: str, mode: int, limit: int, digest=None) -> int:
    """Copy an open file, closing it, and return its size. More than ``limit``
    raises: what the file said about its size is not believed."""
    size = 0
    with os.fdopen(descriptor, "rb") as source, open(target, "xb") as out:
        while True:
            block = source.read(1 << 20)
            if not block:
                break
            size += len(block)
            if size > limit:
                raise UpdateError(f"{os.path.basename(target)} is too large")
            if digest is not None:
                digest.update(block)
            out.write(block)
        os.fchmod(out.fileno(), mode)
    return size


def _copy_tree(source: str, dest: str, only=None) -> str:
    """Copy a program out of a directory somebody else may be writing to, and
    return the digest of what was copied. Links and devices are left out."""
    digest, left = hashlib.sha256(), [MAX_FILES, MAX_TREE]

    def visit(directory: int, target: str, inside: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise UpdateError("this tree is too deep to be a program")
        os.mkdir(target, 0o755)
        for name in sorted(os.listdir(directory)):
            if (name.startswith(".") or name in _LEFT_OUT_NAMES
                    or name.endswith(_LEFT_OUT_SUFFIXES)
                    or not inside and (name in _LEFT_OUT_TOP or name.startswith("invite_")
                                       or only is not None and name not in only)):
                continue
            path = inside + name
            try:
                descriptor = os.open(name, _READ, dir_fd=directory)
            except OSError:
                continue                    # a link, a socket, or gone since
            mode = os.fstat(descriptor).st_mode
            if stat.S_ISDIR(mode):
                try:
                    if "pyvenv.cfg" not in os.listdir(descriptor):
                        visit(descriptor, os.path.join(target, name), path + "/", depth + 1)
                finally:
                    os.close(descriptor)
                continue
            if not stat.S_ISREG(mode) or left[0] <= 0:
                os.close(descriptor)
                if left[0] <= 0:
                    raise UpdateError("this tree has too many files to be a program")
                continue
            left[0] -= 1
            executable = bool(mode & 0o100)
            digest.update(b"\0%d\0" % executable + os.fsencode(path) + b"\0")
            content = hashlib.sha256()
            left[1] -= _copy_file(descriptor, os.path.join(target, name),
                                  0o755 if executable else 0o644, left[1], content)
            digest.update(content.digest())

    root = os.open(source, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    try:
        visit(root, dest, "", 0)
    finally:
        os.close(root)
    return digest.hexdigest()


def _remove(path: str) -> None:
    """Remove a directory, its ``.ready`` first: a half-removed one is a
    leftover, not a version."""
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
        return
    if not os.path.isdir(path):
        return
    ready = os.path.join(path, ".ready")
    if os.path.lexists(ready):
        os.unlink(ready)
        _sync_directory(path)
    shutil.rmtree(path)


def _read_version(tree: str) -> str:
    """What the tree's ``src/version.py`` says, read and never run."""
    raw = _read_at(None, os.path.join(tree, "src", "version.py"), MAX_STATE) or b""
    found = _VERSION_LINE.findall(raw)
    text = found[0].decode("ascii", "replace") if found else ""
    return text if _VERSION.fullmatch(text) else ""


def _numbers(version: str) -> tuple:
    return tuple(int(part) for part in re.findall(r"[0-9]+", version)[:3])


def _why(exc: BaseException) -> str:
    if isinstance(exc, OSError):
        return _clean(exc.strerror or str(exc))
    return _clean(str(exc)) or type(exc).__name__


# -- an installation ----------------------------------------------------------

class Versions:
    """The versions under ``prefix``. ``data`` is the node's state directory,
    ``user`` the account the node runs as when this process is root."""

    def __init__(self, prefix: str, data: str, user: str = "", log=None) -> None:
        self.prefix = os.path.abspath(prefix)
        self.data = os.path.abspath(data)
        self.log = log or (lambda text: print(f"[nmesh] {text}", flush=True))
        self._account = self._find_account(user)
        writable = os.access(self.prefix, os.W_OK)
        # Root owns the program and somebody else runs it.
        self.system = bool(self._account) or not writable
        self.writable = writable
        self._went_back = False

    @classmethod
    def here(cls, data: str, log=None) -> Versions | None:
        """The installation this very file runs from; None for a checkout, a
        container or the layout before."""
        tree = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
        holder = os.path.dirname(tree)
        if os.path.basename(holder) != "versions" or not _is_id(os.path.basename(tree)):
            return None
        return cls(os.path.dirname(holder), data, log=log)

    def _find_account(self, user: str) -> dict:
        """The keywords that make ``subprocess`` run as the node, if we are not."""
        if os.geteuid() != 0:
            return {}
        import pwd
        if user:
            entry = pwd.getpwnam(user)
            uid, gid, name = entry.pw_uid, entry.pw_gid, entry.pw_name
        else:
            try:
                owner = os.stat(self.data)
            except OSError:
                return {}
            uid, gid = owner.st_uid, owner.st_gid
            try:
                name = pwd.getpwuid(uid).pw_name
            except KeyError:
                name = ""
        if uid == 0:
            return {}
        groups = os.getgrouplist(name, gid) if name else [gid]
        return {"user": uid, "group": gid, "extra_groups": groups}

    # -- what is there ---------------------------------------------------------

    def _path(self, *names: str) -> str:
        return os.path.join(self.prefix, *names)

    def tree(self, version_id: str) -> str:
        return self._path("versions", version_id)

    def _linked(self, name: str) -> str | None:
        try:
            holder, _, version_id = os.readlink(self._path(name)).partition("/")
        except OSError:
            return None
        return version_id if holder == "versions" and _is_id(version_id) else None

    def _ready(self, version_id: str | None) -> bool:
        return bool(version_id) and os.path.isfile(
            os.path.join(self.tree(version_id), ".ready"))

    def _ours(self, version_id: str | None) -> bool:
        """May this process run what is in it? A tree taken over from the layout
        before was the node's to write: root runs nothing of it."""
        return bool(version_id) and not (self.system and version_id.endswith("-legacy"))

    def current(self) -> str | None:
        """The id of the version the next start runs."""
        return self._linked("current")

    def previous(self) -> str | None:
        """The id of the version to go back to, or None."""
        found = self._linked("previous")
        return found if self._ready(found) else None

    def running(self) -> str | None:
        """The id of the version this file belongs to: what a node speaks for,
        whatever ``current`` has come to name since it started."""
        tree = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
        name = os.path.basename(tree)
        if _is_id(name) and tree == os.path.realpath(self.tree(name)):
            return name
        return self.current()

    def _load(self) -> dict:
        """The state. One that cannot be read is set aside, not guessed at."""
        path = self._path("state.json")
        try:
            with open(path, "rb") as handle:
                return parse_state(handle.read(MAX_STATE + 1))
        except FileNotFoundError:
            return empty_state()
        except StateError as exc:
            if self.writable:
                self.log(f"state.json is unreadable ({exc}): set aside as state.json.damaged")
                with contextlib.suppress(OSError):
                    os.replace(path, path + ".damaged")
            return empty_state()

    def _save(self, state: dict) -> None:
        content = json.dumps(state, indent=1).encode() + b"\n"
        try:
            _write(self._path("state.json"), content, 0o644)
        except OSError:
            # A full disk must not keep a version that fails: what was set aside
            # for this moment makes the room.
            os.unlink(self._path(".room"))
            _write(self._path("state.json"), content, 0o644)

    def trial(self) -> dict | None:
        """The trial the running version still has to pass, or None."""
        try:
            trial = self._load()["trial"]
        except OSError:
            return None
        if trial is None or trial["id"] != self.running():
            return None
        note = self._note("confirmed")
        return None if note and note["id"] == trial["id"] else trial

    def is_refused(self, version_id: str, version: str) -> bool:
        """Did this version, or these bytes, already fail here?"""
        try:
            refused = self._load()["refused"]
        except OSError:
            return True
        return any(entry["id"] == version_id or entry["version"] == version
                   for entry in refused)

    def status(self) -> dict:
        """What this file knows of ``updates.status``. Never raises."""
        try:
            state = self._load()
        except OSError as exc:
            self.log(f"state.json cannot be read ({_why(exc)})")
            state = empty_state()
        last, previous = state["last"] or {}, self.previous()
        outcome = last.get("outcome", "proven")
        if state["trial"] is not None:
            note = self._note("confirmed")
            outcome = "proven" if note and note["id"] == state["trial"]["id"] else "trial"
        return {"version": _version_in(self.running() or ""), "state": outcome,
                "reason": last.get("reason", "") if outcome != "proven" else "",
                "previous": _version_in(previous) if previous else None,
                "can_rollback": previous is not None,
                "owner": "system" if self.system else "node",
                "refused": [{key: entry[key] for key in ("version", "reason", "at")}
                            for entry in state["refused"]]}

    # -- the lock --------------------------------------------------------------

    @contextlib.contextmanager
    def _locked(self, wait: float):
        descriptor = os.open(self._path("lock"), os.O_RDWR | os.O_CREAT
                             | getattr(os, "O_CLOEXEC", 0), 0o600)
        try:
            deadline = time.monotonic() + wait
            while fcntl is not None:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise UpdateError("another installation is still running") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(descriptor)

    # -- what the node says ----------------------------------------------------

    def _update_dir(self, *names: str) -> int | None:
        """``<data>/update``, or a directory in it, reached without a link."""
        try:
            here = os.open(self.data, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                           | getattr(os, "O_DIRECTORY", 0))     # a pipe would wait
        except OSError:
            return None
        for name in ("update", *names):
            try:
                inner = os.open(name, _DIRECTORY, dir_fd=here)
            except OSError:
                inner = None
            os.close(here)
            if inner is None:
                return None
            here = inner
        return here

    def _note(self, name: str) -> dict | None:
        directory = self._update_dir()
        if directory is None:
            return None
        try:
            raw = _read_at(directory, name, MAX_NOTE)
            return parse_note(raw) if raw is not None else None
        except StateError:
            return None
        finally:
            os.close(directory)

    def _drop(self, *names: str) -> bool:
        """Remove these files of the node's. False if one is still there."""
        directory = self._update_dir()
        if directory is None:
            return True
        gone = True
        try:
            for name in names:
                try:
                    os.unlink(name, dir_fd=directory)
                except FileNotFoundError:
                    pass
                except OSError:
                    gone = False
            os.fsync(directory)
        except OSError:
            gone = False
        finally:
            os.close(directory)
        return gone

    def _tell(self, name: str, doc: dict) -> bool:
        directory = os.path.join(self.data, "update")
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            _write(os.path.join(directory, name),
                   json.dumps({"format": FORMAT, **doc}).encode(), 0o600)
            return True
        except OSError as exc:
            self.log(f"could not write {name} ({_why(exc)})")
            return False

    def confirm(self) -> bool:
        """The running version works. The next step closes its trial."""
        trial = self.trial()
        return trial is not None and self._tell("confirmed", {"id": trial["id"]})

    def note_stopped(self) -> bool:
        """This stop was asked for: the start it ends is not a failed one."""
        trial = self.trial()
        return trial is not None and self._tell("stopped", {"id": trial["id"]})

    def give_up(self, reason: str) -> bool:
        """The running version does not work. The next step goes back."""
        trial = self.trial()
        return (trial is not None and self.previous() is not None
                and self._tell("gave_up", {"id": trial["id"], "reason": _clean(reason)}))

    def request_install(self, envelope_path: str, artifact_path: str,
                        version: str = "", *, person: bool = True, accept: str = "",
                        signatures: int = 2, needs_link: bool = False) -> None:
        """Ask the next step to install this package. Where the node owns the
        program it is prepared now, so what is wrong with it is said at once
        and the restart is short. Blocks: minutes when a dependency changed.

        ``accept`` is the id of a release a person accepted by itself, whoever
        signed it; ``signatures`` is how many it takes without a person."""
        if not self.system:
            self.prepare(envelope_path, artifact_path, accept, person=person,
                         signatures=signatures)
        package = os.path.join(self.data, "update", "package")
        os.makedirs(package, mode=0o700, exist_ok=True)
        for source, name, limit in ((envelope_path, "envelope.json", MAX_ENVELOPE),
                                    (artifact_path, "artifact.nmpkg", MAX_ARTIFACT)):
            target = os.path.join(package, name)
            if os.path.realpath(source) == os.path.realpath(target):
                continue
            descriptor = _open_regular(source)
            if descriptor is None:
                raise UpdateError(f"{source} is not a file that can be read")
            tmp = os.path.join(package, f".{name}.new")
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            _copy_file(descriptor, tmp, 0o600, limit)
            os.replace(tmp, target)
        if not self._tell("request.json", {
                "action": "install", "version": version, "person": person,
                "accept": accept, "signatures": signatures, "needs_link": needs_link}):
            raise UpdateError("the request could not be written")

    def request_rollback(self) -> None:
        """Ask the next step to go back to ``previous``."""
        if self.previous() is None:
            raise UpdateError("there is no version to go back to")
        if not self._tell("request.json", {"action": "rollback", "person": True}):
            raise UpdateError("the request could not be written")

    # -- running things --------------------------------------------------------

    def _environ(self, tree: str) -> dict:
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("NMESH_", "PYTHON")) and name != "VIRTUAL_ENV"}
        env["OQS_INSTALL_PATH"] = os.path.join(tree, ".env", "oqs")
        return env

    def _python(self, version_id: str) -> str:
        return os.path.join(self.tree(version_id), ".env", "venv", "bin", "python")

    def _run(self, argv: list, tree: str, env: dict, timeout: float, *,
             as_node: bool = False, show: bool = False) -> tuple[int, list]:
        """``(status, last lines)``. What does not end in time is killed, with
        everything it started."""
        account = self._account if as_node else {}
        try:
            child = subprocess.Popen(
                argv, cwd=tree, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True, **account)
        except (OSError, subprocess.SubprocessError) as exc:
            return 127, [_why(exc)]
        lines: collections.deque = collections.deque(maxlen=20)

        def read() -> None:
            for raw in iter(lambda: child.stdout.readline(8192), b""):
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    lines.append(text)
                    if show:
                        self.log(text)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            status = child.wait(timeout)
        except subprocess.TimeoutExpired:
            status = 124
            lines.append(f"it did not finish within {int(timeout)} s")
        finally:
            if child.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        reader.join(5)
        return status, list(lines)

    def _helper(self, action: str, **paths: str) -> dict:
        """Run :func:`_check` or :func:`_unpack` where liboqs is: with the
        environment and the ``release_package.py`` of ``current``. The one place
        that needs either, so the one a test replaces."""
        current = self.current()
        module = os.path.join(self.tree(current or "none"), "src", "release_package.py")
        if not self._ours(current) or not os.path.isfile(module):
            raise UpdateError("the version in place cannot check a package: "
                              "install this one with its install.sh")
        argv = [self._python(current), "-I", "-B", os.path.abspath(__file__), action,
                "--module", module]
        for name, value in paths.items():
            argv += [f"--{name}", value]
        tree = self.tree(current)
        status, lines = self._run(argv, tree, self._environ(tree), CHECK_TIMEOUT)
        try:
            doc = json.loads(lines[-1])
            if status == 0 and isinstance(doc, dict):
                return doc
        except (ValueError, IndexError):
            pass
        raise UpdateError(f"the package could not be checked: {_clean(' / '.join(lines[-3:]))}")

    def _try(self, version_id: str) -> None:
        """Does it start? Everything it imports, and nothing it does."""
        tree = self.tree(version_id)
        status, lines = self._run(
            [self._python(version_id), "scripts/nmesh_node.py", "--help"], tree,
            {**self._environ(tree), "PYTHONDONTWRITEBYTECODE": "1",
             "NMESH_BOOT_COUNTED": "1"}, TRY_TIMEOUT, as_node=True)
        if status != 0:
            raise UpdateError("this version does not start here: "
                              + (_clean(" / ".join(lines[-3:])) or f"exit status {status}"))

    # -- environments ----------------------------------------------------------

    def _python_minor(self) -> str:
        """Of the interpreter `start.sh` would pick (`find_python`)."""
        for name in ("python3.14", "python3.13", "python3.12", "python3.11", "python3"):
            found = shutil.which(name)
            if not found:
                continue
            status, lines = self._run(
                [found, "-I", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                self.prefix, dict(os.environ), 30)
            if status == 0 and lines and _numbers(lines[-1]) >= (3, 11):
                return lines[-1]
        return "none"                       # start.sh installs one, or says why not

    def _environment_name(self, tree: str) -> str:
        digest = hashlib.sha256()
        lock = "scripts/requirements.lock"
        if not os.path.isfile(os.path.join(tree, lock)):
            lock = "requirements.txt"
        for name in (lock, "scripts/liboqs.lock"):
            content = _read_at(None, os.path.join(tree, name), MAX_TREE) or b""
            digest.update(b"%s %d\0" % (name.encode(), len(content)) + content)
        digest.update(f"{self._python_minor()} {sys.platform} {platform.machine()}".encode())
        return digest.hexdigest()[:16]

    def _build(self, tree: str, env_dir: str) -> None:
        """Fill ``env_dir`` with ``venv`` and ``oqs``: the tree's own `start.sh`
        knows how on every system. A virtualenv cannot be moved, so it is made
        where it stays."""
        envs = self._path("envs")
        reuse = [os.path.join(envs, name, "oqs") for name in sorted(os.listdir(envs))
                 if name != "legacy" or not self.system]
        env = {**self._environ(tree), "NMESH_SETUP_ONLY": "1",
               "NMESH_VENV": os.path.join(env_dir, "venv"),
               "OQS_INSTALL_PATH": os.path.join(env_dir, "oqs"),
               "OQS_REUSE_FROM": ":".join(reuse + [os.environ.get("OQS_REUSE_FROM", "")])}
        if "NMESH_LIBOQS_CACHE" in os.environ:
            env["NMESH_LIBOQS_CACHE"] = os.environ["NMESH_LIBOQS_CACHE"]
        status, lines = self._run(["bash", "start.sh"], tree, env, BUILD_TIMEOUT, show=True)
        if status != 0:
            raise UpdateError("its Python packages could not be installed: "
                              + _clean(" / ".join(lines[-3:])))

    def _set_environment(self, tree: str, fresh: bool = False) -> None:
        """Give the tree its environment, building it if no version has it.
        ``fresh`` builds it again, and keeps the old one if that fails."""
        name = self._environment_name(tree)
        env_dir = self._path("envs", name)
        ready, aside = os.path.join(env_dir, ".ready"), env_dir + ".old"
        if os.path.isdir(aside) and not os.path.isfile(ready):
            _remove(env_dir)                # a rebuild that was cut
            os.rename(aside, env_dir)
            fresh = False
        if fresh and os.path.isfile(ready):
            _remove(aside)
            os.rename(env_dir, aside)
        if not os.path.isfile(ready):
            try:
                _remove(env_dir)
                os.makedirs(env_dir, mode=0o755)
                self._build(tree, env_dir)
                os.sync()
                _write(ready, b"", 0o644)
            except BaseException:
                with contextlib.suppress(OSError):
                    _remove(env_dir)
                    if os.path.isdir(aside):
                        os.rename(aside, env_dir)
                raise
        self._link(os.path.join(tree, ".env"), f"../../envs/{name}")

    def _repair_environment(self) -> None:
        """A distribution upgrade can take away the Python the current version
        runs on. Its environment is then made again, on the one there is."""
        current = self.current()
        if not self._ours(current):
            return
        tree = self.tree(current)
        if not os.path.isfile(os.path.join(tree, ".env", ".ready")):
            self._set_environment(tree)     # made again, and cut half-way
        env = self._environ(tree)
        status, _ = self._run([self._python(current), "-I", "-c", "import cryptography"],
                              tree, env, TRY_TIMEOUT, as_node=True)
        if status in (0, 124):              # a machine too busy to answer is not broken
            return
        self.log("this version's Python packages no longer load: installing them again")
        self._set_environment(tree, fresh=True)

    # -- preparing a version ---------------------------------------------------

    def policy(self) -> dict:
        """See :func:`parse_policy`. What cannot be read allows nothing."""
        try:
            return parse_policy(_read_at(None, self._path("policy.json"), MAX_NOTE)
                                or b"{}")
        except (OSError, StateError):
            return {"console": False, "releases": []}

    def accepts(self, release_id: str) -> bool:
        """May a person install this very release here, whoever signed it?"""
        if not self.system:
            return True                 # the program is this account's own
        policy = self.policy()
        return policy["console"] or release_id in policy["releases"]

    def prepare(self, envelope_path: str, artifact_path: str, accept: str = "",
                *, person: bool = True, signatures: int = 2) -> str:
        """Verify, unpack and try a package beside the running version. Returns
        its id; nothing that runs has changed."""
        with self._locked(0):
            opened = [_open_regular(envelope_path), _open_regular(artifact_path)]
            try:
                return self._prepare(opened, accept, person, signatures)
            except UpdateError as exc:
                if exc.refuse:
                    state = self._load()
                    self._refuse(state, exc.refuse, str(exc))
                    self._save(state)
                raise

    def _prepare(self, opened: list, accept: str, person: bool,
                 signatures: int) -> str:
        incoming = self._path("versions", ".incoming")
        try:
            _remove(incoming)
            os.makedirs(incoming, mode=0o700)
            # Copied first and checked after: what was checked is what is used.
            paths = []
            for index, (name, limit) in enumerate((("envelope", MAX_ENVELOPE),
                                                   ("artifact", MAX_ARTIFACT))):
                if opened[index] is None:
                    raise UpdateError(f"the package has no readable {name}")
                paths.append(os.path.join(incoming, name))
                descriptor, opened[index] = opened[index], None
                _copy_file(descriptor, paths[index], 0o600, limit)
            return self._prepare_copy(incoming, *paths, accept, person, signatures)
        finally:
            for descriptor in opened:
                if descriptor is not None:
                    os.close(descriptor)
            with contextlib.suppress(OSError):
                _remove(incoming)

    def _prepare_copy(self, incoming: str, envelope: str, artifact: str,
                      accept: str, person: bool, signatures: int) -> str:
        current = self.current() or ""
        info = self._helper(
            "check", envelope=envelope, artifact=artifact, than=_version_in(current),
            keys=self._path("keys.json"))
        if info.get("error"):
            raise UpdateError(_clean(info["error"]))
        version_id = f"{info.get('version')}-{str(info.get('sha256'))[:12]}"
        if not _is_id(version_id):
            raise UpdateError("the package has no usable version")
        if version_id == current:
            return current
        accepted, release_id = info.get("accepted"), info.get("id")
        if not person:
            if self.is_refused(version_id, info["version"]):
                raise UpdateError(f"{info['version']} already failed here")
            if accepted < signatures:
                raise UpdateError("installing without a person takes more accepted signatures")
        elif accepted < 1 and not (accept and accept == release_id
                                   and self.accepts(accept)):
            raise UpdateError("no key this node accepts has signed this package")
        # Two people may give one number to two programs: a person chooses.
        if info.get("newer") is not True and not (person and info.get("same") is True):
            raise UpdateError(f"{info['version']} is not newer than {_version_in(current)}")
        tree = os.path.join(incoming, "tree")

        def unpack() -> None:
            done = self._helper("unpack", artifact=artifact, dest=tree)
            if done.get("error"):
                raise UpdateError(_clean(done["error"]))
        return self._complete(version_id, tree, unpack)

    def _complete(self, version_id: str, incoming: str, fill=lambda: None) -> str:
        """Make ``versions/<id>`` from the tree ``fill`` leaves at ``incoming``."""
        if self._ready(version_id):
            return version_id
        tree = self.tree(version_id)
        try:
            fill()
            missing = [name for name in _NEEDED
                       if not os.path.isfile(os.path.join(incoming, name))]
            if missing or _read_version(incoming) != _version_in(version_id):
                raise UpdateError(f"this is not a whole NMesh {_version_in(version_id)} "
                                  f"({', '.join(missing) or 'src/version.py disagrees'})")
            _remove(tree)
            os.rename(incoming, tree)
            self._set_environment(tree)
            self._run([self._python(version_id), "-I", "-m", "compileall", "-q",
                       "src", "scripts"], tree, self._environ(tree), TRY_TIMEOUT)
            self._try(version_id)
            os.sync()
            _write(os.path.join(tree, ".ready"), b"", 0o644)
        except (UpdateError, OSError) as exc:
            with contextlib.suppress(OSError):
                _remove(tree)
            raise UpdateError(_why(exc), refuse=version_id) from None
        return version_id

    # -- switching -------------------------------------------------------------

    def _link(self, path: str, target: str | None) -> None:
        if target is None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        else:
            directory, name = os.path.split(path)
            tmp = os.path.join(directory, f".{name}.new")
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            os.symlink(target, tmp)
            os.replace(tmp, path)
        _sync_directory(os.path.dirname(path))

    def _switch(self, state: dict, current: str, previous: str | None) -> None:
        """Point both links elsewhere. The first write holds the whole decision,
        ``state`` included; from there on it is only ever finished."""
        state["switch"] = {"current": current, "previous": previous}
        self._save(state)
        self._finish_switch(state)

    def _finish_switch(self, state: dict) -> None:
        switch = state["switch"]
        if switch is None:
            return
        if self._ready(switch["current"]):
            self._link(self._path("current"), f"versions/{switch['current']}")
            self._link(self._path("previous"),
                       f"versions/{switch['previous']}" if switch["previous"] else None)
        else:
            state["trial"] = None           # what it named is gone: stay here
        state["switch"] = None
        self._save(state)

    def _refuse(self, state: dict, version_id: str, reason: str) -> None:
        kept = [entry for entry in state["refused"] if entry["id"] != version_id]
        state["refused"] = [{"id": version_id, "version": _version_in(version_id),
                             "reason": _clean(reason), "at": int(time.time())},
                            *kept][:MAX_REFUSED]

    def _record(self, state: dict, action: str, version: str, outcome: str,
                reason: str = "") -> None:
        state["last"] = {"action": action, "version": version, "outcome": outcome,
                         "reason": _clean(reason), "at": int(time.time())}

    def _go_back(self, state: dict, reason: str) -> bool:
        previous, failed = self.previous(), self.current()
        if previous is None or failed is None:
            self.log("there is no version to go back to")
            return False
        self._refuse(state, failed, reason)
        self._record(state, "rollback", _version_in(failed), "rolled_back", reason)
        state["trial"] = None
        self._switch(state, previous, None)
        self.log(f"back to {_version_in(previous)} from {_version_in(failed)}: {reason}")
        return True

    def _install(self, version_id: str, needs_link: bool) -> None:
        """Switch to a version that is ready, on trial if there is another to
        go back to. The way back stays the last one that proved itself."""
        state, current = self._load(), self.current()
        if version_id == current:
            return
        back, trial = current, state["trial"]
        if trial is not None:
            back = self.previous()
            self._refuse(state, trial["id"], "replaced before it had proved itself")
        if version_id == back:
            raise UpdateError("this is the version to go back to: roll back instead")
        now = int(time.time())
        state["trial"] = None if back is None else {
            "id": version_id, "version": _version_in(version_id), "from": back,
            "boots": 0, "needs_link": needs_link, "at": now}
        self._record(state, "install", _version_in(version_id),
                     "trial" if back else "proven")
        self._drop("confirmed", "stopped", "gave_up")
        self._switch(state, version_id, back)
        self.log(f"{_version_in(version_id)} is installed"
                 + (f", on trial; {_version_in(back)} is kept" if back else ""))

    # -- by a person at the keyboard --------------------------------------------

    def install_tree(self, source: str, needs_link: bool = False) -> str:
        """Install the program in a directory: what ``install.sh`` calls. No
        signature, since whoever runs it could write here by hand; the same
        try, switch and trial as a package."""
        source = os.path.realpath(source)
        with self._locked(LOCK_WAIT):
            os.makedirs(self._path("versions"), mode=0o755, exist_ok=True)
            os.makedirs(self._path("envs"), mode=0o755, exist_ok=True)
            if self.current() is None and os.path.isfile(self._path("src", "version.py")):
                self._adopt()
            state = self._load()
            self._finish_switch(state)
            incoming = self._path("versions", ".incoming")
            _remove(incoming)
            os.makedirs(incoming, mode=0o700)
            try:
                tree = os.path.join(incoming, "tree")
                digest = _copy_tree(source, tree)
                version, current = _read_version(tree), self.current()
                if not version:
                    raise UpdateError(f"{source} holds no NMesh")
                if _ENTRY_MARK in (_read_at(None, os.path.join(tree, "start.sh"),
                                            MAX_TREE) or b""):
                    raise UpdateError(f"{source}/start.sh is the one of an installation: "
                                      "install from a fresh copy of NMesh")
                if current and _numbers(version) < _numbers(_version_in(current)):
                    raise UpdateError(f"{version} is older than {_version_in(current)}: "
                                      "to go back, roll back")
                version_id = self._complete(f"{version}-{digest[:12]}", tree)
            finally:
                with contextlib.suppress(OSError):
                    _remove(incoming)
            self._install(version_id, needs_link)
            self._place_entry(first=True)
            return version_id

    def rollback(self) -> bool:
        """Go back now, for whoever may write here; else ask the step to."""
        if not self.writable:
            self.request_rollback()
            return False
        with self._locked(LOCK_WAIT):
            state = self._load()
            self._finish_switch(state)
            if not self._go_back(state, BY_A_PERSON):
                raise UpdateError("there is no version to go back to")
            return True

    # -- the stable entry points -------------------------------------------------

    def _stable_entry(self) -> bool:
        raw = _read_at(None, self._path("start.sh"), MAX_STATE)
        return raw is not None and _ENTRY_MARK in raw

    def _place_entry(self, first: bool = False) -> None:
        """Bring ``boot.py`` and ``start.sh`` to the current version's. ``first``
        only puts them where there are none of ours yet, from this file's own
        tree when it has one."""
        current = self.current()
        if first:
            if self._stable_entry() and os.path.isfile(self._path("boot.py")):
                return
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            trees = [here] + ([self.tree(current)] if self._ours(current) else [])
        elif not self._ours(current):
            return
        else:
            trees = [self.tree(current)]
        for tree in trees:
            boot = _read_at(None, os.path.join(tree, "src", "boot.py"), MAX_TREE)
            entry = _read_at(None, os.path.join(tree, "scripts", "entry.sh"), MAX_TREE)
            if boot and entry:
                break
        else:
            return
        # start.sh last: it is what makes the rest be used.
        for name, content, mode in (("boot.py", boot, 0o644), ("start.sh", entry, 0o755)):
            if _read_at(None, self._path(name), MAX_TREE) != content:
                _write(self._path(name), content, mode)

    # -- the layout before --------------------------------------------------------

    def adopt(self) -> str:
        """Turn an install of the layout before into this one. Can be asked for
        again: what was cut is finished, what is done is left."""
        with self._locked(LOCK_WAIT):
            return self._adopt()

    def _adopt(self) -> str:
        current = self.current()
        if current is None:
            version = _read_version(self.prefix)
            if not version:
                raise UpdateError(f"{self.prefix} holds no NMesh to take over")
            current = f"{version}-legacy"
            if not self._ready(current):
                tree = self.tree(current)
                _remove(tree)
                os.makedirs(self._path("versions"), mode=0o755, exist_ok=True)
                _copy_tree(self.prefix, tree, only=_LEGACY)
                self._adopt_environment(tree)
                os.sync()
                _write(os.path.join(tree, ".ready"), b"", 0o644)
            self._adopt_keys()
            self._link(self._path("current"), f"versions/{current}")
            self.log(f"{version} is taken over from the layout before")
        self._place_entry(first=True)
        return current

    def _adopt_environment(self, tree: str) -> None:
        env_dir = self._path("envs", "legacy")
        os.makedirs(self._path("envs"), mode=0o755, exist_ok=True)
        if not os.path.exists(self._path(".venv", "bin", "python")):
            if self.system:
                raise UpdateError("the installation has no virtualenv to take over")
            self._set_environment(tree)
            return
        _remove(env_dir)
        os.mkdir(env_dir, 0o755)
        os.symlink("../../.venv", os.path.join(env_dir, "venv"))
        elsewhere = os.environ.get("OQS_INSTALL_PATH") or os.path.expanduser("~/_oqs")
        if os.path.isdir(self._path("_oqs")):
            os.symlink("../../_oqs", os.path.join(env_dir, "oqs"))
        elif os.path.isdir(elsewhere):
            os.symlink(os.path.abspath(elsewhere), os.path.join(env_dir, "oqs"))
        _write(os.path.join(env_dir, ".ready"), b"", 0o644)
        self._link(os.path.join(tree, ".env"), "../../envs/legacy")

    def _adopt_keys(self) -> None:
        """The keys the operator pinned for this program. Not in a system
        install: the file was the node's to write, and these keys now say what
        root runs, so a person adds them again."""
        raw = _read_at(None, os.path.join(self.data, "publishers.json"), 1 << 20)
        target = self._path("keys.json")
        if raw is None or os.path.lexists(target):
            return
        keys = []
        with contextlib.suppress(ValueError, RecursionError, AttributeError):
            for entry in json.loads(raw.decode("utf-8")).values():
                key = entry.get("key")
                if (entry.get("code") is not False and isinstance(key, str)
                        and re.fullmatch("[0-9a-f]{3904}", key)):
                    keys.append({"name": _clean(entry.get("name"), 64), "key": key})
        if self.system:
            for entry in keys:
                digest = hashlib.sha256(bytes.fromhex(entry["key"])).hexdigest()
                self.log(f"signing key not carried over, add it again if it is yours: "
                         f"{entry['name']} (sha256 {digest[:16]}…)")
        elif keys:
            _write(target, json.dumps({"keys": keys[:32]}, indent=1).encode(), 0o644)

    # -- the step ------------------------------------------------------------------

    def step(self) -> int:
        """What runs before every start: see the design. Never raises, and
        returns what `start.sh` has to know about the version it starts."""
        self._went_back = False
        try:
            if not self.writable:           # the node's account, in a system install
                return ON_TRIAL if self._load()["trial"] else PROVEN
            with self._locked(LOCK_WAIT):
                for stage in (self._take_over, self._settle, self._serve,
                              self._count, self._repair_environment, self._tidy):
                    try:
                        stage()
                    except Exception as exc:
                        self.log(f"{stage.__name__.strip('_')}: {_why(exc)}")
            if self._went_back:
                return WENT_BACK
            return ON_TRIAL if self._load()["trial"] else PROVEN
        except Exception as exc:
            self.log(f"{_why(exc)}: starting the version in place")
            return PROVEN

    def _take_over(self) -> None:
        """Adopt an old layout, and never leave ``current`` naming nothing."""
        if self.current() is None and not os.path.lexists(self._path(".git")) \
                and os.path.isfile(self._path("src", "version.py")):
            self._adopt()
        current = self.current()
        if current and os.path.isfile(
                os.path.join(self.tree(current), "scripts", "nmesh_node.py")):
            return
        if self._load()["switch"]:
            return                          # about to be finished
        found = [name for name in self._names("versions") if self._ready(name)]
        found.sort(key=lambda name: (name == self.previous(), _numbers(name)))
        if found:
            self.log(f"the current version is gone: starting {_version_in(found[-1])}")
            self._link(self._path("current"), f"versions/{found[-1]}")

    def _settle(self) -> None:
        state = self._load()
        self._finish_switch(state)
        trial = state["trial"]
        if trial is not None and trial["id"] != self.current():
            trial = state["trial"] = None   # a trial of something that does not run
            self._save(state)
        if trial is not None:
            confirmed, stopped, gave_up = (
                note if note and note["id"] == trial["id"] else None
                for note in map(self._note, ("confirmed", "stopped", "gave_up")))
            if confirmed:
                state["trial"] = None
                state["refused"] = [entry for entry in state["refused"]
                                    if entry["id"] != trial["id"]]
                self._record(state, "install", trial["version"], "proven")
                self._save(state)
                self.log(f"{trial['version']} has proved itself")
            else:
                if stopped and trial["boots"]:
                    trial["boots"] -= 1
                    self._save(state)
                reason = ""
                if gave_up:
                    reason = gave_up["reason"] or "it gave up"
                elif trial["boots"] >= MAX_TRIAL_BOOTS:
                    reason = f"it did not stay up, {trial['boots']} starts in a row"
                if reason:
                    self._went_back = self._go_back(state, reason)
        self._drop("confirmed", "stopped", "gave_up")
        if state["trial"] is None:
            self._place_entry()

    def _serve(self) -> None:
        directory = self._update_dir()
        if directory is None:
            return
        try:
            raw = _read_at(directory, "request.json", MAX_NOTE)
        finally:
            os.close(directory)
        # Gone before it is served: one that kills the step is not tried again.
        if not self._drop("request.json"):
            raise UpdateError("the request cannot be removed, so it is not served")
        if raw is None:
            return
        state = self._load()
        before = state["last"]
        request = {"action": "install", "version": ""}
        try:
            request = parse_request(raw)
            self._record(state, request["action"], request["version"], "failed",
                         "it was interrupted")
            self._save(state)
            if request["action"] == "rollback":
                if not self._go_back(state, BY_A_PERSON):
                    raise UpdateError("there is no version to go back to")
                self._went_back = True
                return
            version_id = self._prepare(self._package(), request["accept"],
                                       request["person"], request["signatures"])
            if version_id == self.current():
                state["last"] = before
                self._save(state)
                return
            self._install(version_id, request["needs_link"])
        except (UpdateError, StateError, OSError) as exc:
            state = self._load()
            if state["switch"] is not None:
                raise                       # decided: the next step finishes it
            if getattr(exc, "refuse", ""):
                self._refuse(state, exc.refuse, str(exc))
            self._record(state, request["action"], request["version"], "failed", _why(exc))
            self.log(f"the request failed: {_why(exc)}")
            self._save(state)

    def _package(self) -> list:
        directory = self._update_dir("package")
        if directory is None:
            return [None, None]
        try:
            return [_open_regular("envelope.json", directory),
                    _open_regular("artifact.nmpkg", directory)]
        finally:
            os.close(directory)

    def _count(self) -> None:
        state = self._load()
        if state["trial"] is not None and state["switch"] is None:
            state["trial"]["boots"] += 1
            self._save(state)

    def _names(self, directory: str) -> list:
        try:
            return os.listdir(self._path(directory))
        except OSError:
            return []

    def _tidy(self) -> None:
        """Remove every version and environment that is neither current nor the
        way back, and what is left of the layout before with its last version."""
        if not os.path.exists(self._path(".room")):
            with contextlib.suppress(OSError):
                _write(self._path(".room"), bytes(ROOM), 0o600)
        kept = {self.current(), self._linked("previous")} - {None}
        if self.current() is None or self._load()["switch"] is not None:
            return
        environments = set()
        for name in kept:
            with contextlib.suppress(OSError):
                environments.add(os.path.basename(
                    os.readlink(os.path.join(self.tree(name), ".env"))))
        for name in self._names("versions"):
            if name not in kept:
                _remove(self._path("versions", name))
        for name in self._names("envs"):
            if name in environments:
                continue
            # In a checkout that became an installation they are somebody's work.
            if name == "legacy" and not os.path.lexists(self._path(".git")):
                for old in (*_LEGACY, *_LEGACY_LEFTOVERS):
                    if old != "start.sh":
                        _remove(self._path(old))
            _remove(self._path("envs", name))


# -- run where liboqs is ------------------------------------------------------

def _load_module(path: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location("nmesh_release_package", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _read_whole(path: str, limit: int) -> bytes:
    raw = _read_at(None, path, limit)
    if raw is None:
        raise UpdateError(f"{path} cannot be read")
    return raw


def _check(args) -> dict:
    """What a package is and who vouches for it; the caller decides."""
    package = _load_module(args.module)
    release = package.parse(_read_whole(args.envelope, MAX_ENVELOPE), package.oqs_verify)
    info = release.artifact_for(package.this_platform())
    if info is None:
        raise UpdateError(f"this release has nothing for {package.this_platform()}")
    package.check_artifact(info, _read_whole(args.artifact, MAX_ARTIFACT))
    return {"version": release.version, "sha256": info.sha256, "id": release.id,
            "accepted": len(package.accepted_signers(release, package.load_keys(args.keys))),
            "newer": package.newer(release.version, args.than),
            "same": release.version == args.than}


def _unpack(args) -> dict:
    package = _load_module(args.module)
    package.unpack(_read_whole(args.artifact, MAX_ARTIFACT), args.dest)
    return {}


# -- command line ---------------------------------------------------------------

def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="boot.py", description="NMesh versions")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("step", "adopt", "install-tree", "status", "rollback"):
        command = commands.add_parser(name)
        if name == "install-tree":
            command.add_argument("source", nargs="?", default=os.path.dirname(
                os.path.dirname(os.path.abspath(__file__))),
                help="the program to install (default: the one this file is in)")
            command.add_argument("--needs-link", action="store_true")
        command.add_argument("--prefix", required=True)
        command.add_argument("--data", required=True)
        command.add_argument("--user", default="", help="the account the node runs as")
    for name, options in (("check", ("envelope", "artifact", "than", "keys")),
                          ("unpack", ("artifact", "dest"))):
        command = commands.add_parser(name)
        for option in ("module", *options):
            command.add_argument("--" + option, required=True)
    args = parser.parse_args(argv)
    os.umask(0o022)
    if args.command in ("check", "unpack"):
        try:
            print(json.dumps(_check(args) if args.command == "check" else _unpack(args)))
        except Exception as exc:
            print(json.dumps({"error": _why(exc)}))
        return 0
    try:
        versions = Versions(args.prefix, args.data, args.user)
        if args.command == "step":
            return versions.step()
        if args.command == "status":
            print(json.dumps(versions.status(), indent=1))
        elif args.command == "adopt":
            versions.adopt()
        elif args.command == "install-tree":
            versions.install_tree(args.source, args.needs_link)
        elif not versions.rollback():
            print("asked for: it happens at the next start")
        return 0
    except (UpdateError, OSError, KeyError) as exc:
        print(f"[nmesh] {_why(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

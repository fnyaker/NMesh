"""What deployed 0.4.x nodes run when they install the next version: their own
updater, copied from `src/updater.py` as it was removed, so it must not be
improved. Left out: the download, and the questions about the running tree."""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import time

from src import boot_guard, safe_file
from src.updater import UpdateError
from src.version import __version__

REQUIRED_ENTRIES = ("src", "start.sh")
REPLACE_ENTRIES = boot_guard.REPLACE_ENTRIES
_BACKUP_DIR = boot_guard.BACKUP_DIR
_STAGE_DIR = ".nmesh-update"
PREFLIGHT_TIMEOUT = 120.0


class PreflightError(UpdateError):
    pass


def _verify_tree(path: str) -> None:
    missing = [entry for entry in REQUIRED_ENTRIES
               if not os.path.exists(os.path.join(path, entry))]
    if missing:
        raise UpdateError("the downloaded release is missing "
                          + ", ".join(missing))


@contextlib.contextmanager
def _exclusive(root: str):
    lock = safe_file.FileLock(os.path.join(root, boot_guard.UPDATE_LOCK))
    try:
        lock.acquire()
    except safe_file.AlreadyLocked:
        raise UpdateError("another installation is still running") from None
    except OSError as exc:
        raise UpdateError(f"could not lock the installation: {exc}") from exc
    try:
        yield
    finally:
        lock.release()


def _sync_tree(path: str) -> None:
    for directory, _dirs, names in os.walk(path):
        for name in names:
            full = os.path.join(directory, name)
            if os.path.islink(full):
                continue
            descriptor = os.open(full, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        safe_file.sync_directory(directory)


def _prepare(source: str, root: str) -> None:
    for script in ("start.sh", "install.sh"):
        path = os.path.join(source, script)
        if os.path.exists(path):
            os.chmod(path, 0o700)
    _precompile(source, root)
    problem = preflight(source)
    if problem:
        raise PreflightError(f"the new version would not start: {problem}")
    try:
        _sync_tree(source)
    except OSError as exc:
        raise UpdateError(f"could not write the new version: {exc}") from exc


def start_swap(root: str, version: str, previous: str, added=()) -> None:
    """That updater's word that the tree is about to be replaced, before it is."""
    shutil.copyfile(os.path.abspath(boot_guard.__file__),
                    os.path.join(root, boot_guard.GUARD_COPY))
    _write_trial(root, state=boot_guard.SWAPPING, version=version,
                 previous=previous, added=list(added))


def start_trial(root: str, version: str, previous: str, added=(), *,
                needs_link: bool = False) -> None:
    """…and that the new tree is in place, on trial from here on."""
    _write_trial(root, version=version, previous=previous, added=list(added),
                 needs_link=bool(needs_link))


def _write_trial(root: str, **said) -> None:
    boot_guard._write(os.path.join(root, boot_guard.TRIAL_FILE),
                      {**said, "boots": 0, "at": int(time.time())})


def _swap_tree(source: str, root: str, version: str = "", *,
               needs_link: bool = False) -> str:
    _prepare(source, root)
    backup = os.path.join(root, _BACKUP_DIR)
    proving = boot_guard.trial(root)
    if proving is not None and proving["state"]:
        # A swap or a rollback that was cut short, on a node that is running
        # all the same. What is in the backup is what worked: finish that first.
        boot_guard.rollback(root, proving, "the installation was interrupted")
        proving = None
    added: list[str] = list(proving["added"]) if proving else []
    previous = proving["previous"] if proving else __version__
    incoming = [entry for entry in REPLACE_ENTRIES
                if os.path.lexists(os.path.join(source, entry))]
    try:
        if proving is None:
            shutil.rmtree(backup, ignore_errors=True)
        os.makedirs(backup, exist_ok=True)
        discard = os.path.join(root, _STAGE_DIR, "replaced")
        os.makedirs(discard, exist_ok=True)
        for entry in incoming:
            if not (os.path.lexists(os.path.join(root, entry))
                    or os.path.lexists(os.path.join(backup, entry))
                    or entry in added):
                added.append(entry)
        start_swap(root, version, previous, added)
    except OSError as exc:
        raise UpdateError(f"could not prepare the installation: {exc}") from exc
    try:
        # What exists first, what is new last: a swap cut before its first
        # backup has then changed nothing at all.
        for entry in sorted(incoming, key=added.__contains__):
            current = os.path.join(root, entry)
            if os.path.lexists(current):
                proven = entry not in added and not os.path.lexists(
                    os.path.join(backup, entry))
                shutil.move(current, os.path.join(
                    backup if proven else discard, entry))
            shutil.move(os.path.join(source, entry), current)
        for directory in (backup, root):
            safe_file.sync_directory(directory)
        start_trial(root, version, previous, added,
                               needs_link=needs_link)
    except Exception as exc:
        # The same way back a power cut takes, so there is only one.
        pending = boot_guard.trial(root)
        if pending is not None:
            boot_guard.rollback(root, pending, "the installation failed")
            boot_guard.take_note(root)      # said here, to whoever asked
        raise UpdateError(f"could not replace the tree: {exc}") from exc
    return backup


def preflight(root: str) -> str:
    script = os.path.join(root, "scripts", "nmesh_node.py")
    if not os.path.isfile(script):
        return "the release has no scripts/nmesh_node.py to start from"
    env = dict(os.environ)
    # Not a start: the launcher's boot guard must not count this one against
    # whatever tree is on trial.
    env["NMESH_BOOT_COUNTED"] = "1"
    env.pop("NMESH_CONSOLE_PASSWORD", None)     # nothing here needs it
    try:
        result = subprocess.run(
            [sys.executable, script, "--help"], cwd=root, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=PREFLIGHT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"it did not finish importing within {int(PREFLIGHT_TIMEOUT)} s"
    except OSError as exc:
        return f"it could not be run ({exc.strerror or exc})"
    if result.returncode == 0:
        return ""
    lines = [line for line in result.stderr.decode("utf-8", "replace")
             .strip().splitlines() if line.strip()]
    return (" / ".join(lines[-3:]) or f"exit status {result.returncode}")[:400]


def _precompile(source: str, root: str) -> None:
    try:
        import compileall
        compileall.compile_dir(os.path.join(source, "src"),
                               ddir=os.path.join(root, "src"), quiet=2)
    except Exception:
        pass


def apply_files_sync(files: dict, version: str, *, root: str,
                     needs_link: bool = False) -> None:
    if not files:
        raise UpdateError("the release is empty")

    stage = os.path.join(root, _STAGE_DIR)
    source = os.path.join(stage, "tree")
    with _exclusive(root):
        shutil.rmtree(stage, ignore_errors=True)
        try:
            _write_files(files, source)
            _verify_tree(source)
            _swap_tree(source, root, version, needs_link=needs_link)
        except OSError as exc:
            raise UpdateError(f"could not write the new version: {exc}") from exc
        finally:
            shutil.rmtree(stage, ignore_errors=True)


def _write_files(files: dict, source: str) -> None:
    os.makedirs(source, exist_ok=True)
    for path, content in files.items():
        safe = safe_relative(path)
        if safe is None:
            # Refused, not sanitised: a package reaching outside its own
            # tree is not a release with one bad path in it.
            raise UpdateError(f"the release contains an unusable path: {path!r}")
        dest = os.path.join(source, safe)
        os.makedirs(os.path.dirname(dest) or source, exist_ok=True)
        with open(dest, "wb") as handle:
            handle.write(content)


def safe_relative(path) -> str | None:
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    norm = os.path.normpath(path.replace("\\", "/"))
    if os.path.isabs(norm) or norm.startswith("..") or norm == ".":
        return None
    parts = norm.split(os.sep)
    if ".." in parts or not all(parts):
        return None
    return norm

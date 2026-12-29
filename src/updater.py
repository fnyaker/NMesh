"""
What GitHub offers, what kind of installation this is, and how to come back.

Three things other modules ask for. ``update_service.py`` decides and installs;
the versions themselves are ``boot.py``'s (``Docs/Architecture/updates.md``).

**GitHub**: the latest release, or the ``__version__`` a branch declares when an
operator follows one (``update_branch``, ``NMESH_UPDATE_BRANCH``), and the source
archive of either. The repository is pinned: ``NMESH_UPDATE_REPO`` is for forks,
and nothing on the mesh reaches it. A download is bounded, an archive that
reaches outside its directory is refused, and ``version.py`` is read, never run.

**The layout**: versions side by side, the tree before that, a checkout, a
container.

**The restart**: a process cannot restart itself, so :func:`restart_plan` says
who does.

Every network call runs in a daemon thread that is abandoned on timeout, never
joined: a hung handshake would otherwise hold up the interpreter's end
(``Docs/Architecture/gotchas.md`` §2).
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import sys
import tarfile
import threading
import urllib.error
import urllib.request

from . import boot, config
from .version import __version__, parse as parse_version

DEFAULT_REPO = "fnyaker/NMesh"
API_TIMEOUT = 15.0
DOWNLOAD_TIMEOUT = 300.0
MAX_API_BYTES = 1 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
_USER_AGENT = f"nmesh/{__version__}"
UPDATE_BRANCH_ENV = "NMESH_UPDATE_BRANCH"

# The one line wanted out of a `version.py`, wherever that file comes from.
_VERSION_LINE = re.compile(rb"""^__version__\s*=\s*['"]([^'"\n]{1,64})['"]""",
                           re.MULTILINE)
# What such a line is allowed to say. Everything else is refused rather than
# trimmed: this value is displayed, and comes back in the install request.
_VERSION_TEXT = re.compile(r"[A-Za-z0-9.+-]{1,64}")

class UpdateError(Exception):
    """Anything that stops an update, phrased for the operator."""


# GitHub's own rules for an account and a repository name. The value is
# spliced into three hosts' URLs, so anything else — a ``/``, ``..``, ``?`` or
# ``#`` — would make it ask an endpoint nobody chose.
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


def repo() -> str:
    """The repository updates come from. An override GitHub could not have
    named counts as not set, the way a bad ``update_branch`` does."""
    raw = os.environ.get("NMESH_UPDATE_REPO")
    if raw and _REPO_RE.fullmatch(raw) and raw.split("/", 1)[1] not in (".", ".."):
        return raw
    return DEFAULT_REPO


def update_branch(config_path=None) -> str:
    """The branch this node follows, or ``""`` when it follows releases.

    ``NMESH_UPDATE_BRANCH`` wins over the file, the way a command-line flag wins
    everywhere else in the project. A name the configuration would refuse counts
    as not set: a half-valid ref is how a URL ends up asking somewhere nobody
    chose, and falling back to the published releases is the safe reading."""
    env = os.environ.get(UPDATE_BRANCH_ENV)
    if env is not None:
        return _validated_branch(env)
    path = config_path or config.path_for(install_root())
    values, _problems = config.load(path)
    return _validated_branch(values.get("update_branch", ""))


def _validated_branch(raw) -> str:
    # Validated by the configuration module rather than again here: one
    # definition of what a usable branch name is, whichever way it arrived.
    try:
        return config.validate("update_branch", raw)
    except Exception:
        return ""


def install_root() -> str:
    """The directory holding the running tree (the parent of ``src``)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def service_managed() -> bool:
    """True when something will restart us if we exit.

    ``install.sh`` sets this in every unit it writes, next to ``Restart=always``
    / ``KeepAlive``. It is what the console checks before leaving to come back
    on freshly installed code: without it, exiting would simply stop the node —
    a worse outcome than running the previous version — so it stays up and says
    so instead."""
    return os.environ.get("NMESH_SERVICE_MANAGED") == "1"


# How this process came into the world, captured **before** anything can chdir
# or rewrite ``sys.argv``. A restart re-runs exactly this, so it has to be the
# launch as it happened, not as the process looks by the time somebody asks.
_LAUNCH = (sys.executable, list(sys.argv), os.getcwd())

# Restart routes, most preferred first. ``service`` is exiting and letting the
# supervisor bring us back; ``reexec`` is replacing this process image with a
# fresh interpreter on the same command line.
RESTART_SERVICE = "service"
RESTART_REEXEC = "reexec"
RESTART_WATCHED = "watched"     # `start.sh` is our parent and starts us again

# How the running tree got here. Only the first takes a signed package.
VERSIONS, OLD, CHECKOUT, CONTAINER, LOOSE = (
    "versions", "old", "checkout", "container", "loose")


def in_container() -> bool:
    return any(map(os.path.exists, ("/.dockerenv", "/run/.containerenv")))


def installed_prefix() -> str:
    """The installation the running tree is a version of, or ``""``."""
    holder, name = os.path.split(os.path.realpath(install_root()))
    if os.path.basename(holder) == "versions" and boot._is_id(name):
        return os.path.dirname(holder)
    return ""


def layout() -> str:
    """``versions`` side by side, the ``old`` layout (one tree, replaced in
    place), somebody's ``checkout``, a ``container`` image, or a ``loose`` copy."""
    root = install_root()
    if installed_prefix():
        return VERSIONS
    if os.path.lexists(os.path.join(root, ".git")):
        return CHECKOUT
    if os.path.isdir(os.path.join(root, ".venv")):
        return OLD
    return CONTAINER if in_container() else LOOSE


def _entry(argv: list) -> tuple | None:
    """The launch that goes through `start.sh`: it decides which version runs,
    so replacing this process without it would start the same one for ever.
    None when this node was not started by one."""
    prefix, args = installed_prefix(), list(argv[1:])
    if prefix:
        shell = shutil.which("sh")
    else:
        # The layout before: its `start.sh` is what turns it into this one.
        prefix, shell = install_root(), shutil.which("bash")
        if layout() != OLD or args[:1] != ["--data"] or os.environ.get("NMESH_VENV"):
            return None
    script = os.path.join(prefix, "start.sh")
    if not shell or not os.path.isfile(script):
        return None
    if args[:1] == ["--data"]:
        del args[:2]                # `start.sh` puts it there itself
    return shell, [script, *args], prefix


def restart_plan() -> tuple[str, tuple, str]:
    """How this node can come back on freshly installed code.

    ``(mode, launch, reason)`` — ``mode`` is one of the constants above, or
    ``""`` when there is no way back and the reason says why.

    **An installation always comes back through its `start.sh`**, whoever runs
    it: the parent that watches a trial, the service manager, or this process
    replacing itself with it. That is where the version to run is decided.

    **A supervisor is preferred whenever there is one.** Exiting is the clean
    route: the whole process image goes, along with any file descriptor, thread
    or C library state an update may have invalidated, and something whose job
    is to start us does the starting.

    **Re-exec is the fallback, and it is what Android needed.** Termux has no
    init a package can reach; without ``termux-services`` a node installs an
    update and then sits on it until somebody reopens the app and types the
    command again. ``os.execv`` is not an exit — it replaces this process with a
    fresh interpreter reading the tree that was just written, keeping the pid,
    the session and the terminal. Nothing outside has to cooperate.

    Every descriptor Python opens is close-on-exec (PEP 446), so the listening
    sockets are gone by the time the new image binds them; the caller still
    stops the node first, because a peer deserves a closed link rather than a
    reset one."""
    executable, argv, cwd = _LAUNCH
    if os.environ.get("NMESH_WATCHED") == "1":
        return RESTART_WATCHED, (executable, argv, cwd), ""
    if service_managed():
        return RESTART_SERVICE, (executable, argv, cwd), ""
    if argv:
        entry = _entry(argv)
        if entry is not None:
            return RESTART_REEXEC, entry, ""
    if not executable or not os.path.isfile(executable):
        return "", (), "this process has no interpreter to start again"
    if not argv or not argv[0]:
        return "", (), "this process does not know how it was started"
    # ``python -m package`` leaves ``argv[0]`` as the module's ``__main__``
    # path, which exists; a zipapp or a frozen build may leave something that
    # is not a file at all, and re-running it would land nowhere.
    entry = argv[0]
    if not os.path.isabs(entry):
        entry = os.path.join(cwd, entry)
    if not os.path.exists(entry):
        return "", (), f"the script this node was started from is gone ({argv[0]})"
    if not os.path.isdir(cwd):
        return "", (), "the directory this node was started in is gone"
    return RESTART_REEXEC, (executable, argv, cwd), ""


def restart_possible() -> tuple[bool, str]:
    """Can this node come back if it leaves? ``(ok, reason_if_not)``."""
    mode, _launch, reason = restart_plan()
    return bool(mode), reason


def reexec() -> None:
    """Replace this process with a fresh one on the same command line.

    Never returns when it works. The caller has already stopped the node: this
    is the last thing the old image does."""
    _mode, launch, _reason = restart_plan()
    if not launch:
        raise OSError("nothing to re-exec")
    executable, argv, cwd = launch
    os.chdir(cwd)
    os.execv(executable, [executable] + list(argv))


# ---------------------------------------------------------------------------
# Bounded network access
# ---------------------------------------------------------------------------

async def _bounded(call, timeout: float, what: str = "talking to GitHub"):
    """Await a blocking call that runs in a daemon thread we never join.

    Not ``to_thread`` / ``run_in_executor``: asyncio joins its default executor
    at shutdown, so one stuck TLS handshake would hang the process on the way
    out. Same shape as ``ip_utils.bounded_getaddrinfo`` — on timeout the thread
    is simply abandoned."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def worker() -> None:
        try:
            result = call()
        except BaseException as exc:      # noqa: BLE001 — relayed to the caller
            result = exc
        if not loop.is_closed():
            loop.call_soon_threadsafe(
                lambda: fut.done() or fut.set_result(result))

    threading.Thread(target=worker, name="nmesh-update", daemon=True).start()
    try:
        result = await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        raise UpdateError(f"timed out {what}") from None
    if isinstance(result, BaseException):
        raise result
    return result


def _fetch(url: str, *, timeout: float, max_bytes: int,
           accept: str = "application/json") -> bytes:
    request = urllib.request.Request(url, headers={
        "Accept": accept,
        "User-Agent": _USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    })
    # Default context: certificates are verified against the system store.
    with urllib.request.urlopen(request, timeout=timeout) as response:
        # Read one byte past the cap so an oversized body is detected rather
        # than silently truncated into something that half-parses.
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise UpdateError("the response from GitHub was implausibly large")
    return body


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------

def _latest_release() -> dict:
    url = f"https://api.github.com/repos/{repo()}/releases/latest"
    try:
        raw = _fetch(url, timeout=API_TIMEOUT, max_bytes=MAX_API_BYTES)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("no published release in "
                              f"{repo()} yet") from exc
        raise UpdateError(f"GitHub answered {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError(f"could not reach GitHub: {exc.reason if hasattr(exc, 'reason') else exc}") from exc
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise UpdateError("GitHub returned something unreadable") from exc
    if not isinstance(document, dict):
        raise UpdateError("GitHub returned something unreadable")
    return document


def _source_version(branch: str) -> str:
    """The version ``src/version.py`` declares at ``branch``.

    Read with a regular expression, never executed: this is a file fetched from
    the network, and the only thing wanted out of it is one string. A value that
    does not parse as a version is an error rather than a candidate — something
    unreadable must never come out looking newer than what is running."""
    url = f"https://raw.githubusercontent.com/{repo()}/{branch}/src/version.py"
    try:
        raw = _fetch(url, timeout=API_TIMEOUT, max_bytes=MAX_SOURCE_BYTES,
                     accept="text/plain")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(f"{repo()} has no src/version.py on "
                              f"{branch}") from exc
        raise UpdateError(f"GitHub answered {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError("could not reach GitHub: "
                          f"{exc.reason if hasattr(exc, 'reason') else exc}") from exc
    match = _VERSION_LINE.search(raw)
    if match is None:
        raise UpdateError(f"no version is declared in src/version.py on {branch}")
    version = match.group(1).decode("utf-8", "replace")
    # Two gates, not one: `parse` keeps whatever follows the numbers as a
    # tie-break suffix, so it alone would accept a "version" carrying anything
    # at all — and this string is shown on a page and repeated in a request.
    if parse_version(version) is None or not _VERSION_TEXT.fullmatch(version):
        raise UpdateError(f"{branch} declares a version that cannot be read")
    return version


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------

def _codeload(ref: str, what: str) -> bytes:
    url = f"https://codeload.github.com/{repo()}/tar.gz/{ref}"
    try:
        return _fetch(url, timeout=DOWNLOAD_TIMEOUT,
                      max_bytes=MAX_DOWNLOAD_BYTES,
                      accept="application/octet-stream")
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"could not download {what}: GitHub answered "
                          f"{exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError(f"could not download {what}: {exc}") from exc


def _download(tag: str) -> bytes:
    return _codeload(f"refs/tags/{tag}", tag)


def _download_branch(branch: str) -> bytes:
    return _codeload(f"refs/heads/{branch}", f"branch {branch}")


def _extract(archive: bytes, dest: str) -> str:
    """Unpack a GitHub source tarball and return its single top-level dir.

    Extraction uses the ``data`` filter: no absolute paths, no ``..``, no
    symlinks pointing outside, no device nodes. An archive that tries any of
    that is refused rather than sanitised."""
    os.makedirs(dest, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            _refuse_unsafe_members(tar, dest)
            try:
                tar.extractall(dest, filter="data")
            except TypeError:
                # Python without the tarfile filters. The members were already
                # checked above, so this stays a safe extraction — there is no
                # branch here that trusts the archive.
                tar.extractall(dest)
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise UpdateError(f"the downloaded archive is unusable: {exc}") from exc
    entries = [name for name in os.listdir(dest)
               if os.path.isdir(os.path.join(dest, name))]
    if len(entries) != 1:
        raise UpdateError("the archive does not look like a source release")
    return os.path.join(dest, entries[0])


def _refuse_unsafe_members(tar: tarfile.TarFile, dest: str) -> None:
    """Reject an archive that reaches outside ``dest`` — never sanitise it.

    Absolute paths, ``..``, links pointing out of the tree, and anything that is
    not a plain file or directory are all grounds for refusal. Quietly rewriting
    such a member would hide the fact that the release is not what it claims."""
    root = os.path.realpath(dest)
    for member in tar.getmembers():
        if member.name.startswith("/") or os.path.isabs(member.name):
            raise UpdateError("the archive contains an absolute path")
        target = os.path.realpath(os.path.join(root, member.name))
        if target != root and not target.startswith(root + os.sep):
            raise UpdateError("the archive tries to write outside its directory")
        if member.issym() or member.islnk():
            link = os.path.realpath(
                os.path.join(os.path.dirname(target), member.linkname))
            if not link.startswith(root + os.sep):
                raise UpdateError("the archive contains a link out of the tree")
        elif not (member.isfile() or member.isdir()):
            raise UpdateError("the archive contains a special file")


def _tree_version(path: str, expected: str) -> None:
    """Refuse a tree that no longer carries the version somebody confirmed.

    A tag names one commit for good, so downloading it is the whole check. A
    branch is whatever was pushed to it last, and between the check an operator
    read and the click that follows, that can be something else entirely —
    installing it would put code on the machine nobody looked at."""
    try:
        with open(os.path.join(path, "src", "version.py"), "rb") as handle:
            raw = handle.read(MAX_SOURCE_BYTES)
    except OSError as exc:
        raise UpdateError("the downloaded tree declares no version") from exc
    match = _VERSION_LINE.search(raw)
    found = match.group(1).decode("utf-8", "replace") if match else ""
    if found != expected:
        raise UpdateError(f"the branch now carries {found or 'no version'}, "
                          f"not {expected} — check again and re-confirm")


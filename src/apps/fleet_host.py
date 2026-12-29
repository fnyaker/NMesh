"""
Host facts & maintenance plans — what this machine *is*, and how to update it.

The fleet app manages heterogeneous machines: an operator asking "update this
node" cannot know whether the target speaks apt, dnf, pacman, apk or brew. So
each managed node describes itself, once, and derives its own maintenance plan.
Detection happens when the fleet app first starts (the app's "install" moment)
and is cached in the app drawer; ``refresh()`` re-runs it on demand.

stdlib only, and deliberately read-only: everything here either reads
``/etc/os-release``, ``/proc``, ``os.statvfs`` or looks a binary up on ``PATH``.
Nothing in this module executes a package manager — it only *names* the command
the fleet app would run, so the decision to run it stays with the caller (and
with the capability check in front of it).

Nothing here is called on the event loop once the app runs: reading a disk can
take for ever, and :class:`HostWorker` is what bounds that.

Robustness: every probe is wrapped. A machine with no ``/proc``, an unreadable
mount, a truncated ``os-release`` or an exotic init system yields a partial
snapshot with ``None`` fields, never an exception. A node that cannot describe
itself must still stay manageable.
"""
from __future__ import annotations

import asyncio
import os
import platform
import shutil
import socket
import threading
import time
from dataclasses import asdict, dataclass, field

# Package managers we know how to drive, most specific first. Each entry maps to
# the argv (never a shell string — no quoting surface) for refresh and upgrade.
_PACKAGE_MANAGERS = [
    ("apt", "apt-get", {
        "refresh": ["apt-get", "update", "-qq"],
        "upgrade": ["apt-get", "-y", "-o", "Dpkg::Options::=--force-confold",
                    "dist-upgrade"],
    }),
    ("dnf", "dnf", {
        "refresh": ["dnf", "-q", "makecache"],
        "upgrade": ["dnf", "-y", "upgrade"],
    }),
    ("yum", "yum", {
        "refresh": ["yum", "-q", "makecache"],
        "upgrade": ["yum", "-y", "update"],
    }),
    ("pacman", "pacman", {
        "refresh": ["pacman", "-Sy", "--noconfirm"],
        "upgrade": ["pacman", "-Su", "--noconfirm"],
    }),
    ("zypper", "zypper", {
        "refresh": ["zypper", "--non-interactive", "refresh"],
        "upgrade": ["zypper", "--non-interactive", "update"],
    }),
    ("apk", "apk", {
        "refresh": ["apk", "update"],
        "upgrade": ["apk", "upgrade"],
    }),
    ("xbps", "xbps-install", {
        "refresh": ["xbps-install", "-S"],
        "upgrade": ["xbps-install", "-yu"],
    }),
    ("brew", "brew", {
        "refresh": ["brew", "update"],
        "upgrade": ["brew", "upgrade"],
    }),
    ("pkg", "pkg", {          # FreeBSD
        "refresh": ["pkg", "update"],
        "upgrade": ["pkg", "upgrade", "-y"],
    }),
]

# Runs as the account that owns it and refuses root: no sudo in front of it, and
# no root command to grant for it.
_NEVER_ROOT = ("brew",)

# Init systems, in the order we probe for them.
_INIT_SYSTEMS = [
    ("systemd", "systemctl"),
    ("openrc", "rc-service"),
    ("runit", "sv"),
    ("launchd", "launchctl"),
    ("s6", "s6-svc"),
]

_MAX_DISKS = 16            # mountpoints reported (bounded output)
STATUS_TIMEOUT = 5.0       # seconds one half of a status snapshot may take
_MOUNTS = "/proc/mounts"
_MAX_FIELD = 256           # any single string field we echo back


# ---------------------------------------------------------------------------
# Calls that a dead disk can hold for ever
# ---------------------------------------------------------------------------

class HostBusy(Exception):
    """The machine did not answer in time, or too many calls already wait."""


class HostWorker:
    """Runs blocking calls off the event loop, never more than ``limit`` at once.

    A thread stuck in the kernel on a dead mount cannot be stopped, only given
    up on. It keeps its place in the count until the kernel lets it go, so a
    mount that never answers costs ``limit`` threads and not one per request;
    once every place is held that way, calls are refused at once.

    Built on :func:`fleet_console.bounded`, whose threads nothing joins: the
    default executor would hold the process open on the way out."""

    def __init__(self, limit: int, timeout: float) -> None:
        self.limit = limit
        self.timeout = timeout
        self._lock = threading.Lock()
        self._running = 0
        self._given_up = 0

    @property
    def running(self) -> int:
        with self._lock:
            return self._running

    def _take(self) -> bool:
        with self._lock:
            if self._given_up >= self.limit:
                raise HostBusy("this machine's disks are not answering")
            if self._running >= self.limit:
                return False
            self._running += 1
            return True

    async def run(self, call, *, late=None, unused=None):
        """The result of ``call()``, or :class:`HostBusy`.

        An open file has to be closed by somebody, exactly once, whatever
        becomes of the caller: ``late(result)`` is handed the result nobody was
        waiting for any more, and ``unused()`` is called instead when the call
        will never run at all. Both run in a thread of their own or the call's."""
        # Here, not at the top: `scripts/nmesh_sudoers.py` loads this file alone.
        from . import fleet_console
        deadline = time.monotonic() + self.timeout
        try:
            while not self._take():
                if time.monotonic() >= deadline:
                    raise HostBusy("this machine is too busy to answer")
                await asyncio.sleep(0.02)
        except BaseException:
            if unused is not None:
                discard(unused)
            raise
        state = {"started": False, "done": False, "left": False, "result": None}

        def job():
            state["started"] = True
            finished = False
            result = None
            try:
                result = call()
                finished = True
                return result
            finally:
                with self._lock:
                    self._running -= 1
                    left = state["left"]
                    if left:
                        self._given_up -= 1
                    elif finished:
                        state.update(done=True, result=result)
                if left and finished and late is not None:
                    late(result)

        try:
            return await fleet_console.bounded(
                job, max(0.01, deadline - time.monotonic()))
        except BaseException as exc:
            timed_out = isinstance(exc, fleet_console.ConsoleError)
            if timed_out or isinstance(exc, asyncio.CancelledError):
                self._leave(state, late)
            elif isinstance(exc, RuntimeError) and not state["started"]:
                with self._lock:
                    self._running -= 1          # no thread could be started
                if unused is not None:
                    unused()
                raise HostBusy("this machine is too busy to answer") from None
            if timed_out:
                raise HostBusy("this machine did not answer in time") from None
            raise

    def _leave(self, state: dict, late) -> None:
        with self._lock:
            state["left"] = True
            done = state["done"]
            if not done:
                self._given_up += 1
        if done and late is not None:
            discard(lambda: late(state["result"]))


def discard(call) -> None:
    """Run a clean-up nobody waits for, off the loop: closing a file on a dead
    mount blocks like reading it does."""
    def quiet() -> None:
        try:
            call()
        except Exception:                       # noqa: BLE001 — nobody to tell
            pass
    try:
        threading.Thread(target=quiet, name="nmesh-discard", daemon=True).start()
    except RuntimeError:
        quiet()


# Apart, so that a file operation stuck on a dead mount leaves a machine that
# still says how it is.
FILES = HostWorker(8, 20.0)        # under the operator's own FILE_TIMEOUT
_BASICS = HostWorker(2, STATUS_TIMEOUT)
_DISKS = HostWorker(2, STATUS_TIMEOUT)


def _clip(value: str | None) -> str | None:
    """Bound a string read from the host. os-release is a file an attacker with
    local write access controls; we never echo an unbounded field onto the mesh."""
    if not isinstance(value, str):
        return None
    value = value.strip().strip('"').strip("'")
    return value[:_MAX_FIELD] or None


def read_os_release(path: str = "/etc/os-release") -> dict:
    """Parse ``os-release`` into a bounded dict. Empty on any problem."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if len(out) >= 64:
                    break
                key, sep, value = line.partition("=")
                cleaned = _clip(value) if sep else None
                if cleaned is not None:
                    out[key.strip()[:_MAX_FIELD]] = cleaned
    except (OSError, UnicodeError):
        return {}
    return out


def detect_package_manager() -> tuple[str | None, dict]:
    """Return ``(name, plan)`` for the first package manager on PATH."""
    for name, binary, plan in _PACKAGE_MANAGERS:
        if shutil.which(binary):
            return name, dict(plan)
    return None, {}


def detect_init_system() -> str | None:
    for name, binary in _INIT_SYSTEMS:
        if shutil.which(binary):
            return name
    return None


def _no_new_privs() -> bool:
    """Whether this process is barred from ever gaining privileges.

    ``NoNewPrivileges=yes`` in a systemd unit, or ``--security-opt
    no-new-privileges`` on a container, sets a flag the kernel never clears: a
    setuid binary like ``sudo`` refuses outright, for this process and every
    child it will ever have. Worth knowing *before* running sudo, because the
    message it prints ("the no new privileges flag is set") tells an operator
    nothing about what to do."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.startswith("NoNewPrivs:"):
                    return line.split(":", 1)[1].strip() == "1"
    except OSError:
        pass
    return False          # not Linux, or a kernel without the flag


def _privilege_escalation() -> str | None:
    """How this node would gain root for a package operation. ``None`` means it
    already is root; ``"none"`` means it has no way to escalate (so an update
    request is refused up front rather than half-run)."""
    try:
        if os.geteuid() == 0:
            return None
    except AttributeError:
        return None  # non-POSIX: no notion of euid here
    for candidate in ("sudo", "doas"):
        if shutil.which(candidate):
            return candidate
    return "none"


@dataclass
class HostFacts:
    """A machine's self-description. Cached at app install, refreshable."""

    hostname: str | None = None
    system: str | None = None            # Linux / Darwin / FreeBSD …
    kernel: str | None = None
    arch: str | None = None
    distro_id: str | None = None         # os-release ID (debian, fedora…)
    distro_name: str | None = None       # os-release PRETTY_NAME
    distro_version: str | None = None
    package_manager: str | None = None
    init_system: str | None = None
    escalation: str | None = None        # None = already root, "sudo"/"doas"/"none"
    no_new_privs: bool = False           # kernel bars this process from setuid
    python: str | None = None
    detected_at: float = 0.0
    plan: dict = field(default_factory=dict)   # package-manager argv, see above

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def update_granted(self) -> bool:
        """True when this node holds the narrow grant `install.sh --allow-update`
        writes: one root-owned script it may run, and nothing else."""
        return os.path.exists(UPDATE_WRAPPER)

    @property
    def update_blocked(self) -> str:
        """Why an update cannot run here, in words an operator can act on.

        Empty when nothing is in the way. Said *before* trying, because the
        alternative is surfacing a raw ``sudo`` message that names a kernel flag
        and no remedy."""
        if not self.package_manager:
            return "no package manager this node knows how to drive"
        if self.package_manager in _NEVER_ROOT:
            return ("Homebrew refuses to run as root, and this node does: run "
                    "brew upgrade from the account that owns it"
                    if self.escalation is None else "")
        if self.escalation is None:
            return ""                     # already root: nothing to escalate
        if self.escalation == "none":
            return "no sudo or doas on this machine, and the node is not root"
        if self.no_new_privs:
            # The exact case an operator meets after `install.sh --allow-update`
            # on a hardened unit written before that flag existed.
            return ("this node runs with NoNewPrivileges, so sudo can never "
                    "elevate — re-run ./install.sh --allow-update on that "
                    "machine, or drop NoNewPrivileges from its service unit")
        # A missing grant is *not* a block: the node may hold a broader sudo
        # rule of its own, and only trying would tell. Hard blocks only here.
        return ""

    @property
    def can_update(self) -> bool:
        """True when this node has both a package manager and a way to be root.

        The grant counts on its own: with the wrapper installed there is a real,
        narrow route to root. Without it we can only say that a sudo binary
        exists — whether it would answer without a password is something only
        trying would tell us, and trying leaves failures in the target's auth
        log."""
        if not self.package_manager:
            return False
        if self.package_manager in _NEVER_ROOT:
            return self.escalation is not None      # any account but root
        if self.no_new_privs and self.escalation not in (None, ):
            # A setuid binary cannot help a process the kernel has already
            # barred; saying "yes" here only moves the failure later.
            return False
        if self.update_granted and self.escalation != "none":
            return True
        return self.escalation != "none"


def detect() -> HostFacts:
    """Probe the machine. Never raises: an unknown field stays ``None``."""
    facts = HostFacts(detected_at=time.time())
    try:
        facts.hostname = _clip(socket.gethostname())
    except OSError:
        pass
    try:
        facts.system = _clip(platform.system())
        facts.kernel = _clip(platform.release())
        facts.arch = _clip(platform.machine())
        facts.python = _clip(platform.python_version())
    except Exception:
        pass
    release = read_os_release()
    facts.distro_id = release.get("ID")
    facts.distro_name = release.get("PRETTY_NAME") or release.get("NAME")
    facts.distro_version = release.get("VERSION_ID") or release.get("VERSION")
    if facts.distro_name is None and facts.system == "Darwin":
        try:
            facts.distro_name = _clip(f"macOS {platform.mac_ver()[0]}")
        except Exception:
            pass
    facts.package_manager, facts.plan = detect_package_manager()
    facts.init_system = detect_init_system()
    facts.escalation = _privilege_escalation()
    facts.no_new_privs = _no_new_privs()
    return facts


def update_argv(facts: HostFacts) -> list[list[str]] | None:
    """The exact commands an update would run on this host, in order.

    Returns ``None`` when the host cannot be updated (no known package manager,
    or no path to root) — the caller refuses the request instead of starting
    something it cannot finish. Each command is an **argv list**, never a shell
    string: there is no quoting or injection surface anywhere in this path."""
    if not facts.can_update:
        return None
    steps = [facts.plan.get("refresh"), facts.plan.get("upgrade")]
    commands = [list(step) for step in steps if step]
    if not commands:
        return None
    if facts.package_manager in _NEVER_ROOT:
        return commands
    if facts.escalation in ("sudo", "doas"):
        prefix = [facts.escalation, "-n"] if facts.escalation == "sudo" else [facts.escalation]
        commands = [prefix + command for command in commands]
    return commands


# The one root command an `install.sh --allow-update` node is allowed to run.
# Root owns it and the node cannot write it; it takes no arguments and runs a
# fixed sequence. See scripts/nmesh_sudoers.py.
UPDATE_WRAPPER = "/usr/local/lib/nmesh/nmesh-update"


def update_plan(facts) -> list:
    """The commands to run for an update, preferring the granted wrapper.

    When the wrapper is installed we run *that*, through sudo, and nothing else
    — a narrow grant is only narrow if it is the thing actually used. Without
    it we fall back to the package manager directly, which needs the node to
    already be root or to have a broader sudo rule of its own.

    ``None`` when it cannot run at all; ``facts.update_blocked`` says why."""
    if getattr(facts, "update_blocked", ""):
        return None
    if os.path.exists(UPDATE_WRAPPER) and facts.package_manager not in _NEVER_ROOT:
        if os.geteuid() == 0 if hasattr(os, "geteuid") else False:
            return [[UPDATE_WRAPPER]]
        if facts.escalation == "sudo":
            return [["sudo", "-n", UPDATE_WRAPPER]]
        if facts.escalation == "doas":
            return [["doas", UPDATE_WRAPPER]]
    return update_argv(facts)


# ---------------------------------------------------------------------------
# Live status (disk / cpu / memory / uptime)
# ---------------------------------------------------------------------------

def _uptime_seconds() -> float | None:
    try:
        with open("/proc/uptime") as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    try:                                    # BSD / macOS
        import subprocess
        # Here, not above: `scripts/nmesh_sudoers.py` loads this file alone.
        from ..process_launcher import inherited_env
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True,
                             text=True, timeout=2, env=inherited_env()).stdout
        marker = out.split("sec = ")[1].split(",")[0]
        return max(0.0, time.time() - float(marker))
    except Exception:
        return None


def _memory() -> dict:
    """Total / available / used bytes. Linux ``/proc/meminfo``, else sysconf."""
    info: dict[str, int | None] = {"total": None, "available": None, "used": None}
    try:
        values = {}
        with open("/proc/meminfo") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    values[key] = int(parts[0]) * 1024     # kB → bytes
        info["total"] = values.get("MemTotal")
        info["available"] = values.get("MemAvailable")
    except (OSError, ValueError):
        try:
            info["total"] = (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
        except (ValueError, OSError, AttributeError):
            pass
    if info["total"] is not None and info["available"] is not None:
        info["used"] = max(0, info["total"] - info["available"])
    return info


# Filesystems whose answer comes from another machine, or from a program: asked
# how full it is, a dead one never answers. `fuseblk` is not among them — that
# is a local disk (NTFS) with a helper.
_NETWORK_FS = {"nfs", "nfs4", "cifs", "smb", "smb2", "smb3", "smbfs", "ncpfs",
               "sshfs", "fuse", "9p", "ceph", "glusterfs", "afs", "coda", "davfs",
               "lustre", "beegfs", "gpfs", "orangefs", "pvfs2", "ocfs2", "gfs2"}


def _is_remote(kind: str) -> bool:
    return kind in _NETWORK_FS or kind.startswith("fuse.")


def _mountpoints() -> list[str]:
    """Real, local filesystems worth reporting — bounded, pseudo-fs and network
    mounts skipped, with whatever is mounted *beneath* a network one."""
    skip_types = {"proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup",
                  "cgroup2", "overlay", "squashfs", "securityfs", "debugfs",
                  "tracefs", "mqueue", "hugetlbfs", "fusectl", "configfs",
                  "pstore", "bpf", "autofs", "binfmt_misc", "nsfs", "ramfs"}
    points: list[str] = []
    remote: list[str] = []
    try:
        with open(_MOUNTS) as handle:
            for line in handle:
                fields = line.split()
                if len(fields) < 3:
                    continue
                point = fields[1]
                if _is_remote(fields[2]):
                    remote.append(point.rstrip("/") + "/")
                    points = [seen for seen in points if seen != point]
                    continue
                if (fields[2] in skip_types
                        or any(point.startswith(root) for root in remote)):
                    continue
                if point not in points:
                    points.append(point)
                if len(points) >= _MAX_DISKS:
                    break
    except OSError:
        pass
    return points or ["/"]


def _disks() -> list[dict]:
    out = []
    for point in _mountpoints():
        try:
            stat = os.statvfs(point)
        except OSError:
            continue          # unreadable / disappeared mount — skip, never fail
        total = stat.f_blocks * stat.f_frsize
        free = stat.f_bavail * stat.f_frsize
        if total <= 0:
            continue
        out.append({
            "mount": point[:_MAX_FIELD],
            "total": total,
            "free": free,
            "used": max(0, total - stat.f_bfree * stat.f_frsize),
        })
    return out[:_MAX_DISKS]


def _load_average() -> list[float] | None:
    try:
        return [round(value, 2) for value in os.getloadavg()]
    except (OSError, AttributeError):
        return None


async def status(facts: HostFacts | None = None) -> dict:
    """:func:`collect_status` without ever holding the event loop. A machine
    whose disks do not answer still reports everything else."""
    snapshot = await _BASICS.run(lambda: collect_status(facts, disks=False))
    try:
        snapshot["disks"] = await _DISKS.run(_disks)
    except HostBusy:
        pass
    return snapshot


def collect_status(facts: HostFacts | None = None, *, disks: bool = True) -> dict:
    """A full status snapshot: identity, uptime, load, memory, disks.

    Every field is optional — a probe that fails contributes ``None`` and the
    snapshot still goes out. A managed node that cannot measure its disks is
    still a managed node."""
    snapshot = {
        "at": time.time(),
        "hostname": None,
        "uptime": _uptime_seconds(),
        "boot_time": None,
        "cpu_count": os.cpu_count(),
        "load": _load_average(),
        "memory": _memory(),
        "disks": _disks() if disks else [],
    }
    try:
        snapshot["hostname"] = _clip(socket.gethostname())
    except OSError:
        pass
    if snapshot["uptime"] is not None:
        snapshot["boot_time"] = time.time() - snapshot["uptime"]
    if facts is not None:
        snapshot["host"] = {
            "system": facts.system,
            "distro": facts.distro_name,
            "kernel": facts.kernel,
            "arch": facts.arch,
            "package_manager": facts.package_manager,
            "init_system": facts.init_system,
            "can_update": facts.can_update,
            "update_granted": facts.update_granted,
        }
    return snapshot

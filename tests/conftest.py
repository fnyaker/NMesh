import asyncio
import errno
import ipaddress
import os
import re
import socket
import sys
import time

import pytest
from src.transport import BaseTransport, BaseServer
from src.transport_manager import TransportManager
from src.packet import Packet, read_frame
from src.mesh import keeping, links
from src.node import MeshNode
from typing import TYPE_CHECKING


def on_the_wire(packet):
    """What the far end reads of something sent: a sealed link hands its medium
    an object that becomes bytes, and gets its number, only as it leaves."""
    return packet if isinstance(packet, Packet) else read_frame(packet.pack())


class FakeTransport(BaseTransport):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[Packet] = []
        self._queue: asyncio.Queue[Packet] = asyncio.Queue()
        self.connect_error: Exception | None = None

    async def connect(self, address: str) -> None:
        if self.connect_error is not None:
            raise self.connect_error

    async def listen(self, address: str) -> None: ...
    async def close(self) -> None: ...

    async def send(self, packet: Packet) -> None:
        self.sent.append(on_the_wire(packet))

    def offer(self, packet: Packet) -> bool:
        self.sent.append(on_the_wire(packet))
        return True

    async def receive(self) -> Packet:
        return await self._queue.get()

    def inject(self, packet: Packet) -> None:
        self._queue.put_nowait(packet)


class FakeServer(BaseServer):
    async def listen(self, address: str) -> None: ...
    async def close(self) -> None: ...


class FakeUDPServer(BaseServer):
    """A UDP listener that answers the contract without a kernel socket.

    Tests that put a node in the punch path used to stub `_sock = None`, which
    only worked because the node read that private directly. The node now asks
    the medium (see `BaseServer`), so the stub answers the same questions a real
    `UDPServer` does, and every test that needs one gets the same faithful
    shape instead of the two lines each knew how to fake.
    """

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.transports: dict[tuple[str, int], BaseTransport] = {}
        self.bound: tuple[str, int] | None = None
        self._closed = False

    async def listen(self, address: str) -> None: ...
    async def close(self) -> None:
        self._closed = True

    def bound_endpoint(self) -> tuple[str, int] | None:
        return self.bound

    def holds(self, remote: tuple[str, int]) -> bool:
        return remote in self.transports

    def adopt(self, remote: tuple[str, int]) -> BaseTransport | None:
        return self.transports.get(remote)

    def send_raw(self, data: bytes, remote: tuple[str, int]) -> bool:
        self.sent.append((data, remote))
        return True


async def settle(node, timeout: float = 2.0) -> None:
    """Wait for the node's detached tasks to finish.

    Gossip fan-out, the AutoNAT dial-back and a failed peer's teardown all run
    off the receive loop now (`_spawn_bounded`), because awaiting them there let
    one slow peer stall an unrelated link. A test that used to read the effect
    straight after the handler waits for the task instead — on the observable
    state, never on a fixed sleep."""
    deadline = asyncio.get_event_loop().time() + timeout
    while node._detached:
        if asyncio.get_event_loop().time() >= deadline:
            raise TimeoutError("detached tasks did not finish")
        await asyncio.sleep(0)


def make_manager() -> TransportManager:
    manager = TransportManager()
    manager.register("fake", FakeTransport, FakeServer)
    return manager


async def make_node() -> tuple[MeshNode, FakeTransport]:
    fake = FakeTransport()
    node = MeshNode(transport_manager=make_manager())
    await node._inject_peer(fake)
    return node, fake


# ---------------------------------------------------------------------------
# Bidirectional fake transport for on-demand routing tests
# ---------------------------------------------------------------------------

class LinkedFakeTransport(BaseTransport):
    """Each send() delivers the packet to partner's recv queue."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[Packet] = []
        self._recv_queue: asyncio.Queue[Packet] = asyncio.Queue()
        self.partner: 'LinkedFakeTransport | None' = None

    async def connect(self, address: str) -> None: ...
    async def listen(self, address: str) -> None: ...
    async def close(self) -> None: ...

    async def send(self, packet: Packet) -> None:
        packet = on_the_wire(packet)
        self.sent.append(packet)
        if self.partner is not None:
            self.partner._recv_queue.put_nowait(packet)

    async def receive(self) -> Packet:
        return await self._recv_queue.get()


class ConnectableFakeTransportManager:
    """
    Drop-in transport manager for on-demand routing tests.

    Pre-register ``address → MeshNode`` mappings with ``register_target``.
    When ``connect(uri)`` is called, a ``LinkedFakeTransport`` pair is created
    and ``_on_new_transport`` is triggered on the target node automatically —
    so the full CHALLENGE → HANDSHAKE → HANDSHAKE_ACK flow runs without any
    manual injection.

    Pass ``target_node=None`` to ``register_target`` to register a dead address
    where no handshake will ever complete (useful for timeout tests).
    """

    def __init__(self) -> None:
        self._targets: dict[str, 'MeshNode | None'] = {}
        self.on_new_connection = None   # set by MeshNode.__init__
        self.connect_calls: int = 0

    def register_target(self, address: str, node: 'MeshNode | None') -> None:
        self._targets[address] = node

    def is_supported(self, scheme: str) -> bool:
        return True

    def dialable_from_gossip(self, uri: str) -> bool:
        return True

    async def connect(self, uri: str) -> BaseTransport:
        self.connect_calls += 1
        if uri not in self._targets:
            raise Exception(f"ConnectableFakeTransportManager: no target for {uri!r}")
        target_node = self._targets[uri]
        client = LinkedFakeTransport()
        if target_node is not None:
            server = LinkedFakeTransport()
            client.partner = server
            server.partner = client
            asyncio.create_task(target_node._on_new_transport(server))
        return client

    async def listen(self, uri: str) -> None: ...
    async def close_all(self) -> None: ...

    def reachability(self, ctx) -> list:
        return []


# ---------------------------------------------------------------------------
# No test ever contacts a real machine
# ---------------------------------------------------------------------------
#
# The suite once ran a real `ssh` to a private address, with a password, and a
# broad `except` hid it: on a network where that machine answered, running the
# tests would have installed software on it. Refusing the call is not enough,
# since the code under test is built to survive a refused connection. So the
# attempt is refused *and recorded*, and the test that made it fails when it is
# torn down, whatever was swallowed in between.
#
# It is an interpreter audit hook, not a patched `socket` module: it sees every
# socket and every process this interpreter starts, whichever library opened
# them and under whatever name it was imported, before anything leaves. It sees
# this process only. A Python started by a test is not covered; a remote shell
# started directly by a test is.

class RealMachineContact(OSError):
    """Raised in place of a connection, a datagram, a lookup or a remote shell."""

    def __init__(self, what: str) -> None:
        super().__init__(errno.ENETUNREACH,
                         f"tests must not contact a real machine: {what}")


# The one way past it: a test marked `real_network`, in a run whose operator set
# NMESH_NETWORK_TESTS=1. Neither is enough alone.
_guard_lifted = False


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_network: reaches a public server on purpose; runs only "
                   "with NMESH_NETWORK_TESTS=1")


def pytest_runtest_setup(item):
    global _guard_lifted
    _guard_lifted = (item.get_closest_marker("real_network") is not None
                     and os.environ.get("NMESH_NETWORK_TESTS") == "1")


# What was refused since the last test was torn down.
_contact_attempts: list[str] = []

_REMOTE_SHELLS = frozenset({"ssh", "scp", "sftp", "ssh-keyscan", "ssh-copy-id"})
_REMOTE_SHELL_WORD = re.compile(
    r"(?:^|[\s;&|(`])(?:\S*/)?(ssh|scp|sftp|ssh-keyscan|ssh-copy-id)(?=\s|$)")
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "busybox"})
_WRAPPERS = frozenset({"sudo", "env", "setsid", "nohup", "timeout", "sshpass",
                       "doas", "su"})


# The two addresses `local_ip_addresses` points an unconnected datagram socket
# at, to read back which of our own addresses the default route leaves from.
# Connecting a datagram socket sends nothing. Allowed for that alone.
_ROUTE_PROBES = frozenset({("8.8.8.8", 80), ("2001:4860:4860::8888", 80)})


def _is_own_address(ip) -> bool:
    """Whether `ip` belongs to this machine: the kernel only binds to its own."""
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        try:
            probe.bind((str(ip), 0))
        except OSError:
            return False
    return True


def _stays_here(host) -> bool:
    """Whether traffic to `host` stays on this machine, or is the multicast or
    broadcast the LAN discovery tests need. A name is never resolved to find
    out: the lookup would itself be the contact."""
    if host is None or host in ("", b"", "localhost", b"localhost"):
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    try:
        ip = ipaddress.ip_address(str(host).split("%", 1)[0])
    except ValueError:
        return host == "<broadcast>"
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (ip.is_loopback or ip.is_unspecified or ip.is_multicast
            or str(ip) == "255.255.255.255" or _is_own_address(ip))


def _is_address(host) -> bool:
    try:
        ipaddress.ip_address(str(host).split("%", 1)[0])
    except ValueError:
        return False
    return True


def _remote_shell_in(argv) -> str | None:
    """The remote shell `argv` would run, directly, behind a wrapper such as
    `sudo`, or inside a `sh -c` line."""
    if isinstance(argv, (str, bytes, os.PathLike)):
        argv = [argv]
    words = [os.fsdecode(word) for word in argv or ()]
    if not words:
        return None
    program = os.path.basename(words[0])
    # It reads public keys and signs in nowhere; its last word is its target.
    if program == "ssh-keyscan" and _is_address(words[-1]) and _stays_here(words[-1]):
        return None
    if program in _REMOTE_SHELLS:
        return program
    if program in _WRAPPERS:
        return next((os.path.basename(word) for word in words[1:]
                     if os.path.basename(word) in _REMOTE_SHELLS), None)
    if program in _SHELLS and "-c" in words[1:-1]:
        found = _REMOTE_SHELL_WORD.search(words[words.index("-c") + 1])
        return found.group(1) if found else None
    return None


def _contact_in(event: str, args: tuple) -> str | None:
    """What real machine this audited event would reach, or None."""
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        sock, address = args[0], args[1]
        if address is None or sock.family == socket.AF_UNIX:
            return None
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if _stays_here(address[0]):
                return None
            if (event == "socket.connect" and sock.type == socket.SOCK_DGRAM
                    and address[:2] in _ROUTE_PROBES):
                return None
            return f"{event} to {address[0]} port {address[1]}"
        if sock.family == getattr(socket, "AF_NETLINK", None):
            return None
        return f"{event} on family {sock.family!r} to {address!r}"
    if event in ("socket.getaddrinfo", "socket.gethostbyname"):
        host = args[0]
        if _is_address(host) or _stays_here(host) or host == socket.gethostname():
            return None
        return f"name lookup of {host!r}"
    # The command line is not quoted: it may carry an account and an address.
    if event == "subprocess.Popen":
        # The program really run is args[0]; argv may call it something else.
        argv = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
        shell = (_remote_shell_in(args[1])
                 or _remote_shell_in([args[0] or "", *argv[1:]]))
        return f"subprocess {shell}" if shell else None
    if event in ("os.exec", "os.posix_spawn"):
        shell = _remote_shell_in(args[1])
        return f"subprocess {shell}" if shell else None
    if event == "os.system":
        found = _REMOTE_SHELL_WORD.search(os.fsdecode(args[0]))
        return f"subprocess {found.group(1)}" if found else None
    return None


_AUDITED = frozenset({
    "socket.connect", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
    "socket.gethostbyname", "subprocess.Popen", "os.exec", "os.posix_spawn",
    "os.system"})


def _refuse_real_machines(event: str, args: tuple) -> None:
    if event not in _AUDITED or _guard_lifted:
        return
    contact = _contact_in(event, args)
    if contact is not None:
        _contact_attempts.append(contact)
        raise RealMachineContact(contact)


sys.addaudithook(_refuse_real_machines)


@pytest.fixture
def contact_attempts() -> list[str]:
    """The refusals recorded so far, for the tests of the guard itself: one that
    provokes a refusal on purpose clears this list, or fails like any other."""
    return _contact_attempts


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item):
    """Fail the test that tried, once every fixture (the event loop included) is
    gone: a task cancelled at shutdown can still be the one that sends."""
    global _guard_lifted
    try:
        return (yield)
    finally:
        _guard_lifted = False
        if _contact_attempts:
            attempts = "\n  ".join(dict.fromkeys(_contact_attempts))
            _contact_attempts.clear()
            pytest.fail("this test tried to contact a real machine; use a fake, "
                        f"or a loopback address:\n  {attempts}", pytrace=False)


# ---------------------------------------------------------------------------
# Keep tests off the public internet
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _every_fault_is_written(monkeypatch):
    """`faults.note` writes a place once a minute; its table is process-wide, so
    a test asserting that a failure reached stderr would otherwise depend on
    which test ran before it in the same worker."""
    from src import faults
    monkeypatch.setattr(faults, "_places", {})


@pytest.fixture(autouse=True)
def _no_public_network_probes(monkeypatch):
    """Stub the node's outward network discovery for every test.

    ``discover_public_ip`` (HTTP to ip.me/…) and the STUN probe reach the public
    internet. On a restricted network (CI, air-gapped) a DNS or connect that
    hangs would wedge the whole run — the cause of a job that never finishes.
    Real discovery is network-dependent and not asserted anywhere here, so make
    both fast no-ops. Tests that exercise discovery inject their own probes."""
    async def _none(self, *args, **kwargs):
        return None
    monkeypatch.setattr(MeshNode, "discover_public_ip", _none, raising=False)
    monkeypatch.setattr(MeshNode, "_probe_stun_if_udp", _none, raising=False)


# ---------------------------------------------------------------------------
# Run as a freshly booted machine
# ---------------------------------------------------------------------------

FRESH_BOOT_UPTIME = 7.0


class _ShiftedClock:
    """A clock that starts just after boot, and still advances normally.

    Not a frozen clock: tests that wait for a deadline must still see time
    move. Only the *origin* is shifted."""

    def __init__(self, base: float):
        self._base = base
        self._real_start = time.monotonic()

    def monotonic(self) -> float:
        return self._base + (time.monotonic() - self._real_start)

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def fresh_boot(request, monkeypatch):
    """Read the node's clock as a machine up for a few seconds.

    ``time.monotonic()`` is measured from the machine's boot, so a developer
    machine up for days and a CI container up for seconds see wildly different
    numbers for the same code. Anything comparing an *absolute* uptime against
    a recorded one — a cooldown seeded with a ``0.0`` sentinel, a window opened
    at import — behaves differently in the two places. That gap is how a test
    suite goes green locally and red in CI, which is exactly what happened here:
    `_last_loss_burst` started at ``0.0``, so on a container booted seconds ago
    the node's first real loss burst fell inside a cooldown that had never run.

    Both the node *and the test module that asked for this fixture* are pointed
    at the shifted clock, and that second half is not optional: a test that
    writes a deadline with its own ``time.monotonic()`` would otherwise place it
    days in the node's future, since the node is reading a clock a few seconds
    past boot. Nothing global is touched, so pytest's own duration reporting and
    timeouts are unaffected.
    """
    import src.node as node_module

    clock = _ShiftedClock(FRESH_BOOT_UPTIME)
    monkeypatch.setattr(node_module, "time", clock, raising=False)
    monkeypatch.setattr(keeping, "time", clock)
    # The caller's module reads the same clock, or "100 s ago" lands in the
    # future. `module` is absent for some node types; that is fine.
    module = getattr(request.node, "module", None)
    if module is not None and hasattr(module, "time"):
        monkeypatch.setattr(module, "time", clock, raising=False)
    yield clock


async def dial_due(node, *, rested: bool = False) -> int:
    """One pass of the loop that dials: start what is due, wait for it to end.
    Returns how many dials that was. ``rested``: long after the last one."""
    if rested:
        for ended in node._link_book._ended.values():
            ended.clear()
    dials = node._start_dials()
    await asyncio.gather(*dials, return_exceptions=True)
    return len(dials)


def owe(node, node_id, reason, *, attempts: int = 0, due_in: float = 0.0,
        urgent: bool = True, wanted: bool = True, failed: tuple = ()) -> None:
    """Put one row in the book of wanted links as if it had lived through that."""
    now = time.monotonic()
    node._link_book._books[reason][node_id] = links.Want(
        now + due_in, wanted, attempts, now + (60.0 if urgent else -1.0), failed)

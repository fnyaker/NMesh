"""
What a link has to survive before it carries anything: a name instead of an
address, IPv6, a slow resolver, a lost first datagram, a busy port, a socket the
system took away, and a far end that hangs up.

Real sockets on loopback, except where the point is which bytes are lost.
"""
import asyncio
import os
import socket
import threading
import time

import pytest

from src import faults
from src.node import MeshNode
from src.packet import Packet
from src.transports import udp
from src.transports.contract import ListenError
from src.transports.manager import TransportError, TransportManager
from src.transports.registry import register_all
from src.transports.spool import SpoolTransport
from src.transports.tcp import TCPServer, TCPTransport
from src.transports.udp import (FLAG_DATA, FLAG_KEEPALIVE, UDPServer,
                                UDPTransport, _FRAME, _MAGIC)
from src.transports.veil import VeilServer, VeilTransport
from tests.network_kit import join

NAME = "node-a.example"


def _packet(payload=b"hello") -> Packet:
    return Packet.create(0x20, bytes(20), bytes(20), payload)


def _flags(frame: bytes) -> int:
    return _FRAME.unpack_from(frame, len(_MAGIC))[3]


def _has_ipv6() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock:
            sock.bind(("::1", 0))
        return True
    except OSError:
        return False


class _IPv6OverIPv4(socket.socket):
    """An IPv6 datagram socket, as Python shows one, on a machine without IPv6:
    ``::1`` is 127.0.0.6 and any other IPv4 address is seen mapped. It stands in
    for the kernel only, so the transport's own handling is what is tested —
    four-part addresses, one spelling per remote, what a socket can send to."""

    LOOPBACK = "127.0.0.6"

    def __init__(self, family=socket.AF_INET, *args, **kwargs):
        self._as_v6 = family == socket.AF_INET6
        super().__init__(socket.AF_INET if self._as_v6 else family, *args, **kwargs)

    @property
    def family(self):
        return socket.AF_INET6 if self._as_v6 else super().family

    def _down(self, addr):
        if not self._as_v6 or addr is None:
            return addr
        host = {"::": "0.0.0.0", "::1": self.LOOPBACK}.get(
            addr[0], addr[0].removeprefix("::ffff:"))
        if ":" in host:
            raise OSError(101, "Network is unreachable")
        return host, addr[1]

    def _up(self, addr):
        if not self._as_v6:
            return addr
        host = {"0.0.0.0": "::", self.LOOPBACK: "::1"}.get(addr[0], f"::ffff:{addr[0]}")
        return host, addr[1], 0, 0

    def setsockopt(self, level, *args):
        if level != socket.IPPROTO_IPV6:
            super().setsockopt(level, *args)

    def bind(self, addr):
        super().bind(self._down(addr))

    def connect(self, addr):
        down = self._down(addr)
        if down[0] == self.LOOPBACK:
            super().bind((self.LOOPBACK, 0))
        super().connect(down)

    def sendto(self, data, addr):
        return super().sendto(data, self._down(addr))

    def recvfrom(self, size):
        data, addr = super().recvfrom(size)
        return data, self._up(addr)

    def getsockname(self):
        return self._up(super().getsockname())

    def getpeername(self):
        return self._up(super().getpeername())


@pytest.fixture
def ipv6(monkeypatch):
    """IPv6 loopback: the kernel's, or a stand-in where it has none."""
    if not _has_ipv6():
        monkeypatch.setattr(socket, "socket", _IPv6OverIPv4)


async def _listener(address="127.0.0.1:0"):
    server, accepted = UDPServer(), asyncio.Queue()
    server.on_new_connection = accepted.put
    await server.listen(address)
    return server, server.bound_endpoint()[1], accepted


async def _exchange(client, accepted):
    """A packet each way, so the link is proved rather than assumed."""
    await client.send(_packet(b"ping"))
    far = await asyncio.wait_for(accepted.get(), 5)
    assert (await asyncio.wait_for(far.receive(), 5)).payload == b"ping"
    await far.send(_packet(b"pong"))
    assert (await asyncio.wait_for(client.receive(), 5)).payload == b"pong"
    return far


@pytest.fixture
def names(monkeypatch):
    """A resolver for one name. ``hold`` seconds per lookup; ``asked`` counts."""
    class Names:
        hold, asked, answers = 0.0, 0, ["127.0.0.1"]
    real = socket.getaddrinfo

    def fake(host, port, family=0, type=0, proto=0, flags=0):
        name = host.decode() if isinstance(host, bytes) else host
        if name is None or not name.endswith(".example"):
            return real(host, port, family, type, proto, flags)
        if flags & socket.AI_NUMERICHOST:
            raise socket.gaierror(socket.EAI_NONAME, "not an address")
        Names.asked += 1
        time.sleep(Names.hold)
        found = []
        for answer in Names.answers:
            if family in (0, socket.AF_INET6 if ":" in answer else socket.AF_INET):
                found += real(answer, port, family, type or socket.SOCK_STREAM)
        if not found:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return found
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return Names


async def _authenticated(node, other, seconds=8.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if any(p.authenticated_id == other and p.session is not None
               for p in node._peers):
            return True
        await asyncio.sleep(0.05)
    return False


def _node() -> MeshNode:
    return MeshNode(transport_manager=register_all(TransportManager()))


# ---------------------------------------------------------------------------
# A name, and IPv6
# ---------------------------------------------------------------------------

class TestAUdpAddressByName:
    async def test_a_dial_by_name_carries_packets(self, names):
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            await client.connect(f"{NAME}:{port}")
            await _exchange(client, accepted)
            assert client.remote_ip() == "127.0.0.1"
            assert names.asked == 1
        finally:
            await client.close()
            await server.close()

    @pytest.mark.parametrize("host", [NAME, "127.0.0.1"])
    async def test_a_join_by_name_authenticates_with_the_listener_up(self, names, host):
        a, b = _node(), _node()
        try:
            await a.start_udp(0, "127.0.0.1")
            await b.start_udp(0, "127.0.0.1")
            await a.start([])
            await join(b, a, f"udp://{host}:{a.udp_port()}")
            assert await _authenticated(b, a.id)
        finally:
            await b.stop()
            await a.stop()
            await b.stop_udp()
            await a.stop_udp()

    async def test_a_name_that_does_not_exist_is_said(self, names):
        names.answers = []
        with pytest.raises(TransportError, match="could not resolve"):
            await register_all(TransportManager()).connect(f"udp://{NAME}:9000")

    async def test_the_listener_takes_the_answer_its_socket_can_reach(self, names):
        names.answers = ["::1", "127.0.0.1"]
        server, _port, _ = await _listener()
        try:
            link = await server.dial(f"{NAME}:9000")
            assert link.remote_address() == "127.0.0.1:9000"
            names.answers = ["::1"]
            assert await server.dial(f"{NAME}:9000") is None
        finally:
            await server.close()


@pytest.mark.usefixtures("ipv6")
class TestUdpOverIpv6:
    async def test_a_dial_and_a_listener(self):
        server, port, accepted = await _listener("[::1]:0")
        client = UDPTransport()
        try:
            await client.connect(f"[::1]:{port}")
            far = await _exchange(client, accepted)
            assert far.remote_ip() == "::1"
            assert far.endpoints()["remote"].startswith("udp://[::1]:")
        finally:
            await client.close()
            await server.close()

    async def test_a_link_adopted_by_the_listener(self):
        server, port, accepted = await _listener("[::1]:0")
        other, _port, _ = await _listener("[::1]:0")
        try:
            link = other.adopt(("::1", port))
            await _exchange(link, accepted)
            assert other.holds(("::1", port))
            assert len(other._transports) == 1, "the answers came back to it"
        finally:
            await other.close()
            await server.close()

    async def test_a_wildcard_listener_serves_both_families_under_one_name_each(self):
        server, port, accepted = await _listener("[::]:0")
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            far = await _exchange(client, accepted)
            assert far.remote_ip() == "127.0.0.1"
            assert server.holds(("127.0.0.1", int(far.remote_address().split(":")[1])))
        finally:
            await client.close()
            await server.close()

    async def test_a_node_joins_through_its_ipv6_listener(self):
        a, b = _node(), _node()
        try:
            await a.start_udp(0, "::1")
            await b.start_udp(0, "::1")
            await a.start([])
            await join(b, a, f"udp://[::1]:{a.udp_port()}")
            assert await _authenticated(b, a.id)
        finally:
            await b.stop()
            await a.stop()
            await b.stop_udp()
            await a.stop_udp()

    async def test_an_ipv4_listener_does_not_stop_an_ipv6_join(self):
        a, b = _node(), _node()
        try:
            await a.start_udp(0, "::1")
            await b.start_udp(0, "127.0.0.1")
            await a.start([])
            await join(b, a, f"udp://[::1]:{a.udp_port()}")
            assert await _authenticated(b, a.id)
        finally:
            await b.stop()
            await a.stop()
            await b.stop_udp()
            await a.stop_udp()

    async def test_what_a_raw_datagram_came_from_is_a_pair(self):
        server, port, _ = await _listener("[::1]:0")
        seen = asyncio.Queue()
        server.on_raw_datagram = lambda data, addr: seen.put_nowait(addr)
        other, other_port, _ = await _listener("[::1]:0")
        try:
            assert other.send_raw(b"NPPB" + bytes(40), ("::1", port))
            assert await asyncio.wait_for(seen.get(), 2) == ("::1", other_port)
        finally:
            await other.close()
            await server.close()


# ---------------------------------------------------------------------------
# A resolver that is slow or dead
# ---------------------------------------------------------------------------

class TestASlowResolverCostsOnlyItsOwnDial:
    @pytest.mark.parametrize("scheme", ["tcp", "udp"])
    async def test_the_loop_runs_and_the_default_executor_is_not_used(
            self, names, monkeypatch, scheme):
        names.hold = 0.6
        loop = asyncio.get_running_loop()

        def refuse(*_a, **_k):
            raise AssertionError("asyncio's default executor was asked")
        monkeypatch.setattr(loop, "run_in_executor", refuse)
        dial = asyncio.create_task(
            register_all(TransportManager()).connect(f"{scheme}://{NAME}:9"))
        worst, last = 0.0, time.monotonic()
        while not dial.done():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            worst, last = max(worst, now - last), now
        try:
            link = await dial
            await link.close()
        except TransportError as exc:
            assert "executor" not in str(exc)       # nothing listens on :9
        assert names.asked == 1
        assert worst < 0.4

    async def test_a_dead_name_is_given_up_on(self, names):
        from src.transports.resolve import ResolveError, resolve
        names.hold = 1.0
        started = time.monotonic()
        with pytest.raises(ResolveError, match="no answer"):
            await resolve(NAME, 9, timeout=0.2)
        assert time.monotonic() - started < 0.8

    async def test_one_lookup_per_name_and_a_bounded_number_of_names(
            self, names, monkeypatch):
        from src.transports import resolve
        names.hold = 0.5
        monkeypatch.setattr(resolve, "DNS_LOOKUPS_MAX", 3)

        def threads():
            return sum(t.name == "nmesh-dns" for t in threading.enumerate())
        before = threads()
        same = [asyncio.create_task(resolve.resolve(NAME, 9)) for _ in range(20)]
        others = [asyncio.create_task(resolve.resolve(f"n{i}.example", 9))
                  for i in range(20)]
        await asyncio.sleep(0.1)
        assert threads() - before <= 3
        assert all([await task for task in same])
        done = await asyncio.gather(*others, return_exceptions=True)
        refused = [r for r in done if isinstance(r, resolve.ResolveError)]
        assert len(refused) == 18 and len(done) - len(refused) == 2
        assert await resolve.resolve(NAME, 9), "the places are given back"

    async def test_one_caller_giving_up_does_not_cancel_the_others(self, names):
        from src.transports.resolve import resolve
        names.hold = 0.3
        first = asyncio.create_task(resolve(NAME, 9))
        second = asyncio.create_task(resolve(NAME, 9))
        await asyncio.sleep(0.05)
        first.cancel()
        assert await second


# ---------------------------------------------------------------------------
# The first datagrams of a link
# ---------------------------------------------------------------------------

def _drop(transport_or_class, monkeypatch, lose):
    """Lose the frames ``lose(transport, frame)`` picks, on their way out."""
    real = UDPTransport._send_raw

    def lossy(self, frame):
        if not lose(self, frame):
            real(self, frame)
    monkeypatch.setattr(UDPTransport, "_send_raw", lossy)


class TestALossDoesNotLoseTheConnection:
    async def test_the_opening_datagram_is_sent_again(self, monkeypatch):
        """The dialler waits for the listener to speak, so nothing else would
        have told the listener it exists."""
        lost = []

        def lose(link, frame):
            if link._owns_socket and len(lost) < 3:
                lost.append(frame)
                return True
        _drop(None, monkeypatch, lose)
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            await asyncio.wait_for(accepted.get(), 5)
            assert len(lost) == 3
        finally:
            await client.close()
            await server.close()

    async def test_the_opening_stops_once_the_far_end_answers(self, monkeypatch):
        monkeypatch.setattr(udp, "UDP_OPENING_WAITS", (0.02,) * 50, raising=False)
        sent = []

        def count(link, frame):
            if link._owns_socket and _flags(frame) & FLAG_KEEPALIVE:
                sent.append(frame)
        _drop(None, monkeypatch, count)
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            far = await asyncio.wait_for(accepted.get(), 5)
            await far.send(_packet())
            await asyncio.wait_for(client.receive(), 5)
            await asyncio.sleep(0.05)
            before = len(sent)
            await asyncio.sleep(0.2)
            assert len(sent) == before
        finally:
            await client.close()
            await server.close()

    @pytest.mark.parametrize("losses", [1, 2])
    async def test_the_first_frames_of_the_answer(self, monkeypatch, losses):
        """The listener's first packet is several segments. Losing the first one
        let the second set the dialler's cursor, past a frame it then refused as
        old and acknowledged as delivered."""
        lost = []

        def lose(link, frame):
            if (not link._owns_socket and _flags(frame) & FLAG_DATA
                    and len(lost) < losses):
                lost.append(frame)
                return True
        _drop(None, monkeypatch, lose)
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            far = await asyncio.wait_for(accepted.get(), 5)
            packets = [_packet(os.urandom(4000)), _packet(b"second")]
            for packet in packets:
                await far.send(packet)
            for packet in packets:
                got = await asyncio.wait_for(client.receive(), 5)
                assert got.pack() == packet.pack()
            assert len(lost) == losses
        finally:
            await client.close()
            await server.close()

    async def test_an_acknowledgement_does_not_pass_a_lost_first_frame(self, monkeypatch):
        """Our first data frame is lost and an ACK of ours arrives before it is
        sent again: the ACK must not tell the far end to start after it."""
        lost = []

        def lose(link, frame):
            if not link._owns_socket and _flags(frame) & FLAG_DATA and not lost:
                lost.append(frame)
                return True
        _drop(None, monkeypatch, lose)
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            far = await asyncio.wait_for(accepted.get(), 5)
            await far.send(_packet(b"the challenge"))
            await asyncio.sleep(0.02)
            assert lost
            await client.send(_packet(b"makes the far end acknowledge"))
            assert (await asyncio.wait_for(client.receive(), 5)).payload == b"the challenge"
        finally:
            await client.close()
            await server.close()

    async def test_every_join_survives_ten_per_cent_loss(self, monkeypatch):
        import random
        rng = random.Random(7)
        _drop(None, monkeypatch, lambda link, frame: rng.random() < 0.10)
        server, port, accepted = await _listener()

        async def one():
            client = UDPTransport()
            try:
                await client.connect(f"127.0.0.1:{port}")
                challenge = await asyncio.wait_for(client.receive(), 8)
                await client.send(_packet(challenge.payload))
                assert (await asyncio.wait_for(client.receive(), 8)).payload == b"done"
                return True
            except (asyncio.TimeoutError, ConnectionError):
                return False
            finally:
                await client.close()

        async def serve(link):
            try:
                await link.send(_packet(os.urandom(3300)))
                await link.receive()
                await link.send(_packet(b"done"))
            except ConnectionError:
                pass
        server.on_new_connection = serve
        try:
            assert all(await asyncio.gather(*(one() for _ in range(60))))
        finally:
            await server.close()


# ---------------------------------------------------------------------------
# A link that ended
# ---------------------------------------------------------------------------

def _open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
class TestAFinishedLinkGivesItsSocketBack:
    async def test_when_the_far_end_hangs_up(self):
        server, port, accepted = await _listener()
        before, clients = _open_descriptors(), []
        try:
            for _ in range(20):
                client = UDPTransport()
                await client.connect(f"127.0.0.1:{port}")
                far = await _exchange(client, accepted)
                await far.close()
                with pytest.raises(ConnectionError, match="FIN"):
                    await asyncio.wait_for(client.receive(), 2)
                clients.append(client)
            await asyncio.sleep(0.05)
            assert _open_descriptors() == before
            for client in clients:              # and nobody's close() is owed
                await client.close()
                assert client._rtx_task is None and client._send_task is None
        finally:
            await server.close()

    async def test_when_the_far_end_goes_silent(self, monkeypatch):
        monkeypatch.setattr(UDPTransport, "SETTINGS",
                            {"keepalive_interval": 0.05, "keepalive_timeout": 0.1})
        server, port, accepted = await _listener()
        before = _open_descriptors()
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            await server.close()
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(client.receive(), 3)
            await asyncio.sleep(0.05)
            assert _open_descriptors() == before - 1       # the server's too
            await client.close()
        finally:
            await server.close()

    async def test_a_dial_cancelled_while_opening_leaves_nothing(self, monkeypatch):
        closed = []

        class Slow(TCPTransport):
            async def connect(self, address):
                await asyncio.sleep(60)

            async def close(self):
                closed.append(self)
        manager = TransportManager()
        manager.register("slow", Slow, TCPServer)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(manager.connect("slow://192.0.2.1:1"), 0.05)
        assert closed


# ---------------------------------------------------------------------------
# A listener
# ---------------------------------------------------------------------------

class TestABusyPort:
    @pytest.fixture(autouse=True)
    def _key(self, monkeypatch):
        monkeypatch.setattr(VeilTransport, "SETTINGS", {"key": "a long enough phrase"})

    @pytest.mark.parametrize("server_class, kind", [
        (TCPServer, socket.SOCK_STREAM), (VeilServer, socket.SOCK_STREAM),
        (UDPServer, socket.SOCK_DGRAM)])
    async def test_is_said_and_the_same_server_can_try_again(self, server_class, kind):
        server = server_class()
        with socket.socket(socket.AF_INET, kind) as holder:
            holder.bind(("127.0.0.1", 0))
            if kind == socket.SOCK_STREAM:
                holder.listen()
            address = f"127.0.0.1:{holder.getsockname()[1]}"
            before = _open_descriptors()
            for _ in range(2):
                with pytest.raises(ListenError, match="already in use") as caught:
                    await server.listen(address)
                assert address in str(caught.value)
                assert caught.value.errno
            assert _open_descriptors() == before
            assert server.bound_endpoint() is None
            await server.close()            # what a caller giving up does
        await server.listen(address)
        with pytest.raises(ListenError, match="already listening"):
            await server.listen(address)
        await server.close()

    async def test_the_manager_can_be_asked_the_same_uri_again(self):
        manager = register_all(TransportManager())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as holder:
            holder.bind(("127.0.0.1", 0))
            uri = f"udp://127.0.0.1:{holder.getsockname()[1]}"
            with pytest.raises(ListenError):
                await manager.listen(uri)
            assert manager.listening_uris() == []
        await manager.listen(uri)
        assert manager.listening_uris() == [uri]
        await manager.close_all()

    async def test_a_listener_closed_and_opened_again_accepts(self):
        server, port, accepted = await _listener()
        await server.close()
        await server.listen(f"127.0.0.1:{port}")
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            await _exchange(client, accepted)
        finally:
            await client.close()
            await server.close()


class TestNothingAPeerNamesClosesTheListener:
    @pytest.mark.parametrize("remote", [
        ("127.0.0.1", 0), ("127.0.0.1", 65536), ("127.0.0.1", 10 ** 30),
        ("127.0.0.1", -1), ("127.0.0.1", True), ("127.0.0.1", None),
        ("127.0.0.1", "80"), ("localhost", 80), ("", 80), (None, 80),
        ("256.1.1.1", 80), ("0.0.0.0", 80), (socket.inet_ntoa(b"\xe0\0\0\1"), 80),
        ("255.255.255.255", 80), ("\ud800", 80), ("a\0b", 80),
        ("fe80::1%nosuchinterface", 80), ("2001:db8::1", 80), (), None])
    async def test_sending_there(self, remote):
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            assert server.send_raw(b"NPPB probe", remote) is False
            assert server.adopt(remote) is None
            assert server.holds(remote) is False
            await asyncio.sleep(0.01)
            await client.connect(f"127.0.0.1:{port}")
            await _exchange(client, accepted)
        finally:
            await client.close()
            await server.close()

    async def test_a_socket_taken_away_is_opened_again_on_the_same_port(self):
        server, port, accepted = await _listener()
        client = UDPTransport()
        try:
            await client.connect(f"127.0.0.1:{port}")
            far = await _exchange(client, accepted)
            server._sock._fatal_error(OSError("the system took it"))
            await asyncio.sleep(0.3)
            assert server.bound_endpoint() == ("127.0.0.1", port)
            # The link that was running goes on, over the new socket.
            await far.send(_packet(b"still here"))
            assert (await asyncio.wait_for(client.receive(), 5)).payload == b"still here"
        finally:
            await client.close()
            await server.close()

    async def test_a_closed_listener_is_not_opened_again(self):
        server, port, _ = await _listener()
        server._sock._fatal_error(OSError("the system took it"))
        await asyncio.sleep(0)
        await server.close()
        await asyncio.sleep(0.2)
        assert server.bound_endpoint() is None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", port))


class _Sink:
    def sendto(self, *_a): ...
    def get_extra_info(self, *_a): return None
    def close(self): ...


class TestAFullTableMakesRoom:
    def _opening(self, server, host, port):
        server._dispatch_datagram(
            _MAGIC + _FRAME.pack(0, 0, 0, FLAG_KEEPALIVE, 0), (host, port))

    async def _full(self, monkeypatch, size=8):
        monkeypatch.setattr(udp, "_MAX_PEERS_UDP", size)
        server = UDPServer()
        server._sock = _Sink()
        server.on_new_connection = lambda _t: asyncio.sleep(0)
        self._opening(server, "198.51.100.1", 1)
        for port in range(size - 1):
            self._opening(server, "192.0.2.66", 1000 + port)
        assert len(server._transports) == size
        return server

    async def test_the_oldest_unanswering_link_of_the_greediest_source_goes(
            self, monkeypatch):
        server = await self._full(monkeypatch)
        evicted = server._transports[("192.0.2.66", 1000)]
        self._opening(server, "198.51.100.2", 1)
        assert ("198.51.100.2", 1) in server._transports
        assert ("198.51.100.1", 1) in server._transports
        assert ("192.0.2.66", 1000) not in server._transports
        assert evicted.is_closed() and evicted._rtx_task is None
        assert len(server._transports) == 8
        await server.close()

    async def test_a_link_the_far_end_answered_on_is_never_the_one(self, monkeypatch):
        server = await self._full(monkeypatch)
        for transport in server._transports.values():
            seq = transport._link._send_seq
            transport._link.build_frame(_packet())
            transport._link.process_ack(seq, 0)
        self._opening(server, "198.51.100.2", 1)
        assert ("198.51.100.2", 1) not in server._transports
        await server.close()

    async def test_nor_is_one_this_node_opened(self, monkeypatch):
        monkeypatch.setattr(udp, "_MAX_PEERS_UDP", 4)
        server = UDPServer()
        server._sock = _Sink()
        server.on_new_connection = lambda _t: asyncio.sleep(0)
        for port in range(4):
            assert server.adopt(("192.0.2.66", 1000 + port))
        self._opening(server, "198.51.100.2", 1)
        assert ("198.51.100.2", 1) not in server._transports
        assert server.adopt(("198.51.100.2", 1)) is None
        assert len(server._transports) == 4
        await server.close()

    async def test_a_link_this_node_opens_takes_the_place_and_the_reader_is_told(
            self, monkeypatch):
        server = await self._full(monkeypatch)
        reading = asyncio.create_task(server._transports[("192.0.2.66", 1000)].receive())
        await asyncio.sleep(0.01)
        assert server.adopt(("198.51.100.2", 1))
        assert len(server._transports) == 8
        with pytest.raises(ConnectionError, match="make room"):
            await asyncio.wait_for(reading, udp._RECV_WAKE / 2)
        await server.close()

    async def test_a_source_that_cannot_be_answered_opens_nothing(self):
        server = UDPServer()
        server._sock = _Sink()
        server.on_new_connection = lambda _t: asyncio.sleep(0)
        self._opening(server, "192.0.2.66", 0)
        assert not server._transports


# ---------------------------------------------------------------------------
# An address that came from the network
# ---------------------------------------------------------------------------

class TestAnAddressFromTheNetwork:
    def test_a_spool_directory_is_named_by_the_configuration_only(self):
        manager = register_all(TransportManager())
        assert SpoolTransport.DIAL_FROM_GOSSIP is False
        assert not manager.dialable_from_gossip("spool:///var/tmp/x")
        for uri in ("tcp://192.0.2.1:9000", "udp://192.0.2.1:9000",
                    "veil://192.0.2.1:9000"):
            assert manager.dialable_from_gossip(uri)

    def test_what_is_not_an_address_or_not_a_medium_is_refused(self):
        manager = register_all(TransportManager())
        for uri in ("", "nonsense", "lora://1", "SPOOL:///x", None, 5):
            assert manager.dialable_from_gossip(uri) is False

    def test_a_medium_says_so_with_a_boolean_or_is_refused(self):
        class Odd(TCPTransport):
            DIAL_FROM_GOSSIP = "no"
        manager = TransportManager()
        manager.register("odd", Odd, TCPServer)
        assert manager.dialable_from_gossip("odd://192.0.2.1:1") is False


# ---------------------------------------------------------------------------
# A dial, address by address
# ---------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class TestADialGoesThroughTheAddresses:
    async def test_tcp_says_why_the_first_one_failed(self, names):
        names.answers = ["127.0.0.2", "127.0.0.1"]
        # Held and not listening: a port merely free is taken by another test.
        with socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.2", 0))
            port = first.getsockname()[1]
            second.bind(("127.0.0.1", port))
            with pytest.raises(ConnectionRefusedError, match="127.0.0.2"):
                await TCPTransport().connect(f"{NAME}:{port}")

    async def test_udp_does_too_and_takes_the_first_that_opens(self, names, monkeypatch):
        names.answers = ["127.0.0.2", "127.0.0.3", "127.0.0.1"]
        real, no_route = udp._open_socket, {"127.0.0.2", "127.0.0.3"}

        def routed(family, *, bind=None, connect=None):
            if (host := (bind or connect)[0]) in no_route:
                raise OSError(101, f"no route to {host}")
            return real(family, bind=bind, connect=connect)
        monkeypatch.setattr(udp, "_open_socket", routed)
        client = UDPTransport()
        await client.connect(f"{NAME}:9")
        assert client.remote_address() == "127.0.0.1:9"
        tasks = [client._rtx_task, client._send_task, client._opening_task]
        await client.close()
        assert all(task.done() for task in tasks)
        no_route.add("127.0.0.1")
        for opening in (UDPTransport().connect, UDPServer().listen):
            with pytest.raises(OSError, match="no route to 127.0.0.2"):
                await opening(f"{NAME}:9")

    async def test_tcp_leaves_from_the_source_address_and_its_family(
            self, names, monkeypatch):
        names.answers = ["::1", "127.0.0.1"]
        monkeypatch.setattr(TCPTransport, "SETTINGS", {"source_address": "127.0.0.2"})
        server, accepted = TCPServer(), asyncio.Queue()
        server.on_new_connection = accepted.put
        await server.listen("127.0.0.1:0")
        port = server._server.sockets[0].getsockname()[1]
        client = TCPTransport()
        try:
            await client.connect(f"{NAME}:{port}")
            far = await asyncio.wait_for(accepted.get(), 5)
            assert far.remote_ip() == "127.0.0.2"
            await far.close()
            names.answers = ["::1"]
            with pytest.raises(ConnectionError, match="can be reached from 127.0.0.2"):
                await TCPTransport().connect(f"{NAME}:{port}")
        finally:
            await client.close()
            await server.close()

    async def test_a_closed_tcp_listener_takes_nobody(self):
        server = TCPServer()
        await server.close()                    # never opened: nothing to do
        await server.listen("127.0.0.1:0")
        port = server._server.sockets[0].getsockname()[1]
        await server.close()
        with pytest.raises(ConnectionRefusedError):
            await asyncio.open_connection("127.0.0.1", port)

    async def test_a_listener_that_cannot_send_looks_nothing_up(self, names):
        server, _port, _ = await _listener()
        server._closed = True
        try:
            for one in (server, UDPServer()):
                assert await one.dial(f"{NAME}:9") is None
                assert one.send_raw(b"NPPB probe", ("127.0.0.1", 9)) is False
            assert names.asked == 0
        finally:
            await server.close()


# ---------------------------------------------------------------------------
# The opening of a link, frame by frame
# ---------------------------------------------------------------------------

def _seq(frame: bytes) -> int:
    return _FRAME.unpack_from(frame, len(_MAGIC))[0]


class TestTheOpeningOfALink:
    def test_one_frame_goes_until_the_far_end_shows_where_it_starts(self):
        link = udp._ReliableLink()
        assert link.opening_clear()
        first = _seq(link.build_frame(_packet()))
        for ack in (first - 2, first + 1000):           # neither says anything
            link.process_ack(ack & 0xFFFFFFFF, 0)
            assert not link.opening_clear()
        assert _seq(link.build_keepalive()) == first
        link._room.clear()
        link.process_ack((first - 1) & 0xFFFFFFFF, 0)
        assert link.opening_clear() and link.unacked_count() == 1
        assert link._room.is_set(), "a parked sender is woken"
        assert _seq(link.build_keepalive()) == (first + 1) & 0xFFFFFFFF

    async def test_the_hellos_are_spaced_out(self, monkeypatch):
        sent = []
        _drop(None, monkeypatch, lambda _link, frame: sent.append(frame) or True)
        client = UDPTransport()
        await client.connect("127.0.0.1:9")
        await asyncio.sleep(0.05)
        assert len(sent) == 1
        await client.close()

    async def test_a_sender_waits_for_the_window_and_leaves_once_closed(self):
        link = UDPTransport(_Sink(), ("192.0.2.1", 9))
        link._link.opened = True
        link._link.build_frame(_packet())
        assert await asyncio.wait_for(link._wait_for_room(1000), 1)
        full = asyncio.create_task(link._wait_for_room(udp._CWND_INITIAL))
        await asyncio.sleep(0.05)
        assert not full.done()
        link._closed = True
        assert await asyncio.wait_for(full, 1) is False

    @pytest.mark.parametrize("sock, remote, server, taken", [
        (True, None, None, False), (False, ("192.0.2.1", 9), None, False),
        (True, ("192.0.2.1", 9), None, True),
        # The listener is being opened again, and the link goes on after it.
        (False, ("192.0.2.1", 9), UDPServer(), True)])
    async def test_what_a_link_needs_to_take_a_packet(self, sock, remote, server, taken):
        link = UDPTransport(_Sink() if sock else None, remote)
        link._server = server
        if taken:
            await link.send(_packet())
        else:
            with pytest.raises(ConnectionError, match="not connected"):
                await link.send(_packet())
        assert link._link._send_queue.qsize() == taken

    async def test_a_far_end_that_never_answers_costs_nothing_afterwards(self, monkeypatch):
        monkeypatch.setattr(UDPTransport, "SETTINGS",
                            {"keepalive_interval": 0.05, "keepalive_timeout": 0.1})
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as silent:
            silent.bind(("127.0.0.1", 0))
            client = UDPTransport()
            await client.connect(f"127.0.0.1:{silent.getsockname()[1]}")
            tasks = [client._rtx_task, client._send_task, client._opening_task]
            with pytest.raises(ConnectionError, match="no frame from the peer"):
                await asyncio.wait_for(client.receive(), 3)
            await asyncio.sleep(0)
            assert client._sock is None and all(task.done() for task in tasks)


# ---------------------------------------------------------------------------
# A listener's socket, taken away and given back
# ---------------------------------------------------------------------------

@pytest.fixture
def noted():
    """The failures the node writes down."""
    seen = []
    faults.watch(lambda where, _exc: seen.append(where))
    yield seen
    faults.watch(None)


class TestAListenerSocketTakenAway:
    async def test_it_is_tried_until_it_opens_and_each_failure_is_noted(
            self, monkeypatch, noted):
        server, port, _ = await _listener()
        loop, attempts = asyncio.get_running_loop(), []
        real = loop.create_datagram_endpoint

        async def refusing(*args, sock, **kwargs):
            attempts.append(sock)
            if len(attempts) < 3:
                raise OSError("not yet")
            return await real(*args, sock=sock, **kwargs)
        monkeypatch.setattr(loop, "create_datagram_endpoint", refusing)
        try:
            server._sock.abort()                # lost, and no error said why
            await asyncio.sleep(0.02)
            assert server.bound_endpoint() is None and not attempts
            with pytest.raises(ListenError, match="already listening"):
                await server.listen("127.0.0.1:0")
            async with asyncio.timeout(3):
                while server.bound_endpoint() is None:
                    await asyncio.sleep(0.01)
            assert server.bound_endpoint() == ("127.0.0.1", port)
            assert noted == ["udp listener reopen"] * 2
            assert [sock.fileno() for sock in attempts[:2]] == [-1, -1]
            server._sock._fatal_error(OSError("the system took it"))
            await asyncio.sleep(0.01)
            assert noted[2:] == ["udp listener socket"]
        finally:
            await server.close()

    async def test_closing_stops_the_reopening(self):
        server, _port, _ = await _listener()
        server._sock.abort()
        await asyncio.sleep(0.01)
        reopening = server._reopen_task
        await server.close()
        await asyncio.wait([reopening], timeout=1)
        assert reopening.cancelled() and server.bound_endpoint() is None
        await server.close()

    async def test_nothing_is_reopened_that_was_never_open_or_is_closing(self):
        server = UDPServer()
        server._socket_lost(None)
        assert server._reopen_task is None
        await server.listen("127.0.0.1:0")
        link = server.adopt(("127.0.0.1", 9))
        close = link.close

        async def lost_meanwhile():
            server._socket_lost(None)
            await close()
        link.close = lost_meanwhile
        await server.close()
        await server.listen("127.0.0.1:0")      # refused while one is reopening
        await server.close()

    @pytest.mark.parametrize("closes_itself", [True, False])
    async def test_a_socket_gets_time_to_flush_and_no_more(self, closes_itself):
        class Flushing(_Sink):
            turns, aborted = 0, False

            def get_extra_info(self, *_a):
                return self

            def fileno(self):
                self.turns += 1
                return -1 if self.aborted or closes_itself and self.turns > 3 else 7

            def abort(self):
                self.aborted = True
        server, flushing = UDPServer(), Flushing()
        server._sock = flushing
        await server.close()
        assert flushing.aborted is not closes_itself
        assert flushing.turns > 3 and flushing.fileno() == -1


# ---------------------------------------------------------------------------
# What a listener's socket can send to
# ---------------------------------------------------------------------------

class TestWhatAListenerReaches:
    @pytest.mark.parametrize("family, bound, remote, wire", [
        (socket.AF_INET, "0.0.0.0", "192.0.2.1", ("192.0.2.1", 9)),
        (socket.AF_INET, "0.0.0.0", "2001:db8::1", None),
        (socket.AF_INET6, "::", "2001:db8::1", ("2001:db8::1", 9, 0, 0)),
        (socket.AF_INET6, "::", "192.0.2.1", ("::ffff:192.0.2.1", 9, 0, 0)),
        (socket.AF_INET6, "2001:db8::2", "192.0.2.1", None),
        (socket.AF_INET6, None, "192.0.2.1", None)])
    def test_by_family(self, family, bound, remote, wire):
        server = UDPServer()
        server._family, server._bound = family, bound and (bound, 9)
        assert server._wire((remote, 9)) == wire

    def test_a_wildcard_ipv6_socket_is_asked_to_take_ipv4(self, monkeypatch):
        asked = []

        class Recording(_IPv6OverIPv4):
            def setsockopt(self, *args):
                asked.append(args)
        monkeypatch.setattr(socket, "socket", Recording)
        udp._open_socket(socket.AF_INET, bind=("127.0.0.1", 0)).close()
        assert not asked
        udp._open_socket(socket.AF_INET6, bind=("::1", 0)).close()
        assert asked == [(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)]

    @pytest.mark.parametrize("family, went", [
        (socket.AF_INET, True), (socket.AF_INET6, False)])
    async def test_a_broadcast_is_ipv4_only(self, family, went):
        server, port, _ = await _listener()
        real, sent = server._sock, []

        class Recording(_Sink):
            get_extra_info = real.get_extra_info

            def sendto(self, *args):
                sent.append(args)
        server._sock, server._family = Recording(), family
        assert await server.broadcast(b"here") is went
        assert sent == [(b"here", ("255.255.255.255", port))] * went
        server._sock = real
        await server.close()

"""
Local integration tests — real nodes over TCP on localhost.

Slower than the unit tests: real post-quantum crypto + a real network stack.
They validate the whole path invite → handshake → E2E session → data, and the
multi-hop routing A→B→C where A and C only talk through B.

Excluded from the default suite (see the pyproject addopts); run it explicitly:
    pytest tests/integration -q
"""
import asyncio
import os
import tempfile

import pytest

from src import MeshNode
from src.node_id import NodeID
from src.transport_manager import TransportManager
from src.proto2 import codes
from src.tcp_transport import TCPTransport, TCPServer
from tests.network_kit import invitation, join


def _mgr() -> TransportManager:
    mgr = TransportManager()
    mgr.register("tcp", TCPTransport, TCPServer)
    return mgr


def make_node() -> MeshNode:
    return MeshNode(_mgr())


def persistent_node(state_dir: str, name: str) -> MeshNode:
    return MeshNode(
        _mgr(),
        identity_path=os.path.join(state_dir, f"{name}.key"),
        cert_store_path=os.path.join(state_dir, f"{name}.certs"),
        session_store_path=os.path.join(state_dir, f"{name}.sessions"),
        network_store_path=os.path.join(state_dir, f"{name}.network"),
    )


async def establish_session(host_addr: str, guest_addr: str) -> tuple[MeshNode, MeshNode]:
    host = make_node()
    guest = make_node()

    await host.start([f"tcp://{host_addr}"])
    await join(guest, host, f"tcp://{host_addr}")

    return host, guest


async def _recv(node: MeshNode, timeout: float = 10.0) -> tuple[NodeID, bytes]:
    return await asyncio.wait_for(node.receive_data(), timeout=timeout)


# ---------------------------------------------------------------------------
# Invite + handshake over real TCP
# ---------------------------------------------------------------------------

class TestInviteAndHandshake:
    async def test_guest_gets_session_after_join(self):
        host, guest = await establish_session("127.0.0.1:19100", "127.0.0.1:19101")
        assert guest.session is not None
        await guest.stop()
        await host.stop()

    async def test_host_gets_session_after_join(self):
        host, guest = await establish_session("127.0.0.1:19102", "127.0.0.1:19103")
        assert host.session is not None
        await guest.stop()
        await host.stop()

    async def test_wrong_code_no_session(self):
        host = make_node()
        guest = make_node()
        await host.start(["tcp://127.0.0.1:19104"])
        good = codes.classify(await invitation(host, "tcp://127.0.0.1:19104"))
        text = codes.make_long(bytes(32), good.net, good.expires_at // 60, good.hosts)
        status = await guest.join_and_wait(text, timeout=20)
        assert (status["ok"], status["why"]) == (False, "no_invitation")
        assert guest.session is None and guest._registry.authority is None
        await guest.stop()
        await host.stop()

    async def test_invite_code_single_use(self):
        host = make_node()
        guest1 = make_node()
        guest2 = make_node()

        await host.start(["tcp://127.0.0.1:19105"])
        text = await invitation(host, "tcp://127.0.0.1:19105")
        assert (await guest1.join_and_wait(text, timeout=20))["ok"]
        status = await guest2.join_and_wait(text, timeout=20)
        assert (status["ok"], status["why"]) == (False, "used")
        assert guest2.session is None

        await guest1.stop()
        await guest2.stop()
        await host.stop()


# ---------------------------------------------------------------------------
# End-to-end encrypted data over a single hop
# ---------------------------------------------------------------------------

class TestDataExchange:
    async def test_guest_to_host(self):
        host, guest = await establish_session("127.0.0.1:19110", "127.0.0.1:19111")
        await guest.send_data(host.id, b"hello host")
        src, data = await _recv(host)
        assert data == b"hello host"
        assert src == guest.id
        await guest.stop()
        await host.stop()

    async def test_host_to_guest(self):
        host, guest = await establish_session("127.0.0.1:19112", "127.0.0.1:19113")
        await host.send_data(guest.id, b"hello guest")
        src, data = await _recv(guest)
        assert data == b"hello guest"
        assert src == host.id
        await guest.stop()
        await host.stop()

    async def test_multiple_messages_ordered(self):
        host, guest = await establish_session("127.0.0.1:19114", "127.0.0.1:19115")
        messages = [f"msg{i}".encode() for i in range(20)]
        for msg in messages:
            await guest.send_data(host.id, msg)
        received = [(await _recv(host))[1] for _ in messages]
        assert received == messages
        await guest.stop()
        await host.stop()

    async def test_large_payload(self):
        host, guest = await establish_session("127.0.0.1:19116", "127.0.0.1:19117")
        blob = bytes(i % 256 for i in range(50_000))
        await guest.send_data(host.id, blob)
        src, data = await _recv(host)
        assert data == blob
        await guest.stop()
        await host.stop()


# ---------------------------------------------------------------------------
# Multi-hop routing: A —— B —— C, with A and C reachable only through B.
# This is the core "route A→C via B" guarantee.
# ---------------------------------------------------------------------------

class TestMultiHopRouting:
    async def _star(self, b_addr: str) -> tuple[MeshNode, MeshNode, MeshNode]:
        b = make_node()        # hub
        a = make_node()        # leaf
        c = make_node()        # leaf

        await b.start([f"tcp://{b_addr}"])
        await join(a, b, f"tcp://{b_addr}")
        await join(c, b, f"tcp://{b_addr}")
        return a, b, c

    async def test_a_to_c_through_b(self):
        a, b, c = await self._star("127.0.0.1:19120")
        # A and C never connected directly — the E2E handshake and data must
        # ride through B.
        await a.send_data(c.id, b"through the hub")
        src, data = await _recv(c, timeout=15.0)
        assert data == b"through the hub"
        assert src == a.id
        for n in (a, b, c):
            await n.stop()

    async def test_bidirectional_through_b(self):
        a, b, c = await self._star("127.0.0.1:19121")
        await a.send_data(c.id, b"a to c")
        await c.send_data(a.id, b"c to a")
        got_c = (await _recv(c, timeout=15.0))[1]
        got_a = (await _recv(a, timeout=15.0))[1]
        assert got_c == b"a to c"
        assert got_a == b"c to a"
        for n in (a, b, c):
            await n.stop()


# ---------------------------------------------------------------------------
# Self-healing: a peer whose socket dies is pruned from the mesh automatically.
# ---------------------------------------------------------------------------

class TestSelfHealing:
    async def test_dead_peer_is_pruned(self):
        host, guest = await establish_session("127.0.0.1:19130", "127.0.0.1:19131")
        assert len(host._peers) == 1
        # Kill the guest's socket hard; the host must reap the dead link.
        await guest.stop()

        loop = asyncio.get_event_loop()
        deadline = loop.time() + 10.0
        while loop.time() < deadline and host._peers:
            await asyncio.sleep(0.05)
        assert host._peers == []
        await host.stop()


# ---------------------------------------------------------------------------
# Direct-link persistence: a restarted node resumes its links from disk, with no
# re-invitation, and makes a new session: the old one's keys are gone.
# ---------------------------------------------------------------------------

class TestRestartRecovery:
    async def test_resume_after_restart_without_reinvite(self):
        with tempfile.TemporaryDirectory() as d:
            addr = "127.0.0.1:19150"
            host = persistent_node(d, "host")
            guest = persistent_node(d, "guest")
            guest_id = guest.id

            await host.start([f"tcp://{addr}"])
            await join(guest, host, f"tcp://{addr}")

            await guest.send_data(host.id, b"before restart")
            src, data = await asyncio.wait_for(host.receive_data(), timeout=15.0)
            assert data == b"before restart"

            # Restart the guest process: brand-new instance, same state dir,
            # no invite, no join call — everything comes from disk.
            await guest.stop()
            guest2 = persistent_node(d, "guest")
            assert guest2.id == guest_id
            assert guest2._routing.contains(host.id)          # link restored
            assert guest2._registry.net == host._registry.net  # and membership
            assert not guest2._has_session(host.id)           # keys are never kept

            await guest2.send_data(host.id, b"after restart")
            src, data = await asyncio.wait_for(host.receive_data(), timeout=20.0)
            assert data == b"after restart"
            assert src == guest_id

            await guest2.stop()
            await host.stop()


# ---------------------------------------------------------------------------
# IP transport: multiple ports, runtime add/remove, advertised URIs.
# ---------------------------------------------------------------------------

class TestMultiPort:
    async def test_listen_multiple_ports_and_runtime_change(self):
        host = make_node()
        await host.start(["tcp://127.0.0.1:19200"])
        await host.add_listen("tcp://127.0.0.1:19201")

        gA, gB = make_node(), make_node()
        await join(gA, host, "tcp://127.0.0.1:19200")
        await join(gB, host, "tcp://127.0.0.1:19201")

        adv = host.advertised_uris()
        assert "tcp://127.0.0.1:19200" in adv
        assert "tcp://127.0.0.1:19201" in adv
        assert "tcp://127.0.0.1:19201" in host._transport_manager.listening_uris()

        # Drop the second port at runtime; new joins to it must fail.
        assert await host.remove_listen("tcp://127.0.0.1:19201")
        assert "tcp://127.0.0.1:19201" not in host.advertised_uris()
        gC = make_node()
        status = await gC.join_and_wait(
            await invitation(host, "tcp://127.0.0.1:19201"), timeout=20)
        assert (status["ok"], status["why"]) == (False, "unreachable")

        await gA.stop(); await gB.stop(); await gC.stop(); await host.stop()


# ---------------------------------------------------------------------------
# Mesh-native public-IP discovery: a joining node learns the source IP a peer
# observed for it — and advertises itself there only once something has proved
# that address reaches its listener.
# ---------------------------------------------------------------------------

class TestObservedAddress:
    async def test_guest_learns_observed_ip(self, monkeypatch):
        # Loopback is nobody's public address and is refused as one; it is all a
        # test has, so here it counts as an address the internet routes.
        monkeypatch.setattr("src.own_addresses.is_global_ip", lambda ip: ip == "127.0.0.1")
        host = make_node()
        guest = make_node()
        await host.start(["tcp://127.0.0.1:19210"])
        await guest.start(["tcp://0.0.0.0:19211"])   # guest also listens
        await join(guest, host, "tcp://127.0.0.1:19210")

        # The host saw the guest connect from loopback and told it so.
        loop = asyncio.get_event_loop()
        deadline = loop.time() + 5.0
        while loop.time() < deadline and "127.0.0.1" not in guest._own.external():
            await asyncio.sleep(0.05)
        assert "127.0.0.1" in guest._own.external()

        # Learned is not announced. An observed IP is where somebody saw us
        # *come from*; pairing it with our own listening port is a claim that
        # whatever sits in front of us forwards that port, and until something
        # proves it the address is not gossiped — two nodes behind one public
        # address used to announce the same URI and strike each other's entry
        # off over it (see Docs/Architecture/transports.md).
        assert "tcp://127.0.0.1:19211" not in guest.advertised_uris()

        # …and once it is proved, and somebody besides that one peer says it is
        # ours, it is announced, on that transport only.
        guest._note_public_scheme("tcp")
        assert "tcp://127.0.0.1:19211" not in guest.advertised_uris()
        guest._own.learn("127.0.0.1", "http")
        assert "tcp://127.0.0.1:19211" in guest.advertised_uris()

        await guest.stop()
        await host.stop()


class TestLinkKeepalive:
    async def test_idle_link_survives_read_timeout(self, monkeypatch):
        """A healthy but idle link must not be torn down by the transport's
        read timeout. The node keepalive pings established peers well inside
        that window, so an idle link stays up in both directions. Regression
        guard for links that used to drop on their own after ~60s of silence.

        We shrink both timers so the test is quick and deterministic: without
        the keepalive the link would die at the 0.6s read timeout; the 0.15s
        keepalive keeps it alive across a 1.5s idle period (>2 read windows)."""
        import src.tcp_transport as tcpmod
        import src.node as nodemod
        monkeypatch.setattr(tcpmod, "_READ_TIMEOUT", 0.6)
        monkeypatch.setattr(nodemod, "_LINK_KEEPALIVE_INTERVAL", 0.15)

        host, guest = await establish_session("127.0.0.1:19212", "")
        try:
            # Idle over twice the read timeout — no application traffic.
            await asyncio.sleep(1.5)
            assert any(p.authenticated_id == host.id and p.session is not None
                       for p in guest._peers), "guest lost its link while idle"
            assert any(p.authenticated_id == guest.id and p.session is not None
                       for p in host._peers), "host lost its link while idle"
            # And data still flows after the idle period.
            await guest.send_data(host.id, b"still alive")
            _, data = await _recv(host, timeout=10.0)
            assert data == b"still alive"
        finally:
            await guest.stop()
            await host.stop()


class TestPingAndAddressGossip:
    async def test_console_ping_measures_rtt(self):
        """The console 'Ping peers' action PINGs every peer; the PONG is timed
        and the round-trip surfaces per peer in the snapshot."""
        host, guest = await establish_session("127.0.0.1:19220", "")
        try:
            res = await host.console_ping_peers()
            assert res["sent"] >= 1
            # Wait for the PONG to land and RTT to be recorded.
            async with asyncio.timeout(5.0):
                while True:
                    p = next((p for p in host._peers
                              if p.authenticated_id == guest.id), None)
                    if p is not None and p.last_rtt is not None:
                        break
                    await asyncio.sleep(0.02)
            snap = await host.console_snapshot()
            rtt = next(pp["rtt_ms"] for pp in snap["peers"]
                       if pp["authenticated_id"] == guest.id.raw.hex())
            assert rtt is not None and rtt >= 0
        finally:
            await guest.stop()
            await host.stop()

    async def test_console_ping_node_by_id(self):
        """Pinging a known node by id returns reachability + RTT, and the
        snapshot marks the routing entry connected with its RTT."""
        host, guest = await establish_session("127.0.0.1:19223", "")
        try:
            res = await host.console_ping_node(guest.id.raw.hex())
            assert res["ok"] and res["reachable"] is True
            assert res["rtt_ms"] is not None and res["rtt_ms"] >= 0

            snap = await host.console_snapshot()
            entry = next(e for e in snap["routing"]
                         if e["id"] == guest.id.raw.hex())
            assert entry["connected"] is True
            assert entry["rtt_ms"] is not None
            assert entry["has_key"] is True

            # An unknown, unreachable id reports not-reachable (no crash).
            from src.node_id import NodeID
            unknown = NodeID(bytes([9]) + b"\x00" * 19)
            r2 = await host.console_ping_node(unknown.raw.hex())
            assert r2["ok"] and r2["reachable"] is False
            # A malformed id is rejected.
            assert (await host.console_ping_node("zz"))["ok"] is False
        finally:
            await guest.stop()
            await host.stop()

    async def test_address_change_gossiped_to_recent_peer(self):
        """When a node's advertised address set changes (here: a new listener),
        it must gossip the new set to its recent peers immediately — the peer
        learns the new address without waiting for the periodic keepalive."""
        host, guest = await establish_session("127.0.0.1:19221", "")
        try:
            await host.add_listen("tcp://127.0.0.1:19222")
            async with asyncio.timeout(5.0):
                while True:
                    entry = guest._routing.get(host.id)
                    if entry and any("19222" in a for a in entry.addresses):
                        break
                    await asyncio.sleep(0.02)
        finally:
            await guest.stop()
            await host.stop()

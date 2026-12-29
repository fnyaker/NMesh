"""
Unit tests for NAT hole-punching coordination messages.

Tests the PUNCH_REQUEST / PUNCH_RELAY handlers and the punch probe/ack
codec, using the FakeTransport pattern from conftest.py (no real UDP
sockets needed for the coordination layer).
"""
import os
import struct
import time
import pytest

from src.node import (
    MeshNode, PUNCH_REQUEST, PUNCH_RELAY,
    _encode_punch_request, _decode_punch_request,
    _encode_punch_relay, _decode_punch_relay,
    _build_punch_probe, _parse_punch_probe,
    _build_punch_ack, _parse_punch_ack,
    _PUNCH_PROBE_MAGIC, _PUNCH_ACK_MAGIC,
    _PunchState, _PUNCH_MAX_PENDING,
)
from src.crypto import CryptoIdentity
from src.node_id import NodeID
from src.packet import Packet
from tests.conftest import FakeTransport, FakeUDPServer, make_manager, make_node
from tests.refusal_kit import Person, punch_datagram


def _routable_peer(node) -> NodeID:
    """A target the node can punch toward: known, with a verify key.

    `_send_punch_probes` gives up before it looks at the address when the target
    is not in the routing table, so a test of the address handling has to put it
    there first — otherwise it passes for the wrong reason.
    """
    ident = CryptoIdentity()
    pub = ident.dsa_public_key
    nid = NodeID.from_public_key(pub)
    node._routing.add(nid, ["tcp://198.51.100.20:9000"], dsa_pub=pub)
    return nid


# ---------------------------------------------------------------------------
# Codec tests
# ---------------------------------------------------------------------------

class TestPunchCodecs:
    def test_punch_request_roundtrip(self):
        target = os.urandom(20)
        encoded = _encode_punch_request(target, 9000)
        decoded = _decode_punch_request(encoded)
        assert decoded is not None
        assert decoded[0] == target
        assert decoded[1] == 9000

    def test_punch_request_truncated(self):
        assert _decode_punch_request(b"\x00" * 10) is None

    def test_punch_relay_roundtrip(self):
        peer_id = os.urandom(20)
        peer_addr = "203.0.113.5:9000"
        observed = "198.51.100.1"
        encoded = _encode_punch_relay(peer_id, peer_addr, observed)
        decoded = _decode_punch_relay(encoded)
        assert decoded is not None
        assert decoded[0] == peer_id
        assert decoded[1] == peer_addr
        assert decoded[2] == observed

    def test_punch_relay_truncated(self):
        assert _decode_punch_relay(b"\x00" * 10) is None

    @pytest.mark.parametrize("which", ["peer", "observed"])
    def test_relay_decode_refuses_an_address_that_is_not_utf8(self, which):
        """Found by `tests/fuzz`: the decoder raised instead of saying None,
        and the link loop then dropped the packet without counting it."""
        good = b"192.0.2.1:9001"
        bad = b"\xff\xfe"
        peer, observed = (bad, good) if which == "peer" else (good, bad)
        data = (b"\x03" * 20 + struct.pack("!H", len(peer)) + peer
                + struct.pack("!H", len(observed)) + observed)
        assert _decode_punch_relay(data) is None

    def test_punch_probe_roundtrip(self):
        node_id = os.urandom(20)
        nonce = os.urandom(16)
        signature = os.urandom(64)
        probe = _build_punch_probe(node_id, nonce, signature)
        parsed = _parse_punch_probe(probe)
        assert parsed is not None
        assert parsed[0] == node_id
        assert parsed[1] == nonce
        assert parsed[2] == signature

    def test_punch_probe_bad_magic(self):
        node_id = os.urandom(20)
        nonce = os.urandom(16)
        signature = os.urandom(64)
        probe = b"XXXX" + node_id + nonce + signature
        assert _parse_punch_probe(probe) is None

    def test_punch_probe_truncated(self):
        assert _parse_punch_probe(b"NPPB" + b"\x00" * 10) is None

    def test_punch_ack_roundtrip(self):
        node_id = os.urandom(20)
        nonce = os.urandom(16)
        signature = os.urandom(64)
        ack = _build_punch_ack(node_id, nonce, signature)
        parsed = _parse_punch_ack(ack)
        assert parsed is not None
        assert parsed[0] == node_id
        assert parsed[1] == nonce
        assert parsed[2] == signature

    def test_punch_ack_bad_magic(self):
        node_id = os.urandom(20)
        nonce = os.urandom(16)
        signature = os.urandom(64)
        ack = b"XXXX" + node_id + nonce + signature
        assert _parse_punch_ack(ack) is None


# ---------------------------------------------------------------------------
# Handler tests (using FakeTransport from conftest)
# ---------------------------------------------------------------------------

async def _authed(node):
    """Authenticate the node's fake peer."""
    peer = node._peers[0]
    peer.authenticated_id = NodeID(os.urandom(20))
    peer.dsa_pub = os.urandom(32)  # fake key
    return peer


class TestPunchRequestHandler:
    async def test_unauthenticated_ignored(self):
        node, _ = await make_node()
        peer = node._peers[0]  # not authenticated
        target = os.urandom(20)
        payload = _encode_punch_request(target, 9000)
        pkt = Packet.create(PUNCH_REQUEST, os.urandom(20),
                            b"\xff" * 20, payload)
        await node._handle_packet(peer, pkt)
        # Should not crash, should not send anything
        assert len(node._peers[0].transport.sent) == 0
        await node.stop()

    async def test_malformed_payload_ignored(self):
        node, _ = await make_node()
        peer = await _authed(node)
        pkt = Packet.create(PUNCH_REQUEST, peer.authenticated_id.raw,
                            b"\xff" * 20, b"\x00" * 5)
        await node._handle_packet(peer, pkt)
        assert len(peer.transport.sent) == 0
        await node.stop()


class TestPunchRelayHandler:
    async def test_unauthenticated_ignored(self):
        node, _ = await make_node()
        peer = node._peers[0]  # not authenticated
        peer_id = os.urandom(20)
        payload = _encode_punch_relay(peer_id, "10.0.0.1:9000", "10.0.0.2")
        pkt = Packet.create(PUNCH_RELAY, os.urandom(20),
                            b"\xff" * 20, payload)
        await node._handle_packet(peer, pkt)
        assert len(node._punch_pending) == 0
        await node.stop()

    async def test_no_udp_server_ignored(self):
        node, _ = await make_node()
        peer = await _authed(node)
        peer_id = os.urandom(20)
        payload = _encode_punch_relay(peer_id, "10.0.0.1:9000", "10.0.0.2")
        pkt = Packet.create(PUNCH_RELAY, peer.authenticated_id.raw,
                            b"\xff" * 20, payload)
        await node._handle_packet(peer, pkt)
        # No UDP server → should not create punch state
        assert len(node._punch_pending) == 0
        await node.stop()

    async def test_malformed_payload_ignored(self):
        node, _ = await make_node()
        peer = await _authed(node)
        pkt = Packet.create(PUNCH_RELAY, peer.authenticated_id.raw,
                            b"\xff" * 20, b"\x00" * 5)
        await node._handle_packet(peer, pkt)
        assert len(node._punch_pending) == 0
        await node.stop()


class TestPunchState:
    def test_init(self):
        target = NodeID(os.urandom(20))
        state = _PunchState(target, "10.0.0.1:9000", "10.0.0.2")
        assert state.target == target
        assert state.remote_udp_addr == "10.0.0.1:9000"
        assert state.my_udp_addr == "10.0.0.2"
        assert state.probes_sent == 0
        assert state.probes_received == 0
        assert state.ack_received is False
        assert state.completed is False
        assert len(state.nonce) == 16

    def test_max_pending_constant(self):
        assert _PUNCH_MAX_PENDING == 16


    async def test_a_malformed_relayed_address_probes_nothing(self):
        """The relay can hand us a peer address that is empty or junk. The probe
        burst must treat that as "no address" and return, not raise out of a
        path that runs on the receive loop — `split_host_port` returns None
        rather than raising, and `int(port)` can still reject."""
        for bad in ("", "198.51.100.9", "[2001:db8::1]", "host:notaport",
                    ":9000"):
            node, _ = await make_node()
            node._punch_enabled = True
            node._udp_server = FakeUDPServer()
            target = _routable_peer(node)
            state = _PunchState(target, bad, "203.0.113.7:9000")
            state.deadline = time.monotonic() + 30.0   # time is not the reason
            await node._send_punch_probes(state)   # must not raise
            assert state.probes_sent == 0
            assert not node._udp_server.sent
            await node.stop()

    async def test_a_usable_relayed_address_is_probed(self):
        """The other half of the same guard: a well-formed address is still
        probed, so the fix above cannot pass by refusing everything."""
        from src.node import _PUNCH_PROBE_COUNT
        node, _ = await make_node()
        node._punch_enabled = True
        node._udp_server = FakeUDPServer()
        target = _routable_peer(node)
        state = _PunchState(target, "198.51.100.9:40001", "203.0.113.7:9000")
        state.deadline = time.monotonic() + 30.0
        await node._send_punch_probes(state)
        assert state.probes_sent == _PUNCH_PROBE_COUNT
        assert len(node._udp_server.sent) == _PUNCH_PROBE_COUNT
        await node.stop()


class TestPunchDatagramsAreMetered:
    """A raw punch datagram is the cheapest thing an attacker can send: no
    link, no session, no handshake. Each one that names a node we know used to
    buy a full ML-DSA verification, and each one that verified bought a
    *signature* and a ~3.4 kB answer to whatever source address it claimed."""

    async def test_a_datagram_flood_is_capped_per_source(self):
        from src.node import (_PUNCH_DGRAM_MAX, _build_punch_probe,
                              _PUNCH_PROBE_MAGIC)
        node, _ = await make_node()
        node._punch_enabled = True
        addr = ("198.51.100.7", 40000)
        allowed = sum(1 for _ in range(_PUNCH_DGRAM_MAX * 4)
                      if node._punch_datagram_allowed(addr))
        assert allowed <= _PUNCH_DGRAM_MAX
        # A different source has its own budget: a shared limit would let one
        # sprayer lock out every real peer.
        assert node._punch_datagram_allowed(("198.51.100.8", 40000))
        await node.stop()

    async def test_a_probe_names_its_recipient_and_its_minute(self):
        """Signing only `magic ‖ src ‖ nonce` made every probe a token valid at
        any node, for ever."""
        from src.node import (_punch_signed_blob, _punch_minutes,
                              _PUNCH_PROBE_MAGIC)
        sender = CryptoIdentity()
        src = NodeID.from_public_key(sender.dsa_public_key).raw
        intended, elsewhere = os.urandom(20), os.urandom(20)
        nonce = os.urandom(16)
        minute = _punch_minutes()[0]
        signature = sender.sign(_punch_signed_blob(
            _PUNCH_PROBE_MAGIC, src, intended, nonce, minute))

        ok = sender.verify(_punch_signed_blob(_PUNCH_PROBE_MAGIC, src,
                                              intended, nonce, minute),
                           signature, sender.dsa_public_key)
        assert ok
        # …and the same bytes replayed at another node do not verify.
        assert not sender.verify(
            _punch_signed_blob(_PUNCH_PROBE_MAGIC, src, elsewhere, nonce,
                               minute),
            signature, sender.dsa_public_key)
        # …nor an hour later.
        assert not sender.verify(
            _punch_signed_blob(_PUNCH_PROBE_MAGIC, src, intended, nonce,
                               minute - 60),
            signature, sender.dsa_public_key)


# ---------------------------------------------------------------------------
# The keepalive burst asks the link, it does not read it
# ---------------------------------------------------------------------------

class _CountingLink:
    """A link that answers the two questions the burst asks, and counts."""

    def __init__(self, keepalives_until=3, closes_after=None):
        self.authenticated = None
        self.sent = 0
        self._keepalives_until = keepalives_until
        self._closes_after = closes_after

    @property
    def authenticated_id(self):
        return self.authenticated

    def is_closed(self) -> bool:
        return (self._closes_after is not None
                and self.sent >= self._closes_after)

    def keepalive(self) -> bool:
        if self.sent >= self._keepalives_until:
            return False
        self.sent += 1
        return True


class TestKeepaliveBurstAsksTheLink:
    """`_kick_punched_link` must prod a punched link through the contract.

    It used to read `transport._closed` and call
    `transport._send_raw(transport._link.build_keepalive())`. Both are private
    to the medium; the burst runs before the link can authenticate, so it
    cannot go through `send()`. The two questions it actually has — is the link
    gone, and put a keepalive out — are `is_closed()` and `keepalive()` on
    `BaseTransport`, and a medium with neither simply ends the burst.
    """

    async def test_burst_stops_when_the_medium_refuses_more_kicks(self):
        node, _fake = await make_node()
        link = _CountingLink(keepalives_until=3)
        # A burst that ignored the refusal would run _PUNCH_KICK_COUNT times.
        await node._kick_punched_link(link, link)
        assert link.sent == 3, "the burst did not stop when the medium said stop"
        await node.stop()

    async def test_burst_stops_when_the_link_closes(self):
        node, _fake = await make_node()
        link = _CountingLink(keepalives_until=99, closes_after=2)
        await node._kick_punched_link(link, link)
        assert link.sent == 2, "the burst kept kicking a closed link"
        await node.stop()

    async def test_burst_stops_once_the_link_authenticates(self):
        import asyncio
        node, _fake = await make_node()
        link = _CountingLink(keepalives_until=99)

        async def _authenticate():
            await asyncio.sleep(0.4)      # let a couple of kicks land
            link.authenticated = NodeID.from_public_key(
                CryptoIdentity().dsa_public_key)

        task = asyncio.create_task(_authenticate())
        await node._kick_punched_link(link, link)
        await task
        assert link.sent < 8, "the burst did not stop at authentication"
        await node.stop()

    def test_a_medium_without_link_liveness_ends_the_burst_not_raises(self):
        """The defaults are the honest answer for a stream or a file: the
        traversal just does not happen. `keepalive()` returning False must end
        the burst, and the base implementation must not raise."""
        from src.transports.contract import BaseTransport

        class _Plain(BaseTransport):
            async def connect(self, address):
                pass

            async def listen(self, address):
                pass

            async def send(self, packet):
                raise AssertionError("the burst must not reach send()")

            async def receive(self):
                raise AssertionError("the burst must not receive")

            async def close(self):
                pass

        link = _Plain()
        assert link.is_closed() is False
        assert link.keepalive() is False



class TestTheSwitch:
    async def test_punching_is_on_by_default_and_said(self):
        node = MeshNode(transport_manager=make_manager())
        assert (await node.console_snapshot())["punch_enabled"] is True

    async def test_off_a_relayed_request_is_ignored(self):
        node, _ = await make_node()
        relay = node._peers[0]
        relay.authenticated_id, relay.session = NodeID(b"\x02" * 20), object()
        node._udp_server = FakeUDPServer()
        target = _routable_peer(node)
        packet = Packet.create(
            PUNCH_RELAY, b"\x02" * 20, node.id.raw,
            _encode_punch_relay(target.raw, "198.51.100.9:40001", "203.0.113.7"))
        node.console_set_punch_enabled(False)
        await node._handle_punch_relay(relay, packet)
        assert node._punch_pending == {}
        node.console_set_punch_enabled(True)        # only the switch was in the way
        await node._handle_punch_relay(relay, packet)
        assert target in node._punch_pending

    async def test_off_a_datagram_is_not_answered(self):
        node = MeshNode(transport_manager=make_manager())
        node._udp_server = FakeUDPServer()
        prober = Person()
        node._routing.add(prober.id, [], prober.pub)
        probe = punch_datagram("probe", prober, node.id)
        addr = ("198.51.100.9", 40001)
        node.console_set_punch_enabled(False)
        node.handle_udp_datagram(probe, addr)
        assert node._udp_server.sent == []
        node.console_set_punch_enabled(True)
        node.handle_udp_datagram(probe, addr)
        assert [to for _data, to in node._udp_server.sent] == [addr]

    async def test_off_attempts_under_way_are_dropped(self):
        node = MeshNode(transport_manager=make_manager())
        target = NodeID(b"\x03" * 20)
        node._punch_pending[target] = _PunchState(target, "198.51.100.9:1", "198.51.100.9")
        node.console_set_punch_enabled(False)
        assert node._punch_pending == {}


class TestReadiness:
    """Why nothing is punching, in words the operator can act on."""

    async def test_each_thing_missing_is_named_in_turn(self):
        node, _ = await make_node()
        node.console_set_punch_enabled(False)
        assert node._punch_readiness() == (False, "hole punching is off")
        node.console_set_punch_enabled(True)
        ready, reason = node._punch_readiness()
        assert not ready and "no UDP listener" in reason
        node._udp_server = FakeUDPServer()
        ready, reason = node._punch_readiness()
        assert not ready and "reachable node" in reason
        peer = node._peers[0]
        peer.authenticated_id, peer.session = NodeID(b"\x01" * 20), object()
        ready, reason = node._punch_readiness()
        assert ready and "ready" in reason

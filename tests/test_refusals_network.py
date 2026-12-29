"""
What an authenticated neighbour, or anybody with a UDP socket, may not do.

Authentication is not trust: a neighbour that proved who it is may still speak
in somebody else's name, or hand over a statement whose author had no right to
make it. And a hole-punch datagram arrives with no link at all, so its
signature is the only thing between a stranger and an answer.
"""
import struct
import time

import pytest

from src import node as node_module
from src.node import (
    CERT_REVOKE, KA_PROPOSE, LINK_RELEASE, OBSERVED_ADDR, PING, PONG,
    PUNCH_RELAY, REACH_PROBE_ACK, _BROADCAST_ID, _DIRECT_TYPES, _KA_BOUNDS,
    _NO_ADDRESSES, _PUNCH_DGRAM_MAX, _PunchState, _encode_punch_relay,
)
from src.packet import Packet
from tests.conftest import FakeUDPServer, make_node, settle
from tests.refusal_kit import (Membership, Person, World, link_as,
                               punch_datagram, spoil)


@pytest.fixture(scope="module")
def world():
    return World()


# ---------------------------------------------------------------------------
# Speaking for somebody else on a direct link
# ---------------------------------------------------------------------------

def _effect_punch(node, _peer, w):
    return w.third.id in node._punch_pending


#: Direct messages whose effect is visible: payload, then what it did.
EFFECTS = {
    PING: (lambda w: _NO_ADDRESSES,
           lambda node, peer, w: any(p.type == PONG
                                     for p in peer.transport.sent)),
    OBSERVED_ADDR: (lambda w: b"198.51.100.77",
                    lambda node, peer, w: "198.51.100.77" in node._own.external()),
    PUNCH_RELAY: (lambda w: _encode_punch_relay(
                      w.third.id.raw, "198.51.100.9:40001", "203.0.113.7"),
                  _effect_punch),
    REACH_PROBE_ACK: (lambda w: struct.pack("!BB", 4, 1) + b"fake",
                      lambda node, peer, w: "fake" in node._inbound_schemes),
    CERT_REVOKE: (lambda w: w.root.revokes(w.third.id),
                  lambda node, peer, w:
                      node._cert_store.revocation_for(w.third.id) is not None),
    KA_PROPOSE: (lambda w: _KA_BOUNDS.pack(500, 1000, 5000, 60000),
                 lambda node, peer, w: peer.ka_window is not None),
    LINK_RELEASE: (lambda w: b"", lambda node, peer, w: peer.released),
}


class TestADirectMessageInAnotherName:
    @staticmethod
    async def _hears(world, kind, payload, *, src, authenticated=True):
        node, _fake = await world.node()
        peer = node._peers[0]
        if authenticated:
            link_as(peer, world.member)
            node._note_reach_probe(world.member.id, "fake")
        node._udp_server = FakeUDPServer()
        await node._handle_packet(peer, Packet.create(
            kind, src.raw, _BROADCAST_ID, payload))
        return node, peer

    @pytest.mark.parametrize("kind", sorted(_DIRECT_TYPES), ids=hex)
    async def test_the_handler_never_sees_it(self, world, kind, monkeypatch):
        """Every direct type, including one added tomorrow. The handler is
        replaced by a recorder, so this is the gate alone."""
        seen = []

        async def _record(_node, _peer, packet):
            seen.append(packet.src_id)
        monkeypatch.setitem(node_module._HANDLERS, kind, _record)
        for src, authenticated in ((world.member.id, True),   # itself
                                   (world.third.id, True),    # another member
                                   (world.member.id, False)): # not yet anybody
            node, _peer = await self._hears(world, kind, b"", src=src,
                                            authenticated=authenticated)
            await node.stop()
        assert seen == [world.member.id.raw]

    @pytest.mark.parametrize("kind", EFFECTS, ids=hex)
    async def test_it_changes_nothing(self, world, kind):
        make, effect = EFFECTS[kind]
        node, peer = await self._hears(world, kind, make(world),
                                       src=world.member.id)
        assert effect(node, peer, world), "the control was not accepted"
        await node.stop()
        node, peer = await self._hears(world, kind, make(world),
                                       src=world.third.id)
        assert not effect(node, peer, world)
        await node.stop()


# ---------------------------------------------------------------------------
# Taking back a membership one never gave
# ---------------------------------------------------------------------------

HELD = ["link", "session", "route"]


class TestARevocationHeardFromTheNetwork:
    async def test_its_issuer_s_ends_everything_it_held(self, world):
        held = await Membership.make(world)
        assert all(held.keeps().values())
        await held.hears(world.root.revokes(world.member.id))
        assert not any(held.keeps().values())
        await held.node.stop()

    async def test_with_a_spoiled_signature_changes_nothing(self, world):
        held = await Membership.make(world)
        await held.hears(spoil(world.root.revokes(world.member.id), -1))
        assert all(held.keeps().values())
        assert held.node._cert_store.revocations() == []
        await held.node.stop()

    @pytest.mark.parametrize("author", ["stranger", "third"])
    async def test_somebody_else_s_does_not_void_the_chain(self, world, author):
        held = await Membership.make(world)
        await held.hears(getattr(world, author).revokes(world.member.id))
        assert held.keeps()["chain"]
        await held.node.stop()

    @pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
        "T5: a revocation is enforced whoever signed it"))
    @pytest.mark.parametrize("author", ["stranger", "third", "relay"])
    @pytest.mark.parametrize("what", HELD)
    async def test_somebody_else_s_takes_nothing(self, world, what, author):
        """The record is well signed by a key that never admitted this member:
        a stranger's, another member's, or the neighbour's that carried it."""
        held = await Membership.make(world)
        await held.hears(getattr(world, author).revokes(world.member.id))
        kept = held.keeps()[what]
        await held.node.stop()
        assert kept


# ---------------------------------------------------------------------------
# Raw hole-punch datagrams
# ---------------------------------------------------------------------------

ADDR = ("198.51.100.7", 40000)

SPOILED = {
    "signature byte": lambda w, me: dict(signature=spoil),
    "signed by another key": lambda w, me: dict(signer=w.stranger),
    "stale minute": lambda w, me: dict(minutes_ago=2),
    "future minute": lambda w, me: dict(minutes_ago=-3),
}


class TestPunchDatagrams:
    @staticmethod
    async def _punching(world):
        """A node with an attempt pending toward ``member``, whose key it has."""
        node, _fake = await make_node()
        node._udp_server = FakeUDPServer()
        node._routing.add(world.member.id, [], world.member.pub)
        state = _PunchState(world.member.id, "", "")
        state.deadline = time.monotonic() + 60.0
        node._punch_pending[world.member.id] = state
        return node, state

    async def test_a_probe_is_answered_and_completes(self, world):
        node, state = await self._punching(world)
        node.handle_udp_datagram(
            punch_datagram("probe", world.member, node.id), ADDR)
        assert [to for _data, to in node._udp_server.sent] == [ADDR]
        assert state.completed and state.probes_received == 1
        await node.stop()

    async def test_an_ack_completes(self, world):
        node, state = await self._punching(world)
        node.handle_udp_datagram(
            punch_datagram("ack", world.member, node.id), ADDR)
        assert state.ack_received and state.completed
        await node.stop()

    async def _refused(self, world, kind, make, sender=None):
        node, state = await self._punching(world)
        node.handle_udp_datagram(make(node), ADDR)
        assert node._udp_server.sent == []
        assert not state.completed and not state.ack_received
        assert state.probes_received == 0
        assert list(node._punch_pending.values()) == [state]
        await node.stop()

    @pytest.mark.parametrize("kind", ["probe", "ack"])
    @pytest.mark.parametrize("change", SPOILED.values(), ids=SPOILED)
    async def test_one_thing_wrong_is_refused(self, world, kind, change):
        await self._refused(world, kind, lambda node: punch_datagram(
            kind, world.member, node.id, **change(world, node)))

    @pytest.mark.parametrize("kind", ["probe", "ack"])
    async def test_one_meant_for_another_node_is_refused(self, world, kind):
        await self._refused(world, kind, lambda node: punch_datagram(
            kind, world.member, world.third.id))

    @pytest.mark.parametrize("kind, other", [("probe", "ack"), ("ack", "probe")])
    async def test_one_kind_is_not_the_other(self, world, kind, other):
        """A captured ack must not be re-labelled into a probe."""
        await self._refused(world, kind, lambda node: punch_datagram(
            kind, world.member, node.id, signed_as=other))

    async def test_a_flood_buys_a_bounded_number_of_verifications(
            self, world, monkeypatch):
        """TE6. Counted at the verifier, through the door the datagrams use."""
        node, _state = await self._punching(world)
        checks = []
        real = node._identity.verify

        def _counted(*args):
            checks.append(1)
            return real(*args)
        monkeypatch.setattr(node._identity, "verify", _counted)
        junk = punch_datagram("probe", world.member, node.id, signature=spoil)
        for _ in range(_PUNCH_DGRAM_MAX * 3):
            node.handle_udp_datagram(junk, ADDR)
        # A refused probe is tried under each minute it may carry.
        assert _PUNCH_DGRAM_MAX <= len(checks) <= 2 * _PUNCH_DGRAM_MAX

        good = punch_datagram("probe", world.member, node.id)
        node.handle_udp_datagram(good, ADDR)
        assert node._udp_server.sent == [], "the exhausted source was served"
        elsewhere = ("198.51.100.8", 40000)
        node.handle_udp_datagram(good, elsewhere)
        assert [to for _data, to in node._udp_server.sent] == [elsewhere]
        await node.stop()

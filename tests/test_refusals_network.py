"""
What an authenticated neighbour may not do.

Authentication is not trust: a neighbour that proved who it is may still speak
in somebody else's name, or hand over a statement whose author had no right to
make it.
"""
import struct

import pytest

from src import features, node as node_module, release_transfer
from src.node import (
    CERT_REVOKE, KA_PROPOSE, LINK_RELEASE, OBSERVED_ADDR, PING, PONG,
    REACH_PROBE_ACK, RELEASE2_ANNOUNCE, RELEASE2_ANSWER, RELEASE2_ASK,
    RELEASE2_SLICE, _BROADCAST_ID, _DIRECT_TYPES, _KA_BOUNDS,
    _NO_ADDRESSES,
)
from src.packet import Packet
from tests.conftest import FakeUDPServer
from tests.refusal_kit import Membership, World, link_as, spoil


@pytest.fixture(scope="module")
def world():
    return World()


# ---------------------------------------------------------------------------
# Speaking for somebody else on a direct link
# ---------------------------------------------------------------------------

#: The number of what a node asked ``world.member``.
_QUESTION = b"q" * release_transfer.ID_LEN


def _asked(node, _peer, world) -> bool:
    """The envelope the announcement told of is being fetched from its sender."""
    return [world.member.id.raw] in node.releases._wanted.values()


def _answered(node, peer, _world) -> bool:
    """The answer reached the question put to the member."""
    return not node.releases._waiting


def _served(node, peer, _world) -> bool:
    return len(node.releases._answering) > 0 or any(
        p.type == RELEASE2_ANSWER for p in peer.transport.sent)


#: Direct messages whose effect is visible: payload, then what it did.
EFFECTS = {
    PING: (lambda w: _NO_ADDRESSES,
           lambda node, peer, w: any(p.type == PONG
                                     for p in peer.transport.sent)),
    OBSERVED_ADDR: (lambda w: b"93.184.216.77",
                    lambda node, peer, w: node._own.knows("93.184.216.77")),
    REACH_PROBE_ACK: (lambda w: struct.pack("!BB", 4, 1) + b"fake",
                      lambda node, peer, w: "fake" in node._inbound_schemes),
    CERT_REVOKE: (lambda w: w.root.revokes(w.third.id),
                  lambda node, peer, w:
                      node._cert_store.revocation_for(w.third.id) is not None),
    KA_PROPOSE: (lambda w: _KA_BOUNDS.pack(500, 1000, 5000, 60000),
                 lambda node, peer, w: peer.ka_window is not None),
    LINK_RELEASE: (lambda w: b"", lambda node, peer, w: peer.released),
    RELEASE2_ANNOUNCE: (
        lambda w: release_transfer.pack_announce("9.0.0", b"envelope", None), _asked),
    RELEASE2_ASK: (lambda w: bytes(48), _served),
    RELEASE2_SLICE: (lambda w: bytes(52) + b"\x00\x00\x00\x01", _served),
    RELEASE2_ANSWER: (lambda w: _QUESTION + b"\x02", _answered),
}


class TestADirectMessageInAnotherName:
    @staticmethod
    async def _hears(world, kind, payload, *, src, authenticated=True):
        node, _fake = await world.node()
        peer = node._peers[0]
        if authenticated:
            link_as(peer, world.member)
            node._note_reach_probe(world.member.id, "fake")
            peer.agreed = frozenset({features.RELEASE2})
            node.releases._waiting[_QUESTION] = (world.member.id.raw,
                                                 lambda status, data: None)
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


async def _linked(world):
    node, _fake = await world.node()
    peer = node._peers[0]
    link_as(peer, world.member)
    peer.agreed = frozenset({features.RELEASE2})
    charged = []
    node._charge_abuse = lambda link, *_reason: charged.append(link)
    return node, peer, charged


@pytest.mark.parametrize("kind", [RELEASE2_ANNOUNCE, RELEASE2_ASK, RELEASE2_SLICE,
                                  RELEASE2_ANSWER], ids=hex)
async def test_a_malformed_release_message_is_charged(world, kind):
    node, peer, charged = await _linked(world)
    await node._handle_packet(peer, Packet.create(
        kind, world.member.id.raw, _BROADCAST_ID, b"\xff"))
    await node.stop()
    assert charged == [peer]


async def test_an_answer_that_comes_too_late_costs_nothing(world):
    """Its question was given up on: a slow link, never a fault."""
    node, peer, charged = await _linked(world)
    await node._handle_packet(peer, Packet.create(
        RELEASE2_ANSWER, world.member.id.raw, _BROADCAST_ID, _QUESTION + b"\x02"))
    await node.stop()
    assert charged == []


async def test_a_node_that_lied_about_a_release_is_charged(world):
    node, peer, charged = await _linked(world)
    node.releases.report(world.member.id.raw, "not what was signed")
    node.releases.report(world.third.id.raw, "gone meanwhile")
    await node.stop()
    assert charged == [peer]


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

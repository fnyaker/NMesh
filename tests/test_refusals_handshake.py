"""
Handshakes that must not open a session, each wrong in exactly one way.

Four messages authenticate a node: HANDSHAKE and its ACK for a link, and the
same pair end to end. A FOUND_NODE introduces one. Every test here takes a
message those handlers accept (the first test proves it) and spoils a single
field, so the check that field belongs to is the only thing that can refuse it.
"""
import os

import pytest

from src import invite as invite_module
from src.invite import _LOCKOUT_TTL, _MAX_FAILURES, compute_response
from src.node import (HANDSHAKE_ACK, INVITE, INVITE_ACK, _ACK_ACCEPTED,
                      _ACK_REJECTED, _BROADCAST_ID, _encode_handshake_ack,
                      _split_handshake)
from src.packet import Packet
from tests.conftest import FakeTransport, make_node
from tests.refusal_kit import (BAD_CHAINS, CARRIERS, SIGNED_CARRIERS,
                               Handshake, HandshakeAck, World, spoil)


@pytest.fixture(scope="module")
def world():
    return World()


every_carrier = pytest.mark.parametrize("carrier", CARRIERS.values(),
                                        ids=CARRIERS)
every_signed_carrier = pytest.mark.parametrize(
    "carrier", SIGNED_CARRIERS.values(), ids=SIGNED_CARRIERS)


class TestTheMessageItself:
    """The controls: without these, every refusal below could be an accident."""

    @every_carrier
    async def test_a_member_is_accepted(self, world, carrier):
        sent = await carrier().deliver(world, world.member, world.member_chain)
        assert sent.accepted
        assert sent.reasons == []

    @every_carrier
    async def test_a_member_two_hands_from_the_root_is_accepted(self, world,
                                                                carrier):
        sent = await carrier().deliver(world, world.deep, world.deep_chain)
        assert sent.accepted


class TestTheSignature:
    @every_signed_carrier
    @pytest.mark.parametrize("at", [0, -1])
    async def test_one_byte_changed_is_refused(self, world, carrier, at):
        sent = await carrier().deliver(world, world.member, world.member_chain,
                                       signature=lambda s: spoil(s, at))
        assert sent.untouched

    @every_signed_carrier
    async def test_made_with_another_key_is_refused(self, world, carrier):
        """Anyone can copy a member's key and chain. Only the member can sign."""
        sent = await carrier().deliver(world, world.member, world.member_chain,
                                       signer=world.stranger)
        assert sent.untouched

    @pytest.mark.parametrize("carrier, reason", [
        (Handshake, "the signature did not match our challenge"),
        (HandshakeAck, "the answer's signature did not match our challenge"),
    ], ids=["Handshake", "HandshakeAck"])
    async def test_made_over_another_challenge_is_refused(self, world, carrier,
                                                          reason):
        """A handshake recorded on one link and replayed on another."""
        replay = carrier()
        replay.replayed_challenge = True
        sent = await replay.deliver(world, world.member, world.member_chain)
        assert sent.untouched
        assert sent.reasons == [reason]


class TestTheIdentity:
    @every_signed_carrier
    async def test_an_id_that_is_not_the_key_presented_is_refused(self, world,
                                                                  carrier):
        """The stranger claims the member's id and shows the member's chain,
        which is public, over its own key and a good signature."""
        sent = await carrier().deliver(world, world.stranger,
                                       world.member_chain, src=world.member.id)
        assert sent.untouched

    async def test_an_entry_carrying_another_node_s_chain_is_refused(self, world):
        """TD9. The chain is good and is not the entry's: believed, it would
        file the member's key under an id of the sender's choosing."""
        sent = await CARRIERS["FoundNode"]().deliver(
            world, world.stranger, world.member_chain)
        assert sent.untouched


class TestTheChain:
    @every_carrier
    @pytest.mark.parametrize("make", BAD_CHAINS.values(), ids=BAD_CHAINS)
    async def test_one_that_does_not_hold_is_refused(self, world, carrier, make):
        sent = await carrier().deliver(world, world.member, make(world))
        assert sent.untouched

    @pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
        "T4: a certificate chain is not bound to the node presenting it"))
    @every_signed_carrier
    @pytest.mark.parametrize("borrowed", [
        pytest.param(lambda w: w.member_chain, id="a member's chain"),
        pytest.param(lambda w: [w.root_cert], id="the root's certificate"),
    ])
    async def test_somebody_else_s_is_refused(self, world, carrier, borrowed):
        """A stranger with a fresh key, its own id, its own good signature, and
        a chain it copied off the wire."""
        sent = await carrier().deliver(world, world.stranger, borrowed(world))
        assert sent.untouched


class TestTheAnswerToAnInvitation:
    """The one answer that may plant a trust anchor."""

    async def _join(self, world, *, chain=None, issued=None):
        node, fake = await make_node()
        peer = node._peers[0]
        peer.joined_by_invite = True
        peer.received_challenge = os.urandom(32)
        await node.initiate_handshake(peer)
        kem_pub = _split_handshake(fake.sent[-1].payload)[0]
        host = world.root
        ciphertext, _shared = host.identity.kem_encapsulate(kem_pub)
        ours = (node.id, node._identity.dsa_public_key)
        cert = (host.identity.issue_cert(*ours) if issued is None
                else issued(ours))
        await node._handle_packet(peer, Packet.create(
            HANDSHAKE_ACK, host.id.raw, node.id.raw, _encode_handshake_ack(
                ciphertext, host.pub,
                [world.root_cert] if chain is None else chain, cert,
                host.identity.sign(peer.received_challenge + ciphertext
                                   + host.pub))))
        await node.stop()
        return node, peer

    async def test_a_genuine_one_brings_the_host_s_root(self, world):
        node, peer = await self._join(world)
        assert peer.authenticated_id == world.root.id
        assert node._cert_store.is_root(world.root.id)

    @pytest.mark.parametrize("issued, reason", [
        (lambda w, ours: w.stranger.identity.issue_cert(*ours),
         "the certificate we were issued names another issuer"),
        (lambda w, ours: w.root.admits(w.third),
         "the certificate we were issued names another subject"),
    ], ids=["another issuer", "another subject"])
    async def test_a_certificate_that_is_not_ours_from_it_is_refused(
            self, world, issued, reason):
        node, peer = await self._join(world,
                                      issued=lambda ours: issued(world, ours))
        assert peer.authenticated_id is None
        assert not node._cert_store.is_root(world.root.id)
        assert [r["reason"] for r in node.handshake_refusals()] == [reason]

    @pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
        "T4: the chain answering an invitation is not bound to the host"))
    async def test_it_cannot_plant_a_root_that_is_not_the_host_s(self, world):
        node, _peer = await self._join(world, chain=[world.stranger.own_cert()])
        assert not node._cert_store.is_root(world.stranger.id)


class TestGuessingAnInvitation:
    """The lockout is node-wide: dropping the link must not buy fresh tries."""

    @pytest.fixture
    def clock(self, monkeypatch):
        now = [1_000_000.0]
        monkeypatch.setattr(invite_module, "time", lambda: now[0])
        return now

    @staticmethod
    async def _present(node, code: str) -> bool:
        """Present a code on a link of its own; was it accepted?"""
        fake = FakeTransport()
        peer = await node._inject_peer(fake)
        peer.pending_challenge = os.urandom(32)
        await node._handle_packet(peer, Packet.create(
            INVITE, os.urandom(20), _BROADCAST_ID,
            compute_response(code, peer.pending_challenge)))
        answers = [p.payload[0] for p in fake.sent if p.type == INVITE_ACK]
        assert answers == [_ACK_ACCEPTED if peer.invite_accepted
                           else _ACK_REJECTED]
        return peer.invite_accepted

    async def test_failures_on_separate_links_lock_the_next_one(self, clock):
        node, _fake = await make_node()
        code = node._invite.generate_code(ttl=3600)
        for _ in range(_MAX_FAILURES):
            assert not await self._present(node, "not the code")
        assert not await self._present(node, code)
        assert node._invite.has_code()       # refused, and not spent
        await node.stop()

    async def test_one_failure_fewer_locks_nobody(self, clock):
        node, _fake = await make_node()
        code = node._invite.generate_code(ttl=3600)
        for _ in range(_MAX_FAILURES - 1):
            assert not await self._present(node, "not the code")
        assert await self._present(node, code)
        assert not node._invite.has_code()
        await node.stop()

    async def test_the_lock_ends(self, clock):
        node, _fake = await make_node()
        code = node._invite.generate_code(ttl=3600)
        for _ in range(_MAX_FAILURES):
            await self._present(node, "not the code")
        clock[0] += _LOCKOUT_TTL + 1
        assert await self._present(node, code)
        await node.stop()

    @pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
        "T8: a good code presented during the lockout counts as a failure and "
        "starts the lockout again"))
    async def test_a_good_code_during_the_lock_does_not_extend_it(self, clock):
        node, _fake = await make_node()
        code = node._invite.generate_code(ttl=3600)
        for _ in range(_MAX_FAILURES):
            await self._present(node, "not the code")
        clock[0] += _LOCKOUT_TTL / 2
        await self._present(node, code)
        clock[0] += _LOCKOUT_TTL / 2 + 1     # the original lock is over
        accepted = await self._present(node, code)
        await node.stop()
        assert accepted

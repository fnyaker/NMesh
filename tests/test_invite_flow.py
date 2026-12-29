import asyncio
import os
import pytest
from src.node import (MeshNode, CHALLENGE, INVITE, INVITE_ACK,
                      HANDSHAKE, _ACK_ACCEPTED, _ACK_REJECTED)
from src.node_id import NodeID
from src.packet import Packet
from src.invite import compute_response
from tests.conftest import FakeTransport, make_node


class TestGenerateInvite:
    async def test_returns_10_char_code(self):
        node, fake = await make_node()
        code = node.generate_invite()
        await node.stop()
        assert len(code) == 10
        assert code.isalnum()


class TestOnNewConnection:
    async def test_sends_challenge_on_connect(self):
        node, _ = await make_node()
        fake2 = FakeTransport()
        await node._on_new_transport(fake2)
        await node.stop()
        # By type, not by position: the capability announcement rides the same
        # round trip, so what matters is that a connecting link is challenged,
        # not that the challenge is the first thing on the wire.
        assert any(p.type == CHALLENGE for p in fake2.sent)

    async def test_challenge_payload_is_32_bytes(self):
        node, _ = await make_node()
        fake2 = FakeTransport()
        await node._on_new_transport(fake2)
        await node.stop()
        challenge = next(p for p in fake2.sent if p.type == CHALLENGE)
        assert len(challenge.payload) == 32

    async def test_stores_pending_challenge(self):
        node, _ = await make_node()
        fake2 = FakeTransport()
        await node._on_new_transport(fake2)
        new_peer = node._peers[1]
        assert new_peer.pending_challenge is not None
        await node.stop()


class TestHandleChallenge:
    async def test_sends_invite_with_hmac(self):
        node, fake = await make_node()
        node._peers[0].join_code = "testcode12"
        challenge = b"\xab" * 32
        pkt = Packet.create(CHALLENGE, NodeID.generate().raw, node.id.raw, challenge)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        assert any(p.type == INVITE for p in fake.sent)

    async def test_invite_payload_is_correct_hmac(self):
        node, fake = await make_node()
        code = "testcode12"
        node._peers[0].join_code = code
        challenge = b"\xab" * 32
        pkt = Packet.create(CHALLENGE, NodeID.generate().raw, node.id.raw, challenge)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        invite_pkt = next(p for p in fake.sent if p.type == INVITE)
        assert invite_pkt.payload == compute_response(code, challenge)

    async def test_no_join_code_ignores_challenge(self):
        node, fake = await make_node()
        challenge = b"\xab" * 32
        pkt = Packet.create(CHALLENGE, NodeID.generate().raw, node.id.raw, challenge)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        assert not any(p.type == INVITE for p in fake.sent)


class TestHandleInvite:
    async def test_valid_invite_sends_accepted_ack(self):
        node, fake = await make_node()
        code = node.generate_invite()
        challenge = node._invite.generate_challenge()
        node._peers[0].pending_challenge = challenge
        response = compute_response(code, challenge)
        pkt = Packet.create(INVITE, NodeID.generate().raw, node.id.raw, response)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        ack = next(p for p in fake.sent if p.type == INVITE_ACK)
        assert ack.payload[0] == _ACK_ACCEPTED

    async def test_invalid_invite_sends_rejected_ack(self):
        node, fake = await make_node()
        node.generate_invite()
        challenge = node._invite.generate_challenge()
        node._peers[0].pending_challenge = challenge
        pkt = Packet.create(INVITE, NodeID.generate().raw, node.id.raw, b"wrong" * 6)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        ack = next(p for p in fake.sent if p.type == INVITE_ACK)
        assert ack.payload[0] == _ACK_REJECTED

    async def test_valid_invite_is_accepted_and_not_yet_spent(self):
        """Spent when the join completes, not when the code is proved: a link cut
        in between used to burn it (`test_invitation_lifecycle.py`)."""
        node, fake = await make_node()
        code = node.generate_invite()
        other = node.generate_invite()
        challenge = node._invite.generate_challenge()
        node._peers[0].pending_challenge = challenge
        response = compute_response(code, challenge)
        pkt = Packet.create(INVITE, NodeID.generate().raw, node.id.raw, response)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        assert next(p for p in fake.sent if p.type == INVITE_ACK
                    ).payload[0] == _ACK_ACCEPTED
        assert sorted(node._invite.live_codes()) == sorted([code, other])

    async def test_a_code_admits_one_node_and_not_a_second(self):
        """The same code, answered correctly on a second link, once the first
        node has proved its key with it."""
        node, first = await make_node()
        code = node.generate_invite()
        second = FakeTransport()
        await node._on_new_transport(second)
        links = [(node._peers[0], first), (node._peers[1], second)]
        answers = []
        for peer, wire in links:
            challenge = node._invite.generate_challenge()
            peer.pending_challenge = challenge
            await node._handle_invite(peer, Packet.create(
                INVITE, NodeID.generate().raw, node.id.raw,
                compute_response(code, challenge)))
            answers += [p.payload[0] for p in wire.sent if p.type == INVITE_ACK]
            if peer.invite_accepted:
                node._invite.reserve(code, os.urandom(20))
        await node.stop()
        assert answers == [_ACK_ACCEPTED, _ACK_REJECTED]
        assert [peer.invite_accepted for peer, _ in links] == [True, False]

    async def test_invalid_invite_records_failure(self):
        node, fake = await make_node()
        node.generate_invite()
        challenge = node._invite.generate_challenge()
        peer = node._peers[0]
        peer.pending_challenge = challenge
        pkt = Packet.create(INVITE, NodeID.generate().raw, node.id.raw, b"wrong" * 6)
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        assert peer._invite_failures == 1
        await node.stop()


class TestHandleInviteAck:
    async def test_accepted_ack_initiates_handshake(self):
        node, fake = await make_node()
        node._peers[0].join_code = "testcode12"
        node._peers[0].invite_sent = True
        pkt = Packet.create(INVITE_ACK, NodeID.generate().raw, node.id.raw,
                            bytes([_ACK_ACCEPTED]))
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        assert any(p.type == HANDSHAKE for p in fake.sent)

    async def test_accepted_ack_clears_join_code(self):
        node, fake = await make_node()
        peer = node._peers[0]
        peer.join_code = "testcode12"
        peer.invite_sent = True
        pkt = Packet.create(INVITE_ACK, NodeID.generate().raw, node.id.raw,
                            bytes([_ACK_ACCEPTED]))
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        assert peer.join_code is None
        await node.stop()

    async def test_rejected_ack_does_not_handshake(self):
        node, fake = await make_node()
        node._peers[0].join_code = "testcode12"
        node._peers[0].invite_sent = True
        pkt = Packet.create(INVITE_ACK, NodeID.generate().raw, node.id.raw,
                            bytes([_ACK_REJECTED]))
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        assert not any(p.type == HANDSHAKE for p in fake.sent)

    async def test_unsolicited_invite_ack_dropped(self):
        node, fake = await make_node()
        node._peers[0].join_code = "testcode12"
        # invite_sent is False — not set
        pkt = Packet.create(INVITE_ACK, NodeID.generate().raw, node.id.raw,
                            bytes([_ACK_ACCEPTED]))
        fake.inject(pkt)
        await asyncio.sleep(0.05)
        await node.stop()
        assert not any(p.type == HANDSHAKE for p in fake.sent)

"""
An invitation from the code to the join, and everything that can go wrong
in between.

The code used to be spent the moment it was proved, before the joiner held
anything: a cut link burned it, and so did an identity the host then refused. A
relayed join that failed left a virtual link at the host that blocked every
retry until a restart. And a join could adopt the trust root of whoever answered.
"""
import asyncio
import struct
import time

import pytest

from src import features, invite, join_ticket
from src.crypto import CryptoIdentity, SessionKey
from src.mesh.constants import (
    _INVITE_HOLD_GRACE, _OFFER_MAX, _OFFER_PER_ISSUER, _SEEK_CLOCK_SKEW,
    _SEEK_MAX_FUTURE,
)
from src.mesh.messages import RELAY_CARRY
from src.node import (
    CHALLENGE, HANDSHAKE, HANDSHAKE_ACK, INVITE, INVITE_ACK, INVITE_OFFER,
    INVITE_SEEK, MeshNode, _ACK_ACCEPTED, _ACK_REJECTED, _decode_handshake,
    _decode_seek, _encode_handshake_ack, _encode_seek, _h_code,
    _seek_signed_blob,
)
from src.node_id import NodeID
from src.packet import Packet
from src.transport import BaseTransport
from src.transport_manager import TransportManager
from tests.conftest import (
    ConnectableFakeTransportManager, FakeServer, FakeTransport,
    LinkedFakeTransport, make_manager, make_node, settle,
)


async def until(condition, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "never happened"
        await asyncio.sleep(0.005)


class _Lossy(LinkedFakeTransport):
    """Loses one type of packet for good, as a link cut at that moment would."""

    lose: int | None = None

    async def send(self, packet: Packet) -> None:
        if packet.type != self.lose:
            await super().send(packet)


class _Net(ConnectableFakeTransportManager):
    """Dials ``host``; the packets it sends back can be cut."""

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self.lose: int | None = None

    async def connect(self, uri: str) -> BaseTransport:
        client, server = LinkedFakeTransport(), _Lossy()
        client.partner, server.partner = server, client
        server.lose = self.lose
        asyncio.create_task(self.host._on_new_transport(server))
        return client


def _joiner(host):
    net = _Net(host)
    return MeshNode(transport_manager=net), net


class TestACodeIsSpentByAJoinAndNotByAnAttempt:
    async def test_a_cut_at_the_last_step_costs_the_same_machine_nothing(self):
        host = MeshNode(transport_manager=make_manager())
        guest, net = _joiner(host)
        code = host.generate_invite()
        net.lose = HANDSHAKE_ACK
        first = await guest.console_join("fake://host:1", code, timeout=0.3)
        assert first["ok"] is False
        assert "same code can be tried again" in first["detail"]
        net.lose = None
        assert (await guest.console_join("fake://host:1", code))["ok"] is True
        await guest.stop()
        await host.stop()

    async def test_and_no_other_machine_can_have_it_meanwhile(self):
        host = MeshNode(transport_manager=make_manager())
        guest, net = _joiner(host)
        thief, _ = _joiner(host)
        code = host.generate_invite()
        net.lose = HANDSHAKE_ACK
        await guest.console_join("fake://host:1", code, timeout=0.3)
        taken = await thief.console_join("fake://host:1", code, timeout=1.0)
        assert taken["ok"] is False
        assert "another machine" in taken["detail"]
        assert not host._cert_store.knows(thief.id)
        for node in (guest, thief, host):
            await node.stop()

    async def test_claiming_somebody_elses_id_does_not_get_round_it(self):
        """The INVITE names its sender in the clear, so the reservation is
        decided on the key proved one message later."""
        host, link = await make_node()
        code = host.generate_invite()
        assert host._invite.reserve(code, b"\x07" * 20)
        peer = host._peers[0]
        peer.pending_challenge = b"c" * 32
        await host._handle_invite(peer, Packet.create(
            INVITE, b"\x07" * 20, host.id.raw,
            invite.compute_response(code, peer.pending_challenge)))
        assert peer.invite_accepted
        other = MeshNode(transport_manager=make_manager())
        sent = FakeTransport()
        mine = await other._inject_peer(sent)
        mine.received_challenge = peer.pending_challenge
        await other.initiate_handshake(mine)
        await host._handle_handshake(peer, next(
            p for p in sent.sent if p.type == HANDSHAKE))
        assert peer.authenticated_id is None
        assert not host._cert_store.knows(other.id)
        assert any("another node" in row["reason"]
                   for row in host.handshake_refusals())
        await other.stop()
        await host.stop()

    async def test_it_is_spent_once_the_other_end_is_heard_from(self):
        host = MeshNode(transport_manager=make_manager())
        guest, _ = _joiner(host)
        code = host.generate_invite()
        assert (await guest.console_join("fake://host:1", code))["ok"] is True
        await until(lambda: not host._invite.has_code())
        late, _ = _joiner(host)
        again = await late.console_join("fake://host:1", code, timeout=1.0)
        assert again["reason"] == "the invitation was refused"
        for node in (guest, late, host):
            await node.stop()

    async def test_a_retry_gets_the_same_certificate(self):
        host = MeshNode(transport_manager=make_manager())
        guest, net = _joiner(host)
        code = host.generate_invite()
        net.lose = HANDSHAKE_ACK
        for _ in range(3):
            await guest.console_join("fake://host:1", code, timeout=0.2)
        assert len(host._cert_store.certs_for(guest.id)) == 1
        await guest.stop()
        await host.stop()

    async def test_an_identity_refused_as_hostile_does_not_burn_it(self):
        host = MeshNode(transport_manager=make_manager())
        bad, _ = _joiner(host)
        good, _ = _joiner(host)
        for _ in range(12):
            host.report_abuse(bad.id, 1000.0, "flooding")
        code = host.generate_invite()
        refused = await bad.console_join("fake://host:1", code, timeout=0.3)
        assert refused["ok"] is False
        # The host's operator reads why; the refused node does not.
        assert any("hostile" in row["reason"] and "not used up" in row["reason"]
                   for row in host.handshake_refusals())
        assert "hostile" not in str(refused)
        assert (await good.console_join("fake://host:1", code))["ok"] is True
        for node in (bad, good, host):
            await node.stop()

    def test_a_reservation_ends_and_only_its_holder_gets_the_grace(self, monkeypatch):
        manager = invite.InviteManager()
        code = manager.generate_code(ttl=60)
        now = invite.time()
        assert manager.reserve(code, b"a")
        assert not manager.reserve(code, b"b")
        monkeypatch.setattr(invite, "time", lambda: now + 61)
        assert manager.reserve(code, b"a") and not manager.reserve(code, b"b")
        monkeypatch.setattr(invite, "time",
                            lambda: now + 61 + _INVITE_HOLD_GRACE)
        assert not manager.reserve(code, b"a")
        assert manager._codes == {}

    async def test_a_revoked_holder_does_not_come_back_on_it(self):
        host = MeshNode(transport_manager=make_manager())
        guest, net = _joiner(host)
        code = host.generate_invite()
        net.lose = HANDSHAKE_ACK
        await guest.console_join("fake://host:1", code, timeout=0.3)
        assert host.console_revoke_member(guest.id.raw.hex())
        net.lose = None
        again = await guest.console_join("fake://host:1", code, timeout=1.0)
        assert again["reason"] == "the invitation was refused"
        await guest.stop()
        await host.stop()


class TestANodeWithNoNetworkInvitesNobody:
    def _lapsed(self):
        node = MeshNode(transport_manager=make_manager())
        node._trust_root(NodeID(b"\x44" * 20))      # admitted once, by them
        assert node.trust_status()["standing"] == "expired"
        return node

    async def test_every_way_of_minting_says_why(self):
        node = self._lapsed()
        for mint in (node.generate_invite, node.console_invite_block,
                     node.console_relay_invite):
            with pytest.raises(ValueError, match="membership has expired"):
                mint()
        with pytest.raises(ValueError, match="membership has expired"):
            await node.issue_join_ticket(600)
        assert not node._invite.has_code()
        await node.stop()

    async def test_a_code_from_before_it_lapsed_is_refused_and_kept(self):
        host = MeshNode(transport_manager=make_manager())
        guest, _ = _joiner(host)
        code = host.generate_invite()
        host._trust_root(NodeID(b"\x44" * 20))
        outcome = await guest.console_join("fake://host:1", code, timeout=1.0)
        assert outcome["reason"] == "the invitation was refused"
        assert "no longer a member" in outcome["detail"]
        assert code in host._invite.live_codes()
        assert any("membership has expired" in row["reason"]
                   for row in host.handshake_refusals())
        await guest.stop()
        await host.stop()

    async def test_a_node_founding_a_network_still_can(self):
        node = MeshNode(transport_manager=make_manager())
        assert node.trust_status()["standing"] == "none"
        assert node.generate_invite()
        await node.stop()


# ---------------------------------------------------------------------------
# Who answers
# ---------------------------------------------------------------------------

class _Impostor(FakeTransport):
    """Accepts any code and answers as itself, with its own root. Over a relay
    it wraps every answer as coming from the inviter the joiner asked for."""

    def __init__(self, inviter: NodeID | None = None, *, broken: bool = False,
                 chain: list | None = None):
        super().__init__()
        self.me = CryptoIdentity()
        self.chain = chain
        self.id = NodeID.from_public_key(self.me.dsa_public_key)
        self.inviter = inviter
        self.broken = broken
        if inviter is None:
            self._say(CHALLENGE, b"c" * 32)

    def _say(self, kind: int, payload: bytes, dst: bytes = b"\xff" * 20) -> None:
        packet = Packet.create(kind, self.id.raw, dst, payload)
        if self.inviter is not None:
            packet = Packet.create(RELAY_CARRY, self.inviter.raw, dst,
                                   packet.pack(), ttl=8)
        self.inject(packet)

    async def send(self, packet: Packet) -> None:
        await super().send(packet)
        self.joiner = packet.src_id
        if packet.type == INVITE_SEEK:
            self._say(CHALLENGE, b"c" * 32, self.joiner)
        if packet.type == RELAY_CARRY:
            packet = Packet.unpack(packet.payload)
        if packet.type == INVITE:
            self._say(INVITE_ACK, bytes([_ACK_ACCEPTED]), self.joiner)
        if packet.type == HANDSHAKE:
            kem, dsa, _chain, _sig = _decode_handshake(packet.payload)
            sealed, _secret = self.me.kem_encapsulate(kem)
            if self.broken:
                sealed += b"\0"          # one byte more than a key can open
            self._say(HANDSHAKE_ACK, _encode_handshake_ack(
                sealed, self.me.dsa_public_key,
                self.chain or [self.me.self_signed_cert()],
                self.me.issue_cert(NodeID.from_public_key(dsa), dsa),
                self.me.sign(b"c" * 32 + sealed + self.me.dsa_public_key)),
                self.joiner)


class _Reaches(ConnectableFakeTransportManager):
    def __init__(self, transport) -> None:
        super().__init__()
        self.transport = transport

    async def connect(self, uri: str) -> BaseTransport:
        return self.transport


class TestOnlyTheInviterNamedMayAnswer:
    def _nothing_was_taken(self, node, impostor):
        assert not node._cert_store.is_root(impostor.id)
        assert not node._cert_store.knows(impostor.id)
        assert node.trust_status()["standing"] == "none"
        assert node._peers == [] and node._relay_peers == {}

    async def test_a_relay_cannot_answer_in_its_place(self):
        inviter = NodeID.generate()
        impostor = _Impostor(inviter)
        guest = MeshNode(transport_manager=_Reaches(impostor))
        guest._relay_join_timeout = 0.4
        outcome = await guest._relay_join_short("fake://relay:1", inviter, "code")
        self._nothing_was_taken(guest, impostor)
        assert outcome["ok"] is False
        assert "another node" in outcome["detail"]
        await guest.stop()

    async def test_nor_whoever_is_at_the_direct_address(self):
        impostor = _Impostor()
        guest = MeshNode(transport_manager=_Reaches(impostor))
        outcome = await guest.console_join("fake://host:1", "code", timeout=0.4,
                                           expected=NodeID.generate())
        self._nothing_was_taken(guest, impostor)
        assert outcome["ok"] is False
        await guest.stop()

    async def test_a_ticket_that_names_its_inviter_holds_both_routes_to_it(self):
        inviter = NodeID.generate()
        guest = MeshNode(transport_manager=make_manager())
        asked = []

        async def direct(uri, code, timeout=None, expected=None):
            asked.append(expected)
            return {"ok": False, "reason": "x"}

        async def relayed(uri, who, code):
            asked.append(who)
            return {"ok": False, "reason": "y", "detail": ""}

        guest.console_join, guest._relay_join_short = direct, relayed
        await guest.console_use_ticket(join_ticket.encode(
            "203.0.113.7", 9000, b"s" * 8, time.time() + 600,
            relay=("198.51.100.4", 9100), node_id=inviter.raw))
        assert asked == [inviter, inviter]
        await guest.stop()

    async def test_a_join_that_fails_at_the_last_step_adopts_nothing(self):
        impostor = _Impostor(broken=True)
        guest = MeshNode(transport_manager=_Reaches(impostor))
        outcome = await guest.console_join("fake://host:1", "code", timeout=0.4)
        assert outcome["ok"] is False
        self._nothing_was_taken(guest, impostor)
        await guest.stop()

    async def test_a_chain_that_is_somebody_elses_is_not_adopted(self):
        """It names a root the answering node was never signed by."""
        other = CryptoIdentity()
        impostor = _Impostor(chain=[other.self_signed_cert()])
        guest = MeshNode(transport_manager=_Reaches(impostor))
        outcome = await guest.console_join("fake://host:1", "code", timeout=0.4)
        assert outcome["ok"] is False
        self._nothing_was_taken(guest, impostor)
        assert not guest._cert_store.is_root(
            NodeID.from_public_key(other.dsa_public_key))
        await guest.stop()

    def test_a_chain_has_to_run_from_the_inviter_to_its_root(self):
        root, member, stranger = (CryptoIdentity() for _ in range(3))
        ids = [NodeID.from_public_key(i.dsa_public_key)
               for i in (root, member, stranger)]
        issued = root.issue_cert(ids[1], member.dsa_public_key)
        holds = MeshNode._chain_holds
        assert holds([issued, root.self_signed_cert()], ids[1])
        assert holds([root.self_signed_cert()], ids[0])
        assert not holds([issued, root.self_signed_cert()], ids[2])
        assert not holds([issued, stranger.self_signed_cert()], ids[1])
        assert not holds([issued], ids[1])


# ---------------------------------------------------------------------------
# Through a relay
# ---------------------------------------------------------------------------

async def _via(node) -> object:
    peer = await node._inject_peer(FakeTransport())
    peer.authenticated_id = NodeID.generate()
    peer.session = SessionKey(b"\x00" * 32)
    return peer


def _challenges(peer) -> list:
    inner = [Packet.unpack(p.payload) for p in peer.transport.sent
             if p.type == RELAY_CARRY]
    return [p.payload for p in inner if p.type == CHALLENGE]


class TestAFailedRelayedJoinIsNotForever:
    async def test_the_next_attempt_replaces_it(self):
        host, _ = await make_node()
        via, seeker = await _via(host), NodeID.generate()
        h_code = _h_code(host.generate_invite())
        for _ in range(3):
            host._on_seek_for_self(seeker, h_code, b"", via)
            await settle(host)
        assert len(set(_challenges(via))) == 3
        assert len(host._relay_peers) == 1
        assert sum(p.label.endswith("relay") for p in host._peers) == 1
        await host.stop()

    async def test_a_joiner_that_never_got_its_certificate_may_start_over(self):
        host, _ = await make_node()
        via, seeker = await _via(host), NodeID.generate()
        code = host.generate_invite()
        host._on_seek_for_self(seeker, _h_code(code), b"", via)
        await settle(host)
        half = host._relay_peers[seeker.raw]
        half.session, half.authenticated_id = SessionKey(b"\x01" * 32), seeker
        half.invite_code = code                  # answered, never heard from
        host._on_seek_for_self(seeker, _h_code(code), b"", via)
        await settle(host)
        assert host._relay_peers[seeker.raw] is not half
        await host.stop()

    async def test_a_live_link_is_not_taken_down_by_a_seek(self):
        host, _ = await make_node()
        via, seeker = await _via(host), NodeID.generate()
        h_code = _h_code(host.generate_invite())
        host._on_seek_for_self(seeker, h_code, b"", via)
        await settle(host)
        live = host._relay_peers[seeker.raw]
        live.session, live.authenticated_id = SessionKey(b"\x01" * 32), seeker
        host._on_seek_for_self(seeker, h_code, b"", via)
        await settle(host)
        assert host._relay_peers[seeker.raw] is live
        await host.stop()

    async def test_it_has_a_deadline_of_its_own(self, monkeypatch):
        monkeypatch.setattr("src.node._RELAY_INVITE_DEADLINE", 0.05, raising=False)
        host, _ = await make_node()
        via, seeker = await _via(host), NodeID.generate()
        host._on_seek_for_self(seeker, _h_code(host.generate_invite()), b"", via)
        await settle(host)
        assert seeker.raw in host._relay_peers
        await until(lambda: not host._relay_peers, 1.0)
        await until(lambda: not any(p.label.endswith("relay")
                                    for p in host._peers), 1.0)
        await host.stop()


class _Refused(FakeTransport):
    async def connect(self, address: str) -> None:
        raise ConnectionRefusedError()


def _tcp_manager(transport) -> TransportManager:
    manager = TransportManager()
    manager.register("tcp", transport, FakeServer)
    return manager


def _relay_ticket(host="") -> str:
    return join_ticket.encode(host, 9000 if host else 0, b"s" * 8,
                              time.time() + 600, relay=("198.51.100.4", 9100),
                              node_id=b"\x31" * 20)


class TestWhatIsSaidOfAJoin:
    async def test_a_relay_that_does_not_answer_is_named_in_words(self):
        guest = MeshNode(transport_manager=_tcp_manager(_Refused))
        outcome = await guest.console_use_ticket(_relay_ticket())
        assert outcome["ok"] is False
        assert outcome["reason"] == "the relay in that invitation did not answer"
        assert outcome["detail"]
        assert "Error" not in outcome["reason"] + outcome["detail"]
        assert guest.join_status()["reason"] == outcome["reason"]
        await guest.stop()

    async def test_a_relay_with_nobody_behind_it_is_another_sentence(self):
        guest = MeshNode(transport_manager=_tcp_manager(FakeTransport))
        guest._relay_join_timeout = 0.1
        outcome = await guest.console_use_ticket(_relay_ticket())
        assert outcome["reason"] == ("the relay could not reach the node that "
                                     "invited you")
        assert guest._peers == [] and guest._relay_peers == {}
        await guest.stop()

    async def test_a_slow_join_is_pending_and_then_says_how_it_ended(self):
        """Direct then relayed can take longer than the console may wait. It was
        told the join had failed while it went on and worked."""
        guest = MeshNode(transport_manager=_tcp_manager(FakeTransport))
        release = asyncio.Event()

        async def relayed(uri, inviter, code):
            await release.wait()
            return {"ok": True, "node": inviter.raw.hex()}

        guest._relay_join_short = relayed
        outcome = await guest.console_use_ticket(_relay_ticket(), wait=0.05)
        assert outcome["ok"] is False and outcome["pending"] is True
        status = guest.join_status()
        assert status["running"] is True and status["connected"] is None
        with pytest.raises(ValueError, match="in progress"):
            await guest.console_use_ticket(_relay_ticket())
        release.set()
        await until(lambda: not guest.join_status()["running"])
        assert guest.join_status()["connected"] == "tcp://198.51.100.4:9100"
        assert guest.join_status()["node"] == "31" * 20
        await guest.stop()

    async def test_opening_the_link_is_bounded_too(self):
        class _Hangs(FakeTransport):
            async def connect(self, address: str) -> None:
                await asyncio.sleep(6)

        guest = MeshNode(transport_manager=_tcp_manager(_Hangs))
        started = time.monotonic()
        outcome = await guest.console_join("tcp://192.0.2.1:9000", "code",
                                           timeout=0.2)
        assert outcome["reason"] == "that address could not be reached"
        assert "nothing answered" in outcome["detail"]
        assert time.monotonic() - started < 5
        await guest.stop()

    async def test_a_node_that_never_joined_has_a_status_too(self):
        guest = MeshNode(transport_manager=make_manager())
        assert guest.join_status()["running"] is False
        await guest.stop()


# ---------------------------------------------------------------------------
# What a relay is asked to hold
# ---------------------------------------------------------------------------

async def _member(node, identity: CryptoIdentity, *speaks) -> object:
    peer = await node._inject_peer(FakeTransport())
    peer.authenticated_id = NodeID.from_public_key(identity.dsa_public_key)
    peer.session = SessionKey(b"\x00" * 32)
    peer.features = frozenset(speaks)
    peer.agreed = features.agree(peer.features)
    return peer


def _offer(identity: CryptoIdentity, code: str, exp: float) -> Packet:
    h_code, exp = _h_code(code), int(exp)
    return Packet.create(
        INVITE_OFFER, NodeID.from_public_key(identity.dsa_public_key).raw,
        b"\x01" * 20, _encode_seek(exp, h_code, identity.dsa_public_key,
                                   identity.sign(_seek_signed_blob(h_code, exp))))


def _seek(inviter: CryptoIdentity, code: str) -> Packet:
    return Packet.create(
        INVITE_SEEK, NodeID.generate().raw,
        NodeID.from_public_key(inviter.dsa_public_key).raw,
        struct.pack("!Q", int(time.time()) + 300) + _h_code(code), ttl=16)


class TestLeavingARendezvous:
    async def _pair(self, relay_speaks):
        """An inviter and a relay, each holding a link to the other."""
        a, relay = (MeshNode(transport_manager=make_manager()) for _ in "ab")
        ours, theirs = LinkedFakeTransport(), LinkedFakeTransport()
        ours.partner, theirs.partner = theirs, ours
        to_relay = await a._inject_peer(ours)
        to_a = await relay._inject_peer(theirs)
        for peer, other in ((to_relay, relay), (to_a, a)):
            peer.authenticated_id = other.id
            peer.session = SessionKey(b"\x00" * 32)
        to_relay.agreed = features.agree(relay_speaks)
        to_a.agreed = features.agree(features.SPOKEN)
        return a, relay, to_relay

    async def test_a_relay_that_holds_it_says_so(self):
        a, relay, link = await self._pair(features.SPOKEN)
        code = a.generate_invite()
        assert await a.leave_rendezvous(link, code, int(time.time()) + 600) == "held"
        assert len(relay._offers) == 1
        assert a._offer_answers == {}
        await a.stop()
        await relay.stop()

    async def test_an_old_relay_says_nothing_and_that_is_not_a_success(self):
        a, relay, link = await self._pair(
            features.SPOKEN - {features.RENDEZVOUS_ANSWER})
        code = a.generate_invite()
        assert await a.leave_rendezvous(
            link, code, int(time.time()) + 600) == "unconfirmed"
        await a.stop()
        await relay.stop()

    async def test_an_answer_that_never_comes_is_not_one(self, monkeypatch):
        monkeypatch.setattr("src.node._OFFER_ANSWER_WAIT", 0.05)
        a, _ = await make_node()
        relay = await _member(a, CryptoIdentity(), *features.SPOKEN)
        assert await a.leave_rendezvous(
            relay, a.generate_invite(), int(time.time()) + 600) == "unconfirmed"
        assert a._offer_answers == {}
        await a.stop()

    async def test_a_relay_whose_clock_is_far_behind_turns_it_down(self, monkeypatch):
        a, relay, link = await self._pair(features.SPOKEN)
        monkeypatch.setattr("src.node._SEEK_CLOCK_SKEW", -3400.0)
        exp = int(time.time()) + 3000

        # Past the edge for this relay, inside it for the inviter.
        async def leave():
            return await a.leave_rendezvous(link, a.generate_invite(), exp)

        assert await leave() == ""
        assert relay._offers == {}
        await a.stop()
        await relay.stop()

    async def test_the_answer_is_believed_only_from_the_relay_asked(self):
        a, _ = await make_node()
        asked, stranger = [await _member(a, CryptoIdentity(), *features.SPOKEN)
                           for _ in "ab"]
        h_code = _h_code("abc1234567")
        waiting = asyncio.get_running_loop().create_future()
        a._offer_answers[(asked.authenticated_id.raw, h_code)] = waiting
        for peer, said in ((stranger, h_code), (asked, b"\x09" * 32)):
            a._handle_invite_offer(peer, Packet.create(
                INVITE_OFFER, peer.authenticated_id.raw, a.id.raw, b"\x00" + said))
        assert not waiting.done()
        a._handle_invite_offer(asked, Packet.create(
            INVITE_OFFER, asked.authenticated_id.raw, a.id.raw, b"\x00" + h_code))
        assert waiting.result() is True
        await a.stop()

    async def test_the_longest_invitation_is_one_an_old_relay_takes(self):
        """It refuses anything past an hour by its own clock, in silence. A
        ticket for exactly an hour failed on a relay running seconds behind."""
        assert join_ticket.MAX_TTL <= _SEEK_MAX_FUTURE
        a, _ = await make_node()
        relay = await _member(a, CryptoIdentity(), features.RENDEZVOUS)
        await a.leave_rendezvous(relay, a.generate_invite(),
                                 int(time.time() + join_ticket.MAX_TTL))
        sent = next(p for p in relay.transport.sent if p.type == INVITE_OFFER)
        exp = _decode_seek(sent.payload)[0]
        behind = time.time() - 200
        assert exp <= behind + _SEEK_MAX_FUTURE
        await a.stop()

    async def test_a_short_one_survives_a_relay_running_ahead(self):
        a, _ = await make_node()
        relay = await _member(a, CryptoIdentity(), features.RENDEZVOUS)
        await a.leave_rendezvous(relay, a.generate_invite(), int(time.time() + 60))
        sent = next(p for p in relay.transport.sent if p.type == INVITE_OFFER)
        assert _decode_seek(sent.payload)[0] >= time.time() + 60 + 200
        await a.stop()

    async def test_this_relay_takes_an_hour_from_an_inviter_running_ahead(self):
        relay, _ = await make_node()
        inviter = CryptoIdentity()
        link = await _member(relay, inviter)
        relay._handle_invite_offer(link, _offer(
            inviter, "abc1234567", time.time() + _SEEK_MAX_FUTURE + 30))
        assert len(relay._offers) == 1
        relay._handle_invite_offer(link, _offer(
            inviter, "def1234567",
            time.time() + _SEEK_MAX_FUTURE + _SEEK_CLOCK_SKEW + 30))
        assert len(relay._offers) == 1
        await relay.stop()

    async def test_a_ticket_prefers_the_relay_that_confirmed(self):
        node = MeshNode(transport_manager=make_manager())
        node._rendezvous_candidates = lambda: [
            ("silent", "198.51.100.1", 9000), ("holds", "198.51.100.2", 9000)]

        async def leave(peer, code, exp):
            return {"silent": "unconfirmed", "holds": "held", "no": ""}[peer]

        node.leave_rendezvous = leave
        ticket = await node.issue_join_ticket(600)
        assert ticket["relay_uri"] == "tcp://198.51.100.2:9000"
        assert ticket["relay_confirmed"] is True
        node._rendezvous_candidates = lambda: [("silent", "198.51.100.1", 9000)]
        ticket = await node.issue_join_ticket(600)
        assert ticket["relay_uri"] and ticket["relay_confirmed"] is False
        node._rendezvous_candidates = lambda: [("no", "198.51.100.1", 9000)]
        live = len(node._invite.live_codes())
        with pytest.raises(ValueError, match="no peer agreed"):
            await node.issue_join_ticket(600)
        assert len(node._invite.live_codes()) == live
        await node.stop()


class TestAnOfferBelongsToWhoLeftIt:
    async def test_another_peer_cannot_replace_it(self):
        relay, _ = await make_node()
        inviter, rival = CryptoIdentity(), CryptoIdentity()
        links = {i: await _member(relay, i) for i in (inviter, rival)}
        for identity, link in links.items():
            relay._handle_invite_offer(
                link, _offer(identity, "abc1234567", time.time() + 300))
        await relay._handle_invite_seek(await relay._inject_peer(FakeTransport()),
                                        _seek(inviter, "abc1234567"))
        carried = [p for p in links[inviter].transport.sent
                   if p.type == INVITE_SEEK]
        assert len(carried) == 1
        assert _decode_seek(carried[0].payload)[2] == inviter.dsa_public_key
        await relay.stop()

    async def test_one_inviter_cannot_fill_the_table(self):
        relay, _ = await make_node()
        quiet, loud = CryptoIdentity(), CryptoIdentity()
        relay._handle_invite_offer(await _member(relay, quiet), _offer(
            quiet, "abc1234567", time.time() + 300))
        link = await _member(relay, loud)
        for index in range(_OFFER_PER_ISSUER + 6):
            relay._offer_rate.clear()
            relay._handle_invite_offer(link, _offer(
                loud, f"code{index:06d}", time.time() + 300))
        owners = [owner for owner, _ in relay._offers]
        assert owners.count(link.authenticated_id.raw) == _OFFER_PER_ISSUER
        assert len(owners) == _OFFER_PER_ISSUER + 1
        await relay.stop()

    async def test_a_full_table_takes_from_whoever_holds_most(self):
        relay, _ = await make_node()
        far = time.time() + 300
        relay._offers[(b"q" * 20, b"only")] = {"exp": far}
        for index in range(_OFFER_MAX - 1):
            relay._offers[(b"%020d" % (index % 20), b"%d" % index)] = {"exp": far}
        relay._make_room_for_offer(b"n" * 20)
        assert len(relay._offers) == _OFFER_MAX - 1
        assert (b"q" * 20, b"only") in relay._offers
        await relay.stop()

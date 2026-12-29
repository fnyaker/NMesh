"""
What one node may do to another, and what it may not.

Each class is a way in, or a way to shut somebody out, that worked: a
revocation signed by nobody in particular, a membership renewed after it was
taken back, a door held shut by silent sockets, an allowance shed by changing
port. The packets are real and accepted as they stand except for the one thing
the test names (`refusal_kit`).
"""
import os
import tempfile
import time

import pytest

from src import cert_store as cert_store_module
from src import node as node_module
from src.cert_store import CertStore
from src.crypto import verify_signature
from src.mesh.codecs import (_decode_punch_relay, _encode_chain,
                             _encode_e2e_handshake, _encode_punch_relay,
                             _encode_punch_request)
from src.node import (
    CERT_RENEW, CERT_RENEWED, CERT_REVOKE, E2E_HANDSHAKE, PUNCH_RELAY,
    PUNCH_REQUEST, _BROADCAST_ID, _E2E_RATE_PER_SENDER,
    _MAX_UNAUTH_PEERS, _MAX_UNAUTH_PER_SOURCE, _UNAUTH_FOR_MEMBERS, _PUNCH_DGRAM_MAX,
    _PUNCH_DGRAM_TOTAL, _PUNCH_REQ_MAX, MeshNode, _PunchState,
)
from src.node_id import NodeID
from src.packet import Packet, PacketError
from src.transports.manager import TransportManager
from src.transports.spool import SpoolServer, SpoolTransport
from tests.conftest import FakeTransport, FakeUDPServer, make_node, settle
from tests.refusal_kit import CARRIERS, Membership, Person, World, link_as


@pytest.fixture(scope="module")
def world():
    return World()


class Addressed(FakeTransport):
    """A link with an address behind it."""

    def __init__(self, ip: str, port: int = 40000) -> None:
        super().__init__()
        self.remote = (ip, port)

    def endpoints(self) -> dict:
        return {"local": None, "remote": f"{self.remote[0]}:{self.remote[1]}"}

    def remote_ip(self) -> str:
        return self.remote[0]


async def _done(into) -> None:
    into.append(1)


class TestARevocationIsOnlyWorthWhatItTakesBack:
    async def test_a_stranger_s_goes_no_further(self, world):
        held = await Membership.make(world)
        before = len(held.member_link.transport.sent)
        await held.hears(world.stranger.revokes(world.third.id))
        assert not [p for p in held.member_link.transport.sent[before:]
                    if p.type == CERT_REVOKE]
        assert held.node._cert_store.revocations_to_share(10) == []
        await held.node.stop()

    async def test_a_member_s_goes_on_even_about_a_node_we_never_met(self, world):
        """Its subject may be linked to somebody further on."""
        held = await Membership.make(world)
        raw = world.root.revokes(NodeID.generate())
        await held.hears(raw)
        assert [p.payload for p in held.member_link.transport.sent
                if p.type == CERT_REVOKE] == [raw]
        await held.node.stop()

    async def test_a_member_s_word_about_a_node_we_cannot_place_changes_nothing(
            self, world):
        """No chain held for it is not the same as its chain having been
        voided, and only the second is a reason to let go of it."""
        held = await Membership.make(world)
        store = held.node._cert_store
        store.add(world.third_cert)
        del store._certs[world.member.id.raw]
        store._chains.clear()
        await held.hears(world.third.revokes(world.member.id))
        kept = held.keeps()
        assert kept["link"] and kept["session"] and kept["route"]
        await held.node.stop()

    async def test_a_link_we_hold_no_certificate_for_falls_with_its_own(self, world):
        """The store is bounded and may have dropped the member's certificate.
        What the link was opened on is remembered with the link."""
        held = await Membership.make(world)
        held.member_link.admitted_by = tuple(world.member_chain)
        del held.node._cert_store._certs[world.member.id.raw]
        held.node._cert_store._chains.clear()
        await held.hears(world.root.revokes(world.member.id))
        assert not held.keeps()["link"]
        await held.node.stop()

    async def test_another_membership_keeps_the_node_and_not_the_link(self, world):
        """Admitted by the root and by a member. One takes it back: the link
        opened on that one goes, the node stays somebody we know."""
        held = await Membership.make(world)
        store = held.node._cert_store
        for cert in (world.middle_cert, world.middle.admits(world.member)):
            store.add(cert)
        held.member_link.admitted_by = tuple(world.member_chain)
        await held.hears(world.root.revokes(world.member.id))
        kept = held.keeps()
        assert not kept["link"]
        assert kept["session"] and kept["route"]
        await held.node.stop()

    @pytest.mark.parametrize("carrier", ["Handshake", "HandshakeAck"])
    async def test_the_handshake_remembers_what_let_the_link_in(
            self, world, carrier, monkeypatch):
        opened = []
        monkeypatch.setattr(node_module.MeshNode, "_log_link_up",
                            lambda _node, peer, _how: opened.append(peer))
        await CARRIERS[carrier]().deliver(world, world.member,
                                          world.member_chain)
        peer, = opened
        assert [c.subject_id for c in peer.admitted_by] == [
            world.member.id, world.root.id]

    async def test_a_stranger_cannot_have_us_revoke_whoever_is_below(self, world):
        """A root that shortened a chain passes revocations on to the members it
        signed itself. On a stranger's word it cut off a whole branch."""
        node, _fake = await make_node()
        middle, deep = Person(), Person()
        node._cert_store.add(node._identity.issue_cert(middle.id, middle.pub))
        node._cert_store.add(node._identity.issue_cert(deep.id, deep.pub))
        node._cert_store.lineage.record(deep.id.raw, [middle.id.raw])
        link_as(node._peers[0], world.relay)

        async def hear(raw):
            await node._handle_packet(node._peers[0], Packet.create(
                CERT_REVOKE, world.relay.id.raw, _BROADCAST_ID, raw))
        await hear(world.stranger.revokes(middle.id))
        assert node._cert_store.get_chain_to_root(deep.id) is not None
        assert node._cert_store.lineage.ancestors(deep.id.raw)
        assert node.console_revoke_member(middle.id.raw.hex())
        assert node._cert_store.get_chain_to_root(deep.id) is None
        await node.stop()

    async def test_the_console_says_no_for_a_member_that_is_not_ours(self, world):
        held = await Membership.make(world)
        assert held.node.console_revoke_member(world.member.id.raw.hex()) is False
        assert held.node._cert_store.revocations() == []
        await held.node.stop()


class TestTheRevocationTable:
    @staticmethod
    def _heard(store, person, count, verify) -> None:
        for _ in range(count):
            assert store.revoke(person.revokes(NodeID.generate()), verify)

    def _store(self, world, monkeypatch, *, most=12, strangers=4):
        monkeypatch.setattr(cert_store_module, "MAX_STRANGER_REVOCATIONS",
                            strangers)
        store = CertStore(NodeID.generate(), max_revocations=most)
        store.add_root(world.root.id)
        store.add_all([*world.member_chain, world.third_cert])
        return store, world.root.identity.verify

    def test_strangers_have_a_small_share_and_spend_only_that(self, world,
                                                             monkeypatch):
        store, verify = self._store(world, monkeypatch)
        real = world.member.revokes(world.deep.id)
        store.revoke(real, verify)
        self._heard(store, world.stranger, 10, verify)
        assert real in store.revocations()
        assert len(store.revocations()) == 5

    def test_a_loud_member_pushes_out_its_own(self, world, monkeypatch):
        store, verify = self._store(world, monkeypatch)
        real = world.member.revokes(world.deep.id)
        store.revoke(real, verify)
        self._heard(store, world.third, 20, verify)
        assert real in store.revocations()
        assert len(store.revocations()) == 12

    def test_a_restart_does_not_mistake_members_for_strangers(self, world,
                                                             monkeypatch):
        """The file gives revocations before certificates, so while it is read
        nobody can be placed yet."""
        store, verify = self._store(world, monkeypatch)
        self._heard(store, world.member, 8, verify)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "certs.json")
            store.save(path)
            back = CertStore.load(path, store._own_id)
        assert sorted(back.revocations()) == sorted(store.revocations())
        assert len(back.revocations()) == 8

    def test_the_roots_come_first_when_there_is_no_time_for_all(self, world,
                                                                monkeypatch):
        store, verify = self._store(world, monkeypatch)
        self._heard(store, world.member, 3, verify)
        real = world.root.revokes(world.deep.id)
        store.revoke(real, verify)
        assert store.revocations_to_share(1) == [real]


class TestAMembershipTakenBackIsNotGivenAgain:
    async def _asks(self, node, fake, member, payload) -> list:
        link_as(node._peers[0], member)
        await node._handle_packet(node._peers[0], Packet.create(
            CERT_RENEW, member.id.raw, node.id.raw, payload))
        return [p for p in fake.sent if p.type == CERT_RENEWED]

    @pytest.mark.parametrize("revoked", [False, True])
    async def test_by_renewing_the_certificate_that_was_revoked(self, revoked):
        node, fake = await make_node()
        member = Person()
        cert = node._identity.issue_cert(member.id, member.pub,
                                         ttl_seconds=10 * 86400)
        node._cert_store.add(cert)
        if revoked:
            assert node.console_revoke_member(member.id.raw.hex())
        answers = await self._asks(node, fake, member, cert.serialize())
        await node.stop()
        assert bool(answers) is not revoked


class TestTheDoor:
    async def _fill(self, node, count, ip) -> list:
        links = [Addressed(ip, 40000 + n) for n in range(count)]
        for link in links:
            await node._on_new_transport(link)
        return links

    async def test_one_address_does_not_keep_others_out(self):
        node, _fake = await make_node()
        node._peers.clear()
        await self._fill(node, _MAX_UNAUTH_PEERS * 2, "198.51.100.7")
        held = [p for p in node._peers if p.authenticated_id is None]
        assert len(held) == _MAX_UNAUTH_PER_SOURCE
        newcomer = Addressed("203.0.113.9")
        await node._on_new_transport(newcomer)
        assert any(p.transport is newcomer for p in node._peers)
        assert len(node._peers) == _MAX_UNAUTH_PER_SOURCE + 1
        await node.stop()

    async def test_at_the_ceiling_the_greediest_makes_room(self):
        node, _fake = await make_node()
        node._peers.clear()
        quiet = (await self._fill(node, 1, "192.0.2.1"))[0]
        for n in range(3):
            await self._fill(node, _MAX_UNAUTH_PER_SOURCE, f"198.51.100.{n + 1}")
        newcomer = Addressed("203.0.113.9")
        await node._on_new_transport(newcomer)
        here = [p.transport for p in node._peers]
        assert newcomer in here and quiet in here
        assert len(here) <= _MAX_UNAUTH_PEERS
        await node.stop()

    async def test_every_newcomer_gets_the_place_that_was_made(self):
        node, _fake = await make_node()
        node._peers.clear()
        await self._fill(node, _MAX_UNAUTH_PER_SOURCE, "198.51.100.7")
        for port in (1, 2):
            newcomer, oldest = Addressed("198.51.100.7", port), node._peers[0]
            ended = []
            oldest.stop = lambda *a, **k: _done(ended)
            await node._on_new_transport(newcomer)
            assert any(p.transport is newcomer for p in node._peers)
            assert oldest not in node._peers
            await settle(node)
            assert ended, "taken off the list, and closed"
        await node.stop()

    async def test_places_are_left_for_the_members_whoever_else_comes(self):
        node, _fake = await make_node()
        node._peers.clear()
        member = NodeID(b"\x07" * 20)
        node._may_be_v2_member = lambda raw: raw == member.raw
        node._routing.add(member, ["tcp://203.0.113.9:9000"])
        for n in range(_MAX_UNAUTH_PEERS):
            await self._fill(node, 1, f"198.51.100.{n + 1}")
        strangers = _MAX_UNAUTH_PEERS - _UNAUTH_FOR_MEMBERS
        assert len(node._peers) == strangers
        held = [p.transport for p in node._peers]
        await self._fill(node, 2, "203.0.113.9")
        assert len(node._peers) == strangers + 2, "a member's address has room"
        assert all(t in [p.transport for p in node._peers] for t in held)
        await node.stop()

    async def test_links_that_ran_out_go_before_anybody_young(self):
        node, _fake = await make_node()
        node._peers.clear()
        await self._fill(node, 2, "192.0.2.1")
        for peer in node._peers:
            peer.connected_at -= node_module._HANDSHAKE_DEADLINE + 1
        strangers = _MAX_UNAUTH_PEERS - _UNAUTH_FOR_MEMBERS
        young = [link for n in (1, 2, 3) for link in await self._fill(
            node, strangers // 3 - 1, f"198.51.100.{n}")]
        young += await self._fill(node, 1, "198.51.100.4")
        await self._fill(node, 1, "203.0.113.9")
        here = [p.transport for p in node._peers]
        assert len(here) == len(young) + 1
        assert all(link in here for link in young)
        await node.stop()

    async def test_dials_of_our_own_are_not_sacrificed(self):
        node, _fake = await make_node()
        node._peers.clear()
        await self._fill(node, _MAX_UNAUTH_PEERS, "198.51.100.7")
        for n in range(_MAX_UNAUTH_PEERS):
            peer = node._new_peer(Addressed("192.0.2.5", n), is_client_side=True)
            node._peers.append(peer)
        node._peers = [p for p in node._peers if p.is_client_side]
        newcomer = Addressed("203.0.113.9")
        await node._on_new_transport(newcomer)
        assert len(node._peers) == _MAX_UNAUTH_PEERS
        assert not any(p.transport is newcomer for p in node._peers)
        await node.stop()

    async def test_the_silent_ones_go_before_one_that_is_talking(self):
        node, _fake = await make_node()
        node._peers.clear()
        links = await self._fill(node, _MAX_UNAUTH_PER_SOURCE, "198.51.100.7")
        node._peers[0].counters.pkts_in = 3
        await self._fill(node, 1, "198.51.100.7")
        here = [p.transport for p in node._peers]
        assert links[0] in here and links[1] not in here
        await node.stop()

    async def test_an_authenticated_link_is_never_the_one_to_go(self, world):
        node, _fake = await make_node()
        node._peers.clear()
        member = (await self._fill(node, 1, "198.51.100.7"))[0]
        link_as(node._peers[0], world.member)
        await self._fill(node, _MAX_UNAUTH_PEERS * 2, "198.51.100.7")
        assert any(p.transport is member for p in node._peers)
        await node.stop()


class TestAnEndToEndHandshakeIsCheapToRefuse:
    @staticmethod
    def _packet(node, who, chain, *, sign=None) -> Packet:
        nonce = os.urandom(32)
        kem_pub, _secret = who.identity.generate_kem_keypair()
        body = nonce + kem_pub + who.pub
        return Packet.create(E2E_HANDSHAKE, who.id.raw, node.id.raw,
                             _encode_e2e_handshake(
                                 nonce, kem_pub, who.pub, chain,
                                 (sign or who.identity.sign)(body)))

    async def test_a_bad_signature_costs_one_check_and_no_chain(self, world,
                                                               monkeypatch):
        node, _fake = await world.node_behind_relay()
        parsed = []
        monkeypatch.setattr(node_module, "_decode_chain", parsed.append)
        await node._handle_packet(node._peers[0], self._packet(
            node, world.deep, world.deep_chain, sign=lambda body: b"\0" * 3309))
        await node.stop()
        assert parsed == []

    async def test_one_sender_is_bounded_and_the_next_is_served(self, world,
                                                               monkeypatch):
        node, _fake = await world.node_behind_relay()
        checks = []
        real = node._identity.verify
        monkeypatch.setattr(node._identity, "verify",
                            lambda *a: checks.append(1) or real(*a))
        for _ in range(_E2E_RATE_PER_SENDER * 3):
            await node._handle_packet(node._peers[0], self._packet(
                node, world.member, world.member_chain))
        assert len(checks) == _E2E_RATE_PER_SENDER
        await node._handle_packet(node._peers[0], self._packet(
            node, world.third, world.third_chain))
        assert world.third.id in node._e2e_sessions
        await node.stop()

    async def test_varying_the_sender_meets_the_link_s_ceiling(self, world,
                                                              monkeypatch):
        monkeypatch.setattr(node_module, "_E2E_RATE_MAX", 3)
        node, _fake = await world.node_behind_relay()
        people = [world.member, world.third, world.middle, world.deep]
        for who in people:
            await node._handle_packet(node._peers[0], self._packet(
                node, who, {world.member: world.member_chain,
                            world.third: world.third_chain,
                            world.middle: [world.middle_cert, world.root_cert],
                            world.deep: world.deep_chain}[who]))
        assert [who.id in node._e2e_sessions for who in people] == [
            True, True, True, False]
        await node.stop()


class TestAnAddressTheNetworkNames:
    @staticmethod
    async def _node():
        from src.node import MeshNode
        manager = TransportManager()
        manager.register("spool", SpoolTransport, SpoolServer)
        return MeshNode(transport_manager=manager)

    async def test_a_spool_makes_nothing_on_this_disk(self, world, tmp_path):
        node = await self._node()
        target = tmp_path / "planted"
        node._routing.add(world.member.id, [f"spool://{target}"], b"")
        assert await node._dial_uri(world.member.id, f"spool://{target}",
                                    0.2) is None
        assert not target.exists()
        await node.stop()

    async def test_one_we_joined_through_is_dialled_again(self, world, tmp_path):
        node = await self._node()
        uri = f"spool://{tmp_path / 'ours'}"
        node._routing.add(world.member.id, [uri], b"", verified=True)
        assert node._may_dial(world.member.id, uri)
        assert not node._may_dial(world.third.id, uri)
        await node.stop()


class TestPunching:
    async def _relay(self, world):
        node, _fake = await make_node()
        node._peers.clear()
        for who, ip in ((world.member, "198.51.100.7"),
                        (world.third, "203.0.113.9")):
            peer = await node._inject_peer(Addressed(ip))
            link_as(peer, who)
        return node, *node._peers

    async def test_each_side_is_told_its_own_address(self, world):
        """The last field. Older builds keep it as an address of their own, and
        it held the other node's."""
        node, asker, target = await self._relay(world)
        await node._handle_packet(asker, Packet.create(
            PUNCH_REQUEST, world.member.id.raw, node.id.raw,
            _encode_punch_request(world.third.id.raw, 9001)))
        told = {}
        for name, peer in (("asker", asker), ("target", target)):
            sent, = [p for p in peer.transport.sent if p.type == PUNCH_RELAY]
            told[name] = _decode_punch_relay(sent.payload)
        assert told["asker"][2] == "198.51.100.7"
        assert told["target"][1:] == ("198.51.100.7:9001", "203.0.113.9")
        await node.stop()

    async def test_no_port_is_not_a_port(self, world):
        node, asker, target = await self._relay(world)
        await node._handle_packet(asker, Packet.create(
            PUNCH_REQUEST, world.member.id.raw, node.id.raw,
            _encode_punch_request(world.third.id.raw, 0)))
        assert not [p for p in target.transport.sent if p.type == PUNCH_RELAY]
        await node.stop()

    async def test_a_peer_cannot_aim_our_probes_for_ever(self, world, monkeypatch):
        node, asker, _target = await self._relay(world)
        node._udp_server = FakeUDPServer()
        aimed = []

        async def probes(state):
            aimed.append(state)
        monkeypatch.setattr(node, "_send_punch_probes", probes)
        for _ in range(_PUNCH_REQ_MAX * 2):
            node._punch_pending.clear()
            await node._handle_packet(asker, Packet.create(
                PUNCH_RELAY, world.member.id.raw, node.id.raw,
                _encode_punch_relay(os.urandom(20), "198.51.100.9:1", "")))
        await settle(node)
        assert len(aimed) == _PUNCH_REQ_MAX
        await node.stop()

    async def test_changing_port_buys_nothing(self):
        node, _fake = await make_node()
        allowed = sum(node._punch_datagram_allowed(("198.51.100.7", port))
                      for port in range(1, _PUNCH_DGRAM_MAX * 3))
        assert allowed == _PUNCH_DGRAM_MAX
        assert node._punch_datagram_allowed(("203.0.113.9", 1))
        await node.stop()

    async def test_nor_does_an_ipv6_customer_s_own_block(self):
        node, _fake = await make_node()
        allowed = sum(node._punch_datagram_allowed((f"2001:db8::{n:x}", 9001))
                      for n in range(1, _PUNCH_DGRAM_MAX * 3))
        assert allowed == _PUNCH_DGRAM_MAX
        await node.stop()

    async def test_forged_addresses_meet_a_ceiling_a_real_punch_does_not(self, world):
        node, _fake = await make_node()
        state = _PunchState(world.member.id, "203.0.113.9:40000", "")
        state.deadline = time.monotonic() + 60
        node._punch_pending[world.member.id] = state
        allowed = sum(node._punch_datagram_allowed((f"10.{n >> 8}.{n & 255}.1", 1))
                      for n in range(_PUNCH_DGRAM_TOTAL * 2))
        assert allowed == _PUNCH_DGRAM_TOTAL
        assert node._punch_datagram_allowed(("203.0.113.9", 40000))
        await node.stop()


class TestTheVersionByte:
    @pytest.mark.parametrize("version", [0, 2, 255])
    def test_another_protocol_s_frame_is_not_read_as_ours(self, version):
        raw = bytearray(Packet.create(1, b"\1" * 20, b"\2" * 20, b"x").pack())
        assert Packet.unpack(bytes(raw)).payload == b"x"
        raw[0] = version
        with pytest.raises(PacketError):
            Packet.unpack(bytes(raw))


class TestWhatTheStoreMakesOfARevocation:
    """`CertStore` alone, on the edges of each of its answers."""

    def _store(self, world, **bounds):
        store = CertStore(NodeID.generate(), **bounds)
        store.add_root(world.root.id)
        for cert in (world.root_cert, world.member_cert, world.third_cert):
            store.add(cert)
        return store

    def test_an_issuer_of_a_shortened_chain_reaches_its_member(self, world):
        store = self._store(world)
        store.lineage.record(world.member.id.raw, (world.middle.id.raw,))
        assert store.revoke(world.middle.revokes(world.member.id),
                            verify_signature)["reaches"]
        assert not store.revoke(world.middle.revokes(world.third.id),
                                verify_signature)["reaches"]

    def test_disowned_is_taken_back_and_nothing_left(self, world):
        store = self._store(world)
        assert not store.is_disowned(world.member.id)
        assert not store.is_disowned(world.stranger.id), "never admitted"
        store.revoke(world.stranger.revokes(world.member.id), verify_signature)
        assert not store.is_disowned(world.member.id), "its chain still holds"
        store.revoke(world.root.revokes(world.member.id), verify_signature)
        assert store.is_disowned(world.member.id)

    def test_what_was_signed_after_is_not_taken_back(self, world):
        store = self._store(world)
        at = world.member_cert.issued_at
        store.revoke(world.third.revokes(world.member.id, issued_at=at - 1),
                     verify_signature)
        assert not store.took_back(world.third.id, world.member_cert)
        store.revoke(world.third.revokes(world.member.id, issued_at=at),
                     verify_signature)
        assert store.took_back(world.third.id, world.member_cert)

    def test_a_table_full_of_what_the_root_said_stays_whole(self, world):
        store = self._store(world, max_revocations=2)
        for _ in range(4):
            assert store.revoke(world.root.revokes(NodeID.generate()),
                                verify_signature)
        assert len(store.revocations()) == 4

    def test_strangers_give_way_before_members_when_full(self, world):
        store = self._store(world, max_revocations=2)
        said = [world.third.revokes(world.member.id),
                world.third.revokes(world.deep.id)]
        for record in (*said, world.stranger.revokes(world.deep.id)):
            store.revoke(record, verify_signature)
        assert store.revocations() == said

    def test_the_bound_holds_for_a_file_too(self, world, tmp_path, monkeypatch):
        store = self._store(world)
        for _ in range(5):
            store.revoke(world.stranger.revokes(NodeID.generate()),
                         verify_signature)
        store.save(str(tmp_path / "certs"))
        monkeypatch.setattr(cert_store_module, "MAX_STRANGER_REVOCATIONS", 2)
        again = CertStore.load(str(tmp_path / "certs"), NodeID.generate())
        assert len(again.revocations()) == 2


class TestTakingBackWhatWeShortened:
    """A chain this node shortened hangs from it directly, so a revocation above
    it has to be passed on by hand."""

    async def _shortened(self):
        node, fake = await make_node()
        middle, member = Person(), Person()
        node._cert_store.add(node._identity.issue_cert(middle.id, middle.pub))
        node._cert_store.add(node._identity.issue_cert(member.id, member.pub))
        node._cert_store.lineage.record(member.id.raw, (middle.id.raw,))
        link_as(node._peers[0], member)
        return node, middle, member

    async def test_the_member_goes_with_whoever_invited_it(self):
        node, middle, member = await self._shortened()
        said, dirty = [], []
        node._announce_revocation = said.append
        node._note_cert_change = lambda: dirty.append(1)
        assert node._take_back(member.id) is True
        await settle(node)
        assert node._cert_store.is_disowned(member.id)
        assert said and dirty
        assert not node._cert_store.lineage.ancestors(member.id.raw)
        assert not any(p.authenticated_id == member.id for p in node._peers)
        await node.stop()

    async def test_nobody_takes_back_themselves(self):
        node, _middle, _member = await self._shortened()
        assert node._take_back(node.id) is False
        assert node._cert_store.get_chain_to_root(node.id) is not None
        await node.stop()

    async def test_one_admitted_by_another_hand_keeps_those_below(self):
        """The issuer we lost is still a member by somebody else."""
        node, middle, member = await self._shortened()
        other = Person()
        node._cert_store.add_root(other.id)
        node._cert_store.add_all([other.own_cert(), other.admits(middle)])
        assert node.console_revoke_member(middle.id.raw.hex())
        assert not node._cert_store.is_disowned(member.id)
        await node.stop()


async def test_an_address_the_network_named_is_dialled_if_its_medium_allows():
    manager = TransportManager()
    manager.register("tcp", FakeTransport, FakeUDPServer)
    manager.register("spool", SpoolTransport, SpoolServer)
    node = MeshNode(manager)
    assert node._may_dial(None, "tcp://192.0.2.4:9000")
    assert not node._may_dial(None, "spool:///tmp/x")


@pytest.mark.parametrize("ptype, charged", [
    (node_module.CERT_REVOKE, True),            # re-sent in its own name
    (node_module.DIR_STORE, False),             # carried for somebody
])
async def test_only_what_a_link_answers_for_is_charged_to_it(world, ptype, charged):
    node, _fake = await world.node_behind_relay()
    counted = []
    node._charge_abuse = counted.append
    node._charge_author(node._peers[0], Packet.create(
        ptype, world.relay.id.raw, node.id.raw, b"x"))
    assert bool(counted) is charged
    await node.stop()


class TestAnAllowanceComesBack:
    """A budget that never resets is a switch: spent once, shut for good."""

    @staticmethod
    def _clock(monkeypatch):
        now = [5000.0]
        monkeypatch.setattr(node_module.time, "monotonic", lambda: now[0])
        return now

    async def test_for_datagrams_from_anywhere(self, monkeypatch):
        node, _fake = await make_node()
        now = self._clock(monkeypatch)
        spray = [(f"10.{n >> 8}.{n & 255}.1", 1)
                 for n in range(_PUNCH_DGRAM_TOTAL + 1)]
        assert [node._punch_datagram_allowed(a) for a in spray][-1] is False
        now[0] += node_module._PUNCH_DGRAM_WINDOW + 1
        assert node._punch_datagram_allowed(("203.0.113.9", 1))
        await node.stop()

    async def test_for_end_to_end_handshakes_in_a_table_that_stays_small(
            self, monkeypatch):
        node, _fake = await make_node()
        now = self._clock(monkeypatch)
        monkeypatch.setattr(node_module, "_MSG_DEDUP_MAX", 4)
        peer, sender = node._peers[0], NodeID.generate()
        for _ in range(_E2E_RATE_PER_SENDER):
            assert node._e2e_handshake_allowed(peer, sender)
        assert not node._e2e_handshake_allowed(peer, sender)
        now[0] += node_module._E2E_RATE_WINDOW + 1
        assert node._e2e_handshake_allowed(peer, sender)
        for _ in range(9):
            node._e2e_handshake_allowed(peer, NodeID.generate())
        assert len(node._e2e_sender_rate) == 4
        await node.stop()


async def test_a_medium_without_addresses_has_only_the_common_ceiling():
    node, _fake = await make_node()
    node._peers.clear()
    for _ in range(_MAX_UNAUTH_PER_SOURCE + 4):
        await node._on_new_transport(FakeTransport())
    assert len(node._peers) == _MAX_UNAUTH_PER_SOURCE + 4
    await node.stop()


def test_a_v1_welcome_from_a_host_whose_chain_ran_out_is_not_taken(world, monkeypatch):
    assert MeshNode._chain_holds(world.member_chain, world.member.id)
    late = max(c.expires_at for c in world.member_chain) + 1
    monkeypatch.setattr("src.cert.time.time", lambda: late)
    assert not MeshNode._chain_holds(world.member_chain, world.member.id)

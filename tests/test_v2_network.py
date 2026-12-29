"""
Who belongs to a network of protocol v2, as several nodes live it.

``test_proto2_registry.py`` holds the documents and what they decide. Here they
travel: a decision taken on one machine is acted on by every other, a node that
was away learns it from anybody, and a restart changes none of it.
"""
import asyncio
import time

import pytest

from src import accusation
from src.mesh.constants import V2_ORPHAN_SECONDS
from src.mesh.links import LOST
from src.node import ABUSE_REPORT, MeshNode
from src.packet import Packet
from src.proto2 import documents as docs
from src.proto2.registry import NotAllowed
from tests.air import Air, stores
from tests.network_kit import (as_v1, connect, designate, enrol, linked, talking,
                               trust_v1, until, v1_members)

ROOT, ONE, TWO, THREE = ("93.184.216.%d" % n for n in (1, 2, 3, 4))
DAY = 86400


@pytest.fixture
async def air():
    air = Air()
    yield air
    await air.stop()


async def _network(air, *ips):
    """A root and members, all linked to it."""
    root = air.node(ROOT)
    others = [air.node(ip) for ip in ips]
    await air.start()
    enrol(root, *others)
    for node in others:
        await connect(node, root, root.air_uri)
    return root, *others


def _hex(node) -> str:
    return node.id.raw.hex()


def _bans(node, other) -> bool:
    return node._registry.is_banned(other._registry.own)


class TestABan:
    async def test_it_reaches_everybody_and_nobody_lets_the_node_back(self, air):
        """The point of the whole of it: the banned node is out everywhere, by
        whatever door it tries, without anybody telling each machine."""
        root, one, two, out = await _network(air, ONE, TWO, THREE)
        await connect(out, one, one.air_uri)
        await connect(two, one, one.air_uri)
        await talking(two, out)
        await root.ban_member(_hex(out))
        for node in (root, one, two):
            await until(lambda n=node: _bans(n, out), what="the ban")
            await until(lambda n=node: not linked(n, out), what="the link's end")
            await until(lambda n=node: not n._sessions2.has(out.id.raw),
                        what="the session's end")
        for node in (root, one, two):
            assert await out._open_dial(node.id, _hex(node), node.air_uri, 3,
                                        False) is None
            assert not linked(node, out)
        # They do not go after it either.
        await asyncio.sleep(0.3)
        for node in (root, one, two):
            assert not node._link_book.wants(out.id, LOST)
            assert not any(client == node.air_ip and address.startswith(THREE)
                           for client, address in air.dialled)

    async def test_a_node_that_was_away_learns_it_from_anybody(self, air):
        root, one, two, out = await _network(air, ONE, TWO, THREE)
        air.cut(two)
        await until(lambda: not two._sealed_peers(), what="the cut")
        for node in (root, one, out):
            two._link_book.forget(node.id)
        await root.ban_member(_hex(out))
        await until(lambda: _bans(one, out), what="the ban at one")
        assert not _bans(two, out)
        two._known_addresses = lambda node: []          # not from the root
        await connect(two, one, one.air_uri)
        await until(lambda: _bans(two, out), what="the ban, from a plain member")

    async def test_it_goes_from_neighbour_to_neighbour(self, air):
        root, one, two, out = await _network(air, ONE, TWO, THREE)
        air.cut(two)
        await until(lambda: not two._sealed_peers(), what="the cut")
        two._known_addresses = lambda node: []
        await connect(two, one, one.air_uri)        # its only way to the root
        await root.ban_member(_hex(out))
        await until(lambda: _bans(two, out), what="the ban, two steps away")

    async def test_it_works_while_the_root_is_gone(self, air):
        root, deputy, one, out = await _network(air, ONE, TWO, THREE)
        await designate(root, deputy)
        await connect(deputy, one, one.air_uri)
        await connect(out, one, one.air_uri)
        await until(lambda: one._registry.authority.in_office(deputy._registry.own),
                    what="the designation")
        air.nodes.remove(root)
        await root.stop()
        await deputy.ban_member(_hex(out))
        await until(lambda: _bans(one, out) and not linked(one, out), what="the ban")

    async def test_lifting_it_lets_the_node_back(self, air):
        root, one = await _network(air, ONE)
        await root.ban_member(_hex(one))
        await until(lambda: not linked(root, one), what="the ban")
        await root.ban_member(_hex(one), lift=True)
        assert not _bans(root, one)
        await connect(one, root, root.air_uri)

    async def test_an_ordinary_member_cannot_ban(self, air):
        root, one, two = await _network(air, ONE, TWO)
        with pytest.raises(NotAllowed):
            await one.ban_member(_hex(two))
        assert not _bans(one, two) and linked(root, two)

    async def test_the_banned_node_says_so_to_its_operator(self, air):
        """It is told when it comes back, and nobody else is accused."""
        root, one = await _network(air, ONE)
        await root.ban_member(_hex(one))
        await until(lambda: not linked(root, one), what="the ban")
        await until(lambda: not linked(one, root), what="its end of it")
        await one._open_dial(root.id, _hex(root), root.air_uri, 3, False)
        assert "banned" in " ".join(r["reason"] for r in one.handshake_refusals())


class TestRemovingWhoInvited:
    async def _with_a_guest_of(self, air):
        root, deputy, host = await _network(air, ONE, TWO)
        await designate(root, deputy)
        guest = air.node(THREE)
        await air.start(guest)
        now = int(time.time())
        member = deputy._registry.sign_member(
            deputy._identity, guest._registry.own, now)
        guest._registry.adopt_first(deputy._registry.authority)
        guest._registry.absorb(docs.MEMBER, member.raw, now)
        await connect(guest, root, root.air_uri)
        await until(lambda: any(m.subject == guest._registry.own for m in
                                root._registry.members(now)), what="its membership")
        return root, deputy, guest

    async def test_those_it_let_in_have_a_moment_and_then_go(self, air, monkeypatch):
        monkeypatch.setattr("src.mesh.network.V2_ORPHAN_SECONDS", 3.0)
        root, deputy, guest = await self._with_a_guest_of(air)
        falls = root.network_falls_with(_hex(deputy))
        assert [row["node"] for row in falls["members"]] == [_hex(guest)]
        await root.change_authority(remove=[_hex(deputy)])
        await until(lambda: not linked(root, deputy), what="the deputy's end")
        await asyncio.sleep(1.5)
        assert linked(root, guest), "cut before anybody could sign for it again"
        await until(lambda: not linked(root, guest), what="the end of the moment")

    async def test_their_sessions_end_too(self, air):
        root, deputy, guest = await self._with_a_guest_of(air)
        one = next(n for n in air.nodes if n.air_ip == TWO)
        await talking(guest, one)
        await root.change_authority(remove=[_hex(deputy)])
        await until(lambda: not one._sessions2.has(guest.id.raw), what="the end")

    async def test_those_the_operator_keeps_stay(self, air, monkeypatch):
        monkeypatch.setattr("src.mesh.network.V2_ORPHAN_SECONDS", 0.5)
        root, deputy, guest = await self._with_a_guest_of(air)
        await root.change_authority(remove=[_hex(deputy)], keep=[_hex(guest)])
        await until(lambda: not linked(root, deputy), what="the deputy's end")
        await asyncio.sleep(2.0)
        assert linked(root, guest) and linked(guest, root)

    async def test_retiring_one_takes_nothing_away(self, air):
        root, deputy, guest = await self._with_a_guest_of(air)
        await root.change_authority(retire=[_hex(deputy)])
        await until(lambda: not deputy._registry.authority.in_office(
            deputy._registry.own), what="its retirement")
        await asyncio.sleep(0.2)
        assert linked(root, deputy) and linked(root, guest)
        with pytest.raises(NotAllowed):
            await deputy.ban_member(_hex(guest))

    def test_the_moment_is_a_minute(self):
        assert V2_ORPHAN_SECONDS == 60


class TestMembershipLasts:
    async def test_it_is_renewed_before_it_ends(self, air):
        root, one = air.node(ROOT), air.node(ONE)
        await air.start()
        enrol(root)
        now = int(time.time())
        old = root._registry.sign_member(root._identity, one._registry.own,
                                         now - 200 * DAY)
        one._registry.adopt_first(root._registry.authority)
        one._registry.absorb(docs.MEMBER, old.raw, now)
        assert one._registry.wants_renewal(now)
        await connect(one, root, root.air_uri)
        await talking(one, root)
        await one._ask_renewal()
        await until(lambda: not one._registry.wants_renewal(now), what="the new one")
        new = one._registry.member_of(one._registry.own, now)
        assert new.expires_at > old.expires_at

    async def test_nobody_renews_for_a_member_that_is_not_due(self, air):
        root, one = await _network(air, ONE)
        await talking(one, root)
        now = int(time.time())
        held = root._registry.member_of(one._registry.own, now)
        await root._renew_for(one.id)
        assert root._registry.member_of(one._registry.own, now) == held

    async def test_a_link_ends_when_its_membership_does(self, air):
        root, one = air.node(ROOT), air.node(ONE)
        await air.start()
        enrol(root)
        now = int(time.time())
        days = root._registry.authority.member_days
        short = root._registry.sign_member(root._identity, one._registry.own,
                                           now - days * DAY + 3)
        one._registry.adopt_first(root._registry.authority)
        one._registry.absorb(docs.MEMBER, short.raw, now)
        one._ask_renewal = root._renew_for = _nothing
        await connect(one, root, root.air_uri)
        await until(lambda: not linked(root, one), 12, "the end of the membership")


async def _nothing(*_a):
    return None


class TestARestart:
    async def test_the_network_is_kept(self, tmp_path):
        air = Air()
        try:
            root = air.node(ROOT, **stores(tmp_path, "root"))
            one = air.node(ONE)
            await air.start()
            made = await root.create_network("home")
            assert made["on_disk"]
            enrol(root, one)
            await root._keep_network()
            await root.ban_member(one._registry.own.hex())
            before = root.network_status()
            await root.stop()
            again = air.node(ROOT, **stores(tmp_path, "root"))
            assert again.network_status() == before
            assert _bans(again, one)
            assert before["name"] == "home" and before["is_root"]
        finally:
            await air.stop()

    async def test_a_power_cut_right_after_founding_loses_nothing(self, tmp_path):
        """What ``create_network`` said was kept is on the disk when it returns:
        nothing here stops the node cleanly."""
        node = MeshNode(Air().node(ROOT)._transport_manager, **stores(tmp_path, "n"))
        assert (await node.create_network("home"))["on_disk"]
        again = MeshNode(Air().node(ROOT)._transport_manager, **stores(tmp_path, "n"))
        assert again._registry.net == node._registry.net is not None

    async def test_a_disk_that_refuses_is_said(self, tmp_path, monkeypatch):
        node = MeshNode(Air().node(ROOT)._transport_manager, **stores(tmp_path, "n"))
        noted = []
        monkeypatch.setattr("src.faults.note", lambda where, exc: noted.append(where))

        def full(*_a):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(node._network_store, "save", full)
        assert (await node.create_network("home"))["on_disk"] is False
        assert noted == ["writing the network store"]
        assert node._network_dirty, "it will not be tried again"

    async def test_what_nobody_can_read_is_set_aside_not_overwritten(self, tmp_path):
        where = stores(tmp_path, "n")
        node = MeshNode(Air().node(ROOT)._transport_manager, **where)
        await node.create_network("home")
        path = where["network_store_path"]
        with open(path, "rb") as f:
            good = f.read()
        with open(path, "wb") as f:
            f.write(good[:-40] + bytes(40))
        again = MeshNode(Air().node(ROOT)._transport_manager, **where)
        assert again._registry.authority is None
        kept = [p.name for p in tmp_path.iterdir() if p.name.startswith("n.network")
                and p.name != "n.network"]
        assert kept, "the file a person could have recovered is gone"


class TestWhichNetworkIsOurs:
    async def test_a_v1_node_follows_its_own_root(self, air):
        root, one = air.node(ROOT), air.node(ONE)
        await air.start()
        v1_members(root, one)
        root._cert_add(one._identity.self_signed_cert())
        await connect(one, root, root.air_uri)
        await root.create_network("home", members=[_hex(one)])
        await until(lambda: one._registry.net == root._registry.net,
                    what="the adoption")
        assert root._registry.legacy_allowed, "a mesh with v1 in it starts open"
        await until(lambda: one._registry.own_credential(int(time.time())),
                    what="its membership")

    async def test_with_two_roots_it_asks(self, air):
        """Adopting the first that comes would let the root of one network take
        the members of another."""
        root, other, one = air.node(ROOT), air.node(TWO), air.node(ONE)
        await air.start()
        v1_members(root, one)
        trust_v1(one, other)
        await connect(one, root, root.air_uri)
        await root.create_network("home")
        await until(lambda: one.network_status()["offers"], what="the offer")
        assert one._registry.authority is None
        [offer] = one.network_status()["offers"]
        assert offer["name"] == "home"
        with pytest.raises(NotAllowed):
            one.adopt_network("ab" * 32)
        one.adopt_network(offer["net"])
        assert one._registry.net == root._registry.net

    async def test_somebody_else_s_root_is_not_even_offered(self, air):
        one, stranger = air.node(ONE), air.node(TWO)
        enrol(stranger)
        one._consider_network(stranger._registry.authority)
        assert one._registry.authority is None
        assert one.network_status()["offers"] == []

    async def test_a_fresh_node_founds_one_without_v1(self, air):
        node = air.node(ROOT)
        await node.create_network("new")
        assert node._registry.legacy_allowed is False
        assert not node._may_speak_v1(None)

    async def test_a_member_does_not_found_a_second(self, air):
        root, one = await _network(air, ONE)
        with pytest.raises(NotAllowed):
            await one.create_network("mine")
        with pytest.raises(NotAllowed):
            await root.create_network("again")
        old, head = air.node(TWO), air.node(THREE)
        v1_members(head, old)
        with pytest.raises(NotAllowed):
            await old.create_network("mine")

    async def test_leaving_ends_the_links_it_gave(self, air):
        root, one = await _network(air, ONE)
        one.forget_network()
        await until(lambda: not linked(one, root), what="the link's end")
        assert one._registry.authority is None


class TestClosingVersion1:
    async def test_everybody_refuses_v1_once_it_is_said(self, air):
        root, deputy = air.node(ROOT), air.node(ONE)
        old = as_v1(air.node(TWO))
        await air.start()
        v1_members(root, deputy, old)
        for node in (root, deputy):
            for other in (root, deputy, old):
                node._cert_add(root._cert_store.certs_for(other.id)[0])
        await connect(deputy, root, root.air_uri)
        await connect(old, deputy, deputy.air_uri)
        await root.create_network("home", members=[_hex(deputy)])
        await until(lambda: deputy._registry.own_credential(int(time.time())),
                    what="the deputy's membership")
        assert linked(deputy, old), "v1 is still allowed"
        await designate(root, deputy)
        with pytest.raises(NotAllowed):             # the old one is not ready
            await root.change_authority(legacy_allowed=False)
        ready = root.network_status()["not_ready"]
        assert [row["node"] for row in root.network_status()["known"]] == [_hex(old)]
        with pytest.raises(NotAllowed) as refusal:  # known by a certificate alone
            await root.change_authority(legacy_allowed=False, given_up=ready)
        assert refusal.value.why == "cuts_off"
        await root.change_authority(legacy_allowed=False, given_up=ready,
                                    cut_off=True)
        await until(lambda: not linked(deputy, old), what="the end of v1")


def _against(subject, *, by) -> bytes:
    return accusation.build(subject.id, by._identity.dsa_public_key,
                            by._identity.sign, kind=accusation.KIND_FLOOD)


async def _accuse(node, neighbour, raw: bytes) -> None:
    peer = next(p for p in node._peers if p.authenticated_id == neighbour.id)
    await node._handle_abuse_report(peer, Packet.create(
        ABUSE_REPORT, neighbour.id.raw, node.id.raw, raw, ttl=1))


class TestTheMeshBehindIt:
    """What the routing and the reputation ask of a membership."""

    async def test_a_lookup_finds_a_member_nobody_told_us_about(self, air):
        root, one, two = await _network(air, ONE, TWO)
        one._routing.remove(two.id)
        found = await one._kad_query_node(root.id, two.id)
        assert two.id in [entry.node_id for entry in found]
        assert one._routing.contains(two.id)

    async def test_a_lookup_does_not_take_a_node_that_is_no_member(self, air):
        root, one = await _network(air, ONE)
        stranger = air.node(TWO)
        root._routing.add(stranger.id, [stranger.air_uri],
                          stranger._identity.dsa_public_key)
        await one._kad_query_node(root.id, stranger.id)
        assert not one._routing.contains(stranger.id)

    async def test_a_member_s_word_against_somebody_is_heard(self, air):
        root, one, two = await _network(air, ONE, TWO)
        subject = air.node(THREE)
        await _accuse(root, one, _against(subject, by=one))
        assert root._reputation.score(subject.id) > 0

    async def test_a_stranger_s_is_not(self, air):
        root, one = await _network(air, ONE)
        subject, stranger = air.node(THREE), air.node(TWO)
        await _accuse(root, one, _against(subject, by=stranger))
        assert root._reputation.score(subject.id) == 0

    async def test_a_neighbour_proves_the_address_we_listen_on(self, air):
        """The greeting of a v2 node names nobody, so the one that dials back has
        to have it prove itself: without this no node ever knows that the
        Internet can reach it."""
        root, one = await _network(air, ONE)
        root._inbound_schemes.clear()
        assert not root._own.is_proved("tcp", 443, ROOT, [ROOT])
        assert await root.probe_reachability() == 1
        await until(lambda: root._own.is_proved("tcp", 443, ROOT, [ROOT]), what="the proof")
        assert root.relay_capable()

    async def test_another_node_behind_our_address_proves_nothing(self, air):
        root, one = await _network(air, ONE)
        await root._transport_manager.stop_listen(root.air_uri)
        neighbour = air.node(ROOT)
        await air.start(neighbour)
        enrol(root, neighbour)
        root._transport_manager.reachability = lambda ctx: []
        answers = []
        real = root._handle_reach_probe_ack

        async def heard(peer, packet):
            answers.append(packet)
            await real(peer, packet)
        root._handle_reach_probe_ack = heard
        await one._reach_probe_answer(
            next(p for p in one._peers if p.authenticated_id == root.id),
            root.id.raw, "tcp", ROOT, 443)
        await asyncio.sleep(0.2)
        assert not root._own.is_proved("tcp", 443, ROOT, [ROOT])


class TestWhatIsShown:
    async def test_a_retired_inviter_whose_membership_ended_is_still_listed(self, air):
        """It is in nobody's hands but the root's: hidden, it could be neither
        named again nor taken off the list."""
        root, other = air.node(ROOT), air.node(ONE)
        now, keys = int(time.time()), root._registry
        pub = other._identity.dsa_public_key
        keys.sign_authority(root._identity, now - 9 * DAY, network_name="home",
                            member_days=1, designate=[pub])
        keys.sign_authority(root._identity, now - 5 * DAY, retire=[other._registry.own])
        assert other._registry.own not in {m.subject for m in keys.members(now)}
        [row] = [r for r in root.network_status()["members"] if r["node"] == _hex(other)]
        assert (row["role"], row["retired"], row["expires_at"]) == ("retired", True, None)
        await root.change_authority(drop=[_hex(other)])
        assert _hex(other) not in {r["node"] for r in root.network_status()["members"]}

    async def test_a_name_another_node_signed_cannot_act_on_a_screen(self, air):
        """A network of an older version, or a hostile root, signs what it likes."""
        root, one = air.node(ROOT), air.node(ONE)
        raw = docs.Authority.make(
            root._identity, root_pub=root._identity.dsa_public_key, epoch=1,
            issued_at=int(time.time()), legacy_allowed=True, member_days=30,
            network_name="Ho\x1b[2Jme\u202e", listed=())
        one._registry.adopt_first(raw)
        assert one.network_status()["name"] == "Ho\ufffd[2Jme\ufffd"

    async def test_a_machine_of_version_1_that_is_off_can_be_let_in(self, air):
        """Seen on the page by its certificate alone: the button has to work."""
        root, one = air.node(ROOT), air.node(ONE)
        v1_members(root, one)
        await root.create_network("home")
        [row] = root.network_status()["known"]
        assert row["node"] == _hex(one)
        await root.accept_member(row["node"])
        status = root.network_status()
        assert _hex(one) in {r["node"] for r in status["members"]} and not status["known"]


class TestTheWayBackIn:
    async def test_a_node_that_is_alone_dials_its_entry_points(self, air):
        root, one = await _network(air, ONE)
        await until(lambda: one._registry.own_credential(int(time.time())),
                    what="the membership")
        one.set_entry_points([root.air_uri])
        one._never_dialled = root._never_dialled = lambda node_id: True
        for peer in list(one._peers):
            one._end_link(peer, "cut by the test")
        await until(lambda: linked(one, root), what="the entry point")

    async def test_and_one_that_never_had_a_link_does_too(self, air):
        """The loop that does it slept until a link opened."""
        dialled, node = [], air.node(ONE, listen=False)

        async def dial(node_id, name, uri, *_):
            dialled.append(uri)

        node._open_dial = dial
        await air.start()
        node.set_entry_points(["tcp://93.184.216.9:443"])
        await until(lambda: dialled, what="the dial")

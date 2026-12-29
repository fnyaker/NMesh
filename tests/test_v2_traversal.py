"""Two nodes that nobody can dial, and the boxes in front of them.

Everything but the wire is real: sealed links to a relay, an end-to-end session
through it, the UDP listener with its reliability layer. The boxes are
``tests/boxes.py``; ``tests/lab/test_boxes.py`` does the same with the kernel's.
"""
import asyncio
import contextvars
import time

import pytest

import src.mesh.traversal as traversal
from src.mesh.constants import (V2_MEET_CANDIDATES, V2_MEET_LEARNED,
                                V2_MEET_PER_PEER, V2_MEET_ROUNDS,
                                V2_MEETINGS_ANSWERED, V2_OUTSIDE_PER_SOURCE)
from src.node_id import NodeID
from src.proto2 import meeting as meet
from src.proto2 import sessions as table
from src.proto2.meeting import Candidate, Kind
from tests.air import Air
from tests.boxes import Boxes, documentation_is_public
from tests.network_kit import connect, enrol, linked, talking, until

R, W = "198.51.100.1", "198.51.100.2"           # the relay, and a second witness
HOME, OFFICE = "203.0.113.1", "203.0.113.200"


@pytest.fixture
async def world(monkeypatch):
    documentation_is_public(monkeypatch)
    air, net = Air(), Boxes()
    yield World(air, net)
    await air.stop()


class World:
    def __init__(self, air, net) -> None:
        self.air, self.net = air, net

    async def build(self, home=None, office=None, *, a_ip="192.168.1.10",
                    b_ip="10.0.0.10", larger="a"):
        """``a`` and ``b`` behind their boxes, each linked to ``r`` over TCP. The
        larger id, which opens the link, is ``larger``'s."""
        a = self.air.node(a_ip, listen=False)
        b = self.air.node(b_ip, listen=False)
        if (a.id.raw > b.id.raw) != (larger == "a"):
            a, b = b, a
        r, w = self.air.node(R), self.air.node(W)
        await self.air.start()
        self.net.plug(a, a_ip, home)
        self.net.plug(b, b_ip, office)
        self.net.plug(r, R)
        self.net.plug(w, W)
        enrol(r, a, b, w)
        for node in (w, a, b):
            # A meeting is what a test asks for, and no other.
            node._maybe_upgrade_path = lambda *_args, **_how: None
            await connect(node, r, r.air_uri)
            for place, ip in ((r, R), (w, W)) if node is not w else ():
                node._routing.add(place.id, [f"udp://{ip}:9001"],
                                  place._identity.dsa_public_key)
        self.a, self.b, self.r, self.w = a, b, r, w
        return a, b, r

    def probes(self, node) -> list:
        return [to for who, data, to in self.net.sent
                if who is node and data[:4] == meet.PROBE_MAGIC]


async def _talk(a, b) -> None:
    for one, other in ((a, b), (b, a)):
        await one.send_data(other.id, b"a word")
        sender, data = await asyncio.wait_for(other.receive_data(), 10)
        assert (sender, bytes(data)) == (one.id, b"a word")


async def _met(a, b, timeout=10.0):
    link = await a._meet(b.id, timeout)
    assert link is not None and link.authenticated_id == b.id, (
        a._traversal_status(), b._traversal_status())
    assert link.transport.scheme() == "udp" and link.sealed is not None
    await until(lambda: linked(b, a), what="the link at the other end")
    await until(lambda: not a._meetings and not b._meetings, what="the end of it")
    return link


@pytest.mark.parametrize("larger", ["a", "b"])
@pytest.mark.parametrize("home, office", [
    (("keep", "port"), ("keep", "port")),
    (("cone", "port"), ("cone", "port")),
    (("cone", "address"), ("keep", "port")),
    (("each", "port"), ("cone", "address")),
    (("each", "port"), ("cone", "all")),
    (("count", "port"), ("cone", "port")),
], ids=["both-keep-the-port", "both-change-the-port", "address-restricted",
        "symmetric-and-address-restricted", "symmetric-and-full-cone",
        "a-counting-one-and-port-restricted"])
async def test_two_boxes_let_a_link_through(world, home, office, larger):
    a, b, r = await world.build(world.net.box(HOME, *home),
                                world.net.box(OFFICE, *office), larger=larger)
    asked = time.monotonic()
    await _met(a, b)
    assert time.monotonic() - asked < 5.0
    assert a._punch_stats == {"attempted": 1, "completed": 1, "failed": 0}
    assert b._punch_stats == {"attempted": 1, "completed": 1, "failed": 0}


async def test_two_symmetric_boxes_fail_cleanly_and_stay_relayed(world):
    a, b, r = await world.build(world.net.box(HOME, "each", "port"),
                                world.net.box(OFFICE, "each", "port"))
    links = len(a._peers), len(b._peers)
    assert await a._meet(b.id, 12.0) is None
    await until(lambda: not b._meetings, what="the end at the other side")
    assert a._traversal_status()["per_destination"] is True
    assert (len(a._peers), len(b._peers)) == links
    assert a._punch_stats["failed"] == b._punch_stats["failed"] == 1
    await _talk(a, b)
    # And it is not tried again at once, by either.
    sent = len(world.net.sent)
    assert await a._meet(b.id, 1.0) is None and await b._meet(a.id, 1.0) is None
    assert len(world.net.sent) == sent
    a._traversal_moved()                        # another network, another chance
    assert a._begin_meeting(b.id) is not None


async def test_ipv6_only_behind_firewalls(world):
    # The machine's own address goes through a firewall unchanged.
    a, b, r = await world.build(
        world.net.box("2001:db8:a::10", "keep", "port"),
        world.net.box("2001:db8:b::10", "keep", "port"),
        a_ip="2001:db8:a::10", b_ip="2001:db8:b::10")
    link = await _met(a, b)
    assert link.remote_addr == "udp://[2001:db8:b::10]:9001"
    assert not [d for _, d, _ in world.net.sent if d[:4] == meet.OUTSIDE_MAGIC]


async def test_the_same_local_network_is_used_directly(world):
    box = world.net.box(HOME, "each", "port")       # which would not let them back
    a, b, r = await world.build(box, box, b_ip="192.168.1.11")
    assert "192.168.1." in (await _met(a, b)).remote_addr


async def test_private_addresses_of_another_network_are_not_tried(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    await _met(a, b)
    assert {ip for node in (a, b) for ip, _ in world.probes(node)} == {HOME, OFFICE}


async def test_both_ask_at_once_and_one_link_comes(world):
    a, b, r = await world.build(world.net.box(HOME, "cone"),
                                world.net.box(OFFICE, "cone"))
    await talking(a, b)
    links = await asyncio.gather(a._meet(b.id, 10), b._meet(a.id, 10))
    assert all(links)
    await until(lambda: not a._meetings and not b._meetings, what="the end")
    for one, other in ((a, b), (b, a)):
        assert sum(p.authenticated_id == other.id for p in one._peers) == 1


_skew = contextvars.ContextVar("skew", default=0.0)


async def test_clocks_ten_minutes_apart(world, monkeypatch):
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + _skew.get())
    late, plug, node = _skew, world.net.plug, world.air.node

    # Whatever the machine at 10.0.0.10 starts, it starts with its own clock.
    def with_its_clock(who, ip, *rest):
        token = late.set(-595.0 if ip == "10.0.0.10" else 0.0)
        try:
            plug(who, ip, *rest)
        finally:
            late.reset(token)
    monkeypatch.setattr(world.net, "plug", with_its_clock)
    a, b, r = await world.build(world.net.box(HOME, "cone"),
                                world.net.box(OFFICE, "cone"))
    slow = a if a._local_ips == ["10.0.0.10"] else b
    on_meeting, seen = slow._on_meeting, []

    def on_its_clock(*args):
        token = late.set(-595.0)
        try:
            seen.append(time.time() - real())
            on_meeting(*args)
        finally:
            late.reset(token)
    monkeypatch.setattr(slow, "_on_meeting", on_its_clock)
    await _met(b if slow is a else a, slow)
    assert seen and seen[0] < -590


async def test_the_link_outlives_the_relay(world):
    a, b, r = await world.build(world.net.box(HOME, "cone"),
                                world.net.box(OFFICE, "cone"))
    await _met(a, b)
    world.air.cut(r)
    await r.stop()
    await until(lambda: not linked(a, r) and not linked(b, r), what="the relay gone")
    await _talk(a, b)


async def test_lost_datagrams_and_lost_messages_are_made_up_for(world):
    a, b, r = await world.build(world.net.box(HOME, "cone"),
                                world.net.box(OFFICE, "cone"))
    await talking(a, b)
    seen: dict = {}

    def every_first(sender, data, to):
        key = sender, data[:4], to
        seen[key] = seen.get(key, 0) + 1
        return seen[key] == 1
    world.net.lose = every_first
    replies, send = [], b._send_in_session

    async def loses_the_first(target, content, data, **how):
        if content == table.MEETING:
            replies.append(data)
            if len(replies) == 1:
                return
        await send(target, content, data, **how)
    b._send_in_session = loses_the_first
    await _met(a, b)
    assert len(replies) == 2


async def test_a_link_that_comes_late_still_comes(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    assert await a._meet(b.id, 0.0) is None
    await until(lambda: linked(a, b), what="the link nobody waited for")


async def test_a_mapping_in_a_box_is_not_an_address_to_keep(world):
    a, b, r = await world.build(world.net.box(HOME, "cone"),
                                world.net.box(OFFICE, "cone"))
    await _met(a, b)
    assert a._routing.get(b.id).addresses == []


async def test_a_dial_that_fails_ends_in_a_meeting(world):
    """The way it is really reached: a route wanted to a node nobody can dial."""
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    link = await a._ensure_route_to(b.id, 5.0)
    assert link is not None and link.met


# -- what somebody can make us do ---------------------------------------------

async def _asked_to_meet(world, candidates, times=1):
    """``b``, a member gone bad, sends ``a`` as many MEET as it likes."""
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    await talking(a, b)
    b._on_meeting = lambda *_: None
    for n in range(times):
        await b._send_in_session(a.id, table.MEETING, meet.Meet(
            n.to_bytes(8, "big"), b"s" * 32, tuple(candidates)).pack())
    return a, b


async def test_a_member_buys_few_datagrams_towards_somebody_else(world):
    victim = [Candidate(Kind.OUTSIDE, "192.0.2.9", 4000 + n) for n in range(8)]
    a, b = await _asked_to_meet(world, victim, times=40)
    await until(lambda: a._meetings, what="the meeting")
    await until(lambda: not a._meetings, 15, what="the end of it")
    sent = [d for who, d, to in world.net.sent if who is a and to[0] == "192.0.2.9"]
    most = V2_MEET_PER_PEER * (V2_MEET_CANDIDATES + V2_MEET_LEARNED) * len(
        V2_MEET_ROUNDS)
    assert 0 < len(sent) <= most
    assert {len(d) for d in sent} == {38}
    assert a._punch_stats["attempted"] == V2_MEET_PER_PEER


async def test_private_addresses_are_refused_from_somebody_elsewhere(world):
    a, b = await _asked_to_meet(world, [
        Candidate(Kind.OUTSIDE, "10.9.9.9", 4053), Candidate(Kind.LOCAL, "172.16.0.1", 4053)])
    await until(lambda: a._meetings, what="the meeting")
    await asyncio.sleep(0.5)
    assert world.probes(a) == []


async def test_only_so_many_meetings_are_answered_at_once(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    message = meet.Meet(b"m" * 8, b"s" * 32, ()).pack()
    for n in range(50):
        a._on_meeting(NodeID(bytes([n]) * 20), b"", message)
    assert len(a._meetings) == V2_MEETINGS_ANSWERED


async def test_the_switch_and_the_listener_decide(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    a.console_set_punch_enabled(False)
    assert await a._meet(b.id, 1.0) is None
    a._on_meeting(b.id, b"", meet.Meet(b"m" * 8, b"s" * 32, ()).pack())
    a.handle_udp_datagram(meet.ask_outside(b"n" * 12), ("192.0.2.9", 5))
    assert not a._meetings and not world.net.sent
    assert a._traversal_status()["reason"] == "hole punching is off"
    a.console_set_punch_enabled(True)
    assert a._traversal_status()["ready"]
    assert a._begin_meeting(b.id) is not None
    a.console_set_punch_enabled(False)
    await until(lambda: not a._meetings, what="the meeting dropped")
    a._udp_server, listener = None, a._udp_server
    a.console_set_punch_enabled(True)
    assert await a._meet(b.id, 1.0) is None
    assert "UDP" in a._traversal_status()["reason"]
    a._udp_server = listener


async def test_a_meeting_cancelled_before_it_began_leaves_nothing(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    waiting = asyncio.create_task(a._meet(b.id, 5.0))
    going = a._begin_meeting(b.id)
    going.task.cancel()
    await asyncio.wait_for(waiting, 5)
    assert not a._meetings or a._meetings[b.id] is not going


# -- where we are seen from ------------------------------------------------------

async def test_a_node_says_where_it_sees_somebody_and_never_more_than_it_is_asked(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    for port in range(100):
        r.handle_udp_datagram(meet.ask_outside(b"n" * 12), ("192.0.2.9", 1000 + port))
    told = [d for who, d, to in world.net.sent if who is r and to[0] == "192.0.2.9"]
    assert len(told) == V2_OUTSIDE_PER_SOURCE
    assert max(map(len, told)) <= len(meet.ask_outside(b"n" * 12))
    assert meet.read_outside(told[0]) == (b"n" * 12, ("192.0.2.9", 1000))


async def test_only_the_place_asked_is_believed(world):
    a, b, r = await world.build(world.net.box(HOME, "cone"), world.net.box(OFFICE))
    lie = ("192.0.2.9", 9)

    def others_answer(sender, data, to):
        if sender.node is a and data[:4] == meet.OUTSIDE_MAGIC:
            number = meet.read_ask(data)
            a.handle_udp_datagram(meet.tell_outside(number, lie), ("192.0.2.66", 9001))
            a.handle_udp_datagram(meet.tell_outside(b"x" * 12, lie), to)
        return False
    world.net.lose = others_answer
    assert await a._outside() == ((HOME if a._local_ips == ["192.168.1.10"]
                                   else OFFICE, 29001 if a._local_ips ==
                                   ["192.168.1.10"] else 9001),) * 2


async def test_stun_is_asked_only_for_what_members_did_not_say(world, monkeypatch):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    asked = []

    async def places():
        asked.append(1)
        return []
    monkeypatch.setattr(a, "_stun_places", places)
    a._stun_servers = (("stun.example.org", 3478),)
    assert len(await a._outside()) == 2 and not asked
    world.net.lose = lambda sender, data, to: to[0] == W
    a._traversal_moved()
    assert len(await a._outside()) == 1 and asked
    a._traversal_moved()
    a._stun_servers = ()
    await a._outside()
    assert len(asked) == 1


async def test_what_a_place_said_is_kept_a_while_unless_the_box_changes_ports(world):
    a, b, r = await world.build(world.net.box(HOME, "each"), world.net.box(OFFICE))
    one, other = (a, b) if a._local_ips == ["192.168.1.10"] else (b, a)
    for node, questions in ((one, 4), (other, 2)):
        await node._outside()
        await node._outside()
        assert len([1 for who, d, _ in world.net.sent
                    if who is node and d[:4] == meet.OUTSIDE_MAGIC]) == questions


async def test_with_nobody_to_ask_the_port_is_taken_to_be_kept(world, monkeypatch):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    for node in (a, b):
        monkeypatch.setattr(node, "_member_places", lambda _target: [])
        mine = HOME if node._local_ips == ["192.168.1.10"] else OFFICE
        node._own.configure([(mine, None)])
        monkeypatch.setattr(node._own, "external", lambda mine=mine: [mine])
    await _met(a, b)


async def test_garbage_on_the_socket_moves_nothing(world):
    a, b, r = await world.build(world.net.box(HOME), world.net.box(OFFICE))
    before = len(world.net.sent)
    for data in (b"", b"NPPB", b"NPAK", b"NPAK\x01", b"NPAK\x02" + bytes(31),
                 b"NPPB" + bytes(34), bytes(4) + b"\x21\x12\xa4\x42" + bytes(40),
                 b"NPPB" + bytes(36) + b"s" * 3309):
        a.handle_udp_datagram(data, ("192.0.2.9", 9))
    assert len(world.net.sent) == before and not a._meetings

"""
The way out of a link (`src/mesh/sending.py`): a full link holds back nobody
but itself, and what keeps a link alive goes ahead of what it carries.
"""
import asyncio

import pytest

from src.mesh import sending
from src.mesh.sending import Outgoing
from src.node import MeshNode, _Peer
from src.node_id import NodeID
from src.packet import Packet
from src.mesh.messages import DATA, PING, PONG
from src.transports.contract import LinkBusy
from tests.conftest import FakeTransport, make_manager


class Medium:
    """Takes a packet when it is let to."""

    def __init__(self) -> None:
        self.sent, self.room, self.gone = [], asyncio.Event(), None
        self.ended, self.refused = [], []
        self.inside = 0
        self.out = Outgoing(self.carry, self.offer, self.ended.append,
                            self.refused.append)

    def offer(self, packet) -> bool:
        if self.gone:
            raise self.gone
        if self.room.is_set():
            self.sent.append(packet)
        return self.room.is_set()

    async def carry(self, packet) -> None:
        self.inside += 1
        assert self.inside == 1, "two packets given to the medium at once"
        try:
            await self.room.wait()
            if self.gone:
                raise self.gone
            self.sent.append(packet)
        finally:
            self.inside -= 1


async def _turns(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


async def test_with_room_nothing_waits_and_no_task_is_made():
    medium = Medium()
    medium.room.set()
    assert medium.out.post("a", 1)
    assert medium.sent == ["a"] and medium.out._flusher is None
    await medium.out.send("b")
    assert medium.sent == ["a", "b"]


async def test_the_urgent_go_first_whoever_waits():
    medium = Medium()
    calls = [asyncio.create_task(medium.out.send(name, name.isupper()))
             for name in ("first", "slow", "PING", "PONG")]
    await _turns()
    for name in ("held", "later", "NOW"):
        medium.out.post(name, 1, name.isupper())
        await _turns()
    medium.room.set()
    await asyncio.gather(*calls)
    await _turns()
    assert medium.sent[:4] == ["first", "PING", "PONG", "slow"]
    assert medium.sent[4:] == ["held", "NOW", "later"]


async def test_what_was_left_first_goes_first():
    medium = Medium()
    medium.out.post("a", 1)
    await _turns()
    medium.out.post("b", 1)
    medium.room.set()
    medium.out.post("c", 1)             # there is room now, but not before b
    await _turns()
    assert medium.sent == ["a", "b", "c"]


async def test_the_box_is_bounded_in_packets_and_in_bytes(monkeypatch):
    monkeypatch.setattr(sending, "_OUTBOX_PACKETS", 3)
    monkeypatch.setattr(sending, "_OUTBOX_BYTES", 100)
    medium = Medium()
    assert [medium.out.post(n, 1) for n in range(5)] == [True] * 3 + [False] * 2
    medium.out.stop()
    medium = Medium()
    assert medium.out.post("large", 1000)       # one always fits, however large
    assert not medium.out.post("small", 1)
    medium.room.set()
    await _turns()
    assert medium.out._held == [0, 0] and medium.out.post("again", 60)


async def test_one_that_gives_up_waiting_gives_its_place_back(monkeypatch):
    monkeypatch.setattr(sending, "_TURN_WAIT", 0.02)
    medium = Medium()
    first = asyncio.create_task(medium.out.send("first"))
    await _turns()
    with pytest.raises(LinkBusy):
        await medium.out.send("late")
    cut = asyncio.create_task(medium.out.send("cut"))
    await _turns()
    cut.cancel()
    medium.room.set()
    await first
    await _turns()
    await asyncio.wait_for(medium.out.send("after"), 1.0)
    assert medium.sent == ["first", "after"]


async def test_cancelled_as_its_turn_comes_the_turn_goes_on():
    medium = Medium()
    first, second, third = (asyncio.create_task(medium.out.send(n)) for n in "abc")
    await _turns()
    pass_turn = medium.out._pass_turn

    def and_cut():
        pass_turn()                     # b's turn has come, b has not run yet
        medium.out._pass_turn = pass_turn
        second.cancel()

    medium.out._pass_turn = and_cut
    medium.room.set()
    await asyncio.wait_for(asyncio.gather(first, third), 1.0)
    await asyncio.wait_for(medium.out.send("d"), 1.0)
    assert medium.sent == ["a", "c", "d"]


async def test_a_link_that_ends_says_so_once_and_empties_its_box():
    medium = Medium()
    for n in range(3):
        medium.out.post(n, 1)
    await _turns()
    medium.gone = ConnectionError("gone")
    medium.room.set()
    await _turns()
    assert medium.ended == [medium.gone] and medium.out._held == [0, 0]
    with pytest.raises(ConnectionError):
        medium.out.post("more", 1)


async def test_too_full_loses_one_packet_and_not_the_rest():
    medium = Medium()
    medium.gone = LinkBusy("full")
    medium.out._box[1].append(("lost", 1))
    medium.out._held = [0, 1]
    medium.room.set()
    await medium.out._flush()
    assert medium.refused == ["lost"] and medium.ended == []


async def test_a_stuck_link_is_waited_for_once_and_a_slow_one_each_time(monkeypatch):
    monkeypatch.setattr(sending, "_OUTBOX_PACKETS", 1)
    monkeypatch.setattr(sending, "_ROOM_WAIT", 0.05)
    medium, clock = Medium(), asyncio.get_running_loop().time
    medium.out.post("held", 1)
    await _turns()                      # the flusher has it: the box is empty
    medium.out.post("queued", 1)
    for longest in (1.0, 0.03, 0.03):
        began = clock()
        assert not await medium.out.pass_on("no", 1)
        assert clock() - began < longest
    medium.room.set()
    await _turns()
    medium.room.clear()
    medium.out.post("held", 1)
    await _turns()
    medium.out.post("queued", 1)
    waiting = asyncio.create_task(medium.out.pass_on("yes", 1))
    await _turns()
    assert not waiting.done()           # it moves again, so it is waited for
    medium.room.set()
    assert await waiting


class _Full(FakeTransport):
    """A link whose far end stopped reading."""

    def offer(self, packet) -> bool:
        return False

    async def send(self, packet) -> None:
        await asyncio.Event().wait()


async def test_a_full_link_does_not_stop_the_reading_of_another(monkeypatch):
    """The packets of A to C, a full link, then a PING of A: answered."""
    monkeypatch.setattr(sending, "_ROOM_WAIT", 0.05)
    node = MeshNode(make_manager())
    links = {}
    for name, transport in (("a", FakeTransport()), ("c", _Full())):
        peer = node._new_peer(transport, is_client_side=False)
        peer.authenticated_id = NodeID(name.encode() * 20)
        peer.session = object()
        node._peers.append(peer)
        links[name] = peer
    a, c = links["a"], links["c"]
    await a.start(node._handle_packet)
    try:
        for n in range(400):            # more than C's box holds
            a.transport.inject(Packet.create(
                DATA, a.authenticated_id.raw, c.authenticated_id.raw,
                n.to_bytes(4, "big")))
        a.transport.inject(Packet.create(PING, a.authenticated_id.raw,
                                         b"\xff" * 20, b"\x00"))
        async with asyncio.timeout(5.0):
            while not any(p.type == PONG for p in a.transport.sent):
                await asyncio.sleep(0.01)
        assert c in node._peers         # full is not gone
    finally:
        for peer in (a, c):
            await peer.stop()


async def test_a_box_full_of_what_it_carries_still_takes_an_answer():
    """A link that is only busy went on being told dead: no PONG got in."""
    medium = Medium()
    while medium.out.post("data", 10):
        pass
    assert medium.out.post("pong", 10, True)
    for _ in range(sending._OUTBOX_URGENT - 1):
        assert medium.out.post("pong", 10, True)
    assert not medium.out.post("pong", 10, True), "that is bounded too"
    medium.room.set()
    await _turns(5)
    assert medium.sent[1] == "pong"
    medium.out.stop()


async def test_a_link_that_trickles_costs_its_neighbour_one_wait(monkeypatch):
    """One packet now and then is not "nothing at all": each was waited for."""
    monkeypatch.setattr(sending, "_ROOM_WAIT", 0.2)
    medium, patience = Medium(), sending.Patience()

    async def slowly(packet) -> None:
        await asyncio.sleep(0.15)
        medium.sent.append(packet)
    medium.out._carry = slowly
    while medium.out.post("data", 10):
        pass
    clock = asyncio.get_running_loop().time
    started = clock()
    for _ in range(20):
        await medium.out.pass_on("more", 10, patience=patience)
    assert clock() - started < 0.5
    medium.out.stop()


async def test_the_pace_of_a_working_link_is_not_counted_against_it():
    patience = sending.Patience()
    for _ in range(10_000):
        patience.waited(0.002, 1000)
        patience.waited(0.05, 60_000)
    assert patience.left() == sending._ROOM_WAIT


async def test_a_medium_that_says_busy_from_offer_keeps_its_link():
    node = MeshNode(make_manager())

    class Busy(_Full):
        def offer(self, packet) -> bool:
            raise LinkBusy("full")
    peer = node._new_peer(Busy(), is_client_side=False)
    node._peers.append(peer)
    node._fan_out(Packet.create(PONG, bytes(20), bytes(20), b"x"), [peer])
    assert peer in node._peers
    await peer.stop()


async def test_a_link_that_fails_behind_our_back_is_ended():
    node = MeshNode(make_manager())

    class Dying(_Full):
        async def send(self, packet) -> None:
            raise ConnectionError("reset")

    peer = node._new_peer(Dying(), is_client_side=False)
    node._peers.append(peer)
    assert peer.post(Packet.create(DATA, bytes(20), bytes(20), b"x"))
    await _turns()
    assert peer not in node._peers


def test_every_built_in_medium_can_take_without_waiting():
    from src.transports.contract import BaseTransport
    from src.transports.tcp import TCPTransport
    from src.transports.udp import UDPTransport
    for medium in (TCPTransport, UDPTransport):
        assert medium.offer is not BaseTransport.offer
        with pytest.raises(ConnectionError):
            medium().offer(Packet.create(DATA, bytes(20), bytes(20), b""))

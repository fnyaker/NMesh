"""
An authenticated peer turned adversary, on real TCP links.

`tests/test_conduct.py` drives the count through fakes; this is the same threat
model with real nodes, real post-quantum handshakes and real sockets. A member
the victim admitted itself floods it, replays what it sent, and speaks in
another member's name, and the victim has to hold the charter's line through all
of it: the adversary is cut and refused with a reason both sides can read, its
count follows its identity across reconnections and relays, nothing it replays
or forges is delivered, and an honest member beside it notices nothing.
"""
import asyncio
import os
import time

import pytest

from src.conduct import REFUSED_HERE, UNREADABLE
from src.node import DATA, FIND_NODE
from src.packet import Packet
from tests.integration import free_port
from tests.integration.test_local import make_node
from tests.network_kit import join, send_raw


async def _member(victim, port):
    node = make_node()
    await join(node, victim, f"tcp://127.0.0.1:{port}")
    return node


async def _warm(sender, receiver):
    """One message through, so the end-to-end session exists and what comes
    next leaves as a single DATA packet."""
    await sender.send_data(receiver.id, b"warm")
    assert (await asyncio.wait_for(receiver.receive_data(), timeout=10.0))[1] == b"warm"


def _link_to(node, other):
    return next(p for p in node._peers
                if p.authenticated_id == other.id and p.session is not None)


async def _until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


async def _junk(link, count):
    """Frames that open under the link's key and hold no packet: what only the
    member at the other end can send."""
    for _ in range(count):
        await send_raw(link, os.urandom(40))


# Where the sender sits in the clear header (`src/packet.py`, HEADER_FORMAT):
# version, type and TTL, one byte each, then the 20-byte source id.
_SRC = slice(3, 23)


@pytest.fixture
async def mesh():
    port = free_port()
    victim = make_node()
    await victim.start([f"tcp://127.0.0.1:{port}"])
    hostile = await _member(victim, port)
    honest = await _member(victim, port)
    try:
        yield victim, hostile, honest, port
    finally:
        for node in (honest, hostile, victim):
            await node.stop()


def _refuses(victim, hostile):
    return lambda: victim._conduct.refused(hostile.id)


class TestAFlooder:
    async def test_is_cut_and_a_person_can_read_why(self, mesh):
        victim, hostile, honest, _port = mesh
        await _junk(_link_to(hostile, victim), 60)
        assert await _until(_refuses(victim, hostile))
        assert await _until(lambda: not any(
            p.authenticated_id == hostile.id for p in victim._peers))
        row, = victim.abuse_status()["nodes"]
        assert (row["node"], row["refused"], row["reason"]) == (
            hostile.id.raw.hex(), True, UNREADABLE)
        assert any(p.authenticated_id == honest.id for p in victim._peers)

    async def test_is_no_longer_served_through_another_member_either(self, mesh):
        victim, hostile, honest, port = mesh
        await hostile.send_data(victim.id, b"before")
        assert (await asyncio.wait_for(victim.receive_data(), timeout=10.0))[1] == b"before"
        await _junk(_link_to(hostile, victim), 60)
        assert await _until(_refuses(victim, hostile))
        relayed = Packet.create(DATA, hostile.id.raw, victim.id.raw, os.urandom(60))
        assert victim._refuse_routed(_link_to(victim, honest), relayed)
        try:
            await asyncio.wait_for(hostile.send_data(victim.id, b"flooder"), 3.0)
        except (Exception, asyncio.TimeoutError):   # noqa: BLE001 — no way there
            pass
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(victim.receive_data(), timeout=3.0)

    async def test_an_honest_member_beside_it_notices_nothing(self, mesh):
        victim, hostile, honest, _port = mesh
        flood = asyncio.ensure_future(_junk(_link_to(hostile, victim), 500))
        await honest.send_data(victim.id, b"still here")
        src, data = await asyncio.wait_for(victim.receive_data(), timeout=10.0)
        assert (src, data) == (honest.id, b"still here")
        await victim.send_data(honest.id, b"and so am I")
        src, data = await asyncio.wait_for(honest.receive_data(), timeout=10.0)
        assert (src, data) == (victim.id, b"and so am I")
        await flood

    async def test_coming_back_is_refused_and_it_is_told_why(self, mesh):
        """Counted per identity: a fresh link is the same adversary. Whoever
        runs the machine reads the reason there, in case it is only broken."""
        victim, hostile, _honest, port = mesh
        await _junk(_link_to(hostile, victim), 60)
        assert await _until(_refuses(victim, hostile))
        assert await _until(lambda: not any(
            p.authenticated_id == victim.id for p in hostile._peers))
        await hostile._dial_uri(victim.id, f"tcp://127.0.0.1:{port}", 3.0)
        assert await _until(lambda: any(
            row["reason"] == "it refuses this machine for a while"
            for row in hostile.handshake_refusals()))
        assert any(row["reason"] == REFUSED_HERE for row in victim.handshake_refusals())
        assert not any(p.authenticated_id == hostile.id for p in victim._peers)

    async def test_an_address_that_turns_out_to_be_it_is_not_linked_either(self, mesh):
        victim, hostile, _honest, _port = mesh
        there = free_port()
        await hostile.add_listen(f"tcp://127.0.0.1:{there}")
        await _junk(_link_to(hostile, victim), 60)
        assert await _until(_refuses(victim, hostile))
        assert await _until(lambda: not any(
            p.authenticated_id == hostile.id for p in victim._peers))
        linked, up = [], hostile._sealed_up
        hostile._sealed_up = lambda *args: (linked.append(args), up(*args))
        await victim._dial_uri(hostile.id, f"tcp://127.0.0.1:{there}", 3.0)
        assert await _until(lambda: any(
            row["reason"] == REFUSED_HERE for row in victim.handshake_refusals()))
        assert not any(p.authenticated_id == hostile.id for p in victim._peers)
        assert linked == [], "ended before it is given anything"

    async def test_the_operator_lets_it_back_in(self, mesh):
        victim, hostile, _honest, port = mesh
        await _junk(_link_to(hostile, victim), 60)
        assert await _until(_refuses(victim, hostile))
        assert victim.console_forgive(hostile.id.raw.hex())
        await hostile._dial_uri(victim.id, f"tcp://127.0.0.1:{port}", 3.0)
        assert await _until(lambda: any(
            p.authenticated_id == hostile.id for p in victim._peers))
        await hostile.send_data(victim.id, b"mended")
        assert (await asyncio.wait_for(victim.receive_data(), 10.0))[1] == b"mended"

    async def test_flooding_a_plane_buys_its_budget_and_nothing_held(self, mesh):
        """Well-formed and far too fast: dropped past the budget, and speed
        alone is never a fault."""
        victim, hostile, honest, _port = mesh
        link = _link_to(hostile, victim)
        before = _link_to(victim, hostile).counters.pkts_out
        for _ in range(2000):
            await link.send(Packet.create(
                FIND_NODE, hostile.id.raw, victim.id.raw, os.urandom(28)))
        await asyncio.sleep(1.0)
        answered = _link_to(victim, hostile).counters.pkts_out - before
        assert answered < 1400
        assert victim.abuse_status()["nodes"] == []
        await honest.send_data(victim.id, b"still here")
        assert (await asyncio.wait_for(victim.receive_data(), 10.0))[1] == b"still here"


class TestWhatItSends:
    async def test_a_replayed_message_is_delivered_once(self, mesh):
        victim, hostile, _honest, _port = mesh
        await _warm(hostile, victim)
        link = _link_to(hostile, victim)
        sent = []
        original = link.send

        async def capture(packet):
            sent.append(packet)
            await original(packet)
        link.send = capture
        await hostile.send_data(victim.id, b"once")
        assert (await asyncio.wait_for(victim.receive_data(), timeout=10.0))[1] == b"once"
        data_packets = [p for p in sent if p.type == DATA]
        assert data_packets
        for _ in range(20):
            for packet in data_packets:
                await original(packet)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(victim.receive_data(), timeout=3.0)

    async def test_a_message_in_another_member_s_name_is_not_delivered(self, mesh):
        """A real message of the adversary's, with only its sender changed to
        another member's: the header is the cipher's associated data, so the
        lie breaks it. The untouched original, sent after, is the control."""
        victim, hostile, honest, _port = mesh
        await _warm(hostile, victim)
        link = _link_to(hostile, victim)
        held = []
        original = link.send

        async def hold(packet):
            held.append(packet)
        link.send = hold
        await hostile.send_data(victim.id, b"whose is this")
        link.send = original
        real = [p for p in held if p.type == DATA]
        assert real
        for packet in real:
            wire = bytearray(packet.pack())
            wire[_SRC] = honest.id.raw
            await original(Packet.unpack(bytes(wire)))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(victim.receive_data(), timeout=3.0)
        for packet in real:
            await original(packet)
        src, data = await asyncio.wait_for(victim.receive_data(), timeout=10.0)
        assert (src, data) == (hostile.id, b"whose is this")

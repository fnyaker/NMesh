"""
A UDP link after its far end crashed, or after a NAT gave it another port.

Both used to leave the link in place, dropping everything the far end sent,
until the keepalive gave up on it 75 s later. What brings a link back must not
let a stranger take one: a source address proves nothing.
"""
import asyncio
import os

import pytest

from src.packet import Packet
from src.transports import udp
from src.transports.udp import (_FRAME, _MAGIC, _MAX_UNACKED, FLAG_ACK_ONLY, FLAG_DATA,
                                FLAG_FIN, FLAG_KEEPALIVE, UDPServer,
                                UDPTransport)

PEER = ("198.51.100.7", 9001)
CURSOR = 5000


class _Wire:
    def __init__(self) -> None:
        self.sent: list = []

    def sendto(self, data, addr=None) -> None:
        self.sent.append((data, addr))

    def get_extra_info(self, *_a): return None
    def close(self): ...

    def fins(self, addr=PEER) -> int:
        return sum(1 for data, to in self.sent if to == addr
                   and _FRAME.unpack_from(data, len(_MAGIC))[3] & FLAG_FIN)


def _packet(payload=b"x") -> Packet:
    return Packet.create(0x01, bytes(20), bytes(20), payload)


def _frame(seq, ack=0xFFFFFFFF, flags=FLAG_KEEPALIVE, payload=b"") -> bytes:
    return _MAGIC + _FRAME.pack(seq & 0xFFFFFFFF, ack & 0xFFFFFFFF, 0, flags,
                                len(payload)) + payload


def _quiet(transport, seconds=udp._LINK_SILENT + 0.5) -> None:
    transport._link._last_recv_time -= seconds


async def _linked(peer=PEER, cursor=CURSOR):
    """A listener holding one link the far end opened and answered on."""
    server = UDPServer()
    server._sock = _Wire()
    opened: list = []

    async def on_new(transport):
        opened.append(transport)
    server.on_new_connection = on_new
    server._dispatch_datagram(_frame(cursor), peer)
    await asyncio.sleep(0)
    link = opened.pop()
    link._link.build_frame(_packet())
    server._dispatch_datagram(_frame(cursor, link._link._send_seq - 1), peer)
    assert link._link.opened
    return server, link, opened


def _ack(link) -> int:
    return link._link._send_seq - 1


@pytest.fixture
async def held():
    server, link, opened = await _linked()
    yield server, link, opened
    await server.close()


class TestAFarEndThatRestarted:
    async def test_its_new_dial_gets_a_link_beside_the_old_one(self, held):
        server, old, opened = held
        _quiet(old)
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        assert len(opened) == 1 and not old.is_closed()
        new = opened[0]
        data = _packet(b"new").pack()
        server._dispatch_datagram(
            _frame(0x7000_0000, new._link._send_seq - 1, FLAG_DATA, data), PEER)
        assert (await asyncio.wait_for(new.receive(), 1)).payload == b"new"
        # The old one still takes what is its own.
        server._dispatch_datagram(
            _frame(CURSOR, _ack(old), FLAG_DATA, _packet(b"old").pack()), PEER)
        assert (await asyncio.wait_for(old.receive(), 1)).payload == b"old"

    async def test_it_takes_the_place_of_the_old_one(self, held):
        server, old, opened = held
        _quiet(old)
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        await old.close()
        assert server.holds(PEER) and server.adopt(PEER) is opened[0]
        await opened[0].close()
        assert not server.holds(PEER) and not server._successors

    async def test_the_end_of_the_new_one_leaves_the_old_one(self, held):
        server, old, opened = held
        _quiet(old)
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        await opened[0].close()
        assert server.adopt(PEER) is old and not old.is_closed()
        server._dispatch_datagram(_frame(0x7000_0001, flags=FLAG_ACK_ONLY), PEER)
        await asyncio.sleep(0)
        assert len(opened) == 1             # its last frames open nothing

    async def test_one_that_answers_our_old_frames_ends_the_link_on_both_sides(
            self, held):
        """The restarted node took our frames for a new link: a new cursor, and
        an acknowledgement of what the old one sent."""
        server, old, opened = held
        old._link.build_frame(_packet())
        far = UDPTransport._from_server(_Wire(), ("192.0.2.1", 9001))
        far._process_frame(old._link.build_keepalive())
        _quiet(old)
        server._dispatch_datagram(far._link.build_ack_only(), PEER)
        assert old.is_closed() and "restarted" in old.end_reason()
        assert not opened and server._sock.fins() == 2
        far._process_frame(server._sock.sent[-1][0])
        assert far.is_closed()
        # What it had already sent opens nothing.
        server._dispatch_datagram(far._link.build_keepalive(), PEER)
        await asyncio.sleep(0)
        assert not opened and not server.holds(PEER)

    async def test_over_real_sockets_in_a_moment(self):
        here, there = UDPServer(), UDPServer()
        at_here: list = []

        async def on_here(transport):
            at_here.append(transport)

        async def on_there(transport):
            await transport.send(_packet(b"who are you"))
        here.on_new_connection, there.on_new_connection = on_here, on_there
        await here.listen("127.0.0.1:0")
        await there.listen("127.0.0.1:0")
        port = there.bound_endpoint()[1]
        link = here.adopt(there.bound_endpoint())
        link.keepalive()
        assert (await asyncio.wait_for(link.receive(), 2)).payload == b"who are you"
        await link.send(_packet())
        await asyncio.sleep(0.05)
        # The process dies: no FIN, no memory.
        there._closed = True
        for _addr, transport in there._links():
            transport._sock = None
        await there.close()
        there = UDPServer()
        there.on_new_connection = on_there
        await there.listen(f"127.0.0.1:{port}")
        try:
            _quiet(link)
            started = asyncio.get_running_loop().time()
            link.keepalive()
            with pytest.raises(ConnectionError, match="restarted"):
                while True:
                    await asyncio.wait_for(link.receive(), 2)
            assert asyncio.get_running_loop().time() - started < 1
            await asyncio.sleep(0.05)
            again = here.adopt(there.bound_endpoint())
            again.keepalive()
            packet = await asyncio.wait_for(again.receive(), 2)
            assert again is not link and packet.payload == b"who are you"
        finally:
            await here.close()
            await there.close()


class TestSomebodySpoofingTheAddress:
    async def test_cannot_open_a_second_link_beside_one_in_use(self, held):
        server, old, opened = held
        for seq in range(0x7000_0000, 0x7000_4000, 0x100):
            server._dispatch_datagram(_frame(seq), PEER)
        await asyncio.sleep(0)
        assert not opened and not server._successors

    async def test_cannot_end_or_mute_a_quiet_one(self, held):
        server, old, opened = held
        _quiet(old)
        for _ in range(2000):
            seq, ack = (int.from_bytes(os.urandom(4), "big") for _ in range(2))
            if old._link.owns(seq) or old._link.answers(ack):
                continue
            for flags in (FLAG_KEEPALIVE, FLAG_DATA, FLAG_FIN, FLAG_ACK_ONLY):
                server._dispatch_datagram(_frame(seq, ack, flags, b"zz"), PEER)
        await asyncio.sleep(0)
        assert not old.is_closed() and server.adopt(PEER) is old
        assert len(opened) <= 1 and len(server._successors) <= 1
        server._dispatch_datagram(
            _frame(CURSOR, _ack(old), FLAG_DATA, _packet(b"real").pack()), PEER)
        assert (await asyncio.wait_for(old.receive(), 1)).payload == b"real"

    async def test_cannot_keep_a_dead_link_alive(self, held):
        """Any frame at all used to count as a sign of life."""
        _server, old, _ = held
        _quiet(old, 200)
        old._process_frame(_frame(0x7000_0000))
        assert not old._link.is_alive()

    async def test_is_let_go_for_the_real_one(self, held, monkeypatch):
        server, old, opened = held
        _quiet(old)
        server._dispatch_datagram(_frame(0x1000_0000), PEER)     # a stranger's
        await asyncio.sleep(0)
        server._dispatch_datagram(_frame(0x7000_0000), PEER)     # too soon
        await asyncio.sleep(0)
        assert len(opened) == 1
        old._successor_after = 0.0
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        assert len(opened) == 2 and opened[0].is_closed()
        assert len(server._successors) == 1 and not old.is_closed()

    async def test_a_successor_counts_in_the_table(self, held, monkeypatch):
        server, old, opened = held
        monkeypatch.setattr(udp, "_MAX_PEERS_UDP", 1)
        _quiet(old)
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        assert not opened


class TestALinkNobodyProved:
    """One datagram opens it, under any address. It used to keep the real owner
    of that address out for as long as the datagram was sent again."""

    async def _forged(self):
        server = UDPServer()
        server._sock = _Wire()
        opened = []

        async def on_new(transport):
            opened.append(transport)
        server.on_new_connection = on_new
        server._dispatch_datagram(_frame(0x1000_0000), PEER)
        await asyncio.sleep(0)
        return server, opened

    async def test_it_gives_way_to_the_real_one(self):
        server, opened = await self._forged()
        fake, = opened
        fake._since -= udp._LINK_SILENT + 0.5
        server._dispatch_datagram(_frame(0x1000_0000), PEER)     # kept fresh
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        assert len(opened) == 2
        assert not server.holds(PEER)
        assert server.adopt(PEER) is not fake and fake.is_closed()
        for transport in opened:
            await transport.close()

    async def test_one_that_is_just_opening_does_not(self):
        server, opened = await self._forged()
        server._dispatch_datagram(_frame(0x7000_0000), PEER)
        await asyncio.sleep(0)
        assert len(opened) == 1 and server.holds(PEER)
        assert server.adopt(PEER) is opened[0]
        for transport in opened:
            await transport.close()


class TestAFarEndThatChangedPort:
    ELSEWHERE = (PEER[0], 41000)

    async def test_the_link_follows_it(self, held):
        server, link, opened = held
        _quiet(link)
        data = _packet(b"from here").pack()
        server._dispatch_datagram(
            _frame(CURSOR, _ack(link), FLAG_DATA, data), self.ELSEWHERE)
        assert (await asyncio.wait_for(link.receive(), 1)).payload == b"from here"
        assert link.remote_address() == "198.51.100.7:41000"
        assert server._sock.sent[-1][1] == self.ELSEWHERE     # the answer too
        assert server.adopt(self.ELSEWHERE) is link and not server.holds(PEER)
        assert not opened
        await link.close()
        assert not server._links() and server._sock.fins(self.ELSEWHERE) == 2

    async def test_a_resend_from_the_new_port_is_enough(self, held):
        """All it may have to say is what we have and it does not know we have."""
        server, link, _ = held
        for n in range(3):
            server._dispatch_datagram(
                _frame(CURSOR + n, _ack(link), FLAG_DATA, _packet().pack()), PEER)
        _quiet(link)
        server._dispatch_datagram(
            _frame(CURSOR, _ack(link), FLAG_DATA, _packet().pack()), self.ELSEWHERE)
        assert server.adopt(self.ELSEWHERE) is link

    async def test_not_while_it_is_heard_where_it_was(self, held):
        """Somebody who sees the traffic can copy a frame and send it from
        beside the far end. Nothing moves, and no link opens that would
        acknowledge this one's data."""
        server, link, opened = held
        server._dispatch_datagram(_frame(CURSOR, _ack(link)), self.ELSEWHERE)
        await asyncio.sleep(0)
        assert server.adopt(PEER) is link
        assert not opened and not server.holds(self.ELSEWHERE)

    async def test_not_twice_in_a_moment(self, held):
        server, link, _ = held
        _quiet(link)
        server._dispatch_datagram(_frame(CURSOR, _ack(link)), self.ELSEWHERE)
        _quiet(link)
        server._dispatch_datagram(_frame(CURSOR, _ack(link)), (PEER[0], 41001))
        assert server.adopt(self.ELSEWHERE) is link
        link._move_after = 0.0
        server._dispatch_datagram(_frame(CURSOR, _ack(link)), PEER)
        assert server.adopt(PEER) is link

    @pytest.mark.parametrize("seq,ack,addr", [
        (CURSOR + _MAX_UNACKED, 0, ELSEWHERE),        # not in the window
        (CURSOR - _MAX_UNACKED - 1, 0, ELSEWHERE),
        (CURSOR, 1, ELSEWHERE),                       # acknowledges the future
        (CURSOR, -_MAX_UNACKED - 1, ELSEWHERE),       # or the past
        (CURSOR, 0, ("198.51.100.8", 9001)),          # another machine
    ])
    async def test_nor_on_half_the_evidence(self, held, seq, ack, addr):
        server, link, _ = held
        _quiet(link)
        server._dispatch_datagram(_frame(seq, _ack(link) + ack), addr)
        assert server.adopt(PEER) is link

    async def test_nor_when_it_could_be_either_of_two(self, held):
        server, link, _ = held
        other = (PEER[0], 9002)
        server._dispatch_datagram(_frame(CURSOR), other)
        twin = server.adopt(other)
        twin._link._send_seq = link._link._send_seq
        twin._link.opened = True
        for one in (link, twin):
            _quiet(one)
        server._dispatch_datagram(_frame(CURSOR, _ack(link)), self.ELSEWHERE)
        assert not server.holds(self.ELSEWHERE)


async def test_what_is_not_a_frame_opens_nothing():
    """A datagram of the right magic and a wrong length used to open a link."""
    server = UDPServer()
    server._sock = _Wire()
    server.on_new_connection = lambda _t: asyncio.sleep(0)
    for data in (_MAGIC, _MAGIC + b"\0" * 5, _frame(1) + b"!",
                 _frame(1, flags=FLAG_DATA, payload=b"abc")[:-1]):
        server._dispatch_datagram(data, PEER)
    assert not server._links()

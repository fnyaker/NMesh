"""
Chat application protocol tests (no network): drive one app's send_* methods,
capture the wire payloads, feed them to another app's dispatcher, and check the
events — plus fuzzing to prove no peer message can crash the app.
"""
import asyncio
import os
import random

import pytest

from src.apps import chat
from src.apps.chat import (
    ChatApp, TextMessage, FileReceived, Frame, FILE_CHUNK_SIZE,
    FileFailed, FileNotReceived,
    _MAX_CHUNKS, _MAX_TRANSFERS, _MAX_TRANSFERS_PER_PEER, _CHUNK, _OFFER,
    GROUP_ID_LEN,
    Edited, Deleted, Reaction, Receipt, Typing, ProfileReceived, new_mid,
    _DELIVERED, _READ,
)
from src.node_id import NodeID


class StubClient:
    def __init__(self):
        self.sent = []
    async def send(self, target, payload):
        self.sent.append((target, payload))
    async def recv(self):
        raise NotImplementedError
    async def close(self):
        pass


def _feed(receiver: ChatApp, sender_stub: StubClient, src: NodeID):
    """Replay every payload the sender emitted into the receiver's dispatcher."""
    for _target, payload in sender_stub.sent:
        receiver._dispatch(src, payload)
    sender_stub.sent.clear()


def _drain(app: ChatApp):
    out = []
    while not app._events.empty():
        out.append(app._events.get_nowait())
    return out


SRC = NodeID(os.urandom(20))
DST = NodeID(os.urandom(20))


def _offer_body(*, tid: int, total: int, size: int, name: bytes = b"f") -> bytes:
    """A FILE_OFFER body, straight onto the wire format — so a test can state a
    count and a size that do not agree, which a sender never would."""
    import hashlib
    return (new_mid() + b"\x00" * GROUP_ID_LEN
            + _OFFER.pack(tid, total, size, hashlib.sha256(b"").digest(),
                          len(name)) + name)


class TestText:
    async def test_text_roundtrip(self):
        a = ChatApp(StubClient())
        b = ChatApp(StubClient())
        mid = await a.send_text(DST, "héllo mesh 🌐")
        _feed(b, a._client, SRC)
        events = _drain(b)
        assert len(events) == 1 and isinstance(events[0], TextMessage)
        assert events[0].src == SRC and events[0].text == "héllo mesh 🌐"
        assert events[0].mid == mid and events[0].reply_to is None

    async def test_text_reply_carries_target(self):
        a = ChatApp(StubClient())
        b = ChatApp(StubClient())
        target = os.urandom(16)
        await a.send_text(DST, "re", reply_to=target)
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert ev.reply_to == target


class TestFile:
    async def test_file_roundtrip_multichunk(self):
        a = ChatApp(StubClient())
        b = ChatApp(StubClient())
        data = os.urandom(FILE_CHUNK_SIZE * 2 + 123)
        await a.send_file(DST, "photo.bin", data)
        _feed(b, a._client, SRC)
        events = _drain(b)
        assert len(events) == 1
        ev = events[0]
        assert isinstance(ev, FileReceived)
        assert ev.name == "photo.bin" and ev.data == data

    async def test_empty_file(self):
        a = ChatApp(StubClient())
        b = ChatApp(StubClient())
        await a.send_file(DST, "empty", b"")
        _feed(b, a._client, SRC)
        events = _drain(b)
        assert len(events) == 1 and isinstance(events[0], FileReceived)
        assert events[0].src == SRC and events[0].name == "empty" and events[0].data == b""

    async def test_corrupt_chunk_no_delivery(self):
        a = ChatApp(StubClient())
        b = ChatApp(StubClient())
        await a.send_file(DST, "f", os.urandom(FILE_CHUNK_SIZE + 10))
        # Corrupt the first chunk's data before delivery: past the type byte
        # and the header, or it is a chunk of another transfer that is dropped.
        target, payload = a._client.sent[1]
        at = 1 + _CHUNK.size
        a._client.sent[1] = (target, payload[:at] + bytes([payload[at] ^ 0xFF])
                             + payload[at + 1:])
        _feed(b, a._client, SRC)
        # The integrity check fails → nothing delivered, and it is said.
        assert [type(e) for e in _drain(b)] == [FileFailed]

    async def test_too_large_rejected(self):
        a = ChatApp(StubClient())
        with pytest.raises(ValueError):
            await a.send_file(DST, "big", b"x" * (256 * 1024 * 1024 + 1))

    # -- what an offer may cost us before anything is verified ------------
    # The sha256 can only speak once the whole file is in memory, so it is not
    # a bound. The declared size is, and it has to hold while chunks arrive.

    async def test_offer_whose_count_contradicts_its_size_is_refused(self):
        """A one-byte file does not need 5 593 chunks.

        Without this the chunk count and the size describe different files, and
        the per-chunk bound below has nothing to measure against — which is how
        a one-byte offer bought gigabytes of buffer."""
        b = ChatApp(StubClient())
        b._on_offer(SRC, _offer_body(tid=1, total=_MAX_CHUNKS, size=1))
        assert (SRC.raw, 1) not in b._transfers

    async def test_chunk_larger_than_the_sender_uses_is_refused(self):
        b = ChatApp(StubClient())
        size = FILE_CHUNK_SIZE * 2
        b._on_offer(SRC, _offer_body(tid=2, total=2, size=size))
        transfer = b._transfers[(SRC.raw, 2)]
        b._on_chunk(SRC, _CHUNK.pack(2, 0) + b"A" * (FILE_CHUNK_SIZE + 1))
        assert transfer.held == 0 and transfer.chunks == {}

    async def test_buffer_never_exceeds_the_declared_size(self):
        b = ChatApp(StubClient())
        size = FILE_CHUNK_SIZE + 100
        b._on_offer(SRC, _offer_body(tid=3, total=2, size=size))
        transfer = b._transfers[(SRC.raw, 3)]
        # Two full chunks would be 96 000 bytes for a 48 100-byte file: the
        # first is kept, the second is not.
        b._on_chunk(SRC, _CHUNK.pack(3, 0) + b"A" * FILE_CHUNK_SIZE)
        b._on_chunk(SRC, _CHUNK.pack(3, 1) + b"B" * FILE_CHUNK_SIZE)
        assert transfer.held == FILE_CHUNK_SIZE and set(transfer.chunks) == {0}

    async def test_one_peer_cannot_hold_every_transfer_slot(self):
        b = ChatApp(StubClient())
        for tid in range(_MAX_TRANSFERS + 4):
            b._on_offer(SRC, _offer_body(tid=tid, total=1, size=10))
        mine = [k for k in b._transfers if k[0] == SRC.raw]
        assert len(mine) <= _MAX_TRANSFERS_PER_PEER


class FakeClock:
    """`time.monotonic` for the chat module, moved by hand (or by a sleep)."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(chat.time, "monotonic", lambda: self.now)


async def _settle(app: ChatApp):
    """Let the app's background jobs (the notices it sends) finish."""
    while app._jobs:
        await asyncio.gather(*list(app._jobs), return_exceptions=True)


def _hold(app, src, tid, size, chunks):
    """An offer of ``size`` bytes from ``src`` with ``chunks`` of it arrived."""
    app._on_offer(src, _offer_body(tid=tid, total=-(-size // FILE_CHUNK_SIZE), size=size))
    for index in range(chunks):
        app._on_chunk(src, _CHUNK.pack(tid, index) + b"x" * FILE_CHUNK_SIZE)


class TestTransfersThatEnd:
    """An inbound transfer that stops holds a slot and memory. It used to hold
    them until the node restarted: eight, and nothing more from that peer ever
    arrived, with neither side told."""

    async def test_eight_interrupted_files_do_not_block_the_ninth(self, monkeypatch):
        clock = FakeClock(monkeypatch)
        b = ChatApp(StubClient())
        for tid in range(_MAX_TRANSFERS_PER_PEER):
            _hold(b, SRC, tid, FILE_CHUNK_SIZE * 2, 1)
        clock.now += chat._TRANSFER_IDLE
        a = ChatApp(StubClient())
        a._next_tid = 100
        await a.send_file(DST, "small", b"hello")
        _feed(b, a._client, SRC)
        got = [e for e in _drain(b) if isinstance(e, FileReceived)]
        assert [e.data for e in got] == [b"hello"]
        assert b._transfers == {}
        await _settle(b)

    async def test_only_a_chunk_that_counts_keeps_a_transfer_alive(self, monkeypatch):
        """Repeating a chunk costs a hostile peer nothing, so it buys nothing."""
        clock = FakeClock(monkeypatch)
        b = ChatApp(StubClient())
        _hold(b, SRC, 1, FILE_CHUNK_SIZE * 3, 1)
        clock.now += chat._TRANSFER_IDLE - 1
        b._on_chunk(SRC, _CHUNK.pack(1, 1) + b"y" * FILE_CHUNK_SIZE)
        clock.now += chat._TRANSFER_IDLE - 1
        b._sweep_transfers()
        assert (SRC.raw, 1) in b._transfers          # a slow one is not a dead one
        b._on_chunk(SRC, _CHUNK.pack(1, 1) + b"y" * FILE_CHUNK_SIZE)     # again
        clock.now += 1
        b._sweep_transfers()
        assert b._transfers == {}
        await _settle(b)

    async def test_the_running_app_sweeps_on_its_own(self, monkeypatch):
        """With nothing else arriving: a slot must not wait for the next offer."""
        monkeypatch.setattr(chat, "_TRANSFER_SWEEP", 0.01)
        monkeypatch.setattr(chat, "_TRANSFER_IDLE", 0.02)

        class Quiet(StubClient):
            async def recv(self):
                await asyncio.Event().wait()
        b = ChatApp(Quiet())
        await b.start()
        try:
            _hold(b, SRC, 1, FILE_CHUNK_SIZE * 2, 1)
            event = await asyncio.wait_for(b.next_event(), 5)
            assert isinstance(event, FileFailed) and b._transfers == {}
        finally:
            await b.stop()

    async def test_both_sides_are_told_which_file_and_why(self, monkeypatch):
        clock = FakeClock(monkeypatch)
        a, b = ChatApp(StubClient()), ChatApp(StubClient())
        mid = await a.send_file(DST, "film.bin", b"z" * (FILE_CHUNK_SIZE + 5))
        a._client.sent.pop()                 # its last chunk is lost on the way
        _feed(b, a._client, SRC)
        clock.now += chat._TRANSFER_IDLE
        b._sweep_transfers()
        (here,) = _drain(b)
        assert (here.src, here.mid, here.name, here.size, here.reason, here.outgoing) == (
            SRC, mid, "film.bin", FILE_CHUNK_SIZE + 5, chat.FAILED_STALLED, False)
        await _settle(b)
        assert [target for target, _ in b._client.sent] == [SRC]
        _feed(a, b._client, DST)
        (there,) = _drain(a)
        assert (there.src, there.mid, there.reason, there.outgoing) == (
            DST, mid, chat.FAILED_STALLED, True)

    async def test_a_damaged_file_is_said_to_be_damaged(self):
        a, b = ChatApp(StubClient()), ChatApp(StubClient())
        mid = await a.send_file(DST, "f", b"q" * 10)
        target, payload = a._client.sent[1]
        a._client.sent[1] = (target, payload[:-1] + b"!")
        _feed(b, a._client, SRC)
        (event,) = _drain(b)
        assert event.mid == mid and event.reason == chat.FAILED_DAMAGED
        await _settle(b)

    async def test_an_offer_with_no_slot_left_is_refused_out_loud(self):
        b = ChatApp(StubClient())
        for tid in range(_MAX_TRANSFERS_PER_PEER):
            b._on_offer(SRC, _offer_body(tid=tid, total=1, size=10))
        assert _drain(b) == []
        b._on_offer(SRC, _offer_body(tid=99, total=1, size=10))
        (event,) = _drain(b)
        assert event.reason == chat.FAILED_BUSY and (SRC.raw, 99) not in b._transfers
        await _settle(b)
        assert len(b._client.sent) == 1

    async def test_one_peer_cannot_declare_more_than_its_share(self, monkeypatch):
        monkeypatch.setattr(chat, "_MAX_INBOUND_PER_PEER", FILE_CHUNK_SIZE * 4)
        b = ChatApp(StubClient())
        _hold(b, SRC, 1, FILE_CHUNK_SIZE * 3, 0)
        _hold(b, SRC, 2, FILE_CHUNK_SIZE * 2, 0)
        _hold(b, DST, 1, FILE_CHUNK_SIZE * 3, 0)       # somebody else is unaffected
        assert set(b._transfers) == {(SRC.raw, 1), (DST.raw, 1)}
        await _settle(b)

    async def test_the_heaviest_peer_gives_way_when_memory_runs_out(self, monkeypatch):
        """Whoever filled the budget must not keep everybody else out of it."""
        monkeypatch.setattr(chat, "_MAX_INBOUND", FILE_CHUNK_SIZE * 5)
        b = ChatApp(StubClient())
        hog, other = NodeID(os.urandom(20)), NodeID(os.urandom(20))
        _hold(b, hog, 1, FILE_CHUNK_SIZE * 9, 3)
        _hold(b, other, 1, FILE_CHUNK_SIZE * 9, 2)
        _hold(b, SRC, 1, FILE_CHUNK_SIZE * 2, 1)
        assert (hog.raw, 1) not in b._transfers
        assert {(other.raw, 1), (SRC.raw, 1)} == set(b._transfers)
        assert sum(t.held for t in b._transfers.values()) <= chat._MAX_INBOUND
        (event,) = _drain(b)
        assert event.src == hog and event.reason == chat.FAILED_BUSY
        await _settle(b)

    async def test_an_offer_repeated_does_not_lose_what_arrived(self):
        a, b = ChatApp(StubClient()), ChatApp(StubClient())
        data = os.urandom(FILE_CHUNK_SIZE + 1)
        await a.send_file(DST, "f", data)
        a._client.sent.insert(2, a._client.sent[0])
        _feed(b, a._client, SRC)
        (event,) = _drain(b)
        assert isinstance(event, FileReceived) and event.data == data

    async def test_a_restarted_sender_reusing_an_id_gets_its_file_through(self):
        """Transfer ids start again at one with the sender's process."""
        b = ChatApp(StubClient())
        _hold(b, SRC, 1, FILE_CHUNK_SIZE * 2, 1)
        a = ChatApp(StubClient())
        await a.send_file(DST, "again", b"whole")
        _feed(b, a._client, SRC)
        lost, got = _drain(b)
        assert isinstance(lost, FileFailed) and got.data == b"whole"
        await _settle(b)


class TestSendingAFile:
    async def test_a_large_file_stays_under_what_any_receiver_takes(self, monkeypatch):
        """2000 chunks in ten seconds is what every deployed version counts, in
        a window that opens whenever it opens. Past it the chunks are dropped,
        the file never completes, and an honest sender is reported as abusive."""
        clock = FakeClock(monkeypatch)
        monkeypatch.setattr(chat, "FILE_CHUNK_SIZE", 10)

        async def sleep(delay, *_a):
            clock.now += max(delay, 0.0)
        monkeypatch.setattr(chat.asyncio, "sleep", sleep)
        stamps = []

        class Clocked(StubClient):
            async def send(self, target, payload):
                if payload[0] == chat._FILE_CHUNK:
                    clock.now += 0.0001          # a fast local link
                    stamps.append(clock.now)
        a = ChatApp(Clocked())
        # Two files at once must not each take a whole allowance.
        await asyncio.gather(a.send_file(DST, "one", b"x" * 30_000),
                             a.send_file(DST, "two", b"x" * 30_000))
        assert len(stamps) == 6000
        busiest = max(sum(1 for s in stamps if start <= s <= start + 10.0)
                      for start in stamps[::50])
        assert busiest <= 1600
        assert stamps[1599] - stamps[0] < 1.0    # and an ordinary file never waits

    async def test_sending_stops_when_the_peer_says_it_is_lost(self):
        class Refusing(StubClient):
            app = None
            async def send(self, target, payload):
                await super().send(target, payload)
                if len(self.sent) == 3:          # the offer and two chunks
                    mid = self.sent[0][1][1:17]
                    self.app._dispatch(SRC, bytes([chat._FILE_FAILED, 1]) + mid)
                    assert self.app._outgoing[(DST.raw, mid)] is None   # not theirs to stop
                    self.app._dispatch(DST, bytes([chat._FILE_FAILED, 2]) + mid)
        a = ChatApp(Refusing())
        a._client.app = a
        with pytest.raises(FileNotReceived) as caught:
            await a.send_file(DST, "f", b"x" * (FILE_CHUNK_SIZE * 6))
        assert caught.value.reason == chat.FAILED_BUSY
        assert len(a._client.sent) == 3 and a._outgoing == {}

    async def test_lanes_do_not_pile_up(self, monkeypatch):
        clock = FakeClock(monkeypatch)
        a = ChatApp(StubClient())
        for _ in range(20):
            await a.send_file(NodeID(os.urandom(20)), "f", b"x")
            clock.now += chat._PACE_PERIOD
        assert len(a._lanes) == 1

    @pytest.mark.parametrize("body", [b"", b"\x01", b"\x01" + b"m" * 15,
                                      b"\x01" + b"m" * 17, b"\x00" + b"m" * 16,
                                      b"\xff" + b"m" * 16])
    async def test_a_malformed_notice_is_dropped(self, body):
        a = ChatApp(StubClient())
        a._dispatch(DST, bytes([chat._FILE_FAILED]) + body)
        assert _drain(a) == []

    async def test_a_node_that_does_not_know_the_notice_ignores_it(self):
        """0.4.123 and older drop an unknown type before anything else: neither
        an event nor a mark against the sender."""
        old = ChatApp(StubClient())
        old._dispatch(SRC, bytes([0x7E, 1]) + b"m" * 16)
        assert _drain(old) == [] and not old._jobs


class TestStream:
    async def test_frame_carries_latency(self):
        a = ChatApp(StubClient())
        b = ChatApp(StubClient())
        await a.send_frame(DST, stream_id=7, seq=42, payload=b"audioframe")
        _feed(b, a._client, SRC)
        events = _drain(b)
        assert len(events) == 1
        fr = events[0]
        assert isinstance(fr, Frame)
        assert fr.stream_id == 7 and fr.seq == 42 and fr.payload == b"audioframe"
        assert fr.latency_ms >= 0


class TestRichProtocol:
    async def _pair(self):
        return ChatApp(StubClient()), ChatApp(StubClient())

    async def test_edit(self):
        a, b = await self._pair()
        mid = new_mid()
        await a.send_edit(DST, mid, "new text")
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert isinstance(ev, Edited) and ev.mid == mid and ev.text == "new text"

    async def test_delete(self):
        a, b = await self._pair()
        mid = new_mid()
        await a.send_delete(DST, mid)
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert isinstance(ev, Deleted) and ev.mid == mid

    async def test_reaction(self):
        a, b = await self._pair()
        mid = new_mid()
        await a.send_reaction(DST, mid, "👍")
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert isinstance(ev, Reaction) and ev.mid == mid and ev.emoji == "👍"

    async def test_receipt(self):
        a, b = await self._pair()
        m1, m2 = new_mid(), new_mid()
        await a.send_receipt(DST, _READ, [m1, m2])
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert isinstance(ev, Receipt) and ev.kind == _READ and ev.mids == [m1, m2]

    async def test_typing(self):
        a, b = await self._pair()
        await a.send_typing(DST, True)
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert isinstance(ev, Typing) and ev.active is True

    async def test_profile_bio_and_avatar(self):
        a, b = await self._pair()
        a.state.set_profile(bio="hi bio", avatar=b"AVATARBYTES")
        await a.send_profile(DST)
        _feed(b, a._client, SRC)
        ev = _drain(b)[0]
        assert isinstance(ev, ProfileReceived)
        assert ev.bio == "hi bio" and ev.avatar == b"AVATARBYTES"


class TestHardening:
    def test_dispatch_fuzz(self):
        app = ChatApp(StubClient())
        rng = random.Random(0xC0A7)
        src = NodeID(os.urandom(20))
        for _ in range(5000):
            payload = bytes(rng.getrandbits(8) for _ in range(rng.randint(0, 256)))
            app._dispatch(src, payload)   # must never raise

"""
UDP over a slow line, in simulated time.

Two real `UDPTransport`s, their loops and timers included, on an event loop
whose clock jumps to the next event: a line of a given rate, delay and buffer
sits between them. Nothing here depends on the machine it runs on.
"""
import asyncio
import random
import selectors

import pytest

from src.packet import Packet
from src.transports import udp
from src.transports.contract import LinkBusy
from src.transports.udp import UDPTransport

RATE = 1_000_000        # bytes a second
DELAY = 0.010           # each way
BUFFER = 4_000_000      # what the line's router queues before it drops
A, B = ("192.0.2.1", 9001), ("198.51.100.1", 9001)


class _JumpingSelector(selectors.DefaultSelector):
    now = 1000.0

    def select(self, timeout=None):
        if timeout is None:
            raise RuntimeError("the simulation has nothing left to do")
        self.now += max(0.0, timeout)
        return super().select(0)


class _Clock:
    def __init__(self, selector) -> None:
        self.monotonic = lambda: selector.now


class _Line:
    """One direction: the socket of the end that sends into it."""

    def __init__(self, loop, clock, rate, *, loss=0.0, seed=1) -> None:
        self._loop, self._clock, self._rate = loop, clock, rate
        self._loss, self._rng = loss, random.Random(seed)
        self._free_at = 0.0
        self.delay, self.far = DELAY, None
        self.stalled_until = 0.0

    def sendto(self, data, _addr) -> None:
        now = self._clock.monotonic()
        self._free_at = max(self._free_at, now)
        if ((self._free_at - now) * self._rate + len(data) > BUFFER
                or self._rng.random() < self._loss):
            return
        self._free_at += len(data) / self._rate
        due = max(self._free_at, self.stalled_until) + self.delay
        self._loop.call_at(due, self.far.feed_datagram, data, None)

    def close(self) -> None: ...
    def get_extra_info(self, _name): return None


def _packet(size: int) -> Packet:
    return Packet.create(0x01, bytes(20), bytes(20), b"\x55" * size)


class _World:
    def __init__(self, monkeypatch, *, rate=RATE, loss=0.0, segments=True,
                 seed=1) -> None:
        selector = _JumpingSelector()
        self.clock = _Clock(selector)
        self.loop = asyncio.SelectorEventLoop(selector)
        self.loop.time = self.clock.monotonic
        self.loop._clock_resolution = 1e-6
        monkeypatch.setattr(udp, "time", self.clock)
        self.line = _Line(self.loop, self.clock, rate, loss=loss, seed=seed)
        self.back = _Line(self.loop, self.clock, 1e9)
        self.a = UDPTransport(self.line, B)
        self.b = UDPTransport(self.back, A)
        self.line.far, self.back.far = self.b, self.a
        if not segments:
            self.a._link.note_segments = lambda *_: None

    def run(self, scenario):
        async def main():
            self.a._start_tasks()
            self.b._start_tasks()
            self.a.keepalive()
            self.b.keepalive()
            await asyncio.sleep(0.05)
            try:
                return await scenario()
            finally:
                await self.a.close()
                await self.b.close()
        try:
            return self.loop.run_until_complete(main())
        finally:
            self.loop.close()

    async def transfer(self, total: int, *, small_every: float = 0.0,
                       size: int = 16_000):
        """Send ``total`` bytes; the rate they arrived at, and how long each
        small packet sent on the way took, as (sent at, took)."""
        started = self.clock.monotonic()
        waits: list = []
        sent_at: list = []
        done = asyncio.Event()

        async def bulk():
            for _ in range(total // size):
                while True:
                    try:
                        await self.a.send(_packet(size))
                        break
                    except LinkBusy:
                        continue

        async def small():
            while not done.is_set():
                await asyncio.sleep(small_every)
                sent_at.append(self.clock.monotonic())
                try:
                    await self.a.send(_packet(1))
                except LinkBusy:
                    waits.append((sent_at.pop() - started, 10.0))

        async def read():
            got = 0
            while got < total // size * size:
                packet = await self.b.receive()
                if len(packet.payload) == 1:
                    at = sent_at.pop(0)
                    waits.append((at - started, self.clock.monotonic() - at))
                else:
                    got += len(packet.payload)
            done.set()

        tasks = [asyncio.ensure_future(bulk())]
        if small_every:
            tasks.append(asyncio.ensure_future(small()))
        try:
            async with asyncio.timeout(600):     # simulated
                await read()
        finally:
            for task in tasks:
                task.cancel()
        return total / (self.clock.monotonic() - started), waits


class TestASmallPacketDoesNotWaitBehindATransfer:
    @pytest.mark.parametrize("size,segments", [
        (16_000, True), (16_000, False), (60_000, True)])
    def test_the_line_stays_full_and_the_queue_short(
            self, monkeypatch, size, segments):
        """Two queues made the wait: 128 packets here, and the megabytes the
        line's router takes before it drops anything."""
        world = _World(monkeypatch, segments=segments)
        rate, waits = world.run(
            lambda: world.transfer(20_000_000, small_every=0.25, size=size))
        assert rate >= 0.85 * RATE
        # The first seconds are the window finding out what the line holds.
        later = [took for at, took in waits if at > 3.0]
        assert len(later) > 40
        assert max(later) <= 0.6

    def test_a_line_slower_than_the_timer_is_not_filled_with_copies(self, monkeypatch):
        """At 125 kB/s a window takes seconds to cross. Each frame timed out on
        its own age while the ones before it were being acknowledged."""
        world = _World(monkeypatch, rate=125_000)
        rate, _ = world.run(lambda: world.transfer(2_000_000))
        assert rate >= 0.85 * 125_000
        assert world.a._link.retransmits < 20

    @pytest.mark.parametrize("segments,least", [(True, 0.75), (False, 0.9)])
    def test_random_loss_is_not_taken_for_a_queue(self, monkeypatch, segments, least):
        rates = []
        for seed in range(4):
            world = _World(monkeypatch, loss=0.01, segments=segments, seed=seed)
            rates.append(world.run(lambda: world.transfer(5_000_000))[0])
        assert sum(rates) / len(rates) >= least * RATE


class TestWhatTheDelayBoundDoesNotMistake:
    def test_one_stall_leaves_the_window_alone(self, monkeypatch):
        world = _World(monkeypatch, rate=100_000_000)
        link = world.a._link

        # A round here is one trip, so the frames of the stall are all it holds.
        # The timer is that of a jittery path: no timeout, whose undoing would
        # put the window back and hide a cut.
        world.line.delay = world.back.delay = 0.05
        link.set_rto_floor(1.0)

        async def stalled():
            task = asyncio.ensure_future(world.transfer(20_000_000))
            await asyncio.sleep(1.0)
            before = link._cwnd, link._ssthresh
            world.line.stalled_until = world.clock.monotonic() + 0.4
            await asyncio.sleep(1.0)
            after = link._cwnd, link._ssthresh
            await task
            return before, after

        before, after = world.run(stalled)
        assert after >= before and after[1] >= before[1]

    def test_a_path_that_got_longer_is_learnt(self, monkeypatch):
        """Otherwise the link sits at its smallest window, 32 kB a round trip,
        until the memory of the shorter path runs out."""
        world = _World(monkeypatch, rate=10_000_000)
        link = world.a._link

        async def moved():
            await world.transfer(5_000_000)
            world.line.delay = 0.250
            await world.transfer(10_000_000)
            return (await world.transfer(10_000_000))[0]

        rate = world.run(moved)
        assert min(link._base) >= 0.250
        assert rate >= 0.5 * 256 * 1200 / 0.260     # what the frame bound allows

    def test_our_own_queue_does_not_become_the_path(self, monkeypatch):
        """A transfer longer than the memory of the path's round trip."""
        monkeypatch.setattr(udp, "_BASE_BUCKET", 3.0)
        world = _World(monkeypatch)
        rate, waits = world.run(
            lambda: world.transfer(30_000_000, small_every=0.25))
        assert min(world.a._link._base) < 0.1
        assert max(took for at, took in waits if at > 3.0) <= 0.6
        assert rate >= 0.85 * RATE


class TestTheSendQueueIsBoundedInBytes:
    async def test_large_packets_fill_it_long_before_the_count(self):
        transport = UDPTransport(object(), B)          # no send loop
        queue = transport._link._send_queue
        sent = 0
        while transport._link.enqueue(_packet(60_000)):
            sent += 1
        assert sent == 3 and queue.qsize() == 3
        waiting = asyncio.create_task(transport.send(_packet(1)))
        await asyncio.sleep(0.01)
        assert not waiting.done()
        queue.get_nowait()
        await asyncio.wait_for(waiting, 1)

    async def test_an_empty_one_takes_any_packet(self, monkeypatch):
        monkeypatch.setattr(udp, "_MAX_SEND_QUEUE_BYTES", 10)
        transport = UDPTransport(object(), B)
        assert transport._link.enqueue(_packet(60_000))

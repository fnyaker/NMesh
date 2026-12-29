"""
The way out of one link: whose turn it is, and what waits without a caller.

A medium takes one packet at a time and may hold its caller while it is full.
Two rules make that harmless to everybody else. What keeps the link alive goes
ahead of what it carries. And nobody who serves one link ever waits for another:
a receive loop leaves its packet here (:meth:`Outgoing.post`) and goes on
reading. No medium and no packet format here: the three functions given know.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Awaitable, Callable

from ..transports.contract import LinkBusy
from .constants import (_OUTBOX_BYTES, _OUTBOX_PACKETS, _OUTBOX_URGENT, _ROOM_FREE,
                        _ROOM_PACE, _ROOM_WAIT, _ROOM_WAIT_REFILL, _TURN_WAIT)


class Patience:
    """How long one link may be left unread while others make room for what it
    brings. Kept by the link served, or one that takes a packet now and then
    would hold every link that sends to it, for as long as it likes."""

    def __init__(self) -> None:
        self._left, self._at = _ROOM_WAIT, time.monotonic()

    def left(self) -> float:
        now = time.monotonic()
        self._left = min(_ROOM_WAIT, self._left + (now - self._at) * _ROOM_WAIT_REFILL)
        self._at = now
        return max(0.0, self._left)

    def waited(self, seconds: float, size: int) -> None:
        """What a link in working order takes for a packet is not counted: that
        wait is what slows a sender to the pace of the way out."""
        if seconds > _ROOM_FREE + size / _ROOM_PACE:
            self._left -= seconds


class Outgoing:
    """``carry(packet)`` gives it to the medium, waiting for room if it must;
    ``offer(packet)`` does the same only if there is room now, and says whether
    it went; ``ended(exc)`` hears that the link failed under a packet nobody was
    waiting for, ``refused(packet)`` that it was too full for one."""

    def __init__(self, carry: Callable[..., Awaitable[None]],
                 offer: Callable[..., bool],
                 ended: Callable[[BaseException], None],
                 refused: Callable[[object], None]) -> None:
        self._carry, self._offer = carry, offer
        self._ended, self._refused = ended, refused
        self._busy = False
        # Urgent first in both: who waits for a turn, and what waits for a send.
        self._turns: tuple[deque, deque] = deque(), deque()
        self._box: tuple[deque, deque] = deque(), deque()
        self._held = [0, 0]                 # bytes in each
        self._flusher: asyncio.Task | None = None
        self._moved = asyncio.Event()       # something left the box
        self._stuck = False                 # nothing did for a whole wait

    async def send(self, packet, urgent: bool = False) -> None:
        """Wait for a turn, then for the medium. Raises what the medium does,
        and ``LinkBusy`` when no turn came in time."""
        if self._busy:
            await self._turn(urgent)
        self._busy = True
        try:
            await self._carry(packet)
        finally:
            self._pass_turn()

    async def _turn(self, urgent: bool) -> None:
        turn = asyncio.get_running_loop().create_future()
        queue = self._turns[0 if urgent else 1]
        queue.append(turn)
        try:
            async with asyncio.timeout(_TURN_WAIT):
                await turn
        except BaseException as exc:
            if turn.done() and not turn.cancelled():
                self._pass_turn()               # it came as we were leaving
            elif turn in queue:
                queue.remove(turn)
            if isinstance(exc, TimeoutError):
                raise LinkBusy("others were waiting for this link") from None
            raise

    def _pass_turn(self) -> None:
        for queue in self._turns:
            while queue:
                turn = queue.popleft()
                if not turn.done():
                    turn.set_result(None)       # the link stays taken: it is theirs
                    return
        self._busy = False

    def post(self, packet, size: int, urgent: bool = False) -> bool:
        """Never waits. False when there is no room even here: the packet is not
        taken. Raises what the medium does when the link is gone."""
        if not self._busy and not any(self._box) and self._offer(packet):
            return True
        # Counted apart: a link busy with what it carries still answers a PING.
        kind, most = (0, _OUTBOX_URGENT) if urgent else (1, _OUTBOX_PACKETS)
        box = self._box[kind]
        if box and self._held[kind] + size > _OUTBOX_BYTES or len(box) >= most:
            return False
        box.append((packet, size))
        self._held[kind] += size
        if self._flusher is None or self._flusher.done():
            self._flusher = asyncio.get_running_loop().create_task(self._flush())
        return True

    async def pass_on(self, packet, size: int, urgent: bool = False,
                      patience: Patience | None = None) -> bool:
        """:meth:`post`, after a short wait for room if there is none: what
        slows a sender down to the pace of the link its packets leave by. A link
        that takes nothing at all is waited for once, not once per packet, and
        ``patience`` is that of the link the packet came by."""
        if self.post(packet, size, urgent):
            return True
        most = _ROOM_WAIT if patience is None else patience.left()
        if self._stuck or most < _ROOM_FREE:
            return False
        self._moved.clear()
        started = time.monotonic()
        try:
            async with asyncio.timeout(most):
                await self._moved.wait()
        except TimeoutError:
            self._stuck = most >= _ROOM_WAIT
        finally:
            if patience is not None:
                patience.waited(time.monotonic() - started, size)
        return self.post(packet, size, urgent)

    async def _flush(self) -> None:
        while any(self._box):
            kind = 0 if self._box[0] else 1
            packet, size = self._box[kind].popleft()
            self._held[kind] -= size
            try:
                await self.send(packet, kind == 0)
                self._stuck = False
                self._moved.set()
            except LinkBusy:
                self._refused(packet)
            except Exception as exc:            # noqa: BLE001 — the link is gone
                self._empty()
                self._ended(exc)
                return

    def _empty(self) -> None:
        for queue in self._box:
            queue.clear()
        self._held = [0, 0]

    def stop(self) -> None:
        self._empty()
        if self._flusher is not None:
            self._flusher.cancel()


__all__ = ["Outgoing", "Patience"]

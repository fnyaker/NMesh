"""
What fleet has to say to each peer, in order, and what gives way when it is slow.

Every reply used to be a task of its own among sixty-four, and the sixty-fifth
was thrown away without a word. A talkative update on a slow link filled them
all, so the one frame that mattered — "it finished" — was the one that went.

One queue per peer, drained by one task, so frames leave in the order they were
said. Three kinds of frame, and only the first is ever a promise:

  - **kept** — an answer, a result, a step. Never dropped. What bounds them is
    admission: a peer with ``MAX_WAITING`` of them unsent has its next request
    refused before any work is done for it (:meth:`Outboxes.congested`), and the
    jobs already running are counted elsewhere and end in a bounded number each;
  - **stream** — a piece of something that keeps coming: a command's output, a
    pushed log line, the current link list. The *oldest* gives way past
    ``MAX_STREAM``, because the newest is the one worth reading, and whoever
    queued it is told so it can be said;
  - **refusal** — the answer to a request nothing was done for. Bounded apart,
    and the newest is dropped: anyone may cause one, enrolled or not.
"""
from __future__ import annotations

import asyncio
from collections import deque

from ..node_id import NodeID

KEPT, STREAM, REFUSAL = "kept", "stream", "refusal"

MAX_WAITING = 64          # kept frames unsent before a peer's requests are refused
MAX_STREAM = 64           # stream frames held per peer; the oldest gives way
MAX_REFUSALS = 32         # refusals held per peer; the newest is dropped
MAX_PEERS = 320           # peers a refusal may open a queue for


class _Frame:
    __slots__ = ("payload", "kind", "need", "dropped")

    def __init__(self, payload: bytes, kind: str, need: str, dropped) -> None:
        self.payload = payload
        self.kind = kind
        self.need = need
        self.dropped = dropped


class _Box:
    __slots__ = ("frames", "count", "task")

    def __init__(self) -> None:
        self.frames: deque = deque()
        self.count = {KEPT: 0, STREAM: 0, REFUSAL: 0}
        self.task: asyncio.Task | None = None


class Outboxes:
    """One queue per peer. ``send(target, payload)`` puts a frame on the mesh
    and never raises; ``allows(node_hex, capability)`` is the ledger, asked as
    each frame leaves."""

    def __init__(self, send, allows) -> None:
        self._send = send
        self._allows = allows
        self._boxes: dict[bytes, _Box] = {}

    def post(self, target: NodeID, payload: bytes, *, kind: str = KEPT,
             need: str = "", dropped=None) -> bool:
        """Queue one frame. False when it was not taken (refusals only).

        ``need`` names the capability the frame is an answer under: one still
        waiting here when that right is taken back is never sent. ``dropped`` is
        called when a stream frame gives way to a newer one."""
        box = self._boxes.get(target.raw)
        if kind == REFUSAL:
            if box is None and len(self._boxes) >= MAX_PEERS:
                return False
            if box is not None and box.count[REFUSAL] >= MAX_REFUSALS:
                return False
        if box is None:
            box = self._boxes[target.raw] = _Box()
        box.frames.append(_Frame(payload, kind, need, dropped))
        box.count[kind] += 1
        if box.count[STREAM] > MAX_STREAM:
            self._give_way(box)
        if box.task is None:
            box.task = asyncio.create_task(self._drain(target, box))
        return True

    def congested(self, target: NodeID) -> bool:
        """Whether this peer already has all the unsent answers we will hold."""
        box = self._boxes.get(target.raw)
        return box is not None and box.count[KEPT] >= MAX_WAITING

    def stop(self) -> None:
        for box in list(self._boxes.values()):
            box.frames.clear()
            if box.task is not None:
                box.task.cancel()
        self._boxes.clear()

    @staticmethod
    def _give_way(box: _Box) -> None:
        for index, frame in enumerate(box.frames):
            if frame.kind == STREAM:
                del box.frames[index]
                box.count[STREAM] -= 1
                if frame.dropped is not None:
                    frame.dropped()
                return

    async def _drain(self, target: NodeID, box: _Box) -> None:
        node_hex = target.raw.hex()
        try:
            while box.frames:
                frame = box.frames.popleft()
                box.count[frame.kind] -= 1
                if frame.need and not self._allows(node_hex, frame.need):
                    continue
                await self._send(target, frame.payload)
        finally:
            # Nothing awaits between the last look at the queue and here, so a
            # frame posted from now on finds no box and opens another.
            if self._boxes.get(target.raw) is box:
                self._boxes.pop(target.raw)

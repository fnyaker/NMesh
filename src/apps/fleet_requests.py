"""
The questions fleet has asked and is still waiting on, and when it stops waiting.

A reply counts only against a question written down here: same id, same kind,
**same node**. The book used to hold sixty-four questions and drop the oldest for
the next one, without a deadline — so the links of a machine that was switched
off, asked for again every twelve seconds, pushed out an update that was still
running somewhere else, and its result was then thrown away as unsolicited.

A question ends in one of three ways, and all three are said: it is answered; it
runs past its deadline; or, with the book full, it gives its place away. Past its
deadline it is still remembered for :data:`LATE` seconds, because on a mesh that
stores and forwards an answer can arrive after the person was told there was
none — and then it is the answer that is true.
"""
from __future__ import annotations

import secrets
import time

RID_LEN = 8
MAX_OPEN = 1024           # questions remembered at once, answered late included
LATE = 600.0              # how long an overdue question still accepts its answer

# kind -> (seconds to the first word, seconds between two words after it).
# A kind that is not here is waited on by a live call with a timeout of its own.
# The machine doing an update or an installation speaks before each step, so
# its silence at the start already means something; the rest say one thing only,
# and what they are given is what the far side may take, with room for the mesh.
DEADLINES = {
    "status": (45.0, 45.0),
    "links": (45.0, 45.0),
    "logs": (45.0, 45.0),
    "shell": (45.0, 45.0),
    "invite": (90.0, 90.0),           # its address is checked from elsewhere first
    "notice": (60.0, 60.0),
    "docker": (150.0, 150.0),
    "docker-slow": (4200.0, 4200.0),
    "scan": (480.0, 480.0),
    "update": (120.0, 3700.0),
    "provision": (240.0, 1900.0),     # an invitation first, tried two ways
}
# What gives way first when the book is full: asked again by itself, and worth
# nothing once it is.
_CHEAP = ("links", "status", "logs", "notice")


class Request:
    """One question. ``op`` and ``detail`` are what an answer is read against:
    ours to say, never the answer's. ``quiet`` is one nobody is waiting on."""

    __slots__ = ("target", "kind", "op", "detail", "slow", "quiet", "at",
                 "heard", "overdue")

    def __init__(self, target, kind: str, op: str, detail, slow: bool,
                 quiet: bool) -> None:
        self.target = target
        self.kind = kind
        self.op = op
        self.detail = detail
        self.slow = slow
        self.quiet = quiet
        self.at = time.monotonic()        # asked, or last heard from
        self.heard = False
        self.overdue = False              # the person was told there is no answer

    def late(self, now: float) -> bool:
        limits = DEADLINES.get(self.kind + "-slow" if self.slow else self.kind)
        return limits is not None and now - self.at > limits[self.heard]


class RequestBook:
    """``lost(rid, request)`` is told of a question that gave its place away."""

    def __init__(self, lost=None) -> None:
        self._open: dict[str, Request] = {}
        self._lost = lost

    def __contains__(self, rid) -> bool:
        return rid in self._open

    def __len__(self) -> int:
        return len(self._open)

    def open(self, target, kind: str, *, op: str = "", detail=None,
             slow: bool = False, quiet: bool = False) -> str:
        while len(self._open) >= MAX_OPEN:
            self._give_way()
        rid = secrets.token_hex(RID_LEN)
        self._open[rid] = Request(target, kind, op, detail, slow, quiet)
        return rid

    def find(self, src, rid: str, kind: str) -> Request | None:
        """The question ``rid`` names, if ``src`` is the node it was put to and
        this is that kind of answer. Counts as a word from it."""
        request = self._open.get(rid)
        if request is None or request.target != src or request.kind != kind:
            return None
        request.at = time.monotonic()
        request.heard, request.overdue = True, False
        return request

    def claim(self, src, rid: str, kind: str = "") -> Request | None:
        """Take the question an answer closes. Same three conditions; without
        ``kind`` (a refusal answers any of them) the first two."""
        request = self._open.get(rid)
        if (request is None or request.target != src
                or (kind and request.kind != kind)):
            return None
        return self._open.pop(rid)

    def forget(self, rid: str) -> None:
        self._open.pop(rid, None)

    def overdue(self) -> list[tuple[str, Request]]:
        """The questions that have just run out of time, each reported once."""
        now = time.monotonic()
        out = []
        for rid, request in list(self._open.items()):
            if request.overdue:
                if now - request.at > LATE:
                    del self._open[rid]
            elif request.late(now):
                request.overdue, request.at = True, now
                out.append((rid, request))
        return out

    def _give_way(self) -> None:
        def worth(item) -> tuple:
            _rid, request = item
            return (not request.overdue, request.kind not in _CHEAP, request.at)
        rid, request = min(self._open.items(), key=worth)
        del self._open[rid]
        if self._lost is not None and not request.overdue:
            self._lost(rid, request)

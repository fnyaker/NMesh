"""
Which nodes this one wants a link with, why, and when to dial them next.

One book for every reason a node is dialled in the background, so that each
remote node has one owner: one schedule per reason, one dial at a time. No
socket and no clock here — times are passed in, and what the book cannot know
(who may be dialled at all, whether a want is already met) is asked of the two
functions it is given. `mesh/keeping.py` does the dialling.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from enum import IntEnum
from typing import Callable

from ..node_id import NodeID
from ..uri import _MAX_ADDRESSES
from .constants import (_LINK_LASTED, _MLO_DIAL_FLOOR, _MLO_DIAL_MAX, _MLO_DIAL_MIN,
                        _MLO_DIAL_PER_PASS, _MLO_DIAL_TRACKED,
                        _NEIGHBOR_MAX_IN_FLIGHT, _NEIGHBOR_RETRY_MAX,
                        _NEIGHBOR_RETRY_MIN, _NEIGHBOR_RETRY_TRACKED,
                        _RECONNECT_BACKOFF_MAX, _RECONNECT_FIRST_DELAY,
                        _RECONNECT_MAX_IN_FLIGHT, _RECONNECT_NODES_TRACKED,
                        _RECONNECT_PATIENT_MAX, _RECONNECT_WINDOW,
                        _RESCUE_FLOOR, _RESCUE_MAX, _RESCUE_MIN,
                        _RESCUE_PER_PASS, _RESCUE_TRACKED, _RETRY_MAX_PER_PASS,
                        _RETRY_NODES_SCANNED, _RETRY_TICK)


class Reason(IntEnum):
    """Why a node is wanted, most urgent first."""
    LOST = 0        # a link to it died under us
    NEAR = 1        # neighbour maintenance names it
    RESCUE = 2      # every link to it loses too many probes
    SECOND = 3      # a bundle needs a second link to it
    MEDIUM = 4      # the medium of one of its addresses asks for a retry


LOST, NEAR, RESCUE, SECOND, MEDIUM = Reason

# Both ask for a way to a node there is none to, so one attempt answers both.
_ROUTE = (LOST, NEAR)
# Met by any link at all; the other two are about a node already linked.
_UNLINKED = (LOST, NEAR, MEDIUM)


@dataclass(frozen=True)
class Rule:
    """What one reason may cost."""
    tracked: int            # nodes remembered
    at_once: int            # dials open at a time…
    gap: float              # …each place staying taken this long after one ends
    first: float            # wait after one failure, doubling…
    longest: float          # …to here
    start: float = 0.0      # wait before the first attempt
    once: bool = False      # one attempt per naming, not a chase

    def delay(self, attempts: int) -> float:
        return min(self.longest, self.first * 2 ** min(attempts - 1, 10))


RULES = {
    LOST: Rule(_RECONNECT_NODES_TRACKED, _RECONNECT_MAX_IN_FLIGHT, 0.0,
               _RECONNECT_FIRST_DELAY, _RECONNECT_BACKOFF_MAX,
               start=_RECONNECT_FIRST_DELAY),
    NEAR: Rule(_NEIGHBOR_RETRY_TRACKED, _NEIGHBOR_MAX_IN_FLIGHT, 0.0,
               _NEIGHBOR_RETRY_MIN, _NEIGHBOR_RETRY_MAX, once=True),
    RESCUE: Rule(_RESCUE_TRACKED, _RESCUE_PER_PASS, _RESCUE_FLOOR,
                 _RESCUE_MIN, _RESCUE_MAX),
    SECOND: Rule(_MLO_DIAL_TRACKED, _MLO_DIAL_PER_PASS, _MLO_DIAL_FLOOR,
                 _MLO_DIAL_MIN, _MLO_DIAL_MAX),
    # The cadence is the medium's: whoever names the node says when it is due.
    MEDIUM: Rule(_RETRY_NODES_SCANNED, _RETRY_MAX_PER_PASS, _RETRY_TICK,
                 0.0, 0.0, once=True),
}


@dataclass
class Want:
    due: float
    wanted: bool = True             # False: only the backoff is remembered
    attempts: int = 0
    urgent_until: float = 0.0       # LOST: when the chase turns patient
    failed: tuple[str, ...] = ()    # SECOND: addresses that did not answer
    up_at: float | None = None      # LOST: when the link it was chased for came


class LinkBook:
    """``refused(node)``: never to be dialled, whatever the reason; asked when
    a want is added and again when it falls due. ``settled(node, reason)``: the
    reason no longer holds; asked when it falls due."""

    def __init__(self, refused: Callable[[NodeID], bool] = lambda node: False,
                 settled: Callable[[NodeID, Reason], bool]
                 = lambda node, reason: False) -> None:
        self._refused = refused
        self._settled = settled
        self._books: dict[Reason, OrderedDict[NodeID, Want]] = {
            reason: OrderedDict() for reason in Reason}
        self._dials: dict[NodeID, Reason] = {}
        self._ended = {reason: deque(maxlen=RULES[reason].at_once)
                       for reason in Reason}

    # -- what is wanted -----------------------------------------------------

    def want(self, node: NodeID, reason: Reason, now: float,
             due: float | None = None) -> bool:
        """Name a node; False when it may not be dialled. One already in the
        book keeps its schedule: what a peer does must not buy it a dial."""
        if self._refused(node):
            self.forget(node)
            return False
        book = self._books[reason]
        held = book.get(node)
        if held is None:
            held = book[node] = Want(now + RULES[reason].start)
            if len(book) > RULES[reason].tracked:
                # What is only remembered goes before what is wanted.
                del book[next((other for other, row in list(book.items())
                               if not row.wanted), next(iter(book)))]
        if held.up_at is not None:
            # Chased, reached, lost again. One that did not last is one more
            # failure, or a peer that answers and hangs up buys a dial each time.
            held.attempts = (held.attempts + 1
                             if now - held.up_at < _LINK_LASTED else 0)
            held.due = now + (RULES[reason].delay(held.attempts)
                              if held.attempts else RULES[reason].start)
            held.up_at = None
        held.wanted = True
        held.urgent_until = now + _RECONNECT_WINDOW
        if due is not None:
            held.due = due
        return True

    def drop(self, node: NodeID, reason: Reason) -> None:
        """No longer wanted for this. Its backoff outlives it, or a link that
        flaps around a threshold would buy a dial each time it crosses."""
        held = self._books[reason].get(node)
        if held is not None:
            held.wanted = False
            if reason in _UNLINKED or not held.attempts:
                self._books[reason].pop(node, None)

    def linked(self, node: NodeID, now: float) -> None:
        """A link to it came up, by whatever path. What the chase cost is kept
        until the link has shown that it lasts."""
        for reason in _UNLINKED:
            if reason is not LOST:
                self._books[reason].pop(node, None)
        held = self._books[LOST].get(node)
        if held is not None:
            held.wanted = False
            if held.up_at is None:
                held.up_at = now

    def forget(self, node: NodeID) -> None:
        for book in self._books.values():
            book.pop(node, None)

    def moved(self, now: float) -> list[NodeID]:
        """This machine changed network: what failed from the old one says
        nothing. Returns the nodes whose dial set out from there."""
        for reason in _ROUTE:
            for node, held in list(self._books[reason].items()):
                if not held.wanted:
                    del self._books[reason][node]
            for held in self._books[reason].values():
                held.attempts, held.due = 0, now
                held.urgent_until = now + _RECONNECT_WINDOW
        return [node for node, reason in self._dials.items() if reason in _ROUTE]

    # -- what to dial -------------------------------------------------------

    def due(self, now: float, room: int) -> list[tuple[NodeID, Reason]]:
        """At most ``room`` dials to start now, one per node, for the most
        urgent reason it has. Within a reason the fewest failures go first: a
        node that never answers must not hold up one that would."""
        rows: list[tuple[Reason, int, NodeID]] = []
        taken = set(self._dials)
        for reason, book in self._books.items():
            for node, held in list(book.items()):
                if (not held.wanted or node in taken
                        or self._due_at(node, reason, held) > now):
                    continue
                if self._refused(node):
                    self.forget(node)
                elif self._settled(node, reason):
                    self.drop(node, reason)
                else:
                    taken.add(node)
                    rows.append((reason, held.attempts, node))
        rows.sort(key=lambda row: row[:2])
        free = {reason: self._free(reason, now) for reason in Reason}
        chosen = []
        for reason, _attempts, node in rows:
            if len(chosen) < room and free[reason] > 0:
                free[reason] -= 1
                chosen.append((node, reason))
        return chosen

    def _due_at(self, node: NodeID, reason: Reason, held: Want) -> float:
        """A node being chased is not dialled sooner for being near as well."""
        lost = self._books[LOST].get(node) if reason is NEAR else None
        return held.due if lost is None or not lost.wanted else max(
            held.due, lost.due)

    def next_due(self, now: float) -> float | None:
        """When `due` next has something to say, or None while only the end of
        a dial can change that."""
        soonest = None
        for reason, book in self._books.items():
            waiting = [self._due_at(node, reason, held)
                       for node, held in list(book.items())
                       if held.wanted and node not in self._dials]
            if not waiting:
                continue
            at = min(waiting)
            if self._free(reason, now) <= 0:
                resting = self._resting(reason, now)
                if not resting:
                    continue
                at = max(at, resting[0])
            soonest = at if soonest is None else min(soonest, at)
        return soonest

    def _resting(self, reason: Reason, now: float) -> list[float]:
        """When each place still held by a dial that ended comes free."""
        gap = RULES[reason].gap
        return [at + gap for at in self._ended[reason] if at + gap > now]

    def _free(self, reason: Reason, now: float) -> int:
        return (RULES[reason].at_once - len(self._resting(reason, now))
                - sum(1 for held in self._dials.values() if held is reason))

    # -- dials --------------------------------------------------------------

    def started(self, node: NodeID, reason: Reason) -> None:
        self._dials[node] = reason

    def ended(self, node: NodeID, worked: bool | None, now: float) -> None:
        """How the dial went; None when it was cut short and proves nothing.
        ``now`` is after it: a delay counted from before a dial that takes
        seconds would have run out by the time it is set."""
        reason = self._dials.pop(node, None)
        if reason is None:
            return
        self._ended[reason].append(now)
        if worked is None:
            return
        if worked:
            if reason in _UNLINKED:
                self.linked(node, now)
            else:
                self._books[reason].pop(node, None)
            return
        for each in _ROUTE if reason in _ROUTE else (reason,):
            held = self._books[each].get(node)
            if held is None or not held.wanted:
                continue
            rule = RULES[each]
            held.attempts += 1
            held.wanted = not rule.once
            # Past the window the wait is flat: the count says how expensive
            # the dials were, not how long we have been trying.
            patient = each is LOST and now >= held.urgent_until
            held.due = now + (_RECONNECT_PATIENT_MAX if patient
                              else rule.delay(held.attempts))

    def note_failed(self, node: NodeID, reason: Reason, uri: str) -> None:
        held = self._books[reason].get(node)
        if held is not None and uri not in held.failed:
            held.failed = (held.failed + (uri,))[-_MAX_ADDRESSES:]

    # -- reading it ---------------------------------------------------------

    def get(self, node: NodeID, reason: Reason) -> Want | None:
        """What is held of it, wanted or only remembered."""
        return self._books[reason].get(node)

    def wants(self, node: NodeID, reason: Reason) -> bool:
        held = self._books[reason].get(node)
        return held is not None and held.wanted

    def wanted(self, reason: Reason) -> list[NodeID]:
        return [node for node, held in list(self._books[reason].items())
                if held.wanted]

    def failures(self, node: NodeID, reason: Reason) -> int:
        held = self._books[reason].get(node)
        return held.attempts if held is not None else 0

    def backing_off(self, node: NodeID, reason: Reason, now: float) -> bool:
        held = self._books[reason].get(node)
        return held is not None and held.due > now

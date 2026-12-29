"""
What one node may ask of us, and what is held against one that misbehaves.

Being in the network is not being trusted. Two things follow, and they are the
whole of what this node does about it, on its own and for itself:

:class:`Budget`
    How often each kind of message is worked on for one node. Past it, the
    message is dropped and nothing else happens: an honest node can be busy, so
    speed alone is never held against anybody.

:class:`Conduct`
    One counter per identity, for what a correct node *never* does: a frame that
    cannot be read, a record whose signature is false. It drains with time.
    Full, the identity is refused for a while: its links are closed, a new one
    is not opened, and the reason is there for a person to read, with a way to
    clear it. Then it starts again from nothing.

An application reports the senders that go past its own limits
(:mod:`src.app_guard`). That is written against them and shown, and at most half
fills the counter: a fault in one app, or one that lies, must not be able to
turn a node away.

Counted here and nowhere else: nothing is told to the other nodes, and nothing
they say about a third one is listened to.

:class:`RateGate` is the same idea for an application, which counts its own
senders by its own rules.
"""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from dataclasses import dataclass

from .node_id import NodeID

LIMIT = 32              # faults a node may add up before it is refused
DRAIN = 60.0            # seconds for one fault to be forgotten
HOLD = 1800.0           # seconds a node that went past it stays refused
FROM_APPS = LIMIT // 2  # what the reports of applications can add up to
MAX_WEIGHT = 8          # what one report can weigh
MAX_REASON = 120
MAX_TRACKED = 1024

# Why, in words a person reads: kept here so that the console can translate each
# (`control/said.py`).
UNREADABLE = "it sent frames that cannot be read"
MALFORMED = "it sent messages in a form the protocol does not allow"
FALSE_RECORD = "it passed on signed records that do not verify"
BAD_RELEASE = "it offered a version of the program that does not verify"
FROM_APP = "an app reports that it sends too much"
REFUSED_HERE = "this machine is refused here for a while"


class Budget:
    """So many messages of one kind per node and per window.

    One table for every kind, so that there is one place to get a bound wrong.
    Each keeps its own ceiling: the kinds are not comparable, and one shared
    count would let the cheapest spend what the others need."""

    __slots__ = ("_seen", "_most")

    def __init__(self, most: int) -> None:
        self._seen: OrderedDict[tuple[str, bytes], tuple] = OrderedDict()
        self._most = max(1, int(most))

    def allow(self, kind: str, who: bytes, maximum: int, window: float,
              now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        key = (kind, who)
        held = self._seen.get(key)
        if held is None or now >= held[1]:
            if held is None and len(self._seen) >= self._most:
                self._make_room(now)
            self._seen[key] = (1, now + window)
            self._seen.move_to_end(key)
            return maximum > 0
        if held[0] >= maximum:
            return False
        self._seen[key] = (held[0] + 1, held[1])
        return True

    def _make_room(self, now: float) -> None:
        """What has run out first; a count still running only when none has."""
        for key in [k for k, (_n, ends) in self._seen.items() if now >= ends]:
            del self._seen[key]
        while len(self._seen) >= self._most:
            self._seen.popitem(last=False)

    def __len__(self) -> int:
        return len(self._seen)


@dataclass
class _Record:
    seen: float = 0.0           # faults this node saw itself
    told: float = 0.0           # faults its applications reported
    at: float = 0.0             # when both were last drained
    until: float = 0.0          # refused until then
    reason: str = ""
    noted: float = 0.0          # the wall clock, for a person


class Conduct:
    """What is held against each identity. In memory: a refusal is shorter than
    most of the reasons to restart a node, and a file of them would outlive the
    fault that filled it."""

    __slots__ = ("_records", "_most")

    def __init__(self, most: int = MAX_TRACKED) -> None:
        self._records: dict[bytes, _Record] = {}
        self._most = max(1, int(most))

    def note(self, node_id: NodeID, weight: float = 1.0, reason: str = "", *,
             from_app: bool = False, now: float | None = None) -> bool:
        """Hold one fault against a node. True when this is what gets it
        refused, and only then."""
        now = time.monotonic() if now is None else now
        try:
            weight = float(weight)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(weight) or weight <= 0:
            return False
        record = self._live(node_id.raw, now)
        if record is None:
            self._make_room(now)
            record = self._records[node_id.raw] = _Record(at=now)
        if now < record.until:
            return False
        weight = min(weight, MAX_WEIGHT)
        if from_app:
            record.told = min(FROM_APPS, record.told + weight)
        else:
            record.seen += weight
        record.reason = str(reason or "")[:MAX_REASON]
        record.noted = time.time()
        if math.ceil(record.seen + record.told) < LIMIT:
            return False
        record.seen = record.told = 0.0
        record.until = now + HOLD
        return True

    def refused(self, node_id: NodeID, now: float | None = None) -> bool:
        record = self._records.get(node_id.raw)
        return record is not None and \
            (time.monotonic() if now is None else now) < record.until

    def reason(self, node_id: NodeID) -> str:
        record = self._records.get(node_id.raw)
        return record.reason if record is not None else ""

    def forgive(self, node_id: NodeID) -> bool:
        return self._records.pop(node_id.raw, None) is not None

    def rows(self, now: float | None = None) -> list[dict]:
        """For the console: the refused first, then the fullest."""
        now = time.monotonic() if now is None else now
        rows = []
        for raw in list(self._records):
            record = self._live(raw, now)
            if record is None:
                continue
            left = max(0.0, record.until - now)
            rows.append({
                "node": raw.hex(), "refused": left > 0,
                "seconds_left": math.ceil(left),
                "faults": LIMIT if left else math.ceil(record.seen + record.told),
                "limit": LIMIT, "reason": record.reason, "at": record.noted,
            })
        rows.sort(key=lambda r: (-r["seconds_left"], -r["faults"], r["node"]))
        return rows

    def _live(self, raw: bytes, now: float) -> _Record | None:
        """The record drained up to now, or None once nothing is left of it."""
        record = self._records.get(raw)
        if record is None or now < record.until:
            return record
        gone = (now - max(record.at, record.until)) / DRAIN
        if gone > 0:
            record.at = now
            record.seen = max(0.0, record.seen - gone)
            record.told = max(0.0, record.told - gone)
        if record.seen <= 0 and record.told <= 0:
            del self._records[raw]
            return None
        return record

    def _make_room(self, now: float) -> None:
        """The emptiest goes first and a refusal last: identities are free, and
        a crowd of new ones must not be a way to be forgotten."""
        if len(self._records) < self._most:
            return
        for raw in list(self._records):
            self._live(raw, now)
        while len(self._records) >= self._most:
            del self._records[min(self._records, key=lambda raw: (
                self._records[raw].until > now,
                self._records[raw].seen + self._records[raw].told,
                self._records[raw].until, self._records[raw].at))]


class RateGate:
    """A per-sender allowance an application can hold, and what it does when
    one is spent.

    Every app that has ever needed this wrote its own — fleet counts requests
    per window, the core counts gossip per link, chat counts messages — and each
    one wrote it slightly differently. The thresholds still belong to the app
    (only chat knows what too many messages is), but the *shape* does not, and
    neither does what happens next: the app reports the sender and the node
    decides, because weighing one app's complaint against another's is a
    node-wide judgement, not an app's.

    Bounded by construction: senders are forgotten oldest-first, so tracking
    cannot itself become the memory the flood was after."""

    __slots__ = ("_max", "_window", "_max_senders", "_seen")

    def __init__(self, max_events: int, window: float,
                 max_senders: int = 512) -> None:
        self._max = max(1, int(max_events))
        self._window = max(0.001, float(window))
        self._max_senders = max(1, int(max_senders))
        self._seen: dict[bytes, tuple[int, float]] = {}

    def allow(self, sender: NodeID, *, now: float | None = None) -> bool:
        """Claim one event. ``False`` once the sender is over its allowance —
        which is the moment the caller should report it."""
        stamp = time.monotonic() if now is None else now
        for key in [k for k, (_n, start) in self._seen.items()
                    if stamp - start > self._window]:
            del self._seen[key]
        while len(self._seen) >= self._max_senders and sender.raw not in self._seen:
            self._seen.pop(next(iter(self._seen)), None)
        count, start = self._seen.get(sender.raw, (0, stamp))
        if stamp - start > self._window:
            count, start = 0, stamp
        count += 1
        self._seen[sender.raw] = (count, start)
        return count <= self._max

    def forget(self, sender: NodeID) -> None:
        self._seen.pop(sender.raw, None)

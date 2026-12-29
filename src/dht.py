"""
What a node holds for the network, and how it asks the network for it.

Three stores are filled by strangers: the content-addressed values here, the
names (:mod:`src.pseudo_dir`) and the packages (:mod:`src.pkg_dir`). They share
one problem and this module is its one answer: **no peer may fill, freeze or
falsify them.**

  - **Falsify.** A value is keyed by its own hash (``sha256(value)[:20]``) and
    ``put`` refuses any other key; a name or package record is signed by the
    node it speaks about. So nothing false gets in, only too much of it.
  - **Fill.** Every bound evicts from **whoever takes the most room**, never
    the globally oldest entry: a flood pushes out its own flood. That takes
    knowing which link brought what, hence ``source``. An entry with no source
    is ours (or comes from a caller that does not say), and is one more holder.
  - **Freeze.** When more entries answer a question than a reply holds, the
    seats are shared between sources and some are drawn at random, so nobody
    who got there first is the only answer for ever. And a question is asked of
    several nodes at once, each answer counted as it comes (:func:`ask_all`),
    so one that never answers costs nobody theirs.

None of it asks whether a node belongs to the network: identities are free, and
how membership is proved is not this module's business. What the node knows
arrives as one function, ``rank`` (:data:`CHOSEN`, :data:`KNOWN`,
:data:`STRANGER`).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import random
import re
import threading
import time
from collections import OrderedDict

from . import safe_file
from .app_package import content_key, KEY_LEN

MAX_VALUE = 60_000                       # fits one packet payload
_MAX_ENTRIES = 8192
# What the node caches for the network by default. This store is filled
# entirely by what peers STORE, so it is memory given away — and 128 MiB is a
# number sized for a server, in a project whose point is running over BLE, LoRa
# and a USB stick. The operator can raise it (`dht_max_mb` in nmesh.conf); the
# default is what a small machine can afford to lose.
_MAX_BYTES = 32 * 1024 * 1024
# What this node published or installed, kept on disk so a restart still serves
# it. The oldest goes first past either bound.
_KEEP_BYTES = 64 * 1024 * 1024
_KEEP_ENTRIES = 8192
_KEPT_NAME = re.compile(r"[0-9a-f]{%d}" % (KEY_LEN * 2))

# How much a record is worth keeping, decided by the node and only by it.
CHOSEN = 2        # ours, or somebody this operator picked or is linked to
KNOWN = 1         # a member of the network, or something this node asked for
STRANGER = 0      # an identity anybody can make

# New records one link may bring us about strangers: a burst for a meeting with
# a whole network, then a trickle. A record refused here is not lost — its
# author re-files it, and a lookup finds it.
_ADMIT_BURST = 256
_ADMIT_EVERY = 30.0                      # seconds per record after the burst
_MAX_SOURCES = 512                       # links whose allowance we remember

_MAX_PROOFS = 8                          # nodes we keep a self-contradiction about
_OPEN_SEATS = 2                          # of a reply's seats, those drawn at random

# One lookup.
_ASK_MAX = 24                            # nodes one question may be put to
_ASK_QUORUM = 3                          # answers wanted before we may stop waiting
_ASK_SETTLE = 1.0                        # …and how much longer the others then get

# Records sent to one peer in one go. A receiver takes 64 per ten seconds on
# either plane and drops the rest; what is left of that is for live gossip.
CATCH_UP_BATCH = 48
_CATCH_UP_GAP = 12.0                     # seconds between two batches to one peer
_CATCH_UP_AGAIN = 3600.0                 # seconds before the same record goes again
_CATCH_UP_PEERS = 256
_CATCH_UP_RECORDS = 1024


# ---------------------------------------------------------------------------
# Content-addressed values
# ---------------------------------------------------------------------------

class ContentStore:
    """Values by hash, bounded in entries and in bytes.

    Evicts from the source holding the most, oldest first. What is ours (no
    source) only competes once it takes more than half: a peer cannot push out
    what this node publishes, however many peers it is."""

    def __init__(self, max_entries: int = _MAX_ENTRIES,
                 max_bytes: int = _MAX_BYTES, *, keep_dir: str | None = None,
                 keep_bytes: int = _KEEP_BYTES,
                 keep_entries: int = _KEEP_ENTRIES) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._held: dict[bytes | None, OrderedDict[bytes, bytes]] = {}
        self._sizes: dict[bytes | None, int] = {}
        self._source_of: dict[bytes, bytes | None] = {}
        self._keep_dir = keep_dir
        self._keep_bytes = keep_bytes
        self._keep_entries = keep_entries
        self._kept: OrderedDict[bytes, int] = OrderedDict()     # key -> size
        self._kept_size = 0
        self._unwritten: dict[bytes, bytes] = {}
        self._dropped: set[bytes] = set()
        self._disk = threading.Lock()
        if keep_dir:
            self._find_kept()

    # -- filling ------------------------------------------------------------

    def put(self, key: bytes, value: bytes, source: bytes | None = None, *,
            keep: bool = False) -> bool:
        """Take a value. ``source`` is the link that brought it, ``None`` for
        our own. ``keep`` is for what this node published or installed: it goes
        to disk at the next :meth:`flush`."""
        if len(key) != KEY_LEN or len(value) > MAX_VALUE:
            return False
        if content_key(value) != key:
            return False  # not content-addressed — reject (anti-poisoning)
        if keep:
            source = None
            self._keep(key, value)
        if key in self._source_of:
            if source is None and self._source_of[key] is not None:
                self._remove(key)        # we want it too: it is ours from now on
                self._add(key, value, None)
            else:
                self._touch(key)
            return True
        self._add(key, value, source)
        while (len(self._source_of) > self._max_entries
               or sum(self._sizes.values()) > self._max_bytes):
            self._remove(next(iter(self._held[self._heaviest()])))
        return key in self

    def _add(self, key: bytes, value: bytes, source: bytes | None) -> None:
        self._held.setdefault(source, OrderedDict())[key] = value
        self._sizes[source] = self._sizes.get(source, 0) + len(value)
        self._source_of[key] = source

    def _touch(self, key: bytes) -> None:
        self._held[self._source_of[key]].move_to_end(key)

    def _remove(self, key: bytes) -> None:
        source = self._source_of.pop(key)
        held = self._held[source]
        self._sizes[source] -= len(held.pop(key))
        if not held:
            del self._held[source], self._sizes[source]

    def _load(self, source: bytes | None) -> float:
        """The share of the store one source takes, of whichever bound it is
        nearest to: many tiny values are as good a flood as a few large ones."""
        return max(self._sizes[source] / max(1, self._max_bytes),
                   len(self._held[source]) / max(1, self._max_entries))

    def _heaviest(self) -> bytes | None:
        sources = list(self._held)
        if None in self._held and len(sources) > 1 and self._load(None) <= 0.5:
            sources.remove(None)
        return max(sources, key=self._load)

    # -- reading ------------------------------------------------------------

    def get(self, key: bytes) -> bytes | None:
        source = self._source_of.get(key, False)
        if source is not False:
            self._touch(key)
            return self._held[source][key]
        if key not in self._kept:
            return None
        value = self._read_kept(key)
        if value is not None:
            self.put(key, value)
        return value

    def __contains__(self, key: bytes) -> bool:
        return key in self._source_of or key in self._kept

    def __len__(self) -> int:
        return len(self._source_of.keys() | self._kept.keys())

    # -- what survives a restart --------------------------------------------

    def _path(self, key: bytes) -> str:
        return os.path.join(self._keep_dir, key.hex())

    def _find_kept(self) -> None:
        """List what an earlier run kept. Names and sizes only: each value is
        checked against its key when it is read."""
        safe_file.clear_unfinished(self._keep_dir)
        found = []
        try:
            with os.scandir(self._keep_dir) as listing:
                for item in listing:
                    if (_KEPT_NAME.fullmatch(item.name)
                            and item.is_file(follow_symlinks=False)):
                        facts = item.stat(follow_symlinks=False)
                        if facts.st_size <= MAX_VALUE:
                            found.append((facts.st_mtime_ns, item.name,
                                          facts.st_size))
        except OSError:
            pass
        for _, name, size in sorted(found):
            self._kept[bytes.fromhex(name)] = size
            self._kept_size += size
        self._bound_kept()

    def _keep(self, key: bytes, value: bytes) -> None:
        if not self._keep_dir:
            return
        if key in self._kept:
            self._kept.move_to_end(key)
            return
        self._dropped.discard(key)
        self._kept[key] = len(value)
        self._kept_size += len(value)
        self._unwritten[key] = bytes(value)
        self._bound_kept()

    def _bound_kept(self) -> None:
        while self._kept and (len(self._kept) > self._keep_entries
                              or self._kept_size > self._keep_bytes):
            self.release(next(iter(self._kept)))

    def release(self, key: bytes) -> None:
        """Stop keeping a value on disk. It stays in memory like any other."""
        size = self._kept.pop(key, None)
        if size is None:
            return
        self._kept_size -= size
        self._unwritten.pop(key, None)
        self._dropped.add(key)

    def _read_kept(self, key: bytes) -> bytes | None:
        value = self._unwritten.get(key)
        if value is not None:
            return value
        try:
            value = safe_file.read(self._path(key), MAX_VALUE)
        except (OSError, ValueError):
            return None                  # unreadable now is not gone
        if value is None or content_key(value) != key:
            self.release(key)            # altered, or removed under us
            return None
        return value

    @property
    def dirty(self) -> bool:
        """Is there anything for :meth:`flush` to do?"""
        return bool(self._unwritten or self._dropped)

    def flush(self) -> None:
        """Bring the disk up to date. Blocks on ``fsync``: call it from a
        writer thread. Raises ``OSError`` and stays dirty when the disk
        refuses."""
        if not self._keep_dir:
            return
        with self._disk:
            os.makedirs(self._keep_dir, mode=0o700, exist_ok=True)
            for key in list(self._dropped):
                if key not in self._kept:
                    try:
                        os.unlink(self._path(key))
                    except FileNotFoundError:
                        pass
                self._dropped.discard(key)
            for key in list(self._unwritten):
                value = self._unwritten.get(key)
                if value is not None:
                    safe_file.write_atomic(self._path(key), value)
                    self._unwritten.pop(key, None)


# ---------------------------------------------------------------------------
# Signed records: what the two directories have in common
# ---------------------------------------------------------------------------

class Admission:
    """How many new records about strangers one source may still bring."""

    def __init__(self, burst: int = _ADMIT_BURST, every: float = _ADMIT_EVERY,
                 clock=time.monotonic) -> None:
        self._burst = burst
        self._every = every
        self._clock = clock
        self._left: OrderedDict[bytes, tuple[float, float]] = OrderedDict()

    def allow(self, source: bytes) -> bool:
        now = self._clock()
        left, since = self._left.get(source, (float(self._burst), now))
        left = min(float(self._burst), left + (now - since) / self._every)
        allowed = left >= 1.0
        self._left[source] = (left - 1.0 if allowed else left, now)
        self._left.move_to_end(source)
        while len(self._left) > _MAX_SOURCES:
            self._left.popitem(last=False)
        return allowed


def fair_order(entries, tier, *, kind_of=None, rng=None):
    """``entries`` best tier first and, inside a tier, one per source in turn.

    ``kind_of`` names what an entry offers, and repeats of it wait behind what
    is new: eight mirrors of one release are one answer. With ``rng`` each
    source's turn is played by the entry held longest, then by any of the
    others, so asking twice does not get the same few twice."""
    tiers: dict = {}
    for entry in entries:
        tiers.setdefault(tier(entry), []).append(entry)
    offered = set()
    for level in sorted(tiers, reverse=True):
        turns: OrderedDict = OrderedDict()
        for entry in tiers[level]:
            turns.setdefault(entry["source"], []).append(entry)
        waiting = list(turns.values())
        if rng is not None:
            for held in waiting:
                held.sort(key=lambda entry: entry["since"])
                rest = held[1:]
                rng.shuffle(rest)
                held[1:] = rest
            rng.shuffle(waiting)
        for held in waiting:
            held.reverse()               # taken from the end
        while waiting:
            for held in waiting:
                at = len(held) - 1
                if kind_of is not None:
                    for back in range(1, min(len(held), 8) + 1):
                        if kind_of(held[-back]) not in offered:
                            at = len(held) - back
                            break
                    offered.add(kind_of(held[at]))
                yield held.pop(at)
            waiting = [held for held in waiting if held]


class SignedBook:
    """Verified records, one per subject, bounded in entries and in bytes.

    What :class:`~src.pseudo_dir.PseudoBook` and
    :class:`~src.pkg_dir.PackageBook` share: who may bring how much, what goes
    when it is full, and which records answer a question. An entry is a ``dict``
    with at least ``id``, ``node_id``, ``ts``, ``raw`` and ``keys``.

    ``rank`` is a function of an entry, asked again each time it matters: a
    stranger may have become a contact since. A book without one treats
    everybody as a stranger."""

    def __init__(self, max_entries: int, max_bytes: int, seats: int, *,
                 max_record: int, proof_kind: int,
                 max_per_node: int | None = None, rank=None,
                 clock=time.monotonic, rng=None) -> None:
        self.rank = rank
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._seats = seats
        self._max_record = max_record
        self._max_per_node = max_per_node
        self._proof_kind = proof_kind
        self._clock = clock
        self._rng = rng or random.SystemRandom()
        self._admission = Admission(clock=clock)
        self._entries: OrderedDict[bytes, dict] = OrderedDict()
        self._by_key: dict[bytes, dict[bytes, None]] = {}
        self._by_raw: dict[bytes, bytes] = {}
        self._bytes = 0
        # Nodes caught signing two things that cannot both hold: the proof, and
        # the entry it was about, which is what its rank is asked of.
        self._equivocations: dict[bytes, tuple[bytes, dict]] = {}

    # -- what the node thinks of it -----------------------------------------

    def _rank(self, entry: dict) -> int:
        rank = STRANGER
        if self.rank is not None:
            try:
                rank = int(self.rank(entry))
            except Exception:            # noqa: BLE001 — never fail a receive loop
                rank = STRANGER
        return max(rank, KNOWN) if entry["asked"] else rank

    # -- mutation -----------------------------------------------------------

    def _file(self, entry: dict, contradicts, source: bytes | None,
              asked: bool) -> bool:
        """Take one verified entry. True only when it **changed our view**:
        that answer is what makes gossip terminate, so it must stay exact."""
        ident, raw = entry["id"], entry["raw"]
        if len(raw) > self._max_record:
            return False
        entry.update(source=source, asked=asked, since=self._clock())
        current = self._entries.get(ident)
        if current is not None:
            # Before the rollback check, deliberately: an attacker replaying the
            # older half is exactly how a contradiction would slip past a check
            # that ran after. See :mod:`src.equivocation`.
            if entry["ts"] == current["ts"] and contradicts(current, entry):
                self._note_equivocation(current, raw)
            if entry["ts"] <= current["ts"]:
                if raw == current["raw"]:
                    self._seen_again(current, source, asked)
                return False             # older or replayed — what we hold stands
        if (source is not None and self._rank(entry) == STRANGER
                and not self._admission.allow(source)):
            return False
        if current is not None:
            entry["since"] = current["since"]
            entry["asked"] = asked or current["asked"]
            if source != entry["node_id"]:
                entry["source"] = current["source"]
            self._drop(ident)
        self._entries[ident] = entry
        self._by_raw[raw] = ident
        self._bytes += len(raw)
        for key in entry["keys"]:
            self._by_key.setdefault(key, {})[ident] = None
        self._enforce_bounds(entry)
        # Whether it *survived* the bounds, not merely whether it was accepted:
        # a record evicted on the way in is one we do not hold, and saying we
        # changed our view would have us re-gossip it every time it arrives —
        # an epidemic that never terminates, exactly under memory pressure.
        return ident in self._entries

    def heard(self, raw: bytes, source: bytes | None = None) -> bool:
        """Is this very record one we hold? Then it is noted as still standing
        and there is nothing left to verify: it was, when it came the first
        time. Most of what gossip and a re-made link bring is this."""
        ident = self._by_raw.get(bytes(raw))
        if ident is None:
            return False
        self._seen_again(self._entries[ident], source, False)
        return True

    def _seen_again(self, entry: dict, source: bytes | None, asked: bool) -> None:
        """The same record once more: somebody still stands by it."""
        self._entries.move_to_end(entry["id"])
        entry["asked"] = entry["asked"] or asked
        # Its author's own link takes it over: a stranger that repeated it to us
        # first must not take it down with its own flood.
        if source == entry["node_id"]:
            entry["source"] = source

    def _drop(self, ident: bytes) -> None:
        entry = self._entries.pop(ident)
        self._by_raw.pop(entry["raw"], None)
        self._bytes -= len(entry["raw"])
        for key in entry["keys"]:
            bucket = self._by_key.get(key)
            if bucket is not None:
                bucket.pop(ident, None)
                if not bucket:
                    del self._by_key[key]

    def _forget(self, ident: bytes) -> None:
        if ident in self._entries:
            self._drop(ident)

    def _enforce_bounds(self, newest: dict) -> None:
        if self._max_per_node is not None:
            own = [ident for ident, entry in self._entries.items()
                   if entry["node_id"] == newest["node_id"]]
            for ident in own[:-self._max_per_node]:
                self._drop(ident)
        while self._entries and (len(self._entries) > self._max_entries
                                 or self._bytes > self._max_bytes):
            self._drop(self._victim())

    def _victim(self) -> bytes:
        """Who makes room: the lowest rank, then whichever source brought the
        most of it, then what has been quiet longest."""
        ranks = {ident: self._rank(entry)
                 for ident, entry in self._entries.items()}
        lowest = min(ranks.values())
        load: dict = {}
        for ident, rank in ranks.items():
            if rank == lowest:
                entry = self._entries[ident]
                load[entry["source"]] = (load.get(entry["source"], 0)
                                         + len(entry["raw"]))
        heaviest = max(load, key=load.get)
        return next(ident for ident, rank in ranks.items() if rank == lowest
                    and self._entries[ident]["source"] == heaviest)

    # -- contradictions -----------------------------------------------------

    def _note_equivocation(self, held: dict, incoming: bytes) -> None:
        """Keep the pair when one node signs two things for one instant.

        The first one seen about each node: a second is the same fact. When the
        table is full, one about somebody worth less makes way; between equals
        the one already there stays, since a table an outsider could churn says
        whatever arrived last."""
        node_id = held["node_id"]
        if node_id in self._equivocations:
            return
        from . import equivocation
        try:
            proof = equivocation.build(self._proof_kind, held["raw"], incoming)
        except Exception:
            return        # a proof we cannot frame is not a reason to fail the offer
        if len(self._equivocations) >= _MAX_PROOFS:
            ranks = {about: self._rank(entry) for about, (_, entry)
                     in self._equivocations.items()}
            least = min(ranks, key=ranks.get)
            if ranks[least] >= self._rank(held):
                return
            del self._equivocations[least]
        self._equivocations[node_id] = (proof, held)

    def equivocations(self) -> dict[bytes, bytes]:
        """``node_id -> proof``. A copy: nothing outside edits the book by
        iterating it."""
        return {node_id: proof
                for node_id, (proof, _) in self._equivocations.items()}

    def equivocated(self, node_id) -> bytes | None:
        if not isinstance(node_id, (bytes, bytearray)):
            return None
        found = self._equivocations.get(bytes(node_id))
        return found[0] if found is not None else None

    # -- reading ------------------------------------------------------------

    def _tier(self, key: bytes, entry: dict):
        """What a reply puts first, for this directory key."""
        return self._rank(entry)

    def _kind_of(self, key: bytes, entry: dict):
        return entry["id"]

    def get(self, key: bytes) -> list[bytes]:
        """Raw records filed under a directory key, at most one reply's worth.

        Everything held under the key is judged here, at the time of asking.
        The best and the evenly shared come first; ``_OPEN_SEATS`` go to any of
        the others, so no crowd keeps a record from ever being answered."""
        entries = [self._entries[ident] for ident in self._by_key.get(key, ())]
        if len(entries) > self._seats:
            ordered = list(fair_order(
                entries, lambda entry: self._tier(key, entry),
                kind_of=lambda entry: self._kind_of(key, entry), rng=self._rng))
            head = max(1, self._seats - _OPEN_SEATS)
            drawn = self._rng.sample(ordered[head:], self._seats - head)
            # Ahead of the last ones: a reply may fill up in bytes before it
            # does in seats, and what is cut is its end.
            entries = ordered[:2][:head] + drawn + ordered[2:head]
        return [entry["raw"] for entry in entries]

    def _ranked(self) -> list[dict]:
        """Every entry, the one worth most last."""
        return sorted(self._entries.values(), key=self._rank)

    def _best(self, hits: list[tuple], limit: int) -> list[dict]:
        """``(match, order, entry)`` cut to ``limit`` and best first. A better
        match always wins; between equals, whom the node knows, then the
        sources in turn — a list cut without that is one a stranger can fill."""
        limit = max(0, int(limit))
        order = {entry["id"]: (match, -self._rank(entry), rest)
                 for match, rest, entry in hits}
        entries = sorted((entry for _, _, entry in hits),
                         key=lambda entry: order[entry["id"]])
        if len(entries) > limit:
            kept = []
            for entry in fair_order(entries, lambda entry: (
                    -order[entry["id"]][0], -order[entry["id"]][1])):
                if len(kept) >= limit:
                    break
                kept.append(entry)
            entries = sorted(kept, key=lambda entry: order[entry["id"]])
        return entries

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def nbytes(self) -> int:
        return self._bytes


# ---------------------------------------------------------------------------
# Asking several nodes at once
# ---------------------------------------------------------------------------

class Answers:
    """How one question went: how many were asked, how many answered."""

    __slots__ = ("asked", "answered")

    def __init__(self) -> None:
        self.asked = 0
        self.answered = 0

    @property
    def quorum(self) -> bool:
        """Did most of those asked answer? Without it an empty result means
        "nobody told us", not "there is none"."""
        return self.answered > self.asked // 2


async def ask_all(first, more, ask, absorb, *, budget: float,
                  limit: int = _ASK_MAX, quorum: int = _ASK_QUORUM,
                  settle: float = _ASK_SETTLE) -> Answers:
    """Put one question to many nodes and take each answer as it comes.

    ``first`` are the nodes known now, asked at once. ``more`` is an awaitable
    finding others (a Kademlia lookup), ``None`` when there is none; it runs
    beside the questions, since one silent node there used to spend the whole
    budget before anybody was asked. ``ask(node)`` returns the answer, or
    ``None`` for no answer; ``absorb(node, answer)`` takes it.

    Ends when everybody has answered, or ``budget`` seconds after it began, or
    ``settle`` seconds after a majority (and ``quorum``) has: a mute node delays
    nobody and takes nothing with it. Never raises for what a node did."""
    result = Answers()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    asked = set()
    running: dict[asyncio.Future, object] = {}
    finding = asyncio.ensure_future(more) if more is not None else None

    def launch(nodes, room: int) -> None:
        for node in nodes:
            if len(asked) >= room:
                break
            if node not in asked:
                asked.add(node)
                running[asyncio.ensure_future(ask(node))] = node
        result.asked = len(asked)

    try:
        # Half the room at most, while others are still being found: a node with
        # many links would otherwise never ask the nodes nearest the key.
        launch(first, limit if finding is None else max(1, limit // 2))
        while running or finding is not None:
            left = deadline - loop.time()
            if left <= 0:
                break
            waiting = set(running)
            if finding is not None:
                waiting.add(finding)
            done, _ = await asyncio.wait(waiting, timeout=left,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                break
            for future in done:
                failed = future.cancelled() or future.exception() is not None
                if future is finding:
                    finding = None
                    if not failed:
                        launch(future.result() or (), limit)
                    continue
                node = running.pop(future)
                if failed or future.result() is None:
                    continue
                result.answered += 1
                try:
                    absorb(node, future.result())
                except Exception:        # noqa: BLE001 — one bad answer, not all
                    pass
            if result.quorum and result.answered >= quorum:
                deadline = min(deadline, loop.time() + settle)
                quorum = limit + 1       # the clock is started once
    finally:
        rest = list(running) + ([finding] if finding is not None else [])
        for future in rest:
            future.cancel()
        if rest:
            await asyncio.gather(*rest, return_exceptions=True)
    return result


class Merge:
    """Several nodes' answers to one directory question, as one list.

    ``decode`` splits a reply into records, ``parse`` verifies one (``None``
    when it does not check out), ``ident`` names what a record is about. The
    newest record about each thing wins **whatever order they came in**: a node
    that kept an old one, on purpose or not, takes nobody back to it."""

    def __init__(self, key: bytes, decode, parse, ident, offer=None) -> None:
        self._key = key
        self._decode = decode
        self._parse = parse
        self._ident = ident
        self._offer = offer
        self._parsed: dict[bytes, dict | None] = {}
        self._found: dict[bytes, dict] = {}

    def add(self, source, blob) -> None:
        """One node's whole reply."""
        if isinstance(blob, (bytes, bytearray)):
            for raw in self._decode(bytes(blob)):
                self.take(source, raw)

    def take(self, source, raw: bytes) -> None:
        """One record. ``source`` is ``None`` for one already in our book."""
        digest = hashlib.sha256(raw).digest()
        if digest not in self._parsed:
            record = self._parse(raw)
            # Filed under one of the record's own keys, derived from what it
            # signed — never from what the sender said it was answering.
            if record is not None and self._key not in record["keys"]:
                record = None
            self._parsed[digest] = record
            if (record is not None and source is not None
                    and self._offer is not None):
                self._offer(record, raw, source)
        record = self._parsed[digest]
        if record is None:
            return
        ident = self._ident(record)
        held = self._found.get(ident)
        if held is None or record["ts"] > held["record"]["ts"]:
            held = self._found[ident] = {"record": record, "raw": raw,
                                         "voices": set()}
        if raw == held["raw"]:
            held["voices"].add(source)

    def results(self) -> list[dict]:
        """``{record, raw, voices}`` per thing found, ``voices`` being how many
        nodes gave that very record. Most voices first."""
        rows = [{**row, "voices": len(row["voices"])}
                for row in self._found.values()]
        rows.sort(key=lambda row: (-row["voices"], -row["record"]["ts"]))
        return rows


# ---------------------------------------------------------------------------
# Telling a peer what we know, once
# ---------------------------------------------------------------------------

class CatchUp:
    """What each peer was already sent, so a link that comes back is not told
    everything again, and is never told more than it will take in one go."""

    def __init__(self, batch: int = CATCH_UP_BATCH,
                 again: float = _CATCH_UP_AGAIN, gap: float = _CATCH_UP_GAP,
                 clock=time.monotonic) -> None:
        self._batch = batch
        self._gap = gap
        self._again = again
        self._clock = clock
        self._sent: OrderedDict[bytes, OrderedDict[bytes, float]] = OrderedDict()

    @staticmethod
    def _digest(raw: bytes) -> bytes:
        return hashlib.sha256(raw).digest()[:16]

    def due(self, peer: bytes, records) -> list[bytes]:
        """The next batch for this peer, in the order given. Nothing while the
        last one is too recent for the peer to take another."""
        now = self._clock()
        sent = self._sent.get(peer)
        if sent and now - next(reversed(sent.values())) < self._gap:
            return []
        sent = sent or {}
        limit = now - self._again
        out: list[bytes] = []
        for raw in records:
            if len(out) >= self._batch:
                break
            if sent.get(self._digest(raw), float("-inf")) <= limit:
                out.append(raw)
        return out

    def sent(self, peer: bytes, raw: bytes) -> None:
        """This record left for this peer."""
        records = self._sent.setdefault(peer, OrderedDict())
        self._sent.move_to_end(peer)
        digest = self._digest(raw)
        records[digest] = self._clock()
        records.move_to_end(digest)
        while len(records) > _CATCH_UP_RECORDS:
            records.popitem(last=False)
        while len(self._sent) > _CATCH_UP_PEERS:
            self._sent.popitem(last=False)

import heapq
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from .ip_utils import is_network_bound
from .mesh.constants import _ADDRESSES_HEARD_RESERVE, _ADDRESSES_VERIFIED_MAX
from .node_id import NodeID
from .uri import _MAX_ADDRESSES, _validate_uri

# How long an address that answered as somebody else is held against the node it
# was filed under. Not for ever: an address is a lease, and the node that owns
# it today may be the one we were looking for tomorrow. Long enough that the
# gossip which taught it to us has stopped repeating itself, short enough that a
# machine changing hands heals on its own.
WRONG_ADDRESS_TTL = 600.0
# …and the gossip does not always stop: two nodes behind one public IP keep
# advertising it, and each expiry buys a post-quantum handshake to learn the
# same thing. The same pair answering as the same node again doubles how long
# it is held, up to this; the strikes are remembered for as long again after
# the record expires, since the expiry is exactly when the address comes back.
WRONG_ADDRESS_TTL_MAX = 6 * 3600.0
# Bounded like everything an outsider can grow: the pairs come from what peers
# advertise, so a flood of invented (node, address) pairs must not be a way to
# grow this table.
MAX_WRONG_ADDRESSES = 256

# A node we have asked this many times, and which has never once answered, stops
# being asked every round. Five is deliberately patient: a node reachable only
# through a relay that is having a bad minute must not be written off, and the
# cost of asking is one small packet.
SILENT_AFTER = 5
# It is then asked again at this interval instead of at every lookup — so a node
# that comes back is found within five minutes, and one that never does costs
# one packet per five minutes instead of one per ten seconds.
SILENT_RETRY = 300.0


@dataclass
class NodeEntry:
    node_id: NodeID
    addresses: list[str] = field(default_factory=list)
    dsa_pub: bytes = b""
    cert_chain: list = field(default_factory=list)
    # Monotonic timestamp of when this entry was last added/refreshed — used to
    # surface the most recently seen nodes. A fresh entry is created on every
    # add(), so this tracks recency of contact without a separate update path.
    last_seen: float = field(default_factory=time.monotonic)
    # Whether this id has ever answered a lookup of ours, how many times running
    # it has not, and when we last asked. Carried across `add`, which is the
    # whole point: an id re-advertised by somebody else must not arrive with a
    # clean sheet, or the count never reaches anything.
    answered_at: float | None = None
    unanswered: int = 0
    asked_at: float = 0.0
    # Where the addresses above came from. `verified`: we dialled it and this
    # very node proved itself there, latest first. `heard`: somebody else said
    # so, mapped to who. Neither: the node said it of itself.
    verified: tuple = ()
    heard: dict = field(default_factory=dict)
    # When this node itself was last behind something we learnt: it spoke to us,
    # or proved itself at an address. Never, for one we were only told about.
    met_at: float | None = None

    def last_sign(self) -> float | None:
        """When it last answered or spoke, or None if it never did."""
        return max((at for at in (self.met_at, self.answered_at)
                    if at is not None), default=None)


def _fair_share(heard: dict, slots: int) -> list[str]:
    """``slots`` hearsay addresses, one per source in turn, so a source naming
    eight takes no more room than one naming one while others have something to
    say. ``heard`` is newest first."""
    if len(heard) <= slots:
        return list(heard)
    by_source: dict[bytes, list[str]] = {}
    for address, source in heard.items():
        by_source.setdefault(source, []).append(address)
    out: list[str] = []
    queues = list(by_source.values())
    while len(out) < slots:
        for queue in queues:
            if queue and len(out) < slots:
                out.append(queue.pop(0))
    return out


class KBucket:
    """One Kademlia bucket: at most `K` entries, oldest-contact first.

    **Order is part of the eviction policy**, not presentation: among entries
    that may go (`RoutingTable._make_room`) the front one does, and being heard
    from moves an entry to the back.

    Kept as an insertion-ordered map keyed by the raw id rather than as a list.
    A list looks like the obvious shape for twenty things and made every
    operation a scan under `NodeEntry.__eq__`, which is a dataclass comparison
    over eight fields including two lists: refreshing an entry that had drifted
    to the back cost **8 µs**, and `add` pays it on every `FOUND_NODE`, every
    address gossip and every probe that carries one. Keyed, all of it is a dict
    lookup and a `move_to_end`, and nothing compares two entries at all."""

    K = 20

    def __init__(self) -> None:
        self._entries: "OrderedDict[bytes, NodeEntry]" = OrderedDict()

    def add(self, entry: NodeEntry) -> NodeEntry | None:
        """Insert or refresh. Returns the entry that would have to go if the
        bucket is full and this one is new — the caller decides, not us."""
        key = entry.node_id.raw
        if key in self._entries:
            # Assigning to a key that exists keeps its place, so the move is
            # explicit: refreshing an entry is what earns it the back.
            self._entries[key] = entry
            self._entries.move_to_end(key)
            return None
        if len(self._entries) < self.K:
            self._entries[key] = entry
            return None
        return next(iter(self._entries.values()))

    def touch(self, node_id: NodeID) -> bool:
        """Move an entry to the back without replacing it — what a bare
        liveness signal earns. See `RoutingTable.touch`."""
        key = node_id.raw
        if key not in self._entries:
            return False
        self._entries.move_to_end(key)
        return True

    def remove(self, node_id: NodeID) -> None:
        self._entries.pop(node_id.raw, None)

    def get(self, node_id: NodeID) -> NodeEntry | None:
        return self._entries.get(node_id.raw)

    @property
    def oldest(self) -> NodeEntry | None:
        return next(iter(self._entries.values()), None)

    @property
    def entries(self) -> list[NodeEntry]:
        return list(self._entries.values())

    def __len__(self) -> int:
        return len(self._entries)


class RoutingTable:

    def __init__(self, own_id: NodeID) -> None:
        self._own_id = own_id
        self._buckets: list[KBucket] = [KBucket() for _ in range(160)]
        # (node_id, address) -> (what it answered as, when we stop believing it).
        # Oldest first, so the bound evicts what we have believed longest.
        # (node, address) → (who answered, held until, strikes, forgotten at)
        self._wrong: "OrderedDict[tuple[bytes, str], tuple[bytes, float, int, float]]" = OrderedDict()
        # Moves whenever what `export_entries` would write about addresses
        # does, so a caller can tell news from repetition.
        self.address_version = 0

    def _bucket_index(self, node_id: NodeID) -> int:
        """Which bucket an id belongs in, or -1 for our own.

        Our own id is at distance 0, whose `bit_length()` is 0 — so the naive
        expression yielded -1, which Python resolves to the *last* bucket.
        `add` guarded against it, `get`/`remove`/`contains` did not, so they
        silently interrogated bucket 159. Harmless only because `add` refuses
        to store us; an accident, not a decision."""
        distance = self._own_id.distance(node_id)
        return distance.bit_length() - 1 if distance else -1

    def add(self, node_id: NodeID, addresses: list[str], dsa_pub: bytes = b"",
            *, source: bytes | None = None,
            verified: bool = False) -> NodeEntry | None:
        """Learn about a node, merging what is said with what is held.

        ``source`` is who said it when that is not the node itself. Fresh
        observations go first and eight addresses is the bound, so without that
        distinction one member naming eight false addresses pushed out every
        true one. Room is therefore given by what an address rests on:

        - ``verified`` — we dialled it and this node proved itself there. At
          most `_ADDRESSES_VERIFIED_MAX`, replaced only by newer proof;
        - said by the node itself (or restored from our own file): the rest;
        - hearsay: what is left, of which `_ADDRESSES_HEARD_RESERVE` slots are
          kept — a node that moved is often heard of before it is met — and
          shared between sources (`_fair_share`)."""
        if node_id == self._own_id:
            return None
        existing = self.get(node_id)
        proven = list(existing.verified) if existing else []
        heard = dict(existing.heard) if existing else {}
        own = ([a for a in existing.addresses if a not in heard and a not in proven]
               if existing else [])
        # Filtered here, at the one door every address comes through. Dropping a
        # bad address without remembering it was a treadmill: the next answer
        # from anybody put it straight back, at the *head* of the list because
        # fresh observations are preferred, and the next pass paid another
        # post-quantum handshake to learn the same thing. That loop is what a
        # real trace showed, once every ten seconds, for as long as the node ran.
        fresh = [a for a in dict.fromkeys(addresses)
                 if not self._struck_off(node_id, a)][:_MAX_ADDRESSES]
        if verified:
            proven = fresh + [a for a in proven if a not in fresh]
            own = (proven[_ADDRESSES_VERIFIED_MAX:]
                   + [a for a in own if a not in proven])
            proven = proven[:_ADDRESSES_VERIFIED_MAX]
        elif source is None:
            own = list(dict.fromkeys([a for a in fresh if a not in proven] + own))
        else:
            told = [a for a in fresh if a not in proven and a not in own]
            # An address keeps its first source: renaming it would let a liar
            # take an honest one into its own share.
            heard = {**{a: heard.get(a, source) for a in told},
                     **{a: s for a, s in heard.items() if a not in told}}
        for address in proven + own:
            heard.pop(address, None)
        own = own[:_MAX_ADDRESSES - len(proven)
                  - min(len(heard), _ADDRESSES_HEARD_RESERVE)]
        kept = _fair_share(heard, _MAX_ADDRESSES - len(proven) - len(own))
        merged_pub = dsa_pub if dsa_pub else (existing.dsa_pub if existing else b"")
        entry = NodeEntry(node_id, proven + own + kept, merged_pub,
                          verified=tuple(proven),
                          heard={a: heard[a] for a in kept})
        if source is None or verified:
            entry.met_at = entry.last_seen
        if existing is not None:
            entry.met_at = entry.met_at or existing.met_at
            entry.answered_at = existing.answered_at
            entry.unanswered = existing.unanswered
            entry.asked_at = existing.asked_at
        bucket = self._buckets[self._bucket_index(node_id)]
        if existing is None and len(bucket) >= KBucket.K:
            self._make_room(bucket, entry)
        refused = bucket.add(entry)
        if refused is None and (
                existing is None
                or set(existing.addresses) != set(entry.addresses)
                or set(existing.verified) != set(entry.verified)
                or existing.dsa_pub != entry.dsa_pub):
            self.address_version += 1
        return refused

    def _make_room(self, bucket: KBucket, newcomer: NodeEntry) -> None:
        """Let one entry of a full bucket go for ``newcomer``, if one may.

        Refusing every newcomer let twenty ids that no longer exist hold a
        bucket for ever; taking the oldest would hand it to whoever mints ids.
        So what may go depends on what each side rests on:

        - an entry that left `SILENT_AFTER` lookups unanswered, and has given no
          sign for `SILENT_RETRY`: the one silent the longest;
        - for a newcomer that spoke to us itself, failing that, one we were only
          ever told about.

        A newcomer we were only told about takes nothing from a node we once
        met, dead or not: naming ids costs nothing."""
        now = time.monotonic()
        met = newcomer.met_at is not None

        def dead(entry: NodeEntry) -> bool:
            sign = entry.last_sign()
            return (entry.unanswered >= SILENT_AFTER
                    and (sign is None or now - sign >= SILENT_RETRY))

        gone = [entry for entry in bucket.entries
                if dead(entry) and (met or entry.last_sign() is None)]
        if not gone and met:
            gone = [entry for entry in bucket.entries if entry.last_sign() is None]
        if gone:
            # `min` keeps the first of equals, and the bucket is oldest first.
            bucket.remove(min(gone, key=lambda e: e.last_sign() or 0.0).node_id)

    def touch(self, node_id: NodeID) -> bool:
        """This node is alive; it told us nothing new about where it is.

        `add` is how recency has always been refreshed, and it does far more
        than that: it merges the addresses it was handed with the ones already
        held, filters every one of them through `wrong_address`, builds a fresh
        entry and re-inserts it. That is right when addresses arrive and pure
        waste when none did — and since a link can be probed ten times a
        second, "none did" is now the overwhelming majority of the calls.

        Returns whether the id was known. An unknown one is *not* created here:
        recency about a node we have never heard of is not an entry, and
        inventing one from a bare liveness signal is how a table fills with ids
        nobody can reach.

        **It moves the entry in its bucket too, and that is not bookkeeping.**
        Bucket position is the eviction order, and `add` has always re-appended
        what it refreshed — so being heard from is what has always kept a node
        out of the firing line. Refreshing `last_seen` alone left the peer we
        probe ten times a second sitting first in the queue while an id a
        stranger merely *mentioned* was promoted past it: proof outranked by
        hearsay, in a table where identities are free to mint."""
        index = self._bucket_index(node_id)
        if index < 0:
            return False                     # our own id is never stored
        bucket = self._buckets[index]
        entry = bucket.get(node_id)
        if entry is None:
            return False
        entry.last_seen = entry.met_at = time.monotonic()
        bucket.touch(node_id)
        return True

    # -- ids that never answer ---------------------------------------------

    def note_answered(self, node_id: NodeID) -> None:
        """This id answered a lookup of ours. Nothing else counts as an answer:
        being mentioned by a peer is what put it here in the first place."""
        entry = self.get(node_id)
        if entry is not None:
            entry.answered_at = entry.asked_at = time.monotonic()
            entry.unanswered = 0

    def note_unanswered(self, node_id: NodeID) -> None:
        entry = self.get(node_id)
        if entry is not None:
            entry.asked_at = time.monotonic()
            entry.unanswered += 1

    def is_silent(self, entry: NodeEntry, now: float | None = None) -> bool:
        """Has this id never once answered, often enough that we should stop
        asking for a while?

        Never once, not lately: an id that has answered before is a node having
        a bad minute, and the answer to that is patience. An id that has answered
        *nothing*, ever, through every path we have, is what a routing table
        looks like when it is still carrying somebody's previous identity —
        re-advertised by everyone, asked after by everyone, for ever."""
        if entry.answered_at is not None or entry.unanswered < SILENT_AFTER:
            return False
        return (time.monotonic() if now is None else now) - entry.asked_at < SILENT_RETRY

    # -- addresses that answered as somebody else --------------------------

    def note_wrong_address(self, node_id: NodeID, address: str,
                           answered_as: NodeID) -> None:
        """This address is not this node's. Drop it, and remember why.

        Only ever called on something we established ourselves — the identity a
        handshake proved against our own challenge, or our own list of the
        addresses we answer on. A *claim* on an unauthenticated link is not
        enough to strike an address off; if it were, saying "I am somebody else"
        would be a way to have a third party's address forgotten.

        An address that only means something on one network (`is_network_bound`)
        is **suspended**, not dropped: a private address that answers as another
        node says which network we are on, not that the node left it. The record
        keeps it from being dialled here; `forget_local_wrong` lifts it when we
        move."""
        if not is_network_bound(address):
            self.drop_address(node_id, address)
        now = time.monotonic()
        self._prune_wrong(now)
        key = (node_id.raw, address)
        previous = self._wrong.pop(key, None)
        strikes = 0
        if previous is not None and previous[0] == answered_as.raw:
            strikes = min(previous[2] + 1, 16)
        while len(self._wrong) >= MAX_WRONG_ADDRESSES:
            self._wrong.popitem(last=False)
        held = min(WRONG_ADDRESS_TTL * (2 ** strikes), WRONG_ADDRESS_TTL_MAX)
        self._wrong[key] = (answered_as.raw, now + held, strikes,
                            now + held + WRONG_ADDRESS_TTL_MAX)

    def wrong_address(self, node_id: NodeID, address: str) -> bytes | None:
        """Who this address answered as, while we still believe it. ``None``
        once the record has expired — the entry is left to the next prune."""
        found = self._wrong.get((node_id.raw, address))
        if found is None:
            return None
        answered_as, until = found[0], found[1]
        return answered_as if time.monotonic() < until else None

    def _struck_off(self, node_id: NodeID, address: str) -> bool:
        """Refused entry to the table, as opposed to held and not dialled."""
        return (self.wrong_address(node_id, address) is not None
                and not is_network_bound(address))

    def forget_local_wrong(self) -> int:
        """We are on another network: what the private addresses of the last one
        answered as says nothing here. Returns how many records went.

        Only those. A global address is the same machine wherever we stand, and
        the strikes against it stay."""
        gone = [key for key in self._wrong if is_network_bound(key[1])]
        for key in gone:
            del self._wrong[key]
        return len(gone)

    def wrong_addresses(self) -> list[dict]:
        """What we are currently refusing to dial, for a console to show."""
        now = time.monotonic()
        return [{"node": node_raw.hex(), "address": address,
                 "answered_as": answered_as.hex(),
                 "for_seconds": round(until - now, 1)}
                for (node_raw, address), (answered_as, until, _s, _f)
                in self._wrong.items() if now < until]

    def _prune_wrong(self, now: float) -> None:
        for key in [k for k, row in self._wrong.items() if now >= row[3]]:
            self._wrong.pop(key, None)

    def remove(self, node_id: NodeID) -> None:
        index = self._bucket_index(node_id)
        if index >= 0:
            self._buckets[index].remove(node_id)

    def drop_address(self, node_id: NodeID, address: str) -> bool:
        """Forget one address of a node, keeping the node. Returns whether it
        was there.

        The removal half of :meth:`note_wrong_address`, and on its own not
        enough: forgetting an address that anybody is still advertising means
        learning it again on the next answer. Call this directly only where
        there is nothing to remember. The entry stays either way — the node is
        real, its other addresses may be good, and a punch can still reach it.

        The entry is edited rather than re-added: ``add`` builds a fresh
        ``NodeEntry``, whose ``last_seen`` defaults to now, so re-adding would
        report a node we have just failed to reach as the most recently seen
        one."""
        entry = self.get(node_id)
        if entry is None or address not in entry.addresses:
            return False
        entry.addresses = [a for a in entry.addresses if a != address]
        entry.verified = tuple(a for a in entry.verified if a != address)
        entry.heard.pop(address, None)
        self.address_version += 1
        return True

    def all_entries(self) -> list[NodeEntry]:
        entries: list[NodeEntry] = []
        for bucket in self._buckets:
            entries.extend(bucket.entries)
        return entries

    def get_closest(self, target: NodeID, count: int = 20) -> list[NodeEntry]:
        """The ``count`` entries nearest ``target`` by XOR distance.

        `nsmallest`, not a full sort of a materialised copy of the table:
        `_handle_find_node` calls this for every FIND_NODE, which an
        authenticated peer may send `_QUERY_RATE_MAX` times a window, and the
        table can hold 160 × K entries. Same answer, same order.

        Silent ids are left out — of what we ask, of what we dial, and of what
        we tell others. Not an accusation and nothing is held against the node:
        we simply stop naming an id that answers nobody, which is how a dead one
        leaves the network instead of being handed round it for ever. Anyone who
        *can* reach it goes on naming it, and we ask again ourselves every
        `SILENT_RETRY`."""
        now = time.monotonic()
        return heapq.nsmallest(
            count, (e for e in self._iter_entries() if not self.is_silent(e, now)),
            key=lambda e: target.distance(e.node_id))

    def silent_ids(self) -> list[str]:
        """The ids we have stopped asking after, for a console to show."""
        now = time.monotonic()
        return [e.node_id.raw.hex() for e in self._iter_entries()
                if self.is_silent(e, now)]

    def _iter_entries(self):
        for bucket in self._buckets:
            yield from bucket.entries

    def get(self, node_id: NodeID) -> NodeEntry | None:
        index = self._bucket_index(node_id)
        # Our own id is never stored (see `add`), so `contains(self._id)` is
        # false for ever — which `_handle_found_node` relies on (gotchas §12).
        # It is stated here now rather than falling out of a negative index.
        if index < 0:
            return None
        return self._buckets[index].get(node_id)

    def contains(self, node_id: NodeID) -> bool:
        return self.get(node_id) is not None

    def export_entries(self) -> list[dict]:
        """Reconnectable peers as JSON-safe dicts (node id, addresses, pubkey).
        Only public information — no secrets.

        ``verified`` and ``heard`` mark addresses that are also in
        ``addresses``: a build that knows neither key reads the file as it
        always did, and a file without them restores as before. A node whose key
        we do not hold (a version-2 member somebody told us of; the link proves
        it) has an empty ``dsa_pub``, which such a build skips."""
        out: list[dict] = []
        for e in self.all_entries():
            if not e.dsa_pub and not e.addresses:
                continue
            row = {
                "id": e.node_id.raw.hex(),
                "addresses": list(e.addresses),
                "dsa_pub": e.dsa_pub.hex(),
            }
            if e.verified:
                row["verified"] = list(e.verified)
            if e.heard:
                row["heard"] = list(e.heard)
            out.append(row)
        return out

    def import_entries(self, entries: list) -> None:
        """Restore peers exported by :meth:`export_entries`, defensively."""
        if not isinstance(entries, list):
            return
        for e in entries:
            if not isinstance(e, dict):
                continue
            try:
                raw = bytes.fromhex(e["id"])
                dsa_pub = bytes.fromhex(e["dsa_pub"])
            except (KeyError, TypeError, ValueError):
                continue
            if len(raw) != 20:
                continue
            node_id = NodeID(raw)
            if dsa_pub and NodeID.from_public_key(dsa_pub) != node_id:
                continue
            raw_addresses = e.get("addresses", [])
            if not isinstance(raw_addresses, list):
                continue
            addresses = [a for a in raw_addresses[:_MAX_ADDRESSES]
                         if isinstance(a, str) and _validate_uri(a) is not None]
            marks = {}
            for mark in ("verified", "heard"):
                raw_mark = e.get(mark)
                marks[mark] = [a for a in raw_mark[:_MAX_ADDRESSES]
                               if isinstance(a, str) and a in addresses] \
                    if isinstance(raw_mark, list) else []
            proven, heard = marks["verified"], marks["heard"]
            if not dsa_pub:
                # Nothing ties this id to a node, so it is a rumour, whatever
                # the file says of its addresses.
                proven, heard = [], addresses
            own = [a for a in addresses if a not in proven and a not in heard]
            if own or not (proven or heard):
                self.add(node_id, own, dsa_pub,
                         source=None if dsa_pub else b"")
            if proven:
                self.add(node_id, proven, dsa_pub, verified=True)
            if heard:
                self.add(node_id, heard, dsa_pub, source=b"")

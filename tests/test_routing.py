import time

import pytest
from src.routing import (KBucket, NodeEntry, RoutingTable, SILENT_AFTER,
                         SILENT_RETRY)
from src.node_id import NodeID
from src.crypto import CryptoIdentity


def make_id(byte: int) -> NodeID:
    return NodeID(bytes([byte]) + b"\x00" * 19)


class TestKBucket:
    def test_add_single(self):
        b = KBucket()
        entry = NodeEntry(make_id(1), ["addr1"])
        result = b.add(entry)
        assert result is None
        assert len(b) == 1

    def test_add_updates_existing(self):
        b = KBucket()
        n = make_id(1)
        b.add(NodeEntry(n, ["addr1"]))
        b.add(NodeEntry(n, ["addr2"]))
        assert len(b) == 1
        assert b.get(n).addresses == ["addr2"]

    def test_updated_node_moves_to_end(self):
        b = KBucket()
        n1 = make_id(1)
        n2 = make_id(2)
        b.add(NodeEntry(n1, ["addr1"]))
        b.add(NodeEntry(n2, ["addr2"]))
        b.add(NodeEntry(n1, ["addr1_updated"]))
        assert b.entries[-1].node_id == n1

    def test_full_bucket_returns_oldest(self):
        b = KBucket()
        for i in range(KBucket.K):
            b.add(NodeEntry(make_id(i), [f"addr{i}"]))
        oldest = b.oldest
        candidate = b.add(NodeEntry(make_id(100), ["new"]))
        assert candidate == oldest

    def test_remove(self):
        b = KBucket()
        n = make_id(1)
        b.add(NodeEntry(n, ["addr"]))
        b.remove(n)
        assert len(b) == 0

    def test_oldest_empty_bucket(self):
        assert KBucket().oldest is None


class TestRoutingTable:
    def setup_method(self):
        self.own = NodeID(b"\x00" * 20)
        self.rt = RoutingTable(self.own)

    def test_add_self_ignored(self):
        self.rt.add(self.own, ["self"])
        assert self.rt.get_closest(self.own) == []

    def test_add_empty_addresses_creates_addressless_entry(self):
        """Empty-address add is allowed (used at handshake to store dsa_pub before PING)."""
        n = make_id(1)
        dsa = b"\xab" * 32
        self.rt.add(n, [], dsa_pub=dsa)
        entry = self.rt.get(n)
        assert entry is not None
        assert entry.addresses == []
        assert entry.dsa_pub == dsa

    def test_add_and_find(self):
        n = make_id(1)
        self.rt.add(n, ["addr1"])
        closest = self.rt.get_closest(n, 1)
        assert closest[0].node_id == n

    def test_add_stores_multiple_addresses(self):
        n = make_id(1)
        self.rt.add(n, ["tcp://a:1", "ble://aa"])
        assert self.rt.get(n).addresses == ["tcp://a:1", "ble://aa"]

    def test_addresses_are_newest_first_and_bounded(self):
        n = make_id(1)
        self.rt.add(n, [f"tcp://old-{i}:1" for i in range(8)])
        self.rt.add(n, ["tcp://fresh:1", "tcp://old-7:1"])
        entry = self.rt.get(n)
        assert entry.addresses[0] == "tcp://fresh:1"
        assert len(entry.addresses) == 8

    def test_remove(self):
        n = make_id(1)
        self.rt.add(n, ["addr1"])
        self.rt.remove(n)
        assert self.rt.get_closest(n) == []

    def test_get_closest_sorted_by_distance(self):
        nodes = [make_id(i) for i in range(1, 6)]
        for n in nodes:
            self.rt.add(n, [f"addr{n.raw[0]}"])
        target = make_id(3)
        closest = self.rt.get_closest(target, 3)
        distances = [target.distance(e.node_id) for e in closest]
        assert distances == sorted(distances)

    def test_get_closest_count_respected(self):
        for i in range(1, 10):
            self.rt.add(make_id(i), [f"addr{i}"])
        assert len(self.rt.get_closest(make_id(1), 3)) == 3

    def test_last_seen_tracks_recency(self):
        # Entries carry a last_seen timestamp; sorting by it gives the most
        # recently added/refreshed nodes first (drives the console's list).
        a, b, c = make_id(1), make_id(2), make_id(3)
        self.rt.add(a, [])
        self.rt.add(b, [])
        self.rt.add(c, [])
        newest_first = sorted(self.rt.all_entries(),
                              key=lambda e: e.last_seen, reverse=True)
        assert [e.node_id for e in newest_first] == [c, b, a]
        # Refreshing an existing node bumps it to the front.
        self.rt.add(a, ["addr"])
        newest_first = sorted(self.rt.all_entries(),
                              key=lambda e: e.last_seen, reverse=True)
        assert newest_first[0].node_id == a


class TestExportImport:
    def test_roundtrip(self):
        rt = RoutingTable(make_id(0))
        first = CryptoIdentity()
        second = CryptoIdentity()
        first_id = NodeID.from_public_key(first.dsa_public_key)
        second_id = NodeID.from_public_key(second.dsa_public_key)
        rt.add(first_id, ["tcp://a:1"], first.dsa_public_key)
        rt.add(second_id, ["tcp://b:2", "spool:///x"], second.dsa_public_key)
        rt.add(make_id(3), [])          # neither a key nor an address
        exported = rt.export_entries()
        assert len(exported) == 2

        rt2 = RoutingTable(make_id(0))
        rt2.import_entries(exported)
        assert rt2.get(first_id).addresses == ["tcp://a:1"]
        assert rt2.get(second_id).dsa_pub == second.dsa_public_key
        assert rt2.get(make_id(3)) is None

    def test_a_member_whose_key_we_do_not_hold_is_kept_as_hearsay(self):
        """Entries of version-2 members come without one. They were all lost at
        a restart; the link is what proves the node, so a rumour is enough."""
        rt = RoutingTable(make_id(0))
        rt.add(make_id(3), ["tcp://192.0.2.3:9000"], source=b"p" * 20)
        rt2 = RoutingTable(make_id(0))
        rows = rt.export_entries()
        rows[0]["verified"] = list(rows[0]["addresses"])      # a file can say so
        rt2.import_entries(rows)
        entry = rt2.get(make_id(3))
        assert entry.addresses == ["tcp://192.0.2.3:9000"] == list(entry.heard)
        assert entry.verified == () and entry.dsa_pub == b"" and entry.met_at is None
        # The key learnt later stays, whoever repeats the entry without it.
        identity = CryptoIdentity()
        node = NodeID.from_public_key(identity.dsa_public_key)
        rt2.add(node, ["tcp://192.0.2.4:9000"], identity.dsa_public_key)
        rt2.add(node, ["tcp://192.0.2.5:9000"], b"", source=b"p" * 20)
        assert rt2.get(node).dsa_pub == identity.dsa_public_key

    def test_import_rejects_unbound_key_and_invalid_addresses(self):
        rt = RoutingTable(make_id(0))
        identity = CryptoIdentity()
        node_id = NodeID.from_public_key(identity.dsa_public_key)
        rt.import_entries([{
            "id": node_id.raw.hex(),
            "dsa_pub": CryptoIdentity().dsa_public_key.hex(),
            "addresses": ["tcp://valid:1"],
        }, {
            "id": node_id.raw.hex(),
            "dsa_pub": identity.dsa_public_key.hex(),
            "addresses": ["not a uri", "tcp://valid:1"],
        }])
        assert rt.get(node_id).addresses == ["tcp://valid:1"]

    def test_import_ignores_garbage(self):
        rt = RoutingTable(make_id(0))
        rt.import_entries("not a list")
        rt.import_entries([{"id": "zz"}, {"bad": 1}, 42, {"id": "00", "dsa_pub": "gg"}])
        assert rt.all_entries() == []


class TestTouchingAnEntry:
    """`add` was how recency got refreshed, and it does far more than that:
    it merges the addresses handed to it with the ones held, re-filters every
    one through `wrong_address`, builds a fresh entry and re-inserts it. Right
    when addresses arrive, four microseconds of nothing when none did — and
    since a link can be probed ten times a second, "none did" is now almost
    every call."""

    def test_it_refreshes_recency(self):
        table = RoutingTable(NodeID(b"\x00" * 20))
        target = NodeID(b"\x11" * 20)
        table.add(target, ["tcp://a:1"], b"\x01" * 32)
        entry = table.get(target)
        entry.last_seen -= 3600.0
        stale = entry.last_seen
        assert table.touch(target) is True
        assert table.get(target).last_seen > stale

    def test_it_keeps_everything_add_would_have_kept(self):
        table = RoutingTable(NodeID(b"\x00" * 20))
        target = NodeID(b"\x11" * 20)
        table.add(target, ["tcp://a:1", "udp://a:2"], b"\x01" * 32)
        table.touch(target)
        entry = table.get(target)
        assert entry.addresses == ["tcp://a:1", "udp://a:2"]
        assert entry.dsa_pub == b"\x01" * 32

    def test_it_never_invents_an_entry(self):
        """Recency about a node we have never heard of is not an entry, and a
        table filled from bare liveness signals is a table of ids nobody can
        reach. The caller falls back to `add`, which is the one door in."""
        table = RoutingTable(NodeID(b"\x00" * 20))
        assert table.touch(NodeID(b"\x11" * 20)) is False
        assert table.get(NodeID(b"\x11" * 20)) is None

    def test_it_keeps_a_live_node_out_of_the_firing_line(self):
        """The regression this method shipped with. Bucket position *is* the
        eviction order, and `add` has always re-appended what it refreshed —
        so being heard from is what protects a node. Refreshing `last_seen`
        alone left the peer we probe ten times a second first in the queue
        while an id a stranger merely mentioned was promoted past it: proof
        outranked by hearsay, in a table where identities are free to mint."""
        table = RoutingTable(NodeID(b"\x00" * 20))
        live = NodeID(bytes([0x80]) + b"\x00" * 19)
        table.add(live, ["tcp://live:1"], b"\x01" * 32)
        bucket = table._buckets[table._bucket_index(live)]
        index = 1
        while len(bucket) < KBucket.K:
            other = NodeID(bytes([0x80]) + bytes([index]) + b"\x00" * 18)
            index += 1
            if table._bucket_index(other) == table._bucket_index(live):
                table.add(other, ["tcp://x:1"], b"\x02" * 32)
        assert bucket.oldest.node_id == live        # first in line to go
        table.touch(live)
        assert bucket.oldest.node_id != live        # …and a probe saves it

    def test_neither_touch_nor_add_compares_two_entries(self):
        """The shape of the cost, asserted structurally rather than by a clock.

        A bucket held its entries in a list, so refreshing one scanned it under
        `NodeEntry.__eq__` — a dataclass comparison over eight fields including
        two lists. On a full bucket that was 8 µs for a `move_to_end`, paid on
        every probe, every `FOUND_NODE` and every address gossip. Keyed by id,
        nothing compares two entries at all; a timing test would only say it is
        fast today, this says *why*."""
        calls = []
        original = NodeEntry.__eq__
        NodeEntry.__eq__ = lambda self, other: (calls.append(1),
                                                original(self, other))[1]
        try:
            table = RoutingTable(NodeID(b"\x00" * 20))
            live = NodeID(bytes([0x80]) + b"\x00" * 19)
            table.add(live, ["tcp://live:1"], b"\x01" * 32)
            index = 1
            while len(table._buckets[table._bucket_index(live)]) < KBucket.K:
                other = NodeID(bytes([0x80]) + bytes([index]) + b"\x00" * 18)
                index += 1
                if table._bucket_index(other) == table._bucket_index(live):
                    table.add(other, ["tcp://x:1"], b"\x02" * 32)
            calls.clear()
            for _ in range(50):
                table.touch(live)
                table.add(live, ["tcp://live:1"], b"\x01" * 32)
            assert calls == [], f"{len(calls)} entry comparisons on the hot path"
        finally:
            NodeEntry.__eq__ = original

    def test_it_leaves_the_lookup_counters_alone(self):
        """Being probed is not answering a lookup — the two are what tell a
        live node from an id somebody keeps re-advertising."""
        table = RoutingTable(NodeID(b"\x00" * 20))
        target = NodeID(b"\x11" * 20)
        table.add(target, ["tcp://a:1"], b"\x01" * 32)
        table.note_unanswered(target)
        table.touch(target)
        entry = table.get(target)
        assert entry.unanswered == 1 and entry.answered_at is None


class TestAFullBucket:
    """Twenty entries, all in the far half. Newcomers are ids 21 and on."""

    def _id(self, n):
        return NodeID(bytes([0x80]) + bytes(18) + bytes([n]))

    def _full(self, **how):
        table = RoutingTable(NodeID(bytes(20)))
        for n in range(KBucket.K):
            table.add(self._id(n), [f"tcp://192.0.2.{n + 1}:9000"], **how)
        return table

    def _kill(self, table, n, silent_since=0.0):
        """Left unanswered, and last heard of long ago if ever."""
        entry = table.get(self._id(n))
        for _ in range(SILENT_AFTER):
            table.note_unanswered(self._id(n))
        if entry.met_at is not None:
            entry.met_at = time.monotonic() - SILENT_RETRY - 100 + silent_since

    def _told(self, table, n):
        table.add(self._id(n), ["tcp://198.51.100.1:9000"], source=b"p" * 20)
        return table.contains(self._id(n))

    def _met(self, table, n):
        table.add(self._id(n), ["tcp://198.51.100.1:9000"])
        return table.contains(self._id(n))

    def test_of_dead_nodes_gives_the_place_of_the_longest_silent(self):
        table = self._full()
        for n in range(KBucket.K):
            self._kill(table, n, silent_since=50.0 if n != 7 else 0.0)
        assert self._met(table, 21) and not table.contains(self._id(7))
        assert len(table.all_entries()) == KBucket.K

    def test_of_live_ones_gives_none(self):
        table = self._full()
        assert not self._met(table, 21) and not self._told(table, 22)

    def test_a_node_heard_from_lately_is_not_dead(self):
        """It answers no lookup, and probes us all the same."""
        table = self._full()
        for n in range(KBucket.K):
            self._kill(table, n)
            table.touch(self._id(n))
        assert not self._met(table, 21)

    def test_hearsay_takes_nothing_from_a_node_we_met(self):
        table = self._full()
        for n in range(KBucket.K):
            self._kill(table, n)
        assert not self._told(table, 21)

    def test_hearsay_replaces_hearsay_that_never_answered(self):
        table = self._full(source=b"p" * 20)
        assert not self._told(table, 21), "naming ids must not empty a bucket"
        self._kill(table, 3)
        assert self._told(table, 21) and not table.contains(self._id(3))

    def test_a_node_we_meet_goes_before_one_we_were_told_of(self):
        """Otherwise a member minting ids keeps every real node out."""
        table = self._full(source=b"p" * 20)
        table.note_answered(self._id(0))
        assert self._met(table, 21)
        assert table.contains(self._id(0)) and not table.contains(self._id(1))

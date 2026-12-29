"""
The public directories in front of somebody who wants to fill, freeze or falsify
them: free identities by the hundred, a link that never stops, a node that never
answers. No node here, and no signatures: every record handed to a book has been
verified by then, and what is under test is what happens next.
"""
import asyncio
import os
import random

import pytest

from src import dht, pkg_dir
from src.app_package import content_key
from src.dht import (Admission, CatchUp, CHOSEN, KNOWN, STRANGER, ContentStore,
                     MAX_VALUE, Merge, ask_all)
from src.pkg_dir import PackageBook, PackageStore, name_key, release_key
from src.pseudo_dir import PseudoBook, dir_key, dir_keys

A, B, C = b"A" * 20, b"B" * 20, b"C" * 20      # links


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def name(pseudo, ts=1, node=None, size=100):
    node = node or os.urandom(20)
    return ({"node_id": node, "pseudo": pseudo, "ts": ts, "key": dir_key(pseudo),
             "keys": dir_keys(pseudo)},
            node + pseudo.encode() + ts.to_bytes(8, "big") + bytes(size))


def package(title, ts=1, node=None, release=None, signer=None, version="1"):
    node, release = node or os.urandom(20), release or os.urandom(20)
    record = {"node_id": node, "node": b"", "kind": pkg_dir.KIND_APP,
              "published": signer is not None, "signer_id": signer,
              "signer": signer, "name": title, "version": version, "notes": "",
              "release": release, "src": b"s" * 32, "ts": ts,
              "keys": [pkg_dir.node_key(node), release_key(release)]
              + pkg_dir.name_keys(title)}
    return record, node + title.encode() + version.encode() + release + bytes([ts])


def knows(*nodes, rank=KNOWN):
    return lambda entry: rank if entry["node_id"] in nodes else STRANGER


class TestFillingTheNames:
    def test_a_flood_pushes_out_itself_and_nobody_else(self):
        book = PseudoBook(max_nodes=20)
        honest = [name(f"honest {i}") for i in range(10)]
        for claim, raw in honest:
            assert book.offer(claim, raw, B)
        for i in range(200):
            book.offer(*name(f"flood {i}"), A)
        assert len(book) == 20
        assert all(book.claim_of(claim["node_id"]) == raw for claim, raw in honest)

    def test_whom_the_node_knows_outlives_any_number_of_strangers(self):
        """Even from one single link, which is all a leaf has."""
        friend = name("friend")
        book = PseudoBook(max_nodes=5, rank=knows(friend[0]["node_id"]))
        book.offer(*friend, A)
        for i in range(50):
            book.offer(*name(f"flood {i}"), A)
        assert book.pseudo_of(friend[0]["node_id"]) == "friend"

    def test_a_stranger_does_not_enter_a_book_full_of_known_nodes(self):
        """And says so: a False here is what keeps it from being passed on."""
        book = PseudoBook(max_nodes=3, rank=lambda e: (
            STRANGER if e["pseudo"] == "stranger" else KNOWN))
        for i in range(3):
            book.offer(*name(f"known {i}"), A)
        assert book.offer(*name("stranger"), B) is False

    def test_one_link_brings_only_so_many_strangers(self):
        clock = Clock()
        book = PseudoBook(clock=clock)
        taken = sum(book.offer(*name(f"n{i}"), A) for i in range(400))
        assert taken == dht._ADMIT_BURST
        assert book.offer(*name("other"), B)          # nobody else pays for it
        clock.now += dht._ADMIT_EVERY
        assert book.offer(*name("later"), A)
        assert not book.offer(*name("too soon"), A)

    def test_known_nodes_and_what_we_asked_for_cost_no_allowance(self):
        friend = name("friend")
        book = PseudoBook(rank=knows(friend[0]["node_id"]))
        for i in range(400):
            book.offer(*name(f"n{i}"), A)
        assert book.offer(*friend, A)
        assert book.offer(*name("asked for"), A, asked=True)

    def test_what_we_asked_for_is_worth_more_than_what_came_by_itself(self):
        book = PseudoBook(max_nodes=5)
        wanted = name("wanted")
        book.offer(*wanted, A, asked=True)
        for i in range(20):
            book.offer(*name(f"n{i}"), A)
        assert book.pseudo_of(wanted[0]["node_id"]) == "wanted"

    def test_an_author_on_its_own_link_does_not_go_down_with_a_flood(self):
        """The attacker repeats a claim first, so as to count it among its own."""
        book = PseudoBook(max_nodes=10)
        victim, raw = name("victim")
        book.offer(victim, raw, A)
        assert book.offer(victim, raw, victim["node_id"]) is False
        for i in range(50):
            book.offer(*name(f"flood {i}"), A)
        assert book.pseudo_of(victim["node_id"]) == "victim"

    def test_a_rank_that_fails_is_a_stranger(self):
        def broken(entry):
            raise RuntimeError
        book = PseudoBook(max_nodes=2, rank=broken)
        assert all(book.offer(*name(f"n{i}"), A) for i in range(4))

    def test_what_is_told_and_stored_first_is_whom_the_node_knows(self):
        friend = name("friend")
        book = PseudoBook(rank=knows(friend[0]["node_id"]))
        book.offer(*friend, A)
        for i in range(5):
            book.offer(*name(f"n{i}"), A)
        assert book.recent(1) == [friend[1]]
        assert book.claims()[-1] == friend[1]         # the end is what a store keeps

    def test_a_record_heard_again_is_recognised_without_its_signature(self):
        book = PseudoBook()
        claim, raw = name("alice", ts=5)
        assert not book.heard(raw, A)
        book.offer(claim, raw, A)
        assert book.heard(raw, B)
        book.offer(*name("alicia", ts=6, node=claim["node_id"]), A)
        assert not book.heard(raw, B)                 # superseded: not what we hold

    def test_the_indexes_hold_nothing_of_what_left(self):
        book = PseudoBook(max_nodes=3)
        for i in range(30):
            book.offer(*name(f"Name {i}"), [A, B, C][i % 3])
        for node_id in list(book._entries):
            book.forget(node_id)
        assert (len(book), book.nbytes, book._by_key, book._by_raw) == (0, 0, {}, {})


class TestFreezingAnAnswer:
    """More records under one key than a reply holds."""

    def test_eight_strangers_do_not_hide_a_publisher_this_operator_chose(self):
        book = PackageBook(rank=lambda e: CHOSEN if e["signer"] else STRANGER)
        real = package("Chat", signer=b"key")
        for _ in range(50):
            book.offer(*package("Chat"), A)
        book.offer(*real, A)                  # nothing but the key sets it apart
        for _ in range(50):
            book.offer(*package("Chat"), A)
        assert book.get(name_key("chat"))[0] == real[1]
        assert book.search("chat", 5)[0]["raw"] == real[1]

    def test_nor_one_nobody_knows_brought_by_another_link(self):
        book = PackageBook()
        real = package("Chat")
        book.offer(*real, B)
        for _ in range(100):
            book.offer(*package("Chat"), A)
        assert real[1] in book.get(name_key("chat"))
        assert real[1] in [e["raw"] for e in book.search("chat", 5)]

    def test_nor_for_ever_one_from_the_same_link(self):
        """Nothing tells them apart, so all that can be promised is a turn."""
        book = PseudoBook(rng=random.Random(1))
        for i in range(20):
            book.offer(*name("alice"), A)
        late = name("alice")
        book.offer(*late, A)
        assert any(late[1] in book.get(dir_key("alice")) for _ in range(60))
        assert all(len(book.get(dir_key("alice"))) == 8 for _ in range(5))

    def test_a_crowd_of_known_nodes_leaves_a_seat_for_a_stranger(self):
        book = PseudoBook(rng=random.Random(1), rank=lambda e: (
            STRANGER if e["source"] == B else KNOWN))
        for _ in range(12):
            book.offer(*name("alice"), A)
        stranger = name("alice")
        book.offer(*stranger, B)
        assert any(stranger[1] in book.get(dir_key("alice")) for _ in range(60))

    def test_the_whole_name_comes_before_a_prefix(self):
        book = PseudoBook()
        exact = name("ali")
        for i in range(30):
            book.offer(*name(f"alice {i}"), A)
        book.offer(*exact, A)
        assert book.get(dir_key("ali"))[0] == exact[1]

    def test_mirrors_of_one_release_are_one_answer(self):
        book = PackageBook()
        other = package("Chat")
        book.offer(*other, A)
        for _ in range(30):
            book.offer(*package("Chat", release=b"r" * 20), A)
        # Seated by right, and not by the draw: it is there every time.
        assert all(other[1] in book.get(name_key("chat")) for _ in range(20))

    def test_a_drawn_record_is_not_the_one_cut_for_size(self):
        """A reply full in bytes loses its end, so the draw is not put there."""
        book = PseudoBook(rng=random.Random(1), rank=lambda e: (
            STRANGER if e["source"] == B else KNOWN))
        for _ in range(12):
            book.offer(*name("alice"), A)
        stranger = name("alice")
        book.offer(*stranger, B)
        assert any(stranger[1] in book.get(dir_key("alice"))[:4]
                   for _ in range(60))

    def test_the_first_holders_asked_are_not_all_one_links_liars(self):
        book = PackageBook()
        release = b"r" * 20
        for _ in range(30):
            book.offer(*package("Chat", release=release), A)
        honest = package("Chat", release=release)
        book.offer(*honest, B)
        first = [e["node_id"] for e in book.holders(release)[:3]]
        assert honest[0]["node_id"] in first

    def test_one_node_cannot_fill_the_packages(self):
        book = PackageBook()
        node = os.urandom(20)
        for i in range(100):
            book.offer(*package(f"App {i}", node=node), None)
        assert len(book) == pkg_dir._MAX_PER_NODE
        assert book.of_node(node)[-1]["name"] == "App 99"

    def test_two_records_within_one_second_do_not_carry_one_instant(self):
        book = PackageBook()
        node = os.urandom(20)
        ts = book.next_ts(node, pkg_dir.KIND_APP, "Chat")
        record, raw = package("Chat", node=node)
        book.offer({**record, "ts": ts + 5}, raw)
        assert book.next_ts(node, pkg_dir.KIND_APP, "chat") == ts + 6


class TestContradictions:
    def _contradict(self, book, node):
        book.offer(*name("one", node=node))
        book.offer(*name("two", node=node))

    def test_a_full_table_makes_room_for_somebody_the_node_knows(self):
        friend = os.urandom(20)
        book = PseudoBook(rank=knows(friend))
        for _ in range(8):
            self._contradict(book, os.urandom(20))
        self._contradict(book, friend)
        assert book.equivocated(friend) is not None
        assert len(book.equivocations()) == 8

    def test_strangers_do_not_churn_it(self):
        friend, first = os.urandom(20), os.urandom(20)
        book = PseudoBook(rank=knows(friend))
        self._contradict(book, friend)
        self._contradict(book, first)
        for _ in range(20):
            self._contradict(book, os.urandom(20))
        assert book.equivocated(friend) and book.equivocated(first)

    def test_the_package_table_makes_room_too(self):
        friend = os.urandom(20)
        book = PackageBook(rank=knows(friend))
        for node in [os.urandom(20) for _ in range(8)] + [friend]:
            book.offer(*package("Chat", node=node))
            book.offer(*package("Chat", node=node))
        assert book.equivocated(friend) is not None


def value(size=100):
    data = os.urandom(size)
    return content_key(data), data


class TestFillingTheStore:
    def test_a_link_pushes_out_only_what_it_brought(self):
        store = ContentStore(max_bytes=100_000)
        ours = [value(1000) for _ in range(40)]
        theirs = [value(1000) for _ in range(20)]
        for key, data in ours:
            store.put(key, data)
        for key, data in theirs:
            store.put(key, data, B)
        for _ in range(500):
            store.put(*value(1000), A)
        assert all(key in store for key, _ in ours + theirs)

    def test_many_links_together_leave_us_our_half(self):
        store = ContentStore(max_bytes=100_000)
        ours = [value(1000) for _ in range(50)]
        for key, data in ours:
            store.put(key, data)
        for i in range(500):
            store.put(*value(1000), bytes([i % 100]) * 20)
        assert all(key in store for key, _ in ours)

    def test_we_do_not_take_it_all_either(self):
        store = ContentStore(max_bytes=100_000)
        theirs = [value(1000) for _ in range(20)]
        for key, data in theirs:
            store.put(key, data, A)
        for _ in range(500):
            store.put(*value(1000))
        assert all(key in store for key, _ in theirs)

    def test_many_small_values_are_a_flood_too(self):
        store = ContentStore(max_entries=20)
        theirs = value(5000)
        store.put(*theirs, B)
        for _ in range(100):
            store.put(*value(10), A)
        assert theirs[0] in store and len(store) == 20

    def test_what_we_come_to_want_becomes_ours(self):
        store = ContentStore(max_bytes=10_000)
        key, data = value(1000)
        store.put(key, data, A)
        store.put(key, data)
        for _ in range(50):
            store.put(*value(1000), A)
        assert store.get(key) == data

    def test_the_accounts_balance(self):
        store = ContentStore(max_bytes=20_000, max_entries=30)
        rng = random.Random(7)
        for _ in range(2000):
            store.put(*value(rng.randint(0, 2000)), rng.choice([None, A, B, C]))
            held = {k: v for group in store._held.values() for k, v in group.items()}
            assert sum(store._sizes.values()) == sum(map(len, held.values())) <= 20_000
            assert held.keys() == store._source_of.keys() and len(held) <= 30


class TestKeeping:
    def test_what_is_published_outlives_the_process(self, tmp_path):
        path = str(tmp_path / "content")
        store = ContentStore(keep_dir=path)
        (key, data), other = value(), value()
        store.put(key, data, keep=True)
        store.put(*other)
        assert store.dirty
        store.flush()
        assert not store.dirty
        again = ContentStore(keep_dir=path)
        assert again.get(key) == data and other[0] not in again

    def test_and_any_flood(self, tmp_path):
        store = ContentStore(max_bytes=5000, keep_dir=str(tmp_path / "c"))
        kept = [value(1000) for _ in range(20)]       # more than memory holds
        for key, data in kept:
            store.put(key, data, keep=True)
        for i in range(100):
            store.put(*value(1000), A)
        assert all(store.get(key) == data for key, data in kept)     # not yet written
        store.flush()
        assert all(store.get(key) == data for key, data in kept)

    def test_an_altered_file_is_no_answer(self, tmp_path):
        store = ContentStore(keep_dir=str(tmp_path))
        key, data = value()
        store.put(key, data, keep=True)
        store.flush()
        (tmp_path / key.hex()).write_bytes(b"something else")
        again = ContentStore(keep_dir=str(tmp_path))
        assert again.get(key) is None
        assert key not in again
        again.flush()
        assert not (tmp_path / key.hex()).exists()

    def test_what_else_lies_in_the_directory_is_left_alone(self, tmp_path):
        (tmp_path / "notes.txt").write_bytes(b"mine")
        (tmp_path / ("a" * 40)).mkdir()
        (tmp_path / ("b" * 40)).write_bytes(bytes(MAX_VALUE + 1))
        (tmp_path / ("c" * 40)).symlink_to(tmp_path / "notes.txt")
        store = ContentStore(keep_dir=str(tmp_path))
        store.flush()
        assert len(store) == 0 and (tmp_path / "notes.txt").exists()

    def test_it_is_bounded_oldest_first(self, tmp_path):
        store = ContentStore(keep_dir=str(tmp_path), keep_bytes=3000)
        kept = [value(1000) for _ in range(5)]
        for key, data in kept:
            store.put(key, data, keep=True)
            store.flush()
        assert {p.name for p in tmp_path.iterdir()} == {
            key.hex() for key, _ in kept[-3:]}

    def test_a_disk_that_refuses_is_asked_again(self, tmp_path, monkeypatch):
        store = ContentStore(keep_dir=str(tmp_path))
        key, data = value()
        store.put(key, data, keep=True)
        write = dht.safe_file.write_atomic

        def refuse(*_):
            raise OSError("full")
        monkeypatch.setattr(dht.safe_file, "write_atomic", refuse)
        with pytest.raises(OSError):
            store.flush()
        assert store.dirty and store.get(key) == data
        monkeypatch.setattr(dht.safe_file, "write_atomic", write)
        store.flush()
        assert ContentStore(keep_dir=str(tmp_path)).get(key) == data

    def test_a_reader_that_fails_once_forgets_nothing(self, tmp_path, monkeypatch):
        store = ContentStore(keep_dir=str(tmp_path))
        key, data = value()
        store.put(key, data, keep=True)
        store.flush()
        again = ContentStore(keep_dir=str(tmp_path))
        read = dht.safe_file.read

        def refuse(*_):
            raise OSError("no descriptors")
        monkeypatch.setattr(dht.safe_file, "read", refuse)
        assert again.get(key) is None
        monkeypatch.setattr(dht.safe_file, "read", read)
        assert again.get(key) == data

    def test_the_package_records_come_back(self, tmp_path):
        from src.crypto import CryptoIdentity
        path, identity = str(tmp_path / "packages"), CryptoIdentity()
        PackageStore(path, identity).save(
            [bytes([i % 256]) * 50 for i in range(pkg_dir.MAX_STORED_RECORDS)]
            + [b"the best"])
        kept = PackageStore(path, identity).load()
        assert len(kept) == pkg_dir.MAX_STORED_RECORDS and kept[-1] == b"the best"
        assert PackageStore(path, CryptoIdentity()).load() == []     # not ours


class TestAsking:
    async def _ask(self, nodes, *, more=None, **options):
        got = {}

        async def ask(node):
            wait, answer = nodes[node]
            await asyncio.sleep(wait)
            if isinstance(answer, Exception):
                raise answer
            return answer
        started = asyncio.get_running_loop().time()
        options.setdefault("budget", 5.0)
        report = await ask_all(options.pop("first", list(nodes)), more, ask,
                               got.__setitem__, **options)
        return got, report, asyncio.get_running_loop().time() - started

    async def test_a_mute_node_takes_nobodys_answer_with_it(self):
        got, report, _ = await self._ask(
            {"mute": (60, b""), "a": (0, b"a"), "b": (0, b"b")}, budget=0.2)
        assert got == {"a": b"a", "b": b"b"}
        assert (report.asked, report.answered) == (3, 2)

    async def test_nor_does_a_search_for_nodes_that_never_ends(self):
        got, _, _ = await self._ask({"a": (0, b"a")}, more=asyncio.sleep(60),
                                    budget=0.2)
        assert got == {"a": b"a"}

    async def test_a_majority_is_waited_for_and_a_mute_minority_is_not(self):
        nodes = {i: (0.05, b"x") for i in range(4)} | {"mute": (60, b"")}
        got, report, took = await self._ask(nodes, settle=0.1)
        assert len(got) == 4 and report.quorum and took < 2

    async def test_without_a_majority_it_waits_its_time(self):
        nodes = {i: (0, b"x") for i in range(3)} | {
            f"slow {i}": (0.3, b"x") for i in range(4)}
        got, _, _ = await self._ask(nodes, settle=0.0)
        assert any(str(node).startswith("slow") for node in got)

    async def test_most_of_them_silent_is_no_quorum(self):
        _, report, _ = await self._ask(
            {"a": (0, b"a"), "b": (60, b""), "c": (60, b"")}, budget=0.1)
        assert not report.quorum

    async def test_those_found_later_are_asked_once(self):
        async def found():
            await asyncio.sleep(0.05)
            return ["a", "b"]
        got, report, _ = await self._ask({"a": (0, b"a"), "b": (0, b"b")},
                                         first=["a"], more=found())
        assert got == {"a": b"a", "b": b"b"} and report.asked == 2

    async def test_room_is_left_for_those_found_later(self):
        async def found():
            return ["nearest"]
        nodes = {i: (0.05, b"x") for i in range(50)} | {"nearest": (0, b"x")}
        got, report, _ = await self._ask(nodes, first=list(range(50)),
                                         more=found(), limit=10)
        assert "nearest" in got and report.asked <= 10

    async def test_a_node_that_fails_or_answers_nonsense_is_one_lost_answer(self):
        got = []

        def absorb(node, answer):
            if node == "bad":
                raise ValueError
            got.append(node)

        async def ask(node):
            if node == "broken":
                raise OSError
            return b"x"

        async def fails():
            raise RuntimeError
        await ask_all(["broken", "bad", "good"], fails(), ask, absorb, budget=1)
        assert got == ["good"]

    async def test_nothing_is_left_running(self):
        before = asyncio.all_tasks()
        await self._ask({"mute": (60, b"")}, more=asyncio.sleep(60), budget=0.05)
        assert asyncio.all_tasks() == before


class TestMerging:
    def _merge(self, offered=None):
        def parse(raw):
            who, ts, key = raw.split(b"|")
            return None if who == b"forged" else {
                "who": who, "ts": int(ts), "keys": [key]}
        return Merge(b"k", lambda blob: blob.split(b","), parse,
                     lambda record: record["who"],
                     offered and (lambda record, raw, source: offered(raw, source)))

    def test_an_old_record_that_comes_last_does_not_win(self):
        merged = self._merge()
        merged.add("a", b"alice|2|k")
        merged.add("b", b"alice|1|k")
        assert [row["record"]["ts"] for row in merged.results()] == [2]

    def test_only_what_answers_the_question_is_taken(self):
        merged = self._merge()
        merged.add("a", b"forged|1|k,bob|1|other,alice|1|k")
        merged.add("b", None)
        assert [row["record"]["who"] for row in merged.results()] == [b"alice"]

    def test_the_voices_are_nodes_not_repetitions(self):
        merged = self._merge()
        merged.add("a", b"crowd|1|k,crowd|1|k,crowd|1|k")
        merged.add("b", b"alice|1|k")
        merged.add("c", b"alice|1|k")
        assert [(row["record"]["who"], row["voices"])
                for row in merged.results()] == [(b"alice", 2), (b"crowd", 1)]

    def test_each_record_is_offered_once_and_ours_never(self):
        offered = []
        merged = self._merge(lambda raw, source: offered.append((raw, source)))
        merged.take(None, b"mine|1|k")
        merged.add("a", b"mine|1|k,alice|1|k")
        merged.add("b", b"alice|1|k")
        assert offered == [(b"alice|1|k", "a")]


class TestCatchingUp:
    def test_a_peer_gets_no_more_than_it_takes_and_then_the_rest(self):
        clock = Clock()
        told = CatchUp(clock=clock)
        records = [b"%d" % i for i in range(100)]
        first = told.due(A, records)
        assert first == records[:dht.CATCH_UP_BATCH]
        for raw in first:
            told.sent(A, raw)
        assert told.due(A, records) == []             # it would drop them
        clock.now += dht._CATCH_UP_GAP
        assert told.due(A, records) == records[48:96]

    def test_a_link_that_comes_back_is_told_only_what_is_new(self):
        clock = Clock()
        told = CatchUp(clock=clock)
        told.sent(A, b"old")
        clock.now += 60
        assert told.due(A, [b"old", b"new"]) == [b"new"]
        assert told.due(B, [b"old", b"new"]) == [b"old", b"new"]
        clock.now += dht._CATCH_UP_AGAIN
        assert told.due(A, [b"old"]) == [b"old"]

    def test_it_fits_what_every_version_accepts(self):
        """64 per ten seconds, on either plane, since they exist."""
        from src.mesh import constants
        assert dht.CATCH_UP_BATCH < min(constants._PSEUDO_RATE_MAX,
                                        constants._PKG_RATE_MAX)
        assert dht._CATCH_UP_GAP > max(constants._PSEUDO_RATE_WINDOW,
                                       constants._PKG_RATE_WINDOW)

    def test_what_it_remembers_is_bounded(self):
        told = CatchUp()
        for i in range(2000):
            told.sent(A, b"%d" % i)
            told.sent(i.to_bytes(20, "big"), b"x")
        assert len(told._sent) == dht._CATCH_UP_PEERS
        assert max(map(len, told._sent.values())) <= dht._CATCH_UP_RECORDS

    def test_so_is_what_admission_remembers(self):
        admission = Admission()
        for i in range(2000):
            assert admission.allow(i.to_bytes(20, "big"))
        assert len(admission._left) == dht._MAX_SOURCES


def test_what_a_node_answers_with_is_read_by_an_older_one():
    """At most eight records and one packet, which is all it ever took."""
    book = PackageBook()
    for _ in range(40):
        record, raw = package("Chat")
        book.offer(record, raw + bytes(10_700))
    blob = pkg_dir.encode_records(book.get(name_key("chat")))
    assert 0 < len(pkg_dir.decode_records(blob)) <= 8 and len(blob) <= 56 * 1024


def test_a_record_too_big_for_the_rest_of_a_reply_does_not_end_it():
    big, small = bytes(20_000), bytes(4_000)
    blob = pkg_dir.encode_records([big, big, big, small])
    assert pkg_dir.decode_records(blob) == [big, big, small]

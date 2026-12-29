"""
Apps over the mesh: watched, agreed on, pinned, fetched and installed.

`test_pkg_dir.py` proves a record says only what was signed. Here the node acts
on records: which one it believes for a watched name, whose signature counts,
and what it checks before an app installs itself.
"""
import asyncio
import io
import json
import os
import tarfile
import time

import pytest

from src import features, pkg_dir
from src.crypto import CryptoIdentity
from src.dht import content_key
from src.node import _DESCRIPTOR_HOLDERS_ASKED, MeshNode, PKG_ANNOUNCE
from src.node_id import NodeID
from src.packet import Packet
from tests.conftest import make_manager, settle

FILES = {"main.py": b"print(1)\n"}
NOW, LATER = int(time.time()), 7200     # further than any run lasts


class _FakePeer:
    """An authenticated peer that records what the node sends it."""

    def __init__(self):
        self.authenticated_id = NodeID(os.urandom(20))
        self.session = object()
        self.sent = []
        self.tarpit_until = 0.0
        self.features = None        # announced nothing: the classic set
        self.agreed = None

    async def send(self, packet):
        self.sent.append(packet)

    def post(self, packet):
        self.sent.append(packet)
        return True

    async def pass_on(self, packet, came_by=None):
        return self.post(packet)

    async def stop(self):
        pass


@pytest.fixture
async def make():
    """Nodes that are stopped whatever the test does."""
    nodes = []

    def one(**options):
        nodes.append(MeshNode(transport_manager=make_manager(), **options))
        return nodes[-1]

    yield one
    for node in nodes:
        await node.stop()


async def _publish(node, version="1.0.0", files=FILES, name="Sketchpad"):
    """Publish an app; its record's id in the directory."""
    await node.publish_store_app(name, version, files)
    return _record_of(node, node, name)


def _record_of(reader, publisher, name="Sketchpad"):
    return next(row["id"] for row in reader.find_packages(name)
                if row["node_id"] == publisher.id.raw.hex())


def _file(node, name="Sketchpad", version="1.0.0", *, src=b"\x22" * 32,
          release=None, published=True, kind=pkg_dir.KIND_APP, ts=None):
    """Somebody else files a record in this node's directory: its id."""
    author = CryptoIdentity()
    raw = _raw(author, name, version, src, release, published, kind, ts)
    record = pkg_dir.parse_record(raw, author.verify)
    node._package_book.offer(record, raw)
    return pkg_dir.entry_key(record).hex(), author


def _raw(author, name="Sketchpad", version="1.0.0", src=b"\x22" * 32,
         release=None, published=True, kind=pkg_dir.KIND_APP, ts=None):
    proof = {"signer_pub": author.dsa_public_key, "signer_sign": author.sign}
    return pkg_dir.build_record(
        kind, name, version, release or os.urandom(20), src,
        author.dsa_public_key, author.sign, ts=ts, **(proof if published else {}))


def _carry(source, reader):
    """What the DHT and the directory would have brought across."""
    for value in [v for held in source._dht_store._held.values() for v in held.values()]:
        reader._dht_store.put(content_key(value), value)
    for raw in source._package_records.values():
        reader._package_book.offer(
            pkg_dir.parse_record(raw, reader._identity.verify), raw)


def _entry(node, record_id):
    return node._package_book.entry(bytes.fromhex(record_id))


class TestWatchingAnApp:
    """A subscription names a package, a record names one node holding it: both
    are twenty bytes of hex, and one must not be read as the other."""

    async def test_every_copy_of_it_says_it_is_watched(self, make):
        node = make()
        record_id = await _publish(node)
        node.subscribe_package(record_id, auto=True, quorum=2)
        copy, _ = _file(node, published=False)
        for ident in (record_id, copy):
            watched = node.package_entry(ident)["subscription"]
            assert watched["auto"] is True and watched["quorum"] == 2

    async def test_the_row_points_at_a_record_a_page_can_open(self, make):
        node = make()
        record_id = await _publish(node)
        node.subscribe_package(record_id)
        row = node.subscriptions()[0]
        assert row["package"]["id"] == record_id
        assert node.package_entry(row["id"]) is None

    async def test_stopping_works_under_either_name(self, make):
        node = make()
        record_id = await _publish(node)
        node.subscribe_package(record_id)
        assert node.unsubscribe_package(record_id) is True
        node.subscribe_package(record_id)
        assert node.unsubscribe_package(node.subscriptions()[0]["id"]) is True
        assert node.subscriptions() == []

    async def test_installing_it_marks_the_version_as_seen(self, make):
        node = make()
        record_id = await _publish(node)
        node.subscribe_package(record_id)
        await node.install_package(record_id)
        assert node.subscriptions()[0]["version_seen"] == "1.0.0"

    async def test_a_new_version_is_asked_for_by_name_and_said_once(self, make):
        node = make()
        record_id = await _publish(node)
        node.subscribe_package(record_id)
        asked = []

        async def lookup(key):
            asked.append(key)
            return []

        node._lookup_package_key = lookup
        await node._subscription_pass()
        await node._subscription_pass()
        assert asked == [pkg_dir.name_key("Sketchpad")] * 2
        said = [row for row in node._activity.recent() if "is offered" in row["text"]]
        assert [row["text"] for row in said] == ["Sketchpad 1.0.0 is offered"]
        assert said[0].get("count", 1) == 1
        assert node.subscriptions()[0]["version_seen"] == "1.0.0"


class TestWhoIsBelievedForAName:
    """A name is not owned: anybody may sign a record under one."""

    async def test_a_stranger_signing_last_does_not_take_the_row(self, make):
        node = make()
        record_id = await _publish(node)
        node.trust_package_signer(record_id)
        node.subscribe_package(record_id)
        _file(node, version="1.0.1", ts=NOW + LATER)
        assert node.subscriptions()[0]["package"]["id"] == record_id

    async def test_a_holder_does_not_hide_a_publisher(self, make):
        node = make()
        published, _ = _file(node, ts=NOW)
        _file(node, version="1.0.1", published=False, ts=NOW + LATER)
        node.subscribe_package(published)
        assert node.subscriptions()[0]["package"]["id"] == published

    async def test_among_equals_the_newest_is_taken(self, make):
        node = make()
        _file(node, ts=NOW - 60)
        newest, _ = _file(node, version="1.0.1", ts=NOW)
        _file(node, ts=NOW - 30)
        node.subscribe_package(newest)
        assert node.subscriptions()[0]["package"]["id"] == newest


class TestAgreement:
    async def test_one_is_met_by_the_key_that_signed_it_once_pinned(self, make):
        node = make()
        record_id = await _publish(node)
        assert node._package_agreement(_entry(node, record_id)) == (0, 1)
        node.trust_package_signer(record_id)
        assert node._package_agreement(_entry(node, record_id)) == (1, 1)

    async def test_two_endorsed_keys_over_one_source_are_two(self, make):
        node = make()
        first, _ = _file(node)
        second, _ = _file(node)
        node.subscribe_package(first, quorum=2)
        node.trust_package_signer(first)
        node.trust_package_signer(second)       # pinned, and never endorsed
        assert node._package_agreement(_entry(node, first)) == (1, 2)
        pin = node.trust_package_signer(second, endorsed=True)
        assert node._package_agreement(_entry(node, first)) == (2, 2)
        assert node.endorse_app_publisher(pin["id"], False) is True
        assert node._package_agreement(_entry(node, first)) == (1, 2)

    async def test_what_never_adds_to_it(self, make):
        """Other code, another name, a mirror, and keys nobody chose."""
        node = make()
        mine, _ = _file(node)
        node.trust_package_signer(mine, endorsed=True)
        for options in ({"src": b"\x33" * 32}, {"name": "Sketchpads"}):
            other, _ = _file(node, **options)
            node.trust_package_signer(other, endorsed=True)
        _file(node, published=False)
        _file(node)
        assert node._package_agreement(_entry(node, mine)) == (1, 1)
        # The number on the card: every publisher of this app, chosen or not.
        assert node.package_entry(mine)["attesters"] == 2

    async def test_a_record_that_read_nothing_agrees_with_nothing(self, make):
        node = make()
        record_id, _ = _file(node, src=b"\x00" * 32)
        node.trust_package_signer(record_id, endorsed=True)
        assert node._package_agreement(_entry(node, record_id)) == (0, 1)


class TestAnAppThatInstallsItself:
    async def _two_publishers(self, make, files=FILES):
        """A reader that wants two keys to agree on ``FILES``. The second one's
        record says that is what it signed; ``files`` is what it did sign."""
        first, second, reader = make(), make(), make()
        await _publish(first)
        info = await second.publish_store_app("Sketchpad", "1.0.0", files)
        second.sign_package_record(
            pkg_dir.KIND_APP, "Sketchpad", "1.0.0", bytes.fromhex(info["release_id"]),
            pkg_dir.source_digest(FILES), signer=second._identity, ts=NOW + LATER)
        for publisher in (first, second):
            _carry(publisher, reader)
            reader.trust_package_signer(_record_of(reader, publisher), endorsed=True)
        reader.subscribe_package(_record_of(reader, second), auto=True, quorum=2)
        assert reader.subscriptions()[0]["package"]["id"] == _record_of(reader, second)
        assert reader.subscriptions()[0]["agreeing"] == 2
        return first, second, reader

    async def test_two_keys_agreeing_on_the_bytes_install_it(self, make):
        _, second, reader = await self._two_publishers(make)
        await reader._subscribed_install_pass()
        assert [app["author"] for app in reader.installed_list()] == [
            second._identity.dsa_public_key.hex()]

    async def test_the_digest_agreed_on_is_checked_against_the_bytes(self, make):
        """The number says two keys agree; one of them signed other bytes."""
        _, _, reader = await self._two_publishers(make, files={"main.py": b"evil\n"})
        await reader._subscribed_install_pass()
        assert reader.installed_list() == []

    async def test_what_is_installed_is_the_release_agreed_on(self, make):
        _, second, reader = await self._two_publishers(make)
        later = await second.publish_signed_app(
            "Sketchpad", "2.0.0", {"main.py": b"evil\n"}, NOW + 2 * LATER)
        _carry(second, reader)
        reader._catalog.offer(
            second._dht_store.get(bytes.fromhex(later["release_id"])),
            reader._identity.verify)
        await reader._subscribed_install_pass()
        assert "2.0.0" not in [app["version"] for app in reader.installed_list()]

    async def test_a_publisher_that_says_two_things_installs_nothing(self, make):
        """Two records signed for one moment: which one is meant is for a
        person to say."""
        _, second, reader = await self._two_publishers(make)
        raw = _raw(second._identity, src=b"\x33" * 32, ts=NOW + LATER)
        reader._package_book.offer(
            pkg_dir.parse_record(raw, reader._identity.verify), raw)
        assert reader.subscriptions()[0]["agreeing"] == 2
        await reader._subscribed_install_pass()
        assert reader.installed_list() == []

    async def test_strangers_saying_two_things_do_not_hide_it(self, make):
        """The table of proofs is small, and identities cost nothing."""
        _, second, reader = await self._two_publishers(make)
        for index in range(pkg_dir._MAX_EQUIVOCATIONS):
            stranger = CryptoIdentity()
            for _ in range(2):
                raw = _raw(stranger, f"x{index}", ts=NOW)
                reader._package_book.offer(
                    pkg_dir.parse_record(raw, reader._identity.verify), raw)
        for ts in (NOW + LATER, NOW + 2 * LATER):   # two things, then a third
            raw = _raw(second._identity, src=pkg_dir.source_digest(FILES), ts=ts,
                       release=None if ts == NOW + LATER else
                       _entry(reader, _record_of(reader, second))["release"])
            reader._package_book.offer(
                pkg_dir.parse_record(raw, reader._identity.verify), raw)
        entry = _entry(reader, _record_of(reader, second))
        # One whose app is watched takes the place of a stranger in the table.
        assert reader._package_book.equivocated(entry["node_id"]) is not None
        assert entry["ts"] == NOW + 2 * LATER
        assert reader.package_entry(entry["id"].hex())["equivocated"]
        await reader._subscribed_install_pass()
        assert reader.installed_list() == []

    async def test_a_record_that_arrives_during_the_check_waits_its_turn(self, make):
        _, second, reader = await self._two_publishers(make)
        real = reader.fetch_signed_app

        async def slow(release):
            found = await real(release)
            info = await second.publish_signed_app(
                "Sketchpad", "6.6.6", {"main.py": b"evil\n"}, NOW + 2 * LATER)
            second.sign_package_record(
                pkg_dir.KIND_APP, "Sketchpad", "6.6.6",
                bytes.fromhex(info["release_id"]), pkg_dir.source_digest(FILES),
                signer=second._identity, ts=NOW + 2 * LATER)
            _carry(second, reader)
            return found

        reader.fetch_signed_app = slow
        await reader._subscribed_install_pass()
        assert _entry(reader, _record_of(reader, second))["version"] == "6.6.6"
        assert [app["version"] for app in reader.installed_list()] == ["1.0.0"]

    async def test_an_old_record_said_again_takes_nobody_back(self, make):
        publisher, reader = make(), make()
        await _publish(publisher)
        old = list(publisher._package_records.values())
        await publisher.publish_store_app("Sketchpad", "2.0.0", {"main.py": b"new\n"},
                                          NOW + LATER)
        _carry(publisher, reader)
        record_id = _record_of(reader, publisher)
        reader.trust_package_signer(record_id)
        reader.subscribe_package(record_id, auto=True)
        await reader._subscribed_install_pass()
        reader._package_book.forget(bytes.fromhex(record_id))      # a restart does it
        for raw in old:
            reader._package_book.offer(
                pkg_dir.parse_record(raw, reader._identity.verify), raw)
        await reader._subscribed_install_pass()
        assert [app["version"] for app in reader.installed_list()] == ["2.0.0"]
        # A person may: they are looking at the version they ask for.
        assert (await reader.install_package(record_id))["version"] == "1.0.0"

    @pytest.mark.parametrize("name", ["Sketchpad", "Sketch  pad"])
    async def test_a_version_already_here_is_not_installed_again(self, make, name):
        node = make()
        await node.publish_store_app(name, "1.0.0", FILES)
        record_id = node.find_packages("sketch")[0]["id"]
        node.trust_package_signer(record_id)
        node.subscribe_package(record_id, auto=True)
        real, installs = node._install_record, []

        async def counted(entry, **options):
            installs.append(entry)
            return await real(entry, **options)

        node._install_record = counted
        await node._subscribed_install_pass()
        await node._subscribed_install_pass()
        assert len(installs) == 1

    async def test_one_app_that_fails_does_not_cost_the_next(self, make):
        node = make()
        for name in ("Alpha", "Beta"):
            record_id = await _publish(node, name=name)
            node.trust_package_signer(record_id)
            node.subscribe_package(record_id, auto=True)
        first, tried = node._subscriptions.list()[0]["name"], []
        real = node._install_record

        async def one_fails(entry, **options):
            tried.append(entry["name"])
            if entry["name"] == first:
                raise RuntimeError("boom")
            return await real(entry, **options)

        node._install_record = one_fails
        await node._subscribed_install_pass()
        assert sorted(tried) == ["Alpha", "Beta"]
        assert len(node.installed_list()) == 1


class TestPinningFromAnAppsPage:
    async def test_the_key_pinned_is_the_one_that_signed(self, make, tmp_path):
        node = make(release_dir=str(tmp_path))
        record_id = await _publish(node)
        assert node.package_entry(record_id)["trusted"] is False
        pin = node.trust_package_signer(record_id)
        assert pin["key"] == node._identity.dsa_public_key.hex()
        assert pin["name"] == "Sketchpad" and pin["endorsed"] is False
        assert node.package_entry(record_id)["trusted"] is True
        # Kept across a restart, until a person takes it back.
        assert make(release_dir=str(tmp_path)).app_publishers() == [pin]
        assert node.unpin_app_publisher(pin["id"]) is True
        assert node.unpin_app_publisher(pin["id"]) is False
        assert node.package_entry(record_id)["trusted"] is False

    async def test_a_node_that_only_holds_it_cannot_be_pinned(self, make):
        """It is a mirror: anybody can hand over a copy."""
        node = make()
        record_id, _ = _file(node, published=False)
        assert node.package_entry(record_id)["signer"] is None
        with pytest.raises(pkg_dir.PackageDirError, match="did not sign"):
            node.trust_package_signer(record_id)
        assert node.app_publishers() == []

    @pytest.mark.parametrize("ident", ["", None, "zz", "ab" * 20])
    async def test_an_id_that_names_nothing_is_refused(self, make, ident):
        with pytest.raises(pkg_dir.PackageDirError, match="no such package"):
            make().trust_package_signer(ident)


class TestFetching:
    async def test_what_a_page_reads_is_json(self, make):
        node = make()
        record_id = await _publish(node)
        described = await node.package_descriptor(record_id)
        row = json.loads(json.dumps({**node.package_entry(record_id),
                                     "descriptor": described}))
        assert row["descriptor"]["publisher"] == row["signer"]
        assert row["descriptor"]["version"] == row["version"] == "1.0.0"

    async def test_the_archive_holds_the_files_that_were_signed(self, make):
        node = make()
        files = {"main.py": b"print(1)\n", "data/a.txt": b"a"}
        record_id = await _publish(node, files=files, name="Sketch Pad!")
        entry, blob, name = await node.fetch_package(record_id)
        assert entry["id"] == record_id and name == "Sketch-Pad--1.0.0.tar.gz"
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            assert {m.name: tar.extractfile(m).read() for m in tar} == files
        assert blob == pkg_dir.tarball(dict(reversed(files.items())))
        assert await node.fetch_package("ab" * 20) is None

    async def test_installing_offers_it_without_claiming_to_have_signed_it(self, make):
        publisher, reader = make(), make()
        record_id = await _publish(publisher)
        _carry(publisher, reader)
        await reader.install_package(record_id)
        ours, = await reader.packages_of(reader.id, wide=False)
        theirs = reader.package_entry(record_id)
        assert ours["release"] == theirs["release"] and ours["src"] == theirs["src"]
        assert ours["published"] is False

    async def test_a_package_nobody_can_hand_over_says_so(self, make):
        node = make()
        record_id, _ = _file(node)
        node.dht_get = _nothing
        with pytest.raises(pkg_dir.PackageDirError, match="could not be fetched"):
            await node.install_package(record_id)


async def _nothing(*_args):
    return None


class TestADescriptorIsAskedOfWhoeverHoldsIt:
    """Until the sweep replicates it, only the node that signed "I hold this"
    has the descriptor, and the DHT would never ask that one."""

    async def _seen_elsewhere(self, make):
        publisher, reader = make(), make()
        record_id = await _publish(publisher)
        raw = publisher._package_book.records()[0]
        reader._package_book.offer(
            pkg_dir.parse_record(raw, reader._identity.verify), raw)
        return publisher, reader, record_id

    async def test_the_holder_is_asked_before_the_dht(self, make):
        publisher, reader, record_id = await self._seen_elsewhere(make)
        asked = []

        async def at(node_id, key):
            asked.append(node_id)
            return publisher._dht_store.get(key)

        async def dht(key):
            pytest.fail("the DHT was asked although the holder answered")

        reader._dht_find_value_at, reader.dht_get = at, dht
        for _ in range(2):              # kept: the second read costs nothing
            assert (await reader.package_descriptor(record_id))["name"] == "Sketchpad"
        assert asked == [publisher.id]

    async def test_a_holder_handing_back_another_release_is_not_believed(self, make):
        """Signed by the same key, well formed, and not what was named."""
        publisher, reader, record_id = await self._seen_elsewhere(make)
        other = await publisher.publish_signed_app("Sketchpad", "0.9.0", FILES)
        fell_back = []

        async def lying(node_id, key):
            return publisher._dht_store.get(bytes.fromhex(other["release_id"]))

        async def dht(key):
            fell_back.append(key)

        reader._dht_find_value_at, reader.dht_get = lying, dht
        assert await reader.package_descriptor(record_id) is None
        assert fell_back == [_entry(reader, record_id)["release"]]

    async def test_the_holders_asked_are_bounded(self, make):
        publisher, reader, record_id = await self._seen_elsewhere(make)
        for _ in range(_DESCRIPTOR_HOLDERS_ASKED + 2):
            _file(reader, release=_entry(reader, record_id)["release"],
                  published=False)
        asked = []

        async def silent(node_id, key):
            asked.append(node_id)

        reader._dht_find_value_at, reader.dht_get = silent, _nothing
        await reader.package_descriptor(record_id)
        assert len(asked) == _DESCRIPTOR_HOLDERS_ASKED
        assert asked[0] == publisher.id     # the record's own node first


class TestRecordsFromThePeers:
    async def _announce(self, node, raw):
        peer, other = _FakePeer(), _FakePeer()
        other.agreed = frozenset({features.PACKAGES})
        node._peers = [peer, other]
        charged = []
        node._charge_author = lambda *a, **k: charged.append(a)
        await node._handle_pkg_announce(peer, Packet.create(
            PKG_ANNOUNCE, peer.authenticated_id.raw, b"\xff" * 20, raw))
        await settle(node)
        passed_on = [p.payload for p in other.sent if p.type == PKG_ANNOUNCE]
        node._peers = []
        return passed_on, charged

    async def test_an_app_is_kept_and_passed_on(self, make):
        node, raw = make(), _raw(CryptoIdentity())
        assert await self._announce(node, raw) == ([raw], [])
        assert len(node._package_book) == 1
        assert await self._announce(node, raw) == ([], [])      # once

    async def test_an_older_nodes_core_release_is_dropped_and_is_no_offence(self, make):
        node, raw = make(), _raw(CryptoIdentity(), "NMesh", kind=pkg_dir.KIND_CORE)
        assert await self._announce(node, raw) == ([], [])
        assert len(node._package_book) == 0
        # Nor through the answer to a question.
        node._dir_targets = lambda key: _value([NodeID(os.urandom(20))])
        node._pkg_find_at = lambda nid, key: _value(pkg_dir.encode_records([raw]))
        assert await node.search_packages("NMesh") == []

    async def test_one_that_does_not_verify_is_charged(self, make):
        node, raw = make(), bytearray(_raw(CryptoIdentity()))
        raw[-1] ^= 1
        passed_on, charged = await self._announce(node, bytes(raw))
        assert passed_on == [] and len(charged) == 1
        assert len(node._package_book) == 0


async def _value(value):
    return value


class TestTheWatchLoop:
    @pytest.fixture
    async def loop_of(self, make, monkeypatch):
        """A node with its loop running and its two passes counted."""
        monkeypatch.setattr("src.node._APP_WATCH_FIRST", 0.01)
        monkeypatch.setattr("src.node._APP_WATCH_SETTLE", 0.0)

        async def start(*, awake=True, fails=False, **options):
            node = make(**options)
            ran = []

            def recorder(name):
                async def record():
                    ran.append(name)
                    if fails:
                        raise RuntimeError("boom")
                return record

            node._subscription_pass = recorder("look")
            node._subscribed_install_pass = recorder("install")
            node.awake = lambda: awake
            node._running = True
            node._ensure_app_watch()
            return node, ran

        return start

    async def _until(self, condition):
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.005)

    async def test_it_looks_then_installs_and_a_failure_does_not_end_it(self, loop_of):
        node, ran = await loop_of(fails=True)
        await self._until(lambda: len(ran) == 2)
        node._update_check_seconds = 0.01
        node._app_watch_wake.set()
        await self._until(lambda: len(ran) >= 7)
        # The wake installs only: it is not a reason to go and look again.
        assert ran[:5] == ["look", "install", "install", "look", "install"]

    async def test_a_wake_before_the_first_look_looks(self, loop_of, monkeypatch):
        monkeypatch.setattr("src.node._APP_WATCH_FIRST", 60.0)
        node, ran = await loop_of()
        node._app_watch_wake.set()
        await self._until(lambda: len(ran) == 2)
        assert ran == ["look", "install"]

    async def test_never_means_it_does_not_look(self, loop_of):
        _, ran = await loop_of(update_check_minutes=0)
        await self._until(lambda: ran)
        assert ran == ["install"]

    async def test_with_nobody_here_only_a_wake_runs_it(self, loop_of):
        node, ran = await loop_of(awake=False, update_when_active=True)
        node._update_check_seconds, asked = 0.01, []

        def nobody():
            """Asked at each sweep; at the third, something wakes the loop."""
            asked.append(list(ran))
            if len(asked) == 3:
                node._app_watch_wake.set()
            return False

        node.awake = nobody
        await self._until(lambda: len(ran) == 2)
        assert ran == ["look", "install"] and asked[:3] == [[], [], []]

    async def test_a_new_interval_is_followed_at_once(self, make):
        node = make()
        assert node.set_update_policy(check_minutes=7, when_active=True) == {
            "check_minutes": 7, "when_active": True}
        assert node._app_watch_wake.is_set()
        assert node.set_update_policy(check_minutes=-3) == {
            "check_minutes": 0, "when_active": True}

    async def test_watching_an_app_wakes_it(self, make):
        node = make()
        record_id = await _publish(node)
        assert not node._app_watch_wake.is_set()
        node.subscribe_package(record_id)
        assert node._app_watch_wake.is_set()


class TestARecordAndWhatItPointsAt:
    async def test_two_versions_in_one_second_are_no_contradiction(self, make):
        node = make()
        await _publish(node)
        record_id = await _publish(node, "1.0.1", {"main.py": b"new\n"})
        entry = _entry(node, record_id)
        assert entry["version"] == "1.0.1" and not entry["contradicted"]

    async def test_installing_ones_own_app_leaves_it_signed(self, make):
        node = make()
        record_id = await _publish(node)
        await node.install_package(record_id)
        assert _entry(node, record_id)["published"] is True

    async def test_a_person_gets_the_release_they_were_shown(self, make):
        node = make()
        record_id = await _publish(node)
        shown = _entry(node, record_id)["release"]
        await node.publish_store_app("Sketchpad", "2.0.0", {"main.py": b"new\n"},
                                     NOW + LATER)
        with pytest.raises(pkg_dir.PackageDirError, match="meanwhile"):
            await node.install_package(record_id, shown)
        now = _entry(node, record_id)["release"]
        assert (await node.install_package(record_id, now))["version"] == "2.0.0"

    @pytest.mark.parametrize("said", [
        {"name": "Sketchpads"}, {"version": "3.0.0"}, {}], ids=["name", "version", "key"])
    async def test_one_that_says_something_else_is_not_followed(self, make, said):
        """Another key's release claimed as one's own, or under other words."""
        node = make()
        release = _entry(node, await _publish(node))["release"]
        author = node._identity if said else CryptoIdentity()
        raw = _raw(author, release=release, ts=NOW + LATER, **said)
        record = pkg_dir.parse_record(raw, node._identity.verify)
        node._package_book.offer(record, raw)
        with pytest.raises(pkg_dir.PackageDirError, match="fetched"):
            await node.install_package(pkg_dir.entry_key(record).hex())

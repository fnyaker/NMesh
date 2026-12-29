"""
What an unattended update may do, and when it has to stop.

Nobody is watching a machine that updates itself: it must not install the same
bad version for ever, must not be stopped by a key anybody can make, must not
take one party for two, and must take the latest version rather than whichever
arrived last.
"""
import asyncio
import json
import os
import subprocess
import time

import pytest

import src.node as node_module
from src import boot_guard as guard
from src import core_release as cr
from src import pkg_dir, updater
from src.crypto import CryptoIdentity
from tests.test_boot_guard import ROOT
from tests.test_node_launcher import launcher  # noqa: F401 — a fixture
from tests.test_release_mesh import _FakePeer, _node, _tree


def _verify(message, signature, public_key):
    return signature == b"signed by " + public_key


def _release(key: bytes, version, sha=None, ts=1000, notes=""):
    return cr.build_release((sha or f"{version}").encode(), version, key,
                            lambda _message: b"signed by " + key, ts, notes)


def _offer(book, key, version, trusted=True, **kwargs):
    return book.offer(_release(key, version, **kwargs), _verify,
                      lambda _key: trusted)


def _versions(book):
    return [cr.parse_release(raw, _verify)["version"] for raw in book.releases()]


class TestOneSignatureOneDescriptor:
    """A release is named by the hash of its descriptor, so what a relay can
    change without breaking the signature is a supply of new names."""

    def test_the_signed_form_and_nothing_else(self):
        raw = _release(b"key", "1.0.0")
        assert cr.parse_release(raw, _verify)["version"] == "1.0.0"
        doc = json.loads(raw)
        for changed in (
                {**doc, "extra": 1},
                {**doc, "sig": doc["sig"].upper()},
                {**doc, "sig": doc["sig"][:2] + " " + doc["sig"][2:]}):
            with pytest.raises(cr.ReleaseError, match="signed form"):
                cr.parse_release(json.dumps(changed, sort_keys=True).encode(),
                                 _verify)
        for respelled in (raw + b" ", json.dumps(doc, indent=1).encode(),
                          raw.replace(b'{', b'{"v": 2, ', 1)):
            with pytest.raises(cr.ReleaseError, match="signed form"):
                cr.parse_release(respelled, _verify)


class TestTheBookKeepsWhatMatters:
    def test_a_long_history_does_not_keep_the_next_version_out(self):
        book = cr.ReleaseBook()
        for patch in range(cr.MAX_CATALOG + 10):
            assert _offer(book, b"key", f"0.4.{patch}") == "new"
        assert _versions(book)[0] == f"0.4.{cr.MAX_CATALOG + 9}"
        assert len(book) == cr.MAX_PER_PUBLISHER
        # And its past does not come back round to push anything out.
        assert _offer(book, b"key", "0.4.1") is None

    def test_a_book_full_of_accepted_keys_still_takes_a_newer_one(self):
        book = cr.ReleaseBook(max_entries=3)
        for index in range(3):
            _offer(book, b"key%d" % index, f"1.0.{index}")
        assert _offer(book, b"other", "0.9.0") is None
        assert _offer(book, b"other", "2.0.0") == "new"
        assert _versions(book) == ["2.0.0", "1.0.2", "1.0.1"]

    def test_the_latest_is_sent_first_and_strangers_last(self):
        book = cr.ReleaseBook()
        for version in ("0.4.9", "0.4.10", "0.4.10-rc1", "junk", "0.4.2"):
            _offer(book, b"key", version)
        _offer(book, b"stranger", "9.0.0", trusted=False)
        assert _versions(book) == ["0.4.10", "0.4.10-rc1", "0.4.9", "0.4.2",
                                   "junk", "9.0.0"]

    async def test_a_newcomer_is_sent_the_latest_first(self):
        node, peer = _node(), _FakePeer()
        node._identity.verify = _verify
        try:
            for patch in range(5):
                node._releases.offer(_release(b"key", f"0.4.{patch}"), _verify)
            await node._sync_releases_to(peer)
            first = cr.parse_release(peer.sent[0].payload[1:], _verify)
            assert first["version"] == "0.4.4" and len(peer.sent) == 5
        finally:
            await node.stop()


class TestTheJournal:
    BAD = "ab" * 20

    def test_a_version_that_runs_has_not_worked_yet(self, tmp_path):
        """Install, start, crash, roll back, install again: five cycles out of
        five before, because the attempt was forgotten at the start."""
        path = str(tmp_path / "journal.json")
        installs = 0
        for _cycle in range(5):
            old = cr.AutoInstallJournal(path)          # the old version runs
            if old.exhausted(self.BAD, "2.0.0"):
                continue
            old.record(self.BAD, "2.0.0")
            installs += 1
            cr.AutoInstallJournal(path).settle("2.0.0", on_trial=True)  # crashes
            back = cr.AutoInstallJournal(path)
            back.settle("1.0.0")
            back.abandon("2.0.0")
        assert installs == 1

    def test_once_proved_it_is_forgotten(self, tmp_path):
        path = str(tmp_path / "journal.json")
        journal = cr.AutoInstallJournal(path)
        journal.record(self.BAD, "2.0.0")
        journal.settle("2.0.0", on_trial=True)
        assert cr.AutoInstallJournal(path).attempts(self.BAD) == 1
        journal.settle("2.0.0")
        assert len(cr.AutoInstallJournal(path)) == 0

    def test_what_failed_by_hand_is_not_installed_unattended(self, tmp_path):
        path = str(tmp_path / "journal.json")
        assert cr.AutoInstallJournal(path).abandon("2.0.0") == 1
        journal = cr.AutoInstallJournal(path)
        # Whoever packaged it: another build of that version is the same news.
        assert journal.exhausted("cd" * 20, "2.0.0")
        assert not journal.exhausted("cd" * 20, "2.0.1")
        journal.forget("cd" * 20, "2.0.0")
        assert not journal.exhausted("cd" * 20, "2.0.0")

    def test_a_power_cut_costs_one_attempt(self):
        journal = cr.AutoInstallJournal()
        journal.interrupted("2.0.0")
        assert not journal.exhausted(self.BAD, "2.0.0")
        for _ in range(cr.MAX_AUTO_ATTEMPTS):
            journal.interrupted("2.0.0")
        assert journal.exhausted(self.BAD, "2.0.0")

    async def test_the_node_tells_the_two_apart(self, tmp_path):
        note = {"version": "2.0.0", "previous": "1.0.0", "restored": True}
        cut, bad = _node(str(tmp_path / "a")), _node(str(tmp_path / "b"))
        try:
            cut.note_rollback({**note, "interrupted": True})
            bad.note_rollback(note)
            assert not cut._auto_journal.exhausted(self.BAD, "2.0.0")
            cut.note_rollback({**note, "interrupted": True})
            assert cut._auto_journal.exhausted(self.BAD, "2.0.0")
            assert bad._auto_journal.exhausted(self.BAD, "2.0.0")
        finally:
            await cut.stop(); await bad.stop()

    async def test_a_node_starting_on_trial_keeps_the_entry(self, tmp_path,
                                                            monkeypatch):
        running = updater.__version__
        cr.AutoInstallJournal(str(tmp_path / "autoinstall.json")).record(
            self.BAD, running)
        monkeypatch.setattr(updater, "pending_version", lambda *_a: running)
        node = _node(str(tmp_path))
        try:
            assert node._auto_journal.attempts(self.BAD) == 1
            node.note_trial_passed()
            assert node._auto_journal.attempts(self.BAD) == 0
            assert node._release_wake.is_set()
        finally:
            await node.stop()


async def _ready(tmp_path, monkeypatch, versions=("9.9.9",), *, auto=True):
    """A node offered these versions by one publisher, and what it installed."""
    publisher, node = _node(), _node()
    for index, version in enumerate(versions):
        info = await publisher.publish_release(
            _tree(str(tmp_path / f"tree{index}"), version),
            ts=int(time.time()) + index)
        node._releases.offer(
            publisher._releases.get(info["release"])["release"],
            node._identity.verify, node._trusts_publisher)
        release = publisher._releases.get(info["release"])
        node._dht_store.put(release["key"], release["release"])
    node._packages = publisher._packages
    node.trust_publisher(publisher._identity.dsa_public_key.hex(), "them",
                         auto=auto)
    for raw in publisher._package_records.values():
        node._package_book.offer(
            pkg_dir.parse_record(raw, node._identity.verify), raw)
    installed = []

    async def apply_files(files, version, **kwargs):
        installed.append((version, kwargs["needs_link"]))
        return {"applied": version, "restart_required": True}
    monkeypatch.setattr(updater, "apply_files", apply_files)
    node.set_restart_hook(lambda: True)
    return publisher, node, installed


def _entry(node, version="9.9.9"):
    return next(node._releases.get(row["key"]) for row in node._releases.list()
                if row["version"] == version)


class TestWhoMayStopAnUpdate:
    async def test_a_key_made_for_the_occasion_may_not(self, tmp_path,
                                                       monkeypatch):
        publisher, node, installed = await _ready(tmp_path, monkeypatch)
        liar = CryptoIdentity()
        try:
            blob = cr.build_release(b"something else", "9.9.9",
                                    liar.dsa_public_key, liar.sign)
            node._releases.offer(blob, node._identity.verify,
                                 node._trusts_publisher)
            assert node.may_auto_install(_entry(node))[0] is True
            # A reader is still told; and a key the operator chose does stop it.
            assert any(row["disputed"] for row in
                       node.release_overview()["releases"])
            node.trust_publisher(liar.dsa_public_key.hex(), "a friend", code=False)
            entry = next(e for e in map(node._releases.get, (
                r["key"] for r in node._releases.list()))
                if e["publisher"] != liar.dsa_public_key)
            assert node.may_auto_install(entry)[0] is False
            assert installed == []
        finally:
            await publisher.stop(); await node.stop()


class TestOneUpdateAtATime:
    async def test_nothing_follows_an_update_that_has_not_proved_itself(
            self, tmp_path, monkeypatch):
        publisher, node, installed = await _ready(tmp_path, monkeypatch)
        node.subscribe_package(node.find_packages("nmesh")[0]["id"], auto=True)
        try:
            monkeypatch.setattr(updater, "pending_version", lambda *_a: "9.9.10")
            assert await node._release_pass() is None
            await node._subscribed_install_pass()
            with pytest.raises(cr.ReleaseError, match="not proved itself"):
                await node.install_release_entry(_entry(node), unattended=True)
            assert installed == []
            assert not node._release_tried          # not a failure of the release
            # A person pressing the button is never held up by it.
            await node.install_release_entry(_entry(node))
            assert installed == [("9.9.9", False)]
        finally:
            await publisher.stop(); await node.stop()

    async def test_only_an_unattended_one_from_a_linked_node_needs_a_link(
            self, tmp_path, monkeypatch):
        publisher, node, installed = await _ready(tmp_path, monkeypatch)
        try:
            await node.install_release_entry(_entry(node), unattended=True)
            monkeypatch.setattr(node, "linked", lambda: True)
            await node.install_release_entry(_entry(node), unattended=True)
            await node.install_release_entry(_entry(node))
            assert [needs for _version, needs in installed] == [False, True, False]
        finally:
            await publisher.stop(); await node.stop()


    async def test_a_version_given_up_on_stays_so_for_a_subscription(
            self, tmp_path, monkeypatch):
        publisher, node, installed = await _ready(tmp_path, monkeypatch)
        node.subscribe_package(node.find_packages("nmesh")[0]["id"], auto=True)
        try:
            node._auto_journal.abandon("9.9.9")
            await node._subscribed_install_pass()
            assert installed == []
            node._auto_journal.forget("", "9.9.9")
            await node._subscribed_install_pass()
            assert [version for version, _ in installed] == ["9.9.9"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_going_back_restarts_the_node(self):
        node, restarts = _node(), []
        node.set_restart_hook(lambda: restarts.append(1) or True)
        try:
            node.leave_for_the_previous_version()
            assert restarts == [1]
        finally:
            await node.stop()


class TestTheAgreementAsked:
    """A subscription asking for two keys means two, whichever way the release
    came, and over code that was read rather than described."""

    def _second_party(self, node, entry, src):
        """Another chosen key vouching for some source, under its own release."""
        friend = CryptoIdentity()
        node.trust_publisher(friend.dsa_public_key.hex(), "friend",
                             endorsed=True, code=False)
        raw = pkg_dir.build_record(
            pkg_dir.KIND_CORE, "NMesh", entry["version"], b"\x07" * 20, src,
            friend.dsa_public_key, friend.sign,
            signer_pub=friend.dsa_public_key, signer_sign=friend.sign)
        node._package_book.offer(
            pkg_dir.parse_record(raw, node._identity.verify), raw)

    async def _quorum_of_two(self, tmp_path, monkeypatch):
        publisher, node, installed = await _ready(tmp_path, monkeypatch)
        record_id = node.find_packages("nmesh")[0]["id"]
        node.subscribe_package(record_id, auto=True, quorum=2)
        return publisher, node, installed, node._package_book.entry(
            bytes.fromhex(record_id))

    async def test_gossip_does_not_walk_around_it(self, tmp_path, monkeypatch):
        publisher, node, installed, _record = await self._quorum_of_two(
            tmp_path, monkeypatch)
        try:
            assert node.may_auto_install(_entry(node))[0] is False
            assert await node._release_pass() is None
            with pytest.raises(cr.ReleaseError, match="not enough"):
                await node.install_release_entry(_entry(node), unattended=True)
            assert installed == []
        finally:
            await publisher.stop(); await node.stop()

    async def test_two_parties_over_the_same_source_are_enough(self, tmp_path,
                                                               monkeypatch):
        publisher, node, installed, record = await self._quorum_of_two(
            tmp_path, monkeypatch)
        try:
            self._second_party(node, _entry(node), record["src"])
            assert await node._release_pass() == "9.9.9"
            assert [version for version, _ in installed] == ["9.9.9"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_two_signatures_over_the_same_bytes_are_enough(
            self, tmp_path, monkeypatch):
        publisher, node, installed, _record = await self._quorum_of_two(
            tmp_path, monkeypatch)
        friend, entry = CryptoIdentity(), _entry(node)
        try:
            package = publisher._packages.get(entry["release_id"].hex())
            node._releases.offer(
                cr.build_release(package, "9.9.9", friend.dsa_public_key,
                                 friend.sign),
                node._identity.verify, node._trusts_publisher)
            assert await node._release_pass() is None      # nobody chose them
            node.trust_publisher(friend.dsa_public_key.hex(), "friend",
                                 endorsed=True, code=False)
            assert await node._release_pass() == "9.9.9"
        finally:
            await publisher.stop(); await node.stop()

    async def test_only_the_releases_own_signer_says_what_is_in_it(
            self, tmp_path, monkeypatch):
        """Two chosen keys agree on some source and one of them files a record
        pointing at a third party's release: that release gains nothing."""
        publisher, node, installed, _record = await self._quorum_of_two(
            tmp_path, monkeypatch)
        entry = _entry(node)
        try:
            for release in (entry["key"], b"\x07" * 20):
                key = CryptoIdentity()
                node.trust_publisher(key.dsa_public_key.hex(), "chosen",
                                     endorsed=True, code=False)
                raw = pkg_dir.build_record(
                    pkg_dir.KIND_CORE, "NMesh", "9.9.9", release, b"\x42" * 32,
                    key.dsa_public_key, key.sign,
                    signer_pub=key.dsa_public_key, signer_sign=key.sign)
                node._package_book.offer(
                    pkg_dir.parse_record(raw, node._identity.verify), raw)
            assert node.may_auto_install(entry)[0] is False
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_digest_borrowed_from_somebody_else_is_not_agreement(
            self, tmp_path, monkeypatch):
        """One chosen key signs its own code and *says* it is the code the
        other one vouched for. The bytes decide."""
        publisher, node, installed, _record = await self._quorum_of_two(
            tmp_path, monkeypatch)
        try:
            entry, honest = _entry(node), b"\x42" * 32
            mine = publisher._identity
            raw = pkg_dir.build_record(
                pkg_dir.KIND_CORE, "NMesh", "9.9.9", entry["key"], honest,
                mine.dsa_public_key, mine.sign, ts=int(time.time()) + 60,
                signer_pub=mine.dsa_public_key, signer_sign=mine.sign)
            node._package_book.offer(
                pkg_dir.parse_record(raw, node._identity.verify), raw)
            self._second_party(node, entry, honest)
            assert node.may_auto_install(entry)[0] is True     # as claimed
            assert await node._release_pass() is None          # as read
            node._release_tried.clear()
            await node._subscribed_install_pass()
            assert installed == []
        finally:
            await publisher.stop(); await node.stop()

    async def test_nor_for_an_app(self):
        node = _node()
        try:
            await node.publish_store_app("Sketchpad", "1.0.0",
                                         {"main.py": b"print(1)\n"})
            row = node.find_packages("sketch")[0]
            node.trust_package_signer(row["id"])
            node.subscribe_package(row["id"], auto=True, quorum=2)
            record, honest = (node._package_book.entry(bytes.fromhex(row["id"])),
                              b"\x42" * 32)
            real = record["src"]
            for src, expected in ((honest, []), (real, ["Sketchpad"])):
                node.sign_package_record(
                    pkg_dir.KIND_APP, "Sketchpad", "1.0.0", record["release"],
                    src, signer=node._identity, ts=int(time.time()) + 60
                    + len(expected))
                friend = CryptoIdentity()
                node.trust_publisher(friend.dsa_public_key.hex(), "friend",
                                     endorsed=True, code=False)
                raw = pkg_dir.build_record(
                    pkg_dir.KIND_APP, "Sketchpad", "1.0.0", b"\x07" * 20, src,
                    friend.dsa_public_key, friend.sign, ts=int(time.time()) - 60,
                    signer_pub=friend.dsa_public_key, signer_sign=friend.sign)
                node._package_book.offer(
                    pkg_dir.parse_record(raw, node._identity.verify), raw)
                best = node._best_for_subscription(node._subscriptions.list()[0])
                assert node._package_agreement(best) == (2, 2)
                await node._subscribed_install_pass()
                assert [app["name"] for app in node.installed_list()] == expected
        finally:
            await node.stop()

    async def test_free_names_do_not_hide_the_real_package(self):
        node = _node()
        try:
            await node.publish_store_app("Sketchpad", "1.0.0",
                                         {"main.py": b"print(1)\n"})
            row = node.find_packages("sketch")[0]
            node.trust_package_signer(row["id"])
            node.subscribe_package(row["id"])
            real = node._package_book.entry(bytes.fromhex(row["id"]))
            crowd = {bytes([n, 1]): {**real, "signer": b"nobody" + bytes([n]),
                                     "node_id": bytes([n]) * 20}
                     for n in range(70)}
            node._package_book._entries = {**crowd, **node._package_book._entries}
            subscription = node._subscriptions.list()[0]
            best = node._best_for_subscription(subscription)
            assert best["signer"] == real["signer"]
            # Same name, other kind; same kind, other name: other packages.
            newer = {**real, "ts": real["ts"] + 60}
            node._package_book._entries = {
                b"1": {**newer, "kind": pkg_dir.KIND_CORE},
                b"2": {**newer, "folded": "sketchpads"}, b"3": real}
            assert node._best_for_subscription(subscription) == real
        finally:
            await node.stop()


class TestDownloading:
    async def _pull(self, node, monkeypatch, answer, size):
        asked = []

        async def slice_(source, release_id, offset):
            asked.append(offset)
            return answer(offset)
        monkeypatch.setattr(node, "_pull_slice", slice_)
        return await node._pull_package(None, {"release_id": b"x", "size": size}), asked

    async def test_a_source_that_answers_a_byte_at_a_time_is_dropped(
            self, monkeypatch):
        node, step = _node(), node_module._RELEASE_SLICE
        try:
            blob = os.urandom(step * 2 + 5)
            honest = lambda offset: blob[offset:offset + step]   # noqa: E731
            assert (await self._pull(node, monkeypatch, honest, len(blob)))[0] == blob
            for bad in (lambda o: blob[o:o + 1], lambda o: blob[o:o + step - 1],
                        lambda o: blob[o:o + step] + b"!", lambda o: None):
                assert await self._pull(node, monkeypatch, bad,
                                        len(blob)) == (None, [0])
        finally:
            await node.stop()

    async def test_the_whole_download_has_an_end(self, tmp_path, monkeypatch):
        publisher, node, _installed = await _ready(tmp_path, monkeypatch)
        node._packages = cr.ReleaseStore()
        try:
            tried = []

            async def forever(source, entry):
                tried.append(source)
                await asyncio.sleep(3600)

            async def sources(entry):
                return ["one", "two"]
            monkeypatch.setattr(node, "_pull_package", forever)
            monkeypatch.setattr(node, "_release_sources_for", sources)
            monkeypatch.setattr(node_module, "_RELEASE_FETCH_TIMEOUT", 0.05)
            assert await asyncio.wait_for(
                node.fetch_release_entry(_entry(node)), 5) is None
            assert tried == ["one"]
        finally:
            await publisher.stop(); await node.stop()


class TestTheLoopSleeps:
    async def test_a_failure_nobody_wants_any_more_wakes_nothing(
            self, tmp_path, monkeypatch):
        publisher, node, _installed = await _ready(tmp_path, monkeypatch)
        rid = _entry(node)["release_id"]
        try:
            node._release_tried[rid] = (1, time.monotonic() - 1)
            assert node._release_retry_delay() >= 59       # its turn will come
            node.set_publisher_auto(
                cr.publisher_id(publisher._identity.dsa_public_key).hex(), False)
            assert node._release_retry_delay() is None
            assert rid not in node._release_tried
        finally:
            await publisher.stop(); await node.stop()


class TestGettingBackOnTheMesh:
    """`needs_link`: up is not enough for a node that updated itself."""

    class _Node:
        def __init__(self):
            self.on_the_mesh, self.said = False, []

        def linked(self):
            return self.on_the_mesh

        def note_trial_passed(self):
            self.said.append("passed")

        def leave_for_the_previous_version(self):
            self.said.append("left")

    async def _run(self, launcher, tmp_path, monkeypatch, *,  # noqa: F811
                   needs_link, linked_after=None):
        module = launcher._boot_guard()
        for name, value in (("HEALTHY_AFTER", 0.02), ("LINK_AGAIN", 0.02),
                            ("LINK_WITHIN", 0.2)):
            monkeypatch.setattr(module, name, value)
        monkeypatch.setattr(launcher, "ROOT", str(tmp_path))
        guard.start_trial(str(tmp_path), "2.0.0", "1.0.0", needs_link=needs_link)
        guard.begin(str(tmp_path))
        node = self._Node()
        launcher._settle_the_trial(node)
        if linked_after is not None:
            await asyncio.sleep(linked_after)
            assert node.said == []
            node.on_the_mesh = True
        for _ in range(100):
            if node.said:
                break
            await asyncio.sleep(0.02)
        return node.said, guard.trial(str(tmp_path))

    async def test_by_hand_staying_up_is_enough(self, launcher, tmp_path,  # noqa: F811
                                                monkeypatch):
        assert await self._run(launcher, tmp_path, monkeypatch,
                               needs_link=False) == (["passed"], None)

    async def test_a_link_found_late_is_a_link(self, launcher, tmp_path,  # noqa: F811
                                               monkeypatch):
        assert await self._run(launcher, tmp_path, monkeypatch, needs_link=True,
                               linked_after=0.1) == (["passed"], None)

    async def test_none_at_all_goes_back(self, launcher, tmp_path, monkeypatch):  # noqa: F811
        said, trial = await self._run(launcher, tmp_path, monkeypatch,
                                      needs_link=True)
        assert said == ["left"] and trial["boots"] > guard.MAX_TRIAL_BOOTS
        assert "mesh" in trial["reason"]


def test_start_sh_goes_back_when_src_went_with_the_installation(tmp_path):
    """The guard lives in what the swap moves; its copy does not."""
    root = tmp_path / "install"
    (root / "src").mkdir(parents=True)
    (root / "src" / "mark").write_text("old")
    for name in ("start.sh",):
        with open(os.path.join(ROOT, name)) as source:
            (root / name).write_text(source.read())
    guard.start_swap(str(root), "2.0.0", "1.0.0")
    (root / guard.BACKUP_DIR).mkdir()
    os.replace(root / "src", root / guard.BACKUP_DIR / "src")
    # The restored script is replaced by one that only says it was run.
    (root / guard.BACKUP_DIR / "start.sh").write_text("echo went back\n")
    result = subprocess.run(["bash", str(root / "start.sh")], timeout=60,
                            capture_output=True, text=True, cwd=root)
    assert result.stdout.splitlines()[-1] == "went back"
    assert (root / "src" / "mark").read_text() == "old"

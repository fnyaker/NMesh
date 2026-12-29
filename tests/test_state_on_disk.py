"""
What a disk can do to a node's state, and what the node may do about it.

A short write, a passing read error, a damaged file, a clock years ahead: none
of them may cost an identity, a membership, an app's data or a setting. Every
class here starts from good data on disk and asks whether it is still there.
"""
import errno
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from src import app_perms, app_storage, config, faults, safe_file, session_store
from src import state_file
from src.app_catalog import InstalledApps
from src.app_registry import AppRegistry
from src.app_storage import AppStorage
from src.cert_store import CertStore
from src.control.modules import settings
from src.crypto import CryptoError, CryptoIdentity, SessionKey
from src.node_id import NodeID
from src.publisher_key import KeyStore, PublisherKeyError
from src.session_store import SessionStore
from src.subscriptions import Subscriptions

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DAY = 86400
A = b"\x01" * 8


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(state_file, "READ_PAUSE", 0)


class Disk:
    """Make one file unreadable, or every write short, and put it back."""

    def __init__(self, monkeypatch):
        self._patch = monkeypatch
        self._broken: set[str] = set()
        real_open = open

        def guarded(path, *args, **kwargs):
            mode = args[0] if args else kwargs.get("mode", "r")
            if "r" in mode and str(path) in self._broken:
                raise OSError(errno.EMFILE, "Too many open files")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr("builtins.open", guarded)

    def breaks(self, path):
        self._broken.add(str(path))

    def heals(self):
        self._broken.clear()

    def fills_up(self):
        """Half of what is asked, then nothing: a disk running out of room."""
        real, given = os.write, []

        def short(descriptor, data):
            if given:
                raise OSError(errno.ENOSPC, "No space left on device")
            given.append(1)
            return real(descriptor, bytes(data)[:len(data) // 2])

        self._patch.setattr(os, "write", short)

    def is_freed(self, real=os.write):
        self._patch.setattr(os, "write", real)


@pytest.fixture
def disk(monkeypatch):
    return Disk(monkeypatch)


def _kept(path):
    """Copies of ``path`` set aside as damaged."""
    directory, name = os.path.split(str(path))
    return [entry for entry in os.listdir(directory)
            if entry.startswith(name + ".damaged-")]


# ---------------------------------------------------------------------------
class TestStateFile:
    def test_a_passing_error_is_asked_again(self, tmp_path, monkeypatch):
        path = tmp_path / "state"
        path.write_bytes(b"data")
        real, failures = safe_file.read, [OSError(errno.EIO, "once")]
        monkeypatch.setattr(safe_file, "read", lambda *a: (
            real(*a) if not failures else (_ for _ in ()).throw(failures.pop())))
        file = state_file.StateFile(str(path), 100)
        assert file.read() == b"data" and not file.blocked

    def test_an_unreadable_file_is_not_written_over_until_it_reads(
            self, tmp_path, disk):
        path = tmp_path / "state"
        path.write_bytes(b"data")
        file = state_file.StateFile(str(path), 100)
        disk.breaks(path)
        with pytest.raises(OSError):
            file.read()
        disk.heals()
        with pytest.raises(OSError):
            file.write(b"new")
        assert path.read_bytes() == b"data"
        assert file.read() == b"data"
        file.write(b"new")
        assert path.read_bytes() == b"new"

    def test_damage_that_cannot_be_moved_is_not_written_over(
            self, tmp_path, monkeypatch):
        path = tmp_path / "state"
        path.write_bytes(b"damaged")
        monkeypatch.setattr(safe_file, "set_aside", lambda _path: None)
        file = state_file.StateFile(str(path), 100)
        file.set_aside("test")
        with pytest.raises(OSError):
            file.write(b"new")
        assert path.read_bytes() == b"damaged"

    def test_nothing_is_written_that_could_not_be_read_back(self, tmp_path):
        path = tmp_path / "state"
        file = state_file.StateFile(str(path), 10)
        file.write(b"x" * 10)
        with pytest.raises(OSError):
            file.write(b"y" * 11)
        assert path.read_bytes() == b"x" * 10

    @pytest.mark.parametrize("content", [
        b"", b"{", b"[]", b"5", b"\x00" * 50, b"\xff\xfe", b"[" * 90_000])
    def test_json_that_is_not_an_object_is_set_aside_with_a_word(
            self, tmp_path, monkeypatch, content):
        said = []
        monkeypatch.setattr(faults, "note", lambda where, exc: said.append(str(exc)))
        path = tmp_path / "state"
        path.write_bytes(content)
        assert state_file.StateFile(str(path), 1 << 20).read_json() is None
        assert len(_kept(path)) == 1 and not path.exists()
        assert len(said) == 1 and "damaged" in said[0]


# ---------------------------------------------------------------------------
class TestAppDrawer:
    def _with_contacts(self, tmp_path):
        identity = CryptoIdentity()
        assert AppStorage(str(tmp_path), identity).put(A, "contacts", b"everyone")
        return identity, tmp_path / (A.hex() + ".drawer")

    def test_a_passing_read_error_does_not_cost_the_drawer(self, tmp_path, disk):
        identity, path = self._with_contacts(tmp_path)
        store = AppStorage(str(tmp_path), identity)
        disk.breaks(path)
        assert store.put(A, "new", b"1") is False
        assert store.delete(A, "contacts") is False
        disk.heals()
        assert store.put(A, "new", b"1") is True       # it recovers by itself
        again = AppStorage(str(tmp_path), identity)
        assert again.get(A, "contacts") == b"everyone" and again.get(A, "new") == b"1"

    def test_unreadable_is_not_answered_as_absent(self, tmp_path, disk):
        identity, path = self._with_contacts(tmp_path)
        store = AppStorage(str(tmp_path), identity)
        disk.breaks(path)
        with pytest.raises(OSError):
            store.get(A, "contacts")
        with pytest.raises(OSError):
            store.list_keys(A)

    def test_an_app_that_took_it_for_absent_cannot_write_its_fresh_start(
            self, tmp_path, disk):
        """Every built-in app catches the error and starts empty, then saves."""
        identity, path = self._with_contacts(tmp_path)
        store = AppStorage(str(tmp_path), identity)
        disk.breaks(path)
        with pytest.raises(OSError):
            store.get(A, "contacts")
        disk.heals()
        assert store.put(A, "contacts", b"nobody") is False
        assert store.delete(A, "contacts") is False
        assert AppStorage(str(tmp_path), identity).get(A, "contacts") == b"everyone"
        # Asked again and answered, it knows what it is replacing.
        assert store.get(A, "contacts") == b"everyone"
        assert store.put(A, "contacts", b"nobody") is True

    def test_a_full_disk_refuses_the_write_and_keeps_the_drawer(
            self, tmp_path, disk):
        identity, _path = self._with_contacts(tmp_path)
        store = AppStorage(str(tmp_path), identity)
        assert store.get(A, "contacts") == b"everyone"
        disk.fills_up()
        assert store.put(A, "big", b"x" * 1000) is False
        disk.is_freed()
        assert store.get(A, "big") is None      # memory claims what disk holds
        assert AppStorage(str(tmp_path), identity).get(A, "contacts") == b"everyone"

    def test_a_damaged_drawer_is_kept_aside(self, tmp_path):
        identity, path = self._with_contacts(tmp_path)
        damaged = path.read_bytes()[:-1]
        path.write_bytes(damaged)
        store = AppStorage(str(tmp_path), identity)
        assert store.get(A, "contacts") is None
        assert store.put(A, "contacts", b"new") is True
        (kept,) = _kept(path)
        assert (tmp_path / kept).read_bytes() == damaged

    def test_a_drawer_too_large_to_read_back_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr(app_storage, "_MAX_FILE", 4096)
        identity, _path = self._with_contacts(tmp_path)
        store = AppStorage(str(tmp_path), identity)
        assert store.put(A, "big", os.urandom(4000)) is False
        assert AppStorage(str(tmp_path), identity).get(A, "contacts") == b"everyone"


# ---------------------------------------------------------------------------
class TestIdentity:
    def test_it_is_on_the_platter_before_it_takes_the_name(
            self, tmp_path, monkeypatch):
        steps = []
        real_sync, real_replace = os.fsync, os.replace
        monkeypatch.setattr(os, "fsync",
                            lambda fd: (steps.append("sync"), real_sync(fd))[1])
        monkeypatch.setattr(os, "replace",
                            lambda *a: (steps.append("rename"), real_replace(*a))[1])
        CryptoIdentity().save(str(tmp_path / "node.key"))
        assert steps[:2] == ["sync", "rename"]

    @pytest.mark.parametrize("damage", [
        lambda data: b"", lambda data: data[:3], lambda data: data[:-1],
        lambda data: b"\x00" * len(data)])
    def test_a_damaged_file_is_refused_and_left_alone(self, tmp_path, damage):
        path = tmp_path / "node.key"
        CryptoIdentity().save(str(path))
        path.write_bytes(damage(path.read_bytes()))
        before = path.read_bytes()
        with pytest.raises(CryptoError, match="node.key"):
            CryptoIdentity.load(str(path))
        assert path.read_bytes() == before

    def test_unreadable_is_not_missing(self, tmp_path, disk):
        path = tmp_path / "node.key"
        CryptoIdentity().save(str(path))
        disk.breaks(path)
        with pytest.raises(CryptoError, match="cannot be read"):
            CryptoIdentity.load(str(path))

    def test_a_directory_we_may_not_enter_is_not_a_missing_file(
            self, tmp_path, monkeypatch):
        """``os.path.exists`` says False there, and a new identity followed."""
        path = str(tmp_path / "node.key")
        CryptoIdentity().save(path)

        def refused(*_args, **_kwargs):
            raise PermissionError(errno.EACCES, "Permission denied")

        monkeypatch.setattr(os, "stat", refused)
        monkeypatch.setattr("builtins.open", refused)
        with pytest.raises(CryptoError, match="cannot be read"):
            CryptoIdentity.load(path)

    def test_a_link_to_a_disk_that_is_not_there_is_not_a_missing_file(self, tmp_path):
        path = tmp_path / "node.key"
        path.symlink_to(tmp_path / "unmounted" / "node.key")
        with pytest.raises(CryptoError, match="cannot be read"):
            CryptoIdentity.load(str(path))

    def test_a_full_disk_does_not_stop_a_node_that_has_its_identity(
            self, tmp_path, disk):
        path = str(tmp_path / "node.key")
        CryptoIdentity().save(path)
        identity = CryptoIdentity.load(path)
        os.chmod(path, 0o644)
        disk.fills_up()
        identity.save(path)                          # what every start does
        assert os.stat(path).st_mode & 0o777 == 0o600


# ---------------------------------------------------------------------------
def _identity():
    identity = CryptoIdentity()
    return identity, NodeID.from_public_key(identity.dsa_public_key)


class TestCertificateStore:
    """node → relay → root, saved the way the node saves it."""

    @pytest.fixture
    def member(self, tmp_path):
        root, root_id = _identity()
        relay, relay_id = _identity()
        me, my_id = _identity()
        path = str(tmp_path / "node.certs")
        store = CertStore.load(path, my_id)
        for cert in (me.self_signed_cert(), root.self_signed_cert(),
                     root.issue_cert(relay_id, relay.dsa_public_key, 90 * DAY),
                     relay.issue_cert(my_id, me.dsa_public_key, 30 * DAY)):
            assert store.add(cert)
        store.add_root(root_id)
        store.save(path)
        assert len(store.get_chain_to_root(my_id)) == 3
        store.path, store.me, store.root, store.relay = path, my_id, root, relay
        return store

    @staticmethod
    def _is_member(store, me):
        return len(store.get_chain_to_root(me) or []) == 3

    @pytest.mark.parametrize("content", [
        b"", b"{", b"[]", b'{"certs": []}', b'{"roots": 5}', b"\x00" * 100,
        b'{"certs": {"zz": 5}}', b'{"certs": {"zz": [5]}}', b'{"roots": [5]}',
        b'{"revocations": ["00"]}', b"[" * 90_000])
    def test_a_damaged_store_is_replaced_by_its_backup(
            self, member, monkeypatch, content):
        said = []
        monkeypatch.setattr(faults, "note", lambda where, exc: said.append(str(exc)))
        with open(member.path, "wb") as handle:
            handle.write(content)
        again = CertStore.load(member.path, member.me)
        assert self._is_member(again, member.me)
        assert len(_kept(member.path)) == 1
        assert any("damaged" in line for line in said)
        assert any("backup" in line for line in said)
        # …and put back at once, not at the next change.
        assert os.path.exists(member.path)
        assert self._is_member(CertStore.load(member.path, member.me), member.me)
        assert len(_kept(member.path)) == 1

    def test_one_flipped_byte_in_our_certificate_is_damage(self, member):
        with open(member.path) as handle:
            document = json.load(handle)
        entry = document["certs"][member.me.raw.hex()][-1]
        entry["signature"] = "00" + entry["signature"][2:]
        with open(member.path, "w") as handle:
            json.dump(document, handle)
        assert self._is_member(CertStore.load(member.path, member.me), member.me)

    def test_damaged_twice_over_still_starts(self, member):
        for path in (member.path, member.path + ".bak"):
            with open(path, "wb") as handle:
                handle.write(b"{")
        store = CertStore.load(member.path, member.me)
        assert store.get_chain_to_root(member.me) is None
        assert _kept(member.path) and _kept(member.path + ".bak")

    def test_a_store_that_vanished_comes_back(self, member):
        os.unlink(member.path)
        assert self._is_member(CertStore.load(member.path, member.me), member.me)

    def test_an_unreadable_store_runs_on_the_backup_and_is_not_touched(
            self, member, disk):
        with open(member.path, "rb") as handle:
            before = handle.read()
        disk.breaks(member.path)
        store = CertStore.load(member.path, member.me)
        assert self._is_member(store, member.me)
        disk.heals()
        with pytest.raises(OSError):
            store.save(member.path)
        with open(member.path, "rb") as handle:
            assert handle.read() == before

    def test_a_store_from_before_backups_gets_one_at_the_first_start(self, member):
        os.unlink(member.path + ".bak")
        CertStore.load(member.path, member.me)
        assert os.path.exists(member.path + ".bak")

    def test_the_backup_follows_membership_and_not_every_stranger(self, member):
        def stamp():
            return os.stat(member.path + ".bak").st_ino
        before = stamp()
        stranger, _id = _identity()
        member.add(stranger.self_signed_cert())
        member.save(member.path)
        assert stamp() == before
        member.add(member.relay.issue_cert(
            member.me, member.certs_for(member.me)[0].subject_pub, 60 * DAY))
        member.save(member.path)
        assert stamp() != before

    def test_a_full_disk_leaves_the_store_as_it_was(self, member, disk):
        disk.fills_up()
        with pytest.raises(OSError):
            member.save(member.path)
        disk.is_freed()
        assert self._is_member(CertStore.load(member.path, member.me), member.me)

    def test_the_file_keeps_the_format_older_nodes_read(self, member):
        with open(member.path) as handle:
            document = json.load(handle)
        assert set(document) == {"roots", "certs", "revocations", "lineage"}
        assert all(isinstance(entry["signature"], str)
                   for held in document["certs"].values() for entry in held)

    # -- the clock --------------------------------------------------------

    @staticmethod
    def _years_ahead(monkeypatch, offset=10 * 365 * DAY):
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + offset)
        return lambda: monkeypatch.setattr(time, "time", real)

    def test_a_clock_ahead_does_not_cost_the_membership(self, member, monkeypatch):
        restore = self._years_ahead(monkeypatch)
        member.prune_expired()
        member.save(member.path)
        assert not self._is_member(member, member.me)       # expired is expired
        restarted = CertStore.load(member.path, member.me)
        assert not self._is_member(restarted, member.me)
        restarted.save(member.path)
        restore()
        # The clock is set right under a running node, and after a restart.
        assert self._is_member(member, member.me)
        assert self._is_member(restarted, member.me)
        assert self._is_member(CertStore.load(member.path, member.me), member.me)

    def test_a_date_blind_membership_verifies_for_nobody(self, member, monkeypatch):
        chain = member.get_chain_to_root(member.me)
        self._years_ahead(monkeypatch)
        member.prune_expired()
        assert member.verify_chain(chain) is None

    def test_strangers_are_still_pruned_and_renewals_replace(
            self, member, monkeypatch):
        stranger, stranger_id = _identity()
        member.add(member.root.issue_cert(stranger_id, stranger.dsa_public_key, DAY))
        mine = member.certs_for(member.me)[0].subject_pub
        for days in (31, 32, 33):
            member.add(member.relay.issue_cert(member.me, mine, days * DAY))
        self._years_ahead(monkeypatch)
        assert member.prune_expired() == 1 + 3
        assert member.certs_for(stranger_id) == []
        # Self-signed, and the longest-lived of what the relay gave us.
        assert len(member.certs_for(member.me)) == 2

    def test_a_revocation_still_removes_it_whatever_the_date(
            self, member, monkeypatch):
        from src import revocation
        relay_id = NodeID.from_public_key(member.relay.dsa_public_key)
        self._years_ahead(monkeypatch)
        record = revocation.build(relay_id, member.root.dsa_public_key,
                                  member.root.sign)
        assert member.revoke(record, member.root.verify)
        assert member.certs_for(relay_id) == []
        member.prune_expired()
        assert member._memberships() == []

    def test_a_crowd_of_issuers_cannot_push_it_out_while_the_clock_is_wrong(
            self, member, monkeypatch):
        restore = self._years_ahead(monkeypatch)
        mine = member.certs_for(member.me)[0].subject_pub
        for _ in range(12):
            attacker, _id = _identity()
            member.add(attacker.issue_cert(member.me, mine, DAY))
        assert len(member.certs_for(member.me)) <= 8
        restore()
        assert self._is_member(member, member.me)

    def test_a_founder_stays_one(self, monkeypatch):
        me, my_id = _identity()
        other, other_id = _identity()
        store = CertStore(my_id)
        store.add(me.self_signed_cert())
        store.add(me.issue_cert(other_id, other.dsa_public_key, DAY))
        self._years_ahead(monkeypatch)
        store.prune_expired()
        assert store.has_issued()

    # -- the writer thread ------------------------------------------------

    def test_a_table_that_changes_during_the_write_does_not_stop_it(
            self, member, monkeypatch):
        """The writer runs beside the loop. Walking a live table raised
        "dictionary changed size", which the node swallowed: nothing written."""
        from src.cert import Certificate
        real, count = Certificate.to_json, [0]

        def meanwhile(cert):
            count[0] += 1
            member._certs[os.urandom(20)] = []
            member._revoked[(os.urandom(20), os.urandom(20))] = {
                "issued_at": 1, "reason": 0, "record": b""}
            return real(cert)

        class Held(list):
            def __iter__(self):
                member._certs[os.urandom(20)] = []
                return super().__iter__()

        for raw, held in list(member._certs.items()):
            member._certs[raw] = Held(held)
        monkeypatch.setattr(Certificate, "to_json", meanwhile)
        member.save(member.path)
        assert count[0] >= 4


# ---------------------------------------------------------------------------
class TestSessions:
    def _store(self, tmp_path, identity=None):
        return SessionStore(str(tmp_path / "s"), identity or CryptoIdentity())

    def test_more_than_fits_loses_the_oldest_and_not_everything(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(session_store, "_MAX_FILE", 20_000)
        store = self._store(tmp_path)
        session, old, new = (NodeID(bytes([n]) * 20) for n in (1, 2, 3))
        queue = [bytes([n]) * 500 for n in range(30)]
        store.save({session: SessionKey(b"k" * 32)}, {}, {},
                   {old: queue, new: queue[:5]}, [{"id": "aa"}])
        assert os.path.getsize(tmp_path / "s") <= 20_000
        state = store.load()
        assert session in state.e2e_sessions and state.routing == [{"id": "aa"}]
        assert state.pending_data[new] == queue[:5]
        kept = state.pending_data[old]
        assert 5 < len(kept) < 30 and kept == queue[-len(kept):]

    def test_even_the_sessions_are_bounded_newest_kept(self, tmp_path, monkeypatch):
        monkeypatch.setattr(session_store, "_MAX_FILE", 5_000)
        store = self._store(tmp_path)
        nodes = [NodeID(n.to_bytes(20, "big")) for n in range(200)]
        store.save({n: SessionKey(b"k" * 32) for n in nodes},
                   {nodes[0]: b"x" * 9000}, {}, {nodes[0]: [b"y" * 9000]})
        kept = list(store.load().e2e_sessions)
        assert 20 < len(kept) < 200 and kept == nodes[-len(kept):]

    def test_tables_that_change_during_the_write_do_not_stop_it(self, tmp_path):
        store = self._store(tmp_path)
        sessions: dict = {}

        class Moving(SessionKey):
            __slots__ = ()

            @property
            def key_bytes(self):
                sessions[NodeID(os.urandom(20))] = SessionKey(b"j" * 32)
                return super().key_bytes

        moving = Moving.from_key(b"k" * 32)
        for n in range(3):
            sessions[NodeID(bytes([n]) * 20)] = moving
        store.save(sessions, {}, {}, {})
        assert len(store.load().e2e_sessions) == 3

    def test_an_unreadable_file_is_not_written_over(self, tmp_path, disk):
        identity, node = CryptoIdentity(), NodeID(b"\x01" * 20)
        self._store(tmp_path, identity).save({node: SessionKey(b"k" * 32)}, {}, {}, {})
        disk.breaks(tmp_path / "s")
        store = self._store(tmp_path, identity)
        assert store.load().e2e_sessions == {}
        disk.heals()
        with pytest.raises(OSError):
            store.save({}, {}, {}, {})
        assert node in self._store(tmp_path, identity).load().e2e_sessions


# ---------------------------------------------------------------------------
class TestSmallStores:
    """One rule for each: unreadable is not written over, damage is kept."""

    def _registry(self, directory):
        return AppRegistry(str(directory))

    def test_the_registry_and_its_grants_survive_an_unreadable_start(
            self, tmp_path, disk):
        first = self._registry(tmp_path)
        assert first.set_enabled("fleet", True)
        from src.app_channel import builtin_id
        app = builtin_id("fleet").hex()
        first.perms.set_grant(app, "readstate.logs", True)
        paths = [tmp_path / "apps.json", tmp_path / app_perms._FILENAME]
        before = [path.read_bytes() for path in paths]
        for path in paths:
            disk.breaks(path)
        second = self._registry(tmp_path)          # it saves as it starts
        second.set_enabled("chat", False)
        disk.heals()
        assert [path.read_bytes() for path in paths] == before
        assert self._registry(tmp_path).is_enabled("fleet")

    def test_a_permission_book_that_grew_too_large_keeps_the_grants(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(app_perms, "_FILE_MAX", 8_000)
        book = app_perms.PermissionBook(str(tmp_path))
        apps = [bytes([n]).hex() * 8 for n in range(1, 5)]
        for app in apps:
            book.declare(app, {"name": "x", "permissions": ["readstate.logs"],
                               "api": [{"name": "o" * 900} for _ in range(20)]})
            book.set_grant(app, "readstate.logs", True)
        again = app_perms.PermissionBook(str(tmp_path))
        for app in apps:
            rows = {row["name"]: row["explicit"]
                    for row in again.view(app)["permissions"]}
            assert rows["readstate.logs"] is True

    @pytest.mark.parametrize("make,change,holds", [
        (Subscriptions, lambda s: s.add(1, "nmesh"), lambda s: len(s) == 1),
        (InstalledApps, lambda s: s.record({"app_id": "ab" * 8, "name": "x"}),
         lambda s: s.is_installed("ab" * 8)),
    ])
    def test_a_list_survives_unreadable_full_and_damaged(
            self, tmp_path, disk, make, change, holds):
        path = tmp_path / "list.json"
        change(make(str(path)))
        before = path.read_bytes()
        disk.breaks(path)
        store = make(str(path))
        assert not holds(store)
        disk.heals()
        with pytest.raises(OSError):
            change(store)
        store = make(str(path))
        assert holds(store)
        disk.fills_up()
        with pytest.raises(OSError):
            store._save()
        disk.is_freed()
        assert path.read_bytes() == before
        path.write_bytes(before[:-1])
        assert not holds(make(str(path)))
        assert len(_kept(path)) == 1

    def test_publisher_keys_and_their_labels(self, tmp_path, disk):
        costs = {"n": 2, "r": 1, "p": 1}
        keys = KeyStore(str(tmp_path))
        row = keys.put(b"p" * 40, b"s" * 40, "pass", label="mine", **costs)
        index = tmp_path / "index.json"
        disk.breaks(index)
        keys.put(b"q" * 40, b"s" * 40, "pass", label="other", **costs)
        disk.heals()
        assert keys.get(row["id"])["label"] == "mine"
        disk.fills_up()
        with pytest.raises(PublisherKeyError):
            keys.put(b"p" * 40, b"s" * 40, "changed", **costs)
        disk.is_freed()
        from src import publisher_key
        assert publisher_key.load(keys.path_for(row["id"]), "pass")[1] == b"s" * 40


# ---------------------------------------------------------------------------
class TestConfigurationFile:
    TYPED = ("# my own notes\n"
             "fleet = true\n"
             "from_the_future = 12\n"
             "console_port = banana\n"
             "# listen = 0.0.0.0:7000 was the old one\n"
             "lora.power = 14\n"
             "odd key.x = 3\n")

    def _file(self, tmp_path, text=None):
        path = tmp_path / "nmesh.conf"
        path.write_text(self.TYPED if text is None else text)
        return path

    def test_one_change_is_one_line(self, tmp_path):
        path = self._file(tmp_path)
        assert settings.write_settings(str(path), {"fleet": False}) == (True, "")
        assert path.read_text() == self.TYPED.replace("fleet = true", "fleet = false")

    def test_a_setting_not_there_yet_is_added_with_its_help(self, tmp_path):
        path = self._file(tmp_path)
        config.update(str(path), {"listen": "0.0.0.0:9100"})
        text = path.read_text()
        assert text.startswith(self.TYPED)
        assert text.endswith("listen = 0.0.0.0:9100\n")
        assert config.SETTINGS["listen"][3] in text

    def test_transport_fields_come_and_go_and_strangers_stay(self, tmp_path):
        path = self._file(tmp_path)
        config.update(str(path), {"transports": {"tcp": {"a": "1", "b": "2"}}})
        assert "lora.power" not in path.read_text()      # the table is the whole
        assert "odd key.x = 3" in path.read_text()       # and that is not in it
        config.update(str(path), {"transports": {"tcp": {"b": "3"}}})
        assert config.load(str(path))[0]["transports"] == {"tcp": {"b": "3"}}

    def test_every_setting_survives_unset_set_unset(self, tmp_path):
        path = tmp_path / "nmesh.conf"
        config.save(str(path), config.defaults())
        blank = path.read_text()
        config.update(str(path), {"spool": "/srv/x", "launch": ["/bin/a", "/bin/b"]})
        values, problems = config.load(str(path))
        assert problems == []
        assert values["spool"] == "/srv/x" and values["launch"] == ["/bin/a", "/bin/b"]
        assert path.read_text().count("spool =") == 1
        config.update(str(path), {"spool": None})
        assert "# spool =\n" in path.read_text()
        assert len(path.read_text().splitlines()) == len(blank.splitlines()) + 1

    def test_a_setting_said_twice_ends_said_once(self, tmp_path):
        path = self._file(tmp_path, "fleet = true\nfleet = false\n")
        config.update(str(path), {"fleet": True})
        assert path.read_text() == "fleet = true\n"

    def test_bytes_that_are_not_text_go_back_as_they_came(self, tmp_path):
        path = tmp_path / "nmesh.conf"
        path.write_bytes(b"# caf\xe9\nfleet = true\n")
        config.update(str(path), {"fleet": False})
        assert path.read_bytes() == b"# caf\xe9\nfleet = false\n"

    @pytest.mark.parametrize("value", ["a\nfleet = true", "a\u2028b", "a\rb"])
    def test_a_value_cannot_become_two_lines(self, tmp_path, value):
        path = self._file(tmp_path)
        saved, _why = settings.write_settings(str(path), {"pseudo": value})
        assert saved is False and path.read_text() == self.TYPED

    def test_an_unreadable_file_is_not_replaced_by_defaults(self, tmp_path, disk):
        path = self._file(tmp_path)
        disk.breaks(path)
        saved, why = settings.write_settings(str(path), {"fleet": False})
        assert saved is False and "too many files" in why
        with pytest.raises(OSError):
            config.save(str(path), config.defaults())
        disk.heals()
        assert path.read_text() == self.TYPED

    def test_a_file_too_large_to_be_read_is_not_replaced(self, tmp_path):
        text = "# x\n" * (config.MAX_LINES + 1)
        path = self._file(tmp_path, text)
        assert settings.write_settings(str(path), {"fleet": True})[0] is False
        path.write_text("#" * (config.MAX_BYTES + 1))
        assert settings.write_settings(str(path), {"fleet": True})[0] is False
        assert path.read_text() == "#" * (config.MAX_BYTES + 1)

    def test_a_full_disk_leaves_it_as_it_was(self, tmp_path, disk):
        path = self._file(tmp_path)
        disk.fills_up()
        assert settings.write_settings(str(path), {"fleet": False})[0] is False
        disk.is_freed()
        assert path.read_text() == self.TYPED

    def test_two_threads_changing_two_things_both_win(self, tmp_path):
        path = str(tmp_path / "nmesh.conf")
        config.save(path, config.defaults())
        wrong = []

        def write(name, values):
            for value in values:
                if not settings.write_settings(path, {name: value})[0]:
                    wrong.append((name, value))
                if config.load(path)[0].get(name) != value:
                    wrong.append((name, "lost"))

        threads = [threading.Thread(target=write, args=arguments) for arguments in (
            ("console_port", range(9001, 9031)), ("dht_max_mb", range(1, 31)),
            ("pseudo", [f"n{n}" for n in range(30)]))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert wrong == []

    def test_another_process_is_waited_for(self, tmp_path, monkeypatch):
        """Held by a real second process, through the file loaded on its own —
        the way install.sh's helper does it."""
        path = self._file(tmp_path)
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import importlib.util, sys\n"
             "s = importlib.util.spec_from_file_location('c', sys.argv[1])\n"
             "c = importlib.util.module_from_spec(s); s.loader.exec_module(c)\n"
             "with c.locked(sys.argv[2]):\n"
             "    print('held', flush=True); sys.stdin.readline()\n"
             "    c.update(sys.argv[2], {'console_port': 9200})\n",
             os.path.join(ROOT, "src", "config.py"), str(path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            assert child.stdout.readline() == "held\n"
            monkeypatch.setattr(config, "LOCK_SECONDS", 0.1)
            saved, why = settings.write_settings(str(path), {"fleet": False})
            assert saved is False and "another program" in why
            monkeypatch.setattr(config, "LOCK_SECONDS", 20.0)
            child.stdin.write("\n")
            child.stdin.flush()
            assert settings.write_settings(str(path), {"fleet": False})[0]
        finally:
            child.communicate(timeout=20)
        assert child.returncode == 0
        values, _problems = config.load(str(path))
        assert values["fleet"] is False and values["console_port"] == 9200

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0,
                        reason="only root can hand a file to somebody else")
    def test_root_leaves_the_file_and_its_lock_to_the_node(self, tmp_path):
        path = self._file(tmp_path)
        os.chown(path, 12345, 12345)
        config.update(str(path), {"fleet": False})
        for written in (path, tmp_path / "nmesh.conf.lock"):
            found = os.stat(written)
            assert (found.st_uid, found.st_gid) == (12345, 12345), written
        assert os.stat(path).st_mode & 0o777 == 0o600

    def test_saving_a_form_writes_only_what_it_changed(self, tmp_path, monkeypatch):
        """Applying takes seconds. What another tab stored meanwhile stays."""
        from src.control.context import Context
        path = self._file(tmp_path, "from_the_future = 12\n")
        module = settings.ConfigModule(Context(node=None, config_path=str(path)))

        def meanwhile(merged, changed):
            settings.write_settings(str(path), {"console_port": 9200})
            return {}, [], set()

        monkeypatch.setattr(module, "_apply", meanwhile)
        module.op_save({"pseudo": "Ada",
                        "console_port": config.defaults()["console_port"]},
                       "local")
        values, _problems = config.load(str(path))
        assert values["pseudo"] == "Ada" and values["console_port"] == 9200
        assert "from_the_future = 12" in path.read_text()

    def test_a_medium_this_build_does_not_have_keeps_its_settings(self, tmp_path):
        from src.control.context import Context
        path = self._file(tmp_path)

        class Manager:
            def options(self):
                return {"tcp": [{"name": "a", "kind": "text"}]}

            def settings(self):
                return {"tcp": {"a": "1"}}

        class Node:
            _transport_manager = Manager()

        module = settings.TransportsModule(Context(node=Node(), config_path=str(path)))
        assert module._store()[0] is True
        assert config.load(str(path))[0]["transports"] == {
            "tcp": {"a": "1"}, "lora": {"power": "14"}}

"""
Fleet ledger & host-facts tests.

The ledger decides who may execute code here, so it must fail *closed*: a
corrupt blob yields no grants rather than forged ones, unknown capability names
never become grants, and no peer can grow it without bound. Host facts must
never raise — a machine that cannot describe itself still has to stay manageable.
"""
import json
import os
import time

import pytest

from src.apps import fleet_host
from src.apps.fleet_state import (
    CAPABILITIES, MAX_GROUPS, MAX_MANAGED, MAX_OPERATORS, MAX_PENDING_IN, MAX_STRANGERS,
    MAX_PROVISION_RECORDS, MAX_SSH_KEYS,
    FleetState, clean_caps, clean_group, clean_label, clean_stack_names,
)

PUB = b"\x11" * 64
A = "aa" * 20
B = "bb" * 20


class MemoryStore:
    """Stands in for the node's encrypted drawer."""

    def __init__(self, initial=None):
        self.data = dict(initial or {})

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        self.data[key] = value
        return True

    def delete(self, key):
        return self.data.pop(key, None) is not None

    def list_keys(self):
        return sorted(self.data)


class TestCapabilities:
    def test_unknown_names_are_dropped(self):
        assert clean_caps(["status", "shell", "root", "shell::", ""]) == [
            "status", "shell"]

    def test_non_lists_are_empty(self):
        for junk in (None, "status", 42, {"status": True}):
            assert clean_caps(junk) == []

    def test_order_is_canonical(self):
        """Normalised order, so a stored grant never depends on request order."""
        assert clean_caps(["shell", "status"]) == clean_caps(["status", "shell"])

    def test_labels_are_bounded(self):
        assert len(clean_label("x" * 5000)) == 128
        assert clean_label(None) == ""


class TestOperators:
    def test_grant_and_gate(self):
        state = FleetState()
        assert state.add_operator(A, PUB, caps=["status"]) is not None
        assert state.allows(A, "status") is True
        assert state.allows(A, "shell") is False
        assert state.allows(B, "status") is False

    def test_grant_without_caps_is_refused(self):
        state = FleetState()
        assert state.add_operator(A, PUB, caps=[]) is None
        assert state.add_operator(A, PUB, caps=["nonsense"]) is None
        assert state.allows(A, "status") is False

    def test_grant_needs_a_real_node_id(self):
        state = FleetState()
        for bad in ("", "zz", "aa" * 19, "aa" * 21, "zz" * 20, None, 5):
            assert state.add_operator(bad, PUB, caps=["status"]) is None

    def test_grant_needs_a_key(self):
        state = FleetState()
        assert state.add_operator(A, b"", caps=["status"]) is None

    def test_remove_revokes(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=list(CAPABILITIES))
        assert state.remove_operator(A) is True
        assert state.allows(A, "shell") is False
        assert state.remove_operator(A) is False

    def test_operator_table_is_bounded(self):
        state = FleetState()
        for i in range(MAX_OPERATORS + 20):
            state.add_operator(f"{i:040x}", PUB, caps=["status"])
        assert len(state.operators()) <= MAX_OPERATORS

    def test_set_caps_replaces_the_grant(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=["status"])
        assert state.set_operator_caps(A, ["status", "update"]) == ["status", "update"]
        assert state.allows(A, "update") is True

    def test_set_caps_narrow_only_can_never_widen(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=["status"])
        assert state.set_operator_caps(A, ["status", "shell"],
                                       narrow_only=True) == ["status"]
        assert state.allows(A, "shell") is False

    def test_set_caps_to_nothing_drops_the_operator(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=["status"])
        assert state.set_operator_caps(A, []) == []
        assert state.operator(A) is None

    def test_set_caps_on_a_stranger_is_none_not_a_grant(self):
        state = FleetState()
        assert state.set_operator_caps(A, ["shell"]) is None
        assert state.operator(A) is None
        assert state.allows(A, "shell") is False

    def test_set_caps_drops_names_it_does_not_know(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=["status"])
        assert state.set_operator_caps(A, ["status", "root"]) == ["status"]

    def test_proof_is_kept_for_audit(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=["status"], proof=b"signed-blob")
        assert state.operators()[0]["proof"]


class TestPending:
    def test_pending_is_not_a_grant(self):
        state = FleetState()
        state.add_pending_in(A, PUB, caps=["shell"], label="x", proof=b"p")
        assert state.allows(A, "shell") is False
        assert len(state.pending_in()) == 1

    def test_pending_queue_is_bounded(self):
        state = FleetState()
        for i in range(MAX_PENDING_IN + 50):
            state.add_pending_in(f"{i:040x}", PUB, caps=["status"], label="",
                                 proof=b"")
        assert len(state.pending_in()) <= MAX_PENDING_IN

    def test_repeat_request_refreshes_rather_than_stacks(self):
        state = FleetState()
        for _ in range(10):
            state.add_pending_in(A, PUB, caps=["status"], label="", proof=b"")
        assert len(state.pending_in()) == 1

    def test_take_consumes(self):
        state = FleetState()
        state.add_pending_in(A, PUB, caps=["status"], label="", proof=b"")
        assert state.take_pending_in(A) is not None
        assert state.take_pending_in(A) is None

    def test_expired_pending_disappears(self, monkeypatch):
        state = FleetState()
        state.add_pending_in(A, PUB, caps=["status"], label="", proof=b"")
        import src.apps.fleet_state as module
        later = time.time() + module.PENDING_TTL * 2
        monkeypatch.setattr(module.time, "time", lambda: later)
        assert state.pending_in() == []


class TestProvisionRecords:
    def test_single_use(self):
        state = FleetState()
        state.add_provisioned("d" * 64, host="10.0.0.1", caps=["status"])
        assert state.take_provisioned("d" * 64) is not None
        assert state.take_provisioned("d" * 64) is None

    def test_bounded(self):
        state = FleetState()
        for i in range(MAX_PROVISION_RECORDS + 30):
            state.add_provisioned(f"{i:064x}", host="h", caps=["status"])
        assert len(state.provisioned()) <= MAX_PROVISION_RECORDS


class TestPersistence:
    def test_roundtrip(self):
        store = MemoryStore()
        state = FleetState(store)
        state.add_operator(A, PUB, caps=["status", "update"], label="lab")
        state.add_managed(B, caps=["shell"], label="server")
        again = FleetState(store)
        assert again.allows(A, "update") is True
        assert again.managed_one(B)["caps"] == ["shell"]

    def test_corrupt_blob_yields_no_grants(self):
        """Fail closed: forget who you trusted rather than trust a forged list."""
        for blob in (b"not json", b"[]", b"null", b'{"operators": 5}',
                     b"\xff\xfe\x00", b""):
            state = FleetState(MemoryStore({"fleet-state": blob}))
            assert state.operators() == []
            assert state.allows(A, "status") is False

    def test_persisted_unknown_capabilities_are_dropped(self):
        """A tampered file cannot smuggle a capability past the loader."""
        blob = json.dumps({"operators": {A: {"pub": PUB.hex(),
                                             "caps": ["status", "root"]}}})
        state = FleetState(MemoryStore({"fleet-state": blob.encode()}))
        assert state.allows(A, "status") is True
        assert state.allows(A, "root") is False

    def test_one_bad_record_does_not_lose_the_others(self):
        blob = json.dumps({"operators": {A: {"pub": PUB.hex(), "caps": ["status"]},
                                         "bogus": "not a dict"}})
        state = FleetState(MemoryStore({"fleet-state": blob.encode()}))
        assert state.allows(A, "status") is True

    def test_version_moves_on_change(self):
        state = FleetState()
        before = state.version
        state.add_operator(A, PUB, caps=["status"])
        assert state.version > before

    def test_a_full_drawer_refuses_a_new_relation_and_keeps_the_others(self):
        """Granting something the next restart forgets is worse than saying
        no: whoever accepted it believes it is done."""
        class FillingStore(MemoryStore):
            full = False

            def put(self, key, value):
                return False if self.full else super().put(key, value)

        store = FillingStore()
        state = FleetState(store)
        assert state.add_operator(A, PUB, caps=["status"]) is not None
        store.full = True
        assert state.add_operator(B, PUB, caps=["status"]) is None
        assert "full" in state.refusal
        assert state.add_managed(B, caps=["status"]) is None
        assert state.allows(B, "status") is False
        assert state.allows(A, "status") is True
        # Taking a right away never waits for room.
        assert state.set_operator_caps(A, []) == []
        assert FleetState(store).operators() == []


# ---------------------------------------------------------------------------
# One entry per relation, and older versions on either side of it
# ---------------------------------------------------------------------------

PROOF = b"\x22" * 5300            # what a signed enrolment weighs


def _old_document(operators=0, managed=0, pending=0) -> dict:
    """The one document versions before this one kept, in their order."""
    import base64
    proof = base64.b64encode(PROOF).decode()
    now = time.time()
    return {
        "operators": {f"{i:040x}": {"pub": PUB.hex(), "caps": ["status"],
                                    "label": f"op{i}", "enrolled_at": now + i,
                                    "proof": proof} for i in range(operators)},
        "managed": {f"{i:040x}": {"caps": ["shell"], "label": f"node{i}",
                                  "enrolled_at": now + i, "grant": proof,
                                  "status": {"uptime": i}, "last_seen": now,
                                  "update_stacks": []} for i in range(managed)},
        "pending_in": {f"{i + 5000:040x}": {"pub": PUB.hex(), "caps": ["full"],
                                            "have": [], "label": "", "at": now + i,
                                            "proof": proof} for i in range(pending)},
        "pending_out": {}, "provisioned": {}, "ssh_keys": {},
        "groups": {}, "log_defaults": {"policy": "always", "megabytes": 4},
    }


def _old_save(document) -> bytes:
    """What an older version writes, its cut included."""
    return json.dumps(document, separators=(",", ":")).encode()[:200 * 1024]


@pytest.fixture
def drawer(tmp_path):
    """The real drawer, with its real limits, reopened from disk each time."""
    from src.app_storage import AppStorage
    from src.apps.chat_state import DrawerStore
    from src.apps.fleet import FLEET_APP_ID
    from src.crypto import CryptoIdentity
    identity = CryptoIdentity()
    return lambda: DrawerStore(AppStorage(str(tmp_path), identity), FLEET_APP_ID)


class TestTheLedgerSurvivesItsSize:
    def test_a_real_fleet_is_still_there_after_a_restart(self, drawer):
        """The 28th managed node used to erase the whole ledger."""
        state = FleetState(drawer())
        state.add_operator(A, PUB, caps=["status"], proof=PROOF)
        for i in range(60):
            assert state.add_managed(f"{i:040x}", caps=["shell"], grant=PROOF)
        again = FleetState(drawer())
        assert again.allows(A, "status") is True
        assert len(again.managed()) == 60
        assert again.grant_proof(f"{7:040x}") == PROOF
        assert [row["id"] for row in again.managed()] == [
            f"{i:040x}" for i in range(60)]

    def test_strangers_requests_cannot_erase_a_grant(self, drawer):
        """Eighteen requests nobody accepted used to be enough."""
        state = FleetState(drawer())
        state.add_operator(A, PUB, caps=["shell"], proof=PROOF)
        for i in range(200):
            state.add_pending_in(f"{i:040x}", b"\x33" * 1952, caps=["full"],
                                 label="x" * 128, proof=PROOF)
        again = FleetState(drawer())
        assert again.allows(A, "shell") is True
        assert len(again.pending_in()) == MAX_STRANGERS

    def test_strangers_requests_give_way_to_an_accepted_relation(self):
        class Tight(MemoryStore):
            def put(self, key, value):
                held = sum(len(v) for k, v in self.data.items() if k != key)
                if held + len(value) > 60_000:
                    return False
                return super().put(key, value)

        store = Tight()
        state = FleetState(store)
        for i in range(MAX_PENDING_IN):
            state.add_pending_in(f"{i:040x}", PUB, caps=["full"], label="", proof=PROOF)
        assert state.add_operator(A, PUB, caps=["status"], proof=PROOF) is not None
        assert FleetState(store).allows(A, "status") is True

    def test_a_queue_full_of_strangers_still_takes_an_operators_request(self):
        state = FleetState()
        state.add_operator(A, PUB, caps=["status"])
        for i in range(MAX_PENDING_IN):
            state.add_pending_in(f"{i:040x}", PUB, caps=["full"], label="", proof=b"",
                                 near=i % 2 == 0)
        assert state.add_pending_in(B, PUB, caps=["full"], label="", proof=b"") is None
        assert state.add_pending_in(A, PUB, caps=["shell"], label="", proof=b"")
        assert len(state.pending_in()) == MAX_PENDING_IN

    def test_a_request_repeated_is_not_a_disk_write_each_time(self):
        writes = []

        class Counting(MemoryStore):
            def put(self, key, value):
                writes.append(key)
                return super().put(key, value)

        state = FleetState(Counting())
        state.add_pending_in(A, PUB, caps=["shell"], label="", proof=b"1")
        writes.clear()
        for turn in range(20):
            state.add_pending_in(A, PUB, caps=["shell"], label="", proof=b"%d" % turn)
        assert writes == []

    def test_a_status_report_is_not_a_disk_write_each_time(self):
        writes = []

        class Counting(MemoryStore):
            def put(self, key, value):
                writes.append(key)
                return super().put(key, value)

        store = Counting()
        state = FleetState(store)
        state.add_managed(A, caps=["status"])
        writes.clear()
        for turn in range(50):
            state.record_status(A, {"uptime": turn})
        assert writes == ["fleet-status"]
        assert state.managed_one(A)["status"]["uptime"] == 49
        assert FleetState(store).managed_one(A)["status"]["uptime"] == 0

    def test_a_full_ledger_refuses_and_every_accepted_node_survives(self, drawer):
        """The drawer's own ceiling, met for real."""
        from src import app_storage
        state = FleetState(drawer())
        accepted = 0
        real_store = app_storage.AppStorage._store
        try:                      # the disk is not what is measured here
            app_storage.AppStorage._store = lambda self, app_id, drawer: (
                self._drawers.__setitem__(app_id, drawer) or True)
            for i in range(MAX_MANAGED):
                if state.add_managed(f"{i:040x}", caps=["shell"],
                                     grant=b"\x22" * 60_000) is None:
                    break
                accepted += 1
        finally:
            app_storage.AppStorage._store = real_store
        assert 50 < accepted < MAX_MANAGED and "full" in state.refusal
        assert state.set_update_stacks(f"{0:040x}", ["web"]) == ["web"]
        again = FleetState(drawer())
        assert len(again.managed()) == accepted
        assert again.update_stacks(f"{0:040x}") == ["web"]

    def test_a_damaged_entry_costs_itself_and_is_reported(self):
        store = MemoryStore()
        state = FleetState(store)
        state.add_operator(A, PUB, caps=["status"])
        state.add_operator(B, PUB, caps=["shell"])
        state.add_managed(B, caps=["shell"])
        store.data["operator:" + A] = store.data["operator:" + A][:40]
        again = FleetState(store)
        assert again.operator(A) is None
        assert again.allows(B, "shell") is True and again.managed_one(B)
        assert any(A in problem for problem in again.problems())
        # Set back by accepting it again, not stuck behind the damage.
        assert again.add_operator(A, PUB, caps=["status"])
        assert FleetState(store).allows(A, "status") is True

    def test_a_damaged_document_does_not_cost_the_relations(self):
        store = MemoryStore()
        FleetState(store).add_operator(A, PUB, caps=["status"])
        store.data["fleet-state"] = b"\x00garbage"
        again = FleetState(store)
        assert again.allows(A, "status") is True and again.problems()
        assert store.data["fleet-state-damaged"] == b"\x00garbage"

    def test_every_change_in_place_survives_a_restart(self):
        store = MemoryStore()
        state = FleetState(store)
        state.add_operator(A, PUB, caps=["status", "shell"])
        state.add_managed(A, caps=["status"])
        state.add_managed(B, caps=["status"])
        state.set_group("prod", [A, B])
        state.add_pending_in(A, PUB, caps=["status"], label="", proof=b"")
        state.set_operator_caps(A, ["status"])
        state.set_update_stacks(A, ["web"])
        state.set_log_policy(A, policy="always")
        state.set_node_groups(A, ["prod", "eu"])
        state.add_pending_in(A, PUB, caps=["shell"], label="", proof=b"")
        state.remove_managed(B)
        state.set_log_defaults(policy="always", megabytes=8)
        again = FleetState(store)
        assert again.allows(A, "shell") is False
        assert again.update_stacks(A) == ["web"]
        assert again.log_policy(A)["own"] == ["policy"]
        assert again.groups() == state.groups()
        assert again.pending_in()[0]["caps"] == ["shell"]
        assert again.managed_one(B) is None
        assert again.log_defaults()["megabytes"] == 8

    def test_a_drawer_that_cannot_be_read_grants_nothing_and_is_not_written(self):
        class Broken(MemoryStore):
            def list_keys(self):
                raise OSError("no")

            def put(self, key, value):
                raise AssertionError("nothing may be written over it")

        state = FleetState(Broken())
        assert state.operators() == [] and state.problems()


class TestComingFromAnOlderVersion:
    def test_the_single_document_is_split_on_the_first_start(self):
        store = MemoryStore({"fleet-state": _old_save(_old_document(2, 3, 1))})
        state = FleetState(store)
        assert len(state.operators()) == 2 and len(state.managed()) == 3
        assert state.log_defaults() == {"policy": "always", "megabytes": 4}
        assert "operator:" + f"{0:040x}" in store.data
        assert "managed:" + f"{2:040x}" in store.data
        again = FleetState(store)
        assert len(again.operators()) == 2 and len(again.pending_in()) == 1
        assert again.grant_proof(f"{1:040x}") == PROOF

    def test_a_document_already_cut_gives_back_what_came_before_the_cut(self):
        """A node running the old version with a cut file loses everything at
        its next restart — and updating it is one."""
        blob = _old_save(_old_document(2, 60))
        with pytest.raises(ValueError):
            json.loads(blob)
        state = FleetState(MemoryStore({"fleet-state": blob}))
        assert len(state.operators()) == 2
        assert 20 <= len(state.managed()) < 60
        assert state.problems()

    def test_migration_keeps_the_newest_requests_within_the_new_cap(self):
        old = _old_document(1)
        old["pending_in"] = {f"{i:040x}": {"pub": "", "caps": ["status"],
                                           "at": time.time() - 1000 + i}
                             for i in range(100)}
        state = FleetState(MemoryStore({"fleet-state": _old_save(old)}))
        kept = [row["id"] for row in state.pending_in()]
        assert len(kept) == MAX_PENDING_IN and f"{99:040x}" in kept
        assert len(state.operators()) == 1


class TestGoingBackToAnOlderVersionAndForthAgain:
    def _fleet(self, managed=3):
        store = MemoryStore()
        state = FleetState(store)
        state.add_operator(A, PUB, caps=["status"], proof=PROOF)
        state.add_operator(B, PUB, caps=["shell"], proof=PROOF)
        for i in range(managed):
            state.add_managed(f"{i:040x}", caps=["shell"], label="x" * 128,
                              grant=PROOF)
        state.set_group("prod", [f"{0:040x}"])
        return store

    def _older(self, store, change):
        """An older version loads the document, changes it, writes it back."""
        document = json.loads(store.data["fleet-state"])
        document.pop("format")
        change(document)
        store.data["fleet-state"] = _old_save(document)

    def test_the_older_version_reads_a_whole_document_well_under_its_cut(self):
        store = self._fleet(managed=2000)
        blob = store.data["fleet-state"]
        assert len(blob) < 130 * 1024
        document = json.loads(blob)
        assert set(document["operators"]) == {A, B}
        assert document["operators"][A]["pub"] == PUB.hex()
        assert document["operators"][A]["caps"] == ["status"]
        assert 200 < len(document["managed"]) < 2000

    def test_a_small_ledger_is_copied_whole(self):
        document = json.loads(self._fleet().data["fleet-state"])
        assert len(document["managed"]) == 3
        assert document["groups"]["prod"]["nodes"] == [f"{0:040x}"]

    def test_a_right_revoked_by_the_older_version_stays_revoked(self):
        store = self._fleet()

        def change(document):
            del document["operators"][A]
            document["operators"][B]["caps"] = ["status"]
        self._older(store, change)
        state = FleetState(store)
        assert state.operator(A) is None
        assert state.allows(B, "shell") is False and state.allows(B, "status")
        assert "operator:" + A not in store.data
        # The proof the copy did not carry is still in the ledger.
        assert state.operator(B)["proof"]

    def test_what_the_older_version_never_saw_is_not_read_as_removed(self):
        store = self._fleet(managed=2000)
        self._older(store, lambda document: document["managed"].pop(f"{0:040x}"))
        state = FleetState(store)
        assert len(state.managed()) == 1999
        assert state.managed_one(f"{0:040x}") is None

    def test_an_older_version_that_cut_its_document_costs_no_managed_node(self):
        store = self._fleet(managed=30)

        def change(document):
            document["managed"] = dict(list(document["managed"].items())[:5])
            document["operators"].update(_old_document(40)["operators"])
        self._older(store, change)
        state = FleetState(store)
        assert state.allows(A, "status") is True
        assert len(state.managed()) == 30


# ---------------------------------------------------------------------------
# Host facts
# ---------------------------------------------------------------------------

class TestHostFacts:
    def test_detect_never_raises(self):
        facts = fleet_host.detect()
        assert facts.detected_at > 0
        assert isinstance(facts.as_dict(), dict)

    def test_status_shape(self):
        status = fleet_host.collect_status(fleet_host.detect())
        for key in ("at", "uptime", "cpu_count", "memory", "disks"):
            assert key in status
        assert isinstance(status["disks"], list)
        for disk in status["disks"]:
            assert disk["total"] > 0 and disk["free"] >= 0

    def test_disks_are_bounded(self):
        assert len(fleet_host.collect_status()["disks"]) <= fleet_host._MAX_DISKS

    def test_network_mounts_are_never_asked(self, tmp_path, monkeypatch):
        """`statvfs` on a server that went away does not come back."""
        mounts = tmp_path / "mounts"
        mounts.write_text("".join(f"src {point} {kind} rw 0 0\n" for point, kind in (
            ("/", "ext4"), ("/nfs", "nfs4"), ("/nfs3", "nfs"), ("/win", "cifs"),
            ("/smb", "smb3"), ("/ssh", "fuse.sshfs"), ("/vm", "9p"),
            ("/ceph", "ceph"), ("/gluster", "fuse.glusterfs"), ("/usb", "fuseblk"),
            ("/nfs/local", "ext4"), ("/nfsdata", "xfs"), ("/proc", "proc"))))
        monkeypatch.setattr(fleet_host, "_MOUNTS", str(mounts))
        asked = []
        real = os.statvfs
        monkeypatch.setattr(fleet_host.os, "statvfs",
                            lambda point: asked.append(point) or real("/"))
        fleet_host._disks()
        assert asked == ["/", "/usb", "/nfsdata"]

    def test_os_release_parsing_is_bounded(self, tmp_path):
        path = tmp_path / "os-release"
        path.write_text('ID="debian"\nPRETTY_NAME="Debian GNU/Linux"\n'
                        + "JUNK=" + "x" * 5000 + "\n"
                        + "\n".join(f"K{i}=v" for i in range(500)))
        parsed = fleet_host.read_os_release(str(path))
        assert parsed["ID"] == "debian"
        assert len(parsed) <= 64
        assert all(len(v) <= fleet_host._MAX_FIELD for v in parsed.values())

    def test_os_release_missing_is_empty(self):
        assert fleet_host.read_os_release("/nonexistent/os-release") == {}

    def test_update_argv_is_argv_never_a_shell_string(self):
        facts = fleet_host.detect()
        commands = fleet_host.update_argv(facts)
        if commands is None:
            pytest.skip("no package manager on this host")
        for command in commands:
            assert isinstance(command, list)
            assert all(isinstance(part, str) for part in command)

    def test_no_package_manager_means_no_update(self):
        facts = fleet_host.HostFacts(package_manager=None, escalation=None)
        assert facts.can_update is False
        assert fleet_host.update_argv(facts) is None

    def test_no_path_to_root_means_no_update(self):
        facts = fleet_host.HostFacts(package_manager="apt", escalation="none",
                                     plan={"refresh": ["apt-get", "update"]})
        assert facts.can_update is False
        assert fleet_host.update_argv(facts) is None

    def test_escalation_is_prefixed(self):
        facts = fleet_host.HostFacts(
            package_manager="apt", escalation="sudo",
            plan={"refresh": ["apt-get", "update"],
                  "upgrade": ["apt-get", "-y", "dist-upgrade"]})
        commands = fleet_host.update_argv(facts)
        assert commands[0][:2] == ["sudo", "-n"]     # never an interactive prompt
        assert commands[1][2] == "apt-get"

    def test_root_needs_no_prefix(self):
        facts = fleet_host.HostFacts(
            package_manager="apk", escalation=None,
            plan={"refresh": ["apk", "update"], "upgrade": ["apk", "upgrade"]})
        assert fleet_host.update_argv(facts) == [["apk", "update"],
                                                 ["apk", "upgrade"]]


class TestSshKeyVault:
    """A container has no `~/.ssh`: the operator must be able to entrust a key
    to the node. It lives in the encrypted drawer, and what the interface reads
    **never** contains the material."""

    KEY = ("-----BEGIN OPENSSH PRIVATE KEY-----\n"
           "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2\n"
           "-----END OPENSSH PRIVATE KEY-----\n")

    def test_roundtrip(self):
        state = FleetState()
        entry = state.add_ssh_key("laptop", self.KEY)
        assert entry["name"] == "laptop"
        assert state.ssh_key_material(entry["id"]) == self.KEY

    def test_listing_never_leaks_material(self):
        state = FleetState()
        state.add_ssh_key("laptop", self.KEY)
        assert "PRIVATE KEY" not in json.dumps(state.ssh_keys())

    def test_only_private_keys_are_accepted(self):
        state = FleetState()
        for junk in ("", "hello", None, 42, "ssh-ed25519 AAAA me@host",
                     "x" * 200_000):
            assert state.add_ssh_key("k", junk) is None
        assert state.ssh_keys() == []

    def test_same_key_twice_is_one_entry(self):
        state = FleetState()
        state.add_ssh_key("a", self.KEY)
        state.add_ssh_key("b", self.KEY)
        assert len(state.ssh_keys()) == 1

    def test_encrypted_key_is_flagged(self):
        state = FleetState()
        entry = state.add_ssh_key("k", "-----BEGIN RSA PRIVATE KEY-----\n"
                                       "Proc-Type: 4,ENCRYPTED\nabc\n")
        assert entry["encrypted"] is True

    def test_vault_is_bounded(self):
        state = FleetState()
        for i in range(MAX_SSH_KEYS + 10):
            state.add_ssh_key(f"k{i}", self.KEY.replace("b3B", f"b{i:02d}"))
        assert len(state.ssh_keys()) <= MAX_SSH_KEYS

    def test_removal_drops_the_material(self):
        state = FleetState()
        entry = state.add_ssh_key("laptop", self.KEY)
        assert state.remove_ssh_key(entry["id"]) is True
        assert state.ssh_key_material(entry["id"]) is None
        assert state.remove_ssh_key(entry["id"]) is False

    def test_material_is_stored_in_the_drawer_not_the_index(self):
        """The state blob stays small: the material has its own entry."""
        store = MemoryStore()
        state = FleetState(store)
        entry = state.add_ssh_key("laptop", self.KEY)
        assert "PRIVATE KEY" not in store.data["fleet-state"].decode()
        assert store.data["sshkey:" + entry["id"]].decode() == self.KEY

    def test_survives_a_reopen(self):
        store = MemoryStore()
        entry = FleetState(store).add_ssh_key("laptop", self.KEY)
        assert FleetState(store).ssh_key_material(entry["id"]) == self.KEY

    def test_a_full_drawer_refuses_rather_than_half_stores(self):
        class FullStore(MemoryStore):
            def put(self, key, value):
                return key == "fleet-state"

        state = FleetState(FullStore())
        assert state.add_ssh_key("laptop", self.KEY) is None
        assert state.ssh_keys() == []


# ---------------------------------------------------------------------------
# Groups, and the stacks Update also brings up
# ---------------------------------------------------------------------------

NODE_A = "a" * 40
NODE_B = "b" * 40


def _managed(state, *nodes):
    for node in nodes:
        state.add_managed(node, caps=["update", "docker"], label="")


class TestGroups:
    """An operator's own names for sets of machines. Local by construction: a
    group says nothing to any node in it."""

    def test_a_node_can_be_in_several_groups(self):
        state = FleetState()
        _managed(state, NODE_A)
        assert state.set_node_groups(NODE_A, ["prod", "eu"]) == ["eu", "prod"]
        assert state.group_nodes("prod") == [NODE_A]
        assert state.group_nodes("eu") == [NODE_A]

    def test_membership_lives_in_one_place(self):
        """Two lists saying who is in a group is two chances for them to
        disagree, so setting from either side is the same edit."""
        state = FleetState()
        _managed(state, NODE_A, NODE_B)
        state.set_group("prod", [NODE_A])
        state.set_node_groups(NODE_B, ["prod"])
        assert sorted(state.group_nodes("prod")) == sorted([NODE_A, NODE_B])
        state.set_node_groups(NODE_A, [])
        assert state.group_nodes("prod") == [NODE_B]

    def test_a_group_only_ever_names_nodes_we_still_manage(self):
        """A membership pointing at a node whose grant is gone is a row that
        looks like a machine and is not one."""
        state = FleetState()
        _managed(state, NODE_A, NODE_B)
        state.set_group("prod", [NODE_A, NODE_B])
        state.remove_managed(NODE_A)
        assert state.group_nodes("prod") == [NODE_B]
        assert state.groups()[0]["nodes"] == [NODE_B]

    def test_a_name_that_is_not_a_name_is_refused(self):
        state = FleetState()
        assert state.set_group("", []) is None
        assert state.set_group("\x00evil", []) is None
        assert state.set_group("  spaced   out  ", [])["name"] == "spaced out"
        assert clean_group("x" * 100) == "x" * 48
        assert clean_group(None) == ""

    def test_a_node_id_that_is_not_one_never_joins(self):
        state = FleetState()
        _managed(state, NODE_A)
        entry = state.set_group("prod", [NODE_A, "nope", 7, None, NODE_A])
        assert entry["nodes"] == [NODE_A]

    def test_groups_are_bounded(self):
        state = FleetState()
        for index in range(MAX_GROUPS + 10):
            state.set_group(f"group-{index}", [])
        assert len(state.groups()) == MAX_GROUPS

    def test_groups_survive_a_reopen(self):
        store = MemoryStore()
        state = FleetState(store)
        _managed(state, NODE_A)
        state.set_group("prod", [NODE_A])
        assert FleetState(store).group_nodes("prod") == [NODE_A]

    def test_a_tampered_blob_yields_no_groups_rather_than_forged_ones(self):
        store = MemoryStore()
        store.data["fleet-state"] = json.dumps(
            {"groups": {"prod": {"nodes": ["not-a-node", NODE_A, 7]},
                        "\x00bad": {"nodes": [NODE_B]}}}).encode()
        state = FleetState(store)
        names = [group["name"] for group in state.groups()]
        assert names == ["prod"]
        assert state.groups()[0]["nodes"] == [NODE_A]

    def test_removing_a_group_leaves_the_nodes_alone(self):
        state = FleetState()
        _managed(state, NODE_A)
        state.set_group("prod", [NODE_A])
        assert state.remove_group("prod") is True
        assert state.remove_group("prod") is False
        assert state.managed_one(NODE_A) is not None


class TestUpdateStacks:
    def test_a_stack_name_is_charset_checked_and_bounded(self):
        assert clean_stack_names(["ok", "al-so_1", "a.b"]) == ["ok", "al-so_1", "a.b"]
        assert clean_stack_names(["; rm -rf /", "../x", "with space", "", None,
                                  "x" * 90]) == []
        assert clean_stack_names("not a list") == []
        assert clean_stack_names(["dup", "dup"]) == ["dup"]

    def test_the_choice_is_remembered_per_node(self):
        state = FleetState()
        _managed(state, NODE_A, NODE_B)
        assert state.set_update_stacks(NODE_A, ["site", "bad name"]) == ["site"]
        assert state.update_stacks(NODE_A) == ["site"]
        assert state.update_stacks(NODE_B) == []

    def test_re_enrolment_does_not_forget_it(self):
        """Refreshing a grant should not also silently drop a choice an operator
        made about that machine."""
        state = FleetState()
        _managed(state, NODE_A)
        state.set_update_stacks(NODE_A, ["site"])
        state.add_managed(NODE_A, caps=["update", "docker", "shell"], label="x")
        assert state.update_stacks(NODE_A) == ["site"]

    def test_an_unmanaged_node_has_no_choice_to_remember(self):
        state = FleetState()
        assert state.set_update_stacks(NODE_A, ["site"]) == []
        assert state.update_stacks(NODE_A) == []


class TestHeldCredentials:
    """A credential this node holds for something else — a Portainer token. It
    lives in the drawer, not in the ledger blob the console reads every poll."""

    def test_a_secret_round_trips_through_the_drawer(self):
        store = MemoryStore()
        state = FleetState(store)
        assert state.write_secret("portainer", {"url": "https://x:9443",
                                                "token": "ptr_abc"}) is True
        assert FleetState(store).read_secret("portainer")["token"] == "ptr_abc"

    def test_it_is_not_in_the_blob_the_console_reads(self):
        store = MemoryStore()
        state = FleetState(store)
        state.write_secret("portainer", {"token": "ptr_abc"})
        assert "ptr_abc" not in store.data["fleet-state"].decode()

    def test_forgetting_actually_forgets(self):
        store = MemoryStore()
        state = FleetState(store)
        state.write_secret("portainer", {"token": "ptr_abc"})
        assert state.write_secret("portainer", None) is True
        assert state.read_secret("portainer") is None
        assert FleetState(store).read_secret("portainer") is None

    def test_an_oversized_or_unserialisable_secret_is_refused(self):
        state = FleetState()
        assert state.write_secret("x", {"a": "y" * 8192}) is False
        assert state.write_secret("x", {"a": object()}) is False
        assert state.read_secret("x") is None

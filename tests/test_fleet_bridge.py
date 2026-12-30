"""
The console's side of fleet: what the page is told must be what happened.

The bridge alone, on a real app with a stubbed way out: the routes above it are
`test_console_fleet.py`'s.
"""
import asyncio
import json
import time

import pytest

from src.apps import fleet, fleet_state, fleet_web
from src.apps.fleet import (CommandOutput, CommandResult, Failure, InviteIssued,
                            NodeAdopted)
from src.apps.fleet_state import FleetState
from src.apps.fleet_web import FleetBridge
from src.node_id import NodeID
from tests.test_fleet import Peer
from tests.test_fleet_state import MemoryStore


class TestWhatThePageIsTold:
    """The bridge's side of defects where the console knew less, or said more,
    than what had happened."""

    def _bridge(self, *, store=None):
        app = Peer().app
        app.state = FleetState(store)
        bridge = FleetBridge(app)
        bridge.start(asyncio.get_running_loop())
        return app, bridge

    async def test_one_browser_connected_is_not_the_other(self):
        app, bridge = self._bridge()
        target = "ee" * 20
        app.state.add_managed(target, caps=["manage", "passwordless"])

        async def session(_node):
            return "token"
        app.console_session = session
        assert (await asyncio.to_thread(bridge.remote_connect, "first", target))[0]
        assert bridge.remote_targets("first")[0]["connected"] is True
        assert bridge.remote_targets("second")[0]["connected"] is False
        assert bridge.remote_targets("")[0]["connected"] is False
        assert bridge.remote_targets()[0]["connected"] is True
        bridge.stop()

    async def test_two_invitations_from_one_machine_go_to_who_asked(self):
        app, bridge = self._bridge()
        target = NodeID(bytes.fromhex("ee" * 20))
        rids = {}

        async def request_invite(node, *, form):
            rids[form] = "%016d" % len(rids)
            if len(rids) == 2:              # both are waiting: answered at once
                for rid in sorted(rids.values()):
                    app._emit(InviteIssued(target, rid, "code-" + rid[-1], "short", 0.0))
            return rids[form]
        app.request_invite = request_invite
        short, long = await asyncio.gather(*(asyncio.to_thread(
            bridge.api_invite, target.raw.hex(), form) for form in ("short", "long")))
        assert (short["text"], long["text"]) == (
            "code-" + rids["short"][-1], "code-" + rids["long"][-1])
        # One that is not there is not answered with one that is.
        for rid in ("aa", "bb"):
            app._emit(InviteIssued(target, rid, rid, "short", time.time() + 3601))
        node = target.raw.hex()
        assert bridge.take_invite(node, "cc") is None
        assert bridge.take_invite(node, "bb")["text"] == "bb"
        assert bridge.take_invite("dd" * 20, "aa") is None
        assert bridge.take_invite(node)["text"] == "aa"
        # And the feed says how long it is good for, never what it is.
        said = bridge.snapshot()["log"][-1]["text"]
        assert "1 hour" in said and "bb" not in said
        bridge.stop()

    async def test_an_invitation_refused_says_why_by_its_key(self):
        app, bridge = self._bridge()
        target = NodeID(bytes.fromhex("ee" * 20))

        async def request_invite(node, *, form):
            app._emit(Failure(target, "%016d" % 1, "in its words", "not_allowed"))
            return "%016d" % 1
        app.request_invite = request_invite
        answer = await asyncio.to_thread(bridge.api_invite, target.raw.hex())
        assert (answer["error"], answer["why"]) == ("in its words", "not_allowed")
        bridge.stop()

    async def test_a_machine_that_says_nothing_ends_the_job(self):
        app, bridge = self._bridge()
        node = NodeID(bytes.fromhex("ee" * 20))
        rid = await asyncio.to_thread(bridge.update, node.raw.hex())
        bridge._on_event(CommandOutput(node, rid, "update", "", {"index": 1}))
        bridge._on_event(Failure(node, rid, "that machine did not answer", "no_answer"))
        snapshot = bridge.snapshot()
        assert snapshot["jobs"][-1]["state"] == "failed"
        assert snapshot["jobs"][-1]["why"] == "no_answer"
        assert snapshot["updates"][node.raw.hex()]["running"] is False
        # It was only late: the job is running again.
        bridge._on_event(CommandOutput(node, rid, "update", "hello"))
        assert bridge.snapshot()["jobs"][-1]["state"] == "running"
        bridge._on_event(CommandResult(node, rid, "update", True))
        assert bridge.snapshot()["jobs"][-1]["state"] == "ok"
        bridge.stop()

    async def test_a_running_job_outlives_the_finished_ones(self):
        _app, bridge = self._bridge()
        bridge._job("update", "update", "ee" * 20)
        for index in range(500):
            bridge._job(f"poll-{index}", "status", "ff" * 20)
            bridge._finish(f"poll-{index}", "ok")
        rids = [job["rid"] for job in bridge.snapshot()["jobs"]]
        assert "update" in rids and "poll-499" in rids
        assert len(rids) <= fleet_web.DONE_JOBS + 2
        bridge.stop()

    async def test_a_group_nobody_let_us_update_is_not_a_success(self):
        app, bridge = self._bridge()
        app.state.add_managed("ee" * 20, caps=["status"])
        app.state.set_group("prod", ["ee" * 20])
        answer = await asyncio.to_thread(bridge.update_group, "prod")
        assert answer["ok"] is False and answer["error"]
        assert answer["refused"] == ["ee" * 20] and answer["why"]["ee" * 20]
        assert (await asyncio.to_thread(bridge.update_group, "none"))["ok"] is False
        app.state.add_managed("dd" * 20, caps=["update"])
        app.state.set_group("prod", ["ee" * 20, "dd" * 20])
        answer = await asyncio.to_thread(bridge.update_group, "prod")
        assert answer["ok"] is True and answer["started"] == ["dd" * 20]
        bridge.stop()

    async def test_the_log_setting_is_said_before_the_log_page_is_opened(self):
        app, bridge = self._bridge()
        app.state.add_managed("ee" * 20, caps=["logs"])
        snapshot = bridge.snapshot()
        assert snapshot["log_defaults"]["policy"] == "active"
        assert snapshot["managed"][0]["log_policy"] == {
            "policy": "active", "megabytes": 2.0, "own": []}
        bridge.api_logs_policy("ee" * 20, "always")
        assert bridge.snapshot()["managed"][0]["log_policy"]["own"] == ["policy"]
        bridge.api_logs_policy("ee" * 20, "default")
        bridge.set_log_defaults(policy="never")
        policy = bridge.snapshot()["managed"][0]["log_policy"]
        assert (policy["policy"], policy["own"]) == ("never", [])
        bridge.stop()

    async def test_levels_are_said_once_and_hold_together(self):
        _app, bridge = self._bridge()
        snapshot = bridge.snapshot()
        levels = snapshot["levels"]
        assert levels["see"] == ["status", "logs", "links"]
        assert set(levels["see"]) < set(levels["maintain"])
        assert levels["full"] == ["full"]
        worth = {row["name"]: row["level"] for row in snapshot["capabilities"]}
        assert set(worth) == set(fleet_state.CAPABILITIES)
        order = list(levels)
        for name, caps in levels.items():            # no level hides a bigger one
            assert max(order.index(worth[cap]) for cap in caps) == order.index(name)
        for cap in ("shell", "docker", "provision"):
            assert worth[cap] == "full"
            assert "equivalent to full control" in fleet_state.CAP_DESCRIPTIONS[cap]
        bridge.stop()

    async def test_a_password_waits_for_its_reader_across_a_restart(self):
        store = MemoryStore()
        _app, bridge = self._bridge(store=store)
        bridge._on_event(NodeAdopted(NodeID(bytes.fromhex("cd" * 20)), "h", "l",
                                     "generated-password-123"))
        bridge.stop()
        _app, bridge = self._bridge(store=store)
        assert bridge.waiting_passwords()[0]["node"] == "cd" * 20
        assert "generated" not in json.dumps(bridge.snapshot())
        assert bridge.take_password("cd" * 20)["password"] == "generated-password-123"
        bridge.stop()

    async def test_a_password_read_leaves_the_disk(self, monkeypatch):
        store = MemoryStore()
        state = FleetState(store)
        state.add_password("cd" * 20, "generated-password-123")
        state.read_password("cd" * 20)
        now = fleet_state.time.time()
        monkeypatch.setattr(fleet_state.time, "time",
                            lambda: now + fleet_state.PASSWORD_GRACE + 1)
        assert state.read_password("cd" * 20) is None
        assert not any(b"generated" in value for value in store.data.values())

    async def test_an_upload_over_a_file_needs_to_be_told(self):
        app, bridge = self._bridge()
        node = "ee" * 20
        app.state.add_managed(node, caps=["shell"])
        written, folder = [], {"path": "/d", "entries": [{"name": "a"}]}

        async def list_files(_node, _path):
            return folder

        async def write_file(_node, _path, name, _uid, _offset, _data, _final,
                             overwrite):
            written.append((name, overwrite))
            return {"done": True}

        async def read_file(_node, path, _offset=0):
            if path == "/d/b":
                return {"data": b""}
            raise fleet.FileTransferError("no such file")
        app.list_files, app.write_file = list_files, write_file
        app.read_file = read_file
        upload = lambda name, **how: asyncio.to_thread(      # noqa: E731
            bridge.files_upload, node, "", name, b"x", **how)
        with pytest.raises(fleet.FileTransferError, match="already there"):
            await upload("a")
        await upload("a", overwrite=True)
        await upload("c")
        folder["truncated"] = 3                       # a listing cut short
        with pytest.raises(fleet.FileTransferError, match="already there"):
            await upload("b")
        await upload("c")
        assert written == [("a", True), ("c", False), ("c", False)]
        bridge.stop()

    async def test_only_a_shell_a_page_reads_is_kept(self):
        app, bridge = self._bridge()
        said = []

        async def attend(sid):
            said.append(sid)
        app.attend_shell = attend
        for index in range(3):
            bridge._open_shell_record("%032x" % index, "ee" * 20)
        bridge._shells["%032x" % 0]["read_at"] -= fleet_web._SHELL_WATCHED + 1
        bridge._shells["%032x" % 1]["read_at"] -= fleet_web._SHELL_WATCHED + 1
        bridge.shell_data("%032x" % 1)
        bridge._shells["%032x" % 2]["open"] = False
        await bridge._attend_shells()
        assert said == [(1).to_bytes(16, "big")]
        bridge.stop()

    async def test_a_new_shell_drops_an_ended_one_first(self):
        _app, bridge = self._bridge()
        for index in range(fleet_web.MAX_SHELLS):
            bridge._open_shell_record("%032x" % index, "ee" * 20)
        bridge._shells["%032x" % 5]["open"] = False
        bridge._open_shell_record("ff" * 16, "ee" * 20)
        assert "%032x" % 0 in bridge._shells and "%032x" % 5 not in bridge._shells
        bridge.stop()


class TestGroupNames:
    def test_a_new_group_does_not_empty_the_one_of_that_name(self):
        state = FleetState()
        state.set_group("prod", ["ee" * 20])
        assert state.set_group("prod", [], create=True) is None
        assert "already" in state.refusal
        assert state.groups()[0]["nodes"] == ["ee" * 20]
        assert state.set_group("prod", [])["nodes"] == []       # an edit still is

    def test_a_rename_that_is_refused_loses_nothing(self):
        store = MemoryStore()
        state = FleetState(store)
        state.set_group("prod", ["ee" * 20])
        state.set_group("test", ["dd" * 20])
        assert state.rename_group("prod", "test") is None and state.refusal
        assert state.rename_group("prod", "\x00") is None
        assert state.rename_group("none", "new") is None
        assert [g["name"] for g in state.groups()] == ["prod", "test"]
        assert state.rename_group("prod", "prod")["nodes"] == ["ee" * 20]
        at = state.groups()[0]["at"]
        assert state.rename_group("prod", "live")["nodes"] == ["ee" * 20]
        for ledger in (state, FleetState(store)):
            assert {g["name"]: g["nodes"] for g in ledger.groups()} \
                == {"live": ["ee" * 20], "test": ["dd" * 20]}
        assert next(g["at"] for g in state.groups() if g["name"] == "live") == at

"""
Console tests for the fleet page and the built-in app toggles.

Two boundaries are checked here. First, the usual console one: nothing under
``/api/fleet/*`` is reachable without a session, and a disabled app is a 404 rather than a half-wired surface. Second, the toggle
itself — enabling an app must actually start it, disabling must stop it and take
its page away, and uninstalling must purge its drawer.

A real server runs on an ephemeral loopback port and every HTTP call goes
through a worker thread, so the event loop stays free to service the console's
``run_coroutine_threadsafe`` bridge (a synchronous call from the loop thread
would deadlock against it).
"""
import asyncio
import base64
import json
import os
import tempfile
import threading
import time

import pytest

from src.app_registry import FLEET_APP_ID, AppHost, AppRegistry
from src.apps.fleet import CommandResult, FleetApp, Failure, StatusReceived
from src.apps.fleet_state import FleetState
from src.apps.fleet_web import FleetBridge
from src.crypto import CryptoIdentity
from src.node import MeshNode
from src.node_id import NodeID
from src.proto2 import codes
from src import webconsole
from src.webconsole import WebConsole
from tests.conftest import make_manager
from tests.test_webconsole import _login, _op as ask_operation, _request, PW


class StubClient:
    """Stands in for the connector: records sends, never yields inbound data."""

    def __init__(self):
        self.sent = []

    async def send(self, target, payload):
        self.sent.append((target, payload))

    async def recv(self):
        await asyncio.Event().wait()

    async def close(self):
        pass


class _StubApp:
    """Just enough of the app for the bridge's own bookkeeping.

    The shell buffer and the wait on it touch nothing else: a whole node and a
    console to prove a condition variable would be a slower test proving less.
    """

    def __init__(self):
        self.state = FleetState()
        self.node_id = NodeID(b"\x11" * 20)

    def add_listener(self, _listener):
        pass

    def remove_listener(self, _listener):
        pass


async def _make(enabled=False, state_dir=None):
    """A node + console with the fleet app wired through an AppHost."""
    node = MeshNode(transport_manager=make_manager())
    registry = AppRegistry(state_dir)
    if enabled:
        registry.set_enabled("fleet", True)
    host = AppHost(registry, app_storage=node.app_storage)
    built = {}

    def factory():
        async def build():
            identity = CryptoIdentity()
            node_id = NodeID.from_public_key(identity.dsa_public_key)
            app = FleetApp(StubClient(), node.app_auth(FLEET_APP_ID),
                           state=FleetState(), auto_status=False)
            built["app"] = app
            return app, FleetBridge(app)
        return build

    host.register("fleet", factory())
    await host.apply()
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                         password=PW, app_host=host)
    console.start(loop=asyncio.get_running_loop())
    return node, console, host, built


async def _post(console, path, token, body, headers=None):
    return await asyncio.to_thread(_request, console, "POST", path, token, body,
                                   None, False, None, headers)


async def _op(console, name, params, token):
    return await asyncio.to_thread(ask_operation, console, name, params, token)


async def _get(console, path, token=None, headers=None):
    return await asyncio.to_thread(_request, console, "GET", path, token, None,
                                   None, False, None, headers)


class TestTheTerminalPage:
    """`/term` rides with the fleet app: no fleet, no page — the same rule as
    every other sub-page, so a console with the app off has no dead route."""

    async def test_it_is_served_only_when_the_app_runs(self):
        node, console, host, _ = await _make(enabled=False)
        try:
            for path in ("/term", "/term.js", "/term.css"):
                status, _, _, _ = await _get(console, path)
                assert status == 404
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_the_page_is_public_and_its_api_is_not(self):
        """Like /fleet: the markup is public, the session guards every call it
        makes. A login form behind a login is not a login form."""
        node, console, host, _ = await _make(enabled=True)
        try:
            for path in ("/term", "/term.js", "/term.css"):
                status, _, body, _ = await _get(console, path)
                assert status == 200 and body
            status, _, _, _ = await _get(console, "/api/fleet/files?node="
                                         + "ee" * 20)
            assert status == 401
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestFileRoutes:
    async def test_they_need_a_session_and_a_real_node(self):
        node, console, host, _built = await _make(enabled=True)
        try:
            status, _, _, _ = await _get(console, "/api/fleet/files?node=zz")
            assert status == 401
            _status, token = await _login(console)
            for path in ("/api/fleet/files?node=nothex",
                         "/api/fleet/file?node=nothex&path=/tmp"):
                status, _, _, data = await _get(console, path, token)
                assert status == 400 and "node" in data["error"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_node_that_granted_nothing_is_refused_here(self):
        """Refused by this console, before it costs a round trip: an operation
        that can only come back denied is one to stop at home."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            built["app"].state.add_managed("ee" * 20, caps=["status"])
            status, _, _, data = await _get(
                console, "/api/fleet/files?node=" + "ee" * 20, token)
            assert status == 502 and "has not granted" in data["error"]
            status, _, _, data = await _post(console, "/api/fleet/mkdir", token,
                                             {"node": "ee" * 20, "path": "/tmp",
                                              "name": "x"})
            assert status == 502 and "has not granted" in data["error"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_an_upload_without_a_file_is_a_bad_request(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            built["app"].state.add_managed("ee" * 20, caps=["shell"])
            status, _, _, data = await _post(console, "/api/fleet/upload", token,
                                             {"node": "ee" * 20, "path": "/tmp"})
            assert status == 400 and "file" in data["error"]
            status, _, _, data = await _post(console, "/api/fleet/upload", token,
                                             {"node": "ee" * 20, "path": "/tmp",
                                              "data": "aGk=", "name": ""})
            assert status == 400 and "name" in data["error"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_shell_can_be_found_by_node_rather_than_by_sid(self):
        """The terminal page has just asked for a shell and knows the node, not
        the session — the open answers asynchronously."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, _ = await _get(
                console, "/api/fleet/shell?node=" + "ee" * 20, token)
            assert status == 404
            bridge = host.bridge("fleet")
            bridge._open_shell_record("ab" * 16, "ee" * 20)
            status, _, _, data = await _get(
                console, "/api/fleet/shell?node=" + "ee" * 20, token)
            assert status == 200 and data["sid"] == "ab" * 16
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestANodeThatIsNotText:
    """`node` is read once at the top of the fleet routes and used as a key and
    a path part further down. An object or a list there got as far as a dict
    lookup and came back as the interpreter's own message."""

    ROUTES = ("update", "status", "revoke", "mkdir", "stacks", "scan", "shell",
              "password", "invite", "enrol", "approve", "deny", "caps-set")

    async def test_it_is_refused_as_a_bad_node_and_never_as_an_exception(self):
        node, console, host, _built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            for route in self.ROUTES:
                for value in ({"a": 1}, [1, 2], 5, True):
                    status, _, _, data = await _post(
                        console, "/api/fleet/" + route, token, {"node": value})
                    assert status == 400, (route, value, status, data)
                    assert data["error"] == "bad node id"
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_the_id_spelling_is_checked_the_same_way(self):
        node, console, host, _built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, data = await _post(console, "/api/fleet/update", token,
                                             {"id": ["ee" * 20]})
            assert status == 400 and data["error"] == "bad node id"
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestDisabledApp:
    async def test_fleet_api_is_absent_when_disabled(self):
        node, console, host, _ = await _make(enabled=False)
        try:
            _status, token = await _login(console)
            status, _, _, _ = await _get(console, "/api/fleet/state", token)
            assert status == 404
            status, _, _, _ = await _get(console, "/fleet")
            assert status == 404
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_fleet_api_requires_auth_when_enabled(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            status, _, _, _ = await _get(console, "/api/fleet/state")
            assert status == 401
            status, _, _, _ = await _post(console, "/api/fleet/enrol", None,
                                          {"node": "aa" * 20, "caps": ["status"]})
            assert status == 401
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestAppToggles:
    async def test_enable_starts_the_app_and_serves_its_page(self):
        node, console, host, built = await _make(enabled=False)
        try:
            _status, token = await _login(console)
            status, _, _, body = await _op(
                console, "apps.set", {"app": "fleet", "action": "enable"}, token)
            assert status == 200
            entry = next(a for a in body["apps"] if a["id"] == "fleet")
            assert entry["enabled"] is True and entry["running"] is True
            status, _, _, snapshot = await _get(console, "/api/fleet/state", token)
            assert status == 200 and len(snapshot["me"]) == 40
            status, _, page, _ = await _get(console, "/fleet")
            assert status == 200 and b"NMesh" in page
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_disable_stops_the_app_and_takes_the_page_away(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            assert (await _get(console, "/api/fleet/state", token))[0] == 200
            status, _, _, body = await _op(
                console, "apps.set", {"app": "fleet", "action": "disable"}, token)
            assert status == 200
            entry = next(a for a in body["apps"] if a["id"] == "fleet")
            assert entry["running"] is False
            assert (await _get(console, "/api/fleet/state", token))[0] == 404
            assert (await _get(console, "/fleet"))[0] == 404
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_toggle_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as data:
            node, console, host, _ = await _make(enabled=False, state_dir=data)
            try:
                _status, token = await _login(console)
                await _op(
                console, "apps.set", {"app": "fleet", "action": "enable"}, token)
            finally:
                console.stop()
                await host.stop_all()
                await node.stop()
            assert AppRegistry(data).is_enabled("fleet") is True

    async def test_uninstall_purges_the_drawer(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            node.app_store_put(FLEET_APP_ID, "fleet-state", b"a ledger")
            assert node.app_store_get(FLEET_APP_ID, "fleet-state") is not None
            _status, token = await _login(console)
            status, _, _, _ = await _op(
                console, "apps.set", {"app": "fleet", "action": "uninstall"}, token)
            assert status == 200
            # Uninstall means the state is gone, not just the wiring.
            assert node.app_store_get(FLEET_APP_ID, "fleet-state") is None
            assert host.registry.is_enabled("fleet") is False
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_unknown_app_is_refused(self):
        node, console, host, _ = await _make()
        try:
            _status, token = await _login(console)
            for app in ("../etc", "", 5):
                status, _, _, _ = await _op(
                    console, "apps.set", {"app": app, "action": "enable"}, token)
                assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_apps_appear_in_the_state_snapshot(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            _s, _h, _b, snapshot = await _get(console, "/api/state", token)
            names = {a["id"] for a in snapshot["apps"]}
            assert {"chat", "fleet"} <= names
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestFleetRoutes:
    async def test_snapshot_shape(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            _s, _h, _b, snapshot = await _get(console, "/api/fleet/state", token)
            for key in ("me", "managed", "operators", "pending_in",
                        "capabilities", "host", "log"):
                assert key in snapshot
            assert {c["name"] for c in snapshot["capabilities"]} >= {"status",
                                                                    "shell"}
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_enrol_validates_its_input(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            for body in ({"node": "nothex", "caps": ["status"]},
                         {"node": "aa" * 20, "caps": []},
                         {"node": "aa" * 20, "caps": ["root"]},
                         {"node": "", "caps": ["status"]}):
                status, _, _, _ = await _post(console, "/api/fleet/enrol", token,
                                              body)
                assert status == 400, body
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_enrol_reaches_the_app(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            target = "bb" * 20
            status, _, _, _ = await _post(console, "/api/fleet/enrol", token,
                                          {"node": target, "caps": ["status"],
                                           "label": "lab"})
            assert status == 200
            pending = built["app"].state.pending_out()
            assert [p["id"] for p in pending] == [target]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_caps_routes_reach_the_ledger(self):
        """The three rights routes, over HTTP: what a human here may set, and
        what a node we manage may only ask for."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            app = built["app"]
            peer = "cc" * 20
            app.state.add_operator(peer, b"\x01" * 32, caps=["status"],
                                   label="boss")
            status, _, _, _ = await _post(console, "/api/fleet/caps-set", token,
                                          {"node": peer,
                                           "caps": ["status", "update"]})
            assert status == 200
            assert app.state.allows(peer, "update") is True

            # Nothing to change on a node we do not manage.
            status, _, _, _ = await _post(console, "/api/fleet/caps-request",
                                          token, {"node": "dd" * 20,
                                                  "caps": ["shell"]})
            assert status == 400
            status, _, _, _ = await _post(console, "/api/fleet/caps-drop", token,
                                          {"node": "dd" * 20, "caps": ["shell"]})
            assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_nothing_ticked_grants_nothing_through_the_route(self):
        """The dialog says "what you leave ticked is exactly what it holds". An
        empty list came back as everything the stranger had asked for."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            app, peer = built["app"], "cc" * 20
            for ticked in ([], ["statsu"], "full"):
                app.state.add_pending_in(peer, b"\x01" * 32, caps=["full"],
                                         label="x", proof=b"")
                status, _, _, answer = await _post(
                    console, "/api/fleet/approve", token,
                    {"node": peer, "caps": ticked})
                assert status == 400 and answer["ok"] is False and answer["error"]
                assert app.state.operator(peer) is None, ticked
                assert await asyncio.to_thread(
                    console._fleet.approve, peer, ticked) is False
                assert app.state.operator(peer) is None, ticked
            status, _, _, answer = await _post(
                console, "/api/fleet/approve", token, {"node": peer, "caps": ["full"]})
            assert status == 200 and answer["ok"] is True and "error" not in answer
            assert app.state.operator(peer)["caps"] == ["full"]
            # And a rights change with no list in it is not "no rights".
            status, _, _, answer = await _post(
                console, "/api/fleet/caps-set", token, {"node": peer})
            assert status == 400 and answer["error"]
            assert app.state.operator(peer)["caps"] == ["full"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_request_turned_down_and_a_relation_ended_reach_the_ledger(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            state, asking, boss = built["app"].state, "cc" * 20, "dd" * 20
            state.add_pending_in(asking, b"\x01" * 32, caps=["full"], label="x",
                                 proof=b"")
            state.add_operator(boss, b"\x02" * 32, caps=["status"], label="boss")
            status, _, _, answer = await _post(
                console, "/api/fleet/deny", token, {"node": asking})
            assert status == 200 and answer["ok"] is True
            assert state.pending_in() == [] and state.operator(asking) is None
            assert state.allows(boss, "status") is True
            status, _, _, answer = await _post(
                console, "/api/fleet/revoke", token, {"node": boss})
            assert status == 200 and answer["ok"] is True
            assert state.allows(boss, "status") is False
            # Said once: there is nothing left to do it to.
            for route, peer in (("deny", asking), ("revoke", boss)):
                status, _, _, answer = await _post(
                    console, "/api/fleet/" + route, token, {"node": peer})
                assert status in (400, 404) and answer["ok"] is False
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_refused_action_says_so_in_one_shape(self):
        """``ok`` false and a sentence, whatever the route: a page reading
        neither announced success on the actions that had been refused."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            built["app"]._repo_root = "/nowhere"
            stranger, target = "dd" * 20, [{"ip": "192.0.2.5"}]
            deploy = {"targets": target, "username": "bob", "password": "x"}
            for route, body in (
                    ("enrol", {"node": stranger, "caps": []}),
                    ("approve", {"node": stranger, "caps": ["status"]}),
                    ("deny", {"node": stranger}),
                    ("revoke", {"node": stranger}),
                    ("caps-request", {"node": stranger, "caps": ["shell"]}),
                    ("caps-drop", {"node": stranger, "caps": ["shell"]}),
                    ("caps-set", {"node": stranger, "caps": ["shell"]}),
                    ("scan", {"node": "nothex"}),
                    ("provision", {"targets": []}),
                    ("provision", dict(deploy, caps=[])),
                    ("provision", dict(deploy, caps=["statut"])),
                    ("provision", dict(deploy, node=stranger, caps=[])),
                    ("input", {"node": stranger, "sid": "zz", "data": ""}),
                    ("docker", {"node": stranger, "op": "stacks"}),
                    ("groups", {"op": "remove", "group": "none"}),
                    ("no-such-action", {"node": stranger})):
                status, _, _, answer = await _post(console, "/api/fleet/" + route,
                                                   token, body)
                assert status in (400, 404, 502), (route, body, answer)
                assert answer["ok"] is False, (route, answer)
                assert answer["error"].strip(), (route, answer)
            status, _, _, answer = await _post(console, "/api/fleet/status", token,
                                               {"node": stranger})
            assert status == 200 and answer["ok"] is True and answer["rid"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_caps_routes_refuse_junk(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            peer = "cc" * 20
            built["app"].state.add_operator(peer, b"\x01" * 32, caps=["status"])
            for route, body in (("caps-set", {"node": "nothex", "caps": ["status"]}),
                                ("caps-set", {"node": peer, "caps": ["root"]}),
                                ("caps-request", {"node": peer, "caps": []}),
                                ("caps-drop", {"node": peer, "caps": "shell"})):
                status, _, _, _ = await _post(console, "/api/fleet/" + route,
                                              token, body)
                assert status == 400, (route, body)
            # An unknown capability must not have quietly become a grant.
            assert set(built["app"].state.operator(peer)["caps"]) == {"status"}
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_remote_targets_lists_only_manage_grants(self):
        """The context selector offers only what has been granted."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            state = built["app"].state
            managed = "ee" * 20
            other = "ff" * 20
            state.add_managed(managed, caps=["status", "manage"], label="edge")
            state.add_managed(other, caps=["status"], label="sensor")
            _s, _h, _b, data = await _get(console, "/api/remote/targets", token)
            assert data["available"] is True
            ids = [entry["id"] for entry in data["targets"]]
            assert ids == [managed]
            assert data["targets"][0]["connected"] is False
            # The page has to know which of two things to ask for.
            assert data["targets"][0]["passwordless"] is False
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_remote_routes_need_a_session_and_a_grant(self):
        node, console, host, built = await _make(enabled=True)
        try:
            # No session at all.
            status, _, _, _ = await _get(console, "/api/remote/targets", None)
            assert status == 401
            _status, token = await _login(console)
            # A node we do not manage cannot be connected to.
            status, _, _, data = await _post(console, "/api/remote/connect", token,
                                             {"node": "ee" * 20, "password": "x" * 12})
            assert status == 403 and "granted" in data["error"]
            # `manage` alone does not make the password optional.
            built["app"].state.add_managed("ee" * 20, caps=["manage"])
            status, _, _, data = await _post(console, "/api/remote/connect", token,
                                             {"node": "ee" * 20})
            assert status == 403 and "password" in data["error"]
            # Nor is a real node id.
            status, _, _, _ = await _post(console, "/api/remote/connect", token,
                                          {"node": "nothex", "password": "x" * 12})
            assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_passwordless_grant_connects_with_no_password(self):
        """A machine this operator provisioned never had a password they could
        type: the grant is the key, and the page must be able to use it."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            target = "ee" * 20
            built["app"].state.add_managed(target,
                                           caps=["manage", "passwordless"])

            async def session(node_id):
                assert node_id.raw.hex() == target
                return "granted-token"

            built["app"].console_session = session
            status, _, _, data = await _post(console, "/api/remote/connect",
                                             token, {"node": target})
            assert status == 200 and data["ok"] is True
            _s, _h, _b, targets = await _get(console, "/api/remote/targets", token)
            row = targets["targets"][0]
            assert row["passwordless"] is True and row["connected"] is True
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_the_context_header_without_a_session_is_refused(self):
        """With no remote session the request is refused — never run locally.
        An ignored header would act on the wrong machine."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            built["app"].state.add_managed("ee" * 20, caps=["manage"])
            status, _, _, data = await _get(console, "/api/state", token,
                                            headers={"X-NMesh-Node": "ee" * 20})
            assert status == 409
            assert "connect" in data["error"]
            status, _, _, _ = await _get(console, "/api/state", token,
                                         headers={"X-NMesh-Node": "nothex"})
            assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_our_own_id_in_the_header_stays_local(self):
        """Naming ourselves is not a round trip through the mesh."""
        node, console, host, _built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, data = await _get(console, "/api/state", token,
                                            headers={"X-NMesh-Node": node.id.raw.hex()})
            assert status == 200 and data["id"] == node.id.raw.hex()
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_shell_input_requires_valid_base64(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            for data in ("not base64!!", 5, None, "=="):
                status, _, _, _ = await _post(
                    console, "/api/fleet/input", token,
                    {"node": "aa" * 20, "sid": "cc" * 16, "data": data})
                assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_page_that_says_nothing_gets_the_shape_it_always_got(self):
        """A page from before this change, against a node from after it. That is
        the case a version number exists for."""
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, data = await _get(console, "/api/fleet/state", token)
            assert status == 200
            # The flat shape, with every key where it has always been.
            for key in ("managed", "operators", "capabilities", "host", "jobs",
                        "groups", "log", "log_seq"):
                assert key in data, key
            assert "sections" not in data
            # …and it says who answered, which is the half the page needs to
            # notice that the node updated under it.
            assert data["build"] and data["proto"] == 1
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_page_that_asks_for_sections_gets_only_what_moved(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, first = await _get(
                console, "/api/fleet/state?proto=2", token)
            assert status == 200 and first["proto"] == 2 and first["full"] is True
            assert "managed" in first["sections"]
            have = ",".join(f"{name}:{rev}" for name, rev in first["revs"].items())
            # Nothing moved: nothing comes back.
            status, _, _, again = await _get(
                console, f"/api/fleet/state?proto=2&have={have}", token)
            assert again["sections"] == {} and again["full"] is False
            # One thing moved: one thing comes back.
            built["app"].state.add_managed("ee" * 20, caps=["status"], label="one")
            status, _, _, delta = await _get(
                console, f"/api/fleet/state?proto=2&have={have}", token)
            assert set(delta["sections"]) == {"managed"}
            assert delta["sections"]["managed"][0]["id"] == "ee" * 20
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_claim_that_cannot_be_read_is_answered_in_full(self):
        """Always correct, and only ever slower — which is the right way round
        for something a browser sends."""
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, data = await _get(
                console, "/api/fleet/state?proto=2&have=nonsense%3Bdrop", token)
            assert status == 200
            assert "managed" in data["sections"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_held_read_answers_the_moment_the_pty_speaks(self):
        """The latency a terminal has is whatever it waits before asking again.
        A held read has none: it answers on the byte, not on the next tick."""
        bridge = FleetBridge(_StubApp())
        bridge._open_shell_record("ab" * 16, "ee" * 20)

        def speak():
            time.sleep(0.05)
            bridge._append_shell("ab" * 16, b"hello")

        threading.Thread(target=speak, daemon=True).start()
        started = time.monotonic()
        answer = bridge.wait_shell("ab" * 16, 0, 5.0)
        assert time.monotonic() - started < 2.0
        assert base64.b64decode(answer["data"]) == b"hello"

    async def test_a_held_read_returns_at_once_when_there_is_backlog(self):
        """Holding a read that already has an answer would add exactly the
        latency the hold exists to remove."""
        bridge = FleetBridge(_StubApp())
        bridge._open_shell_record("ab" * 16, "ee" * 20)
        bridge._append_shell("ab" * 16, b"already here")
        started = time.monotonic()
        answer = bridge.wait_shell("ab" * 16, 0, 5.0)
        assert time.monotonic() - started < 1.0
        assert base64.b64decode(answer["data"]) == b"already here"

    async def test_a_held_read_gives_up_rather_than_parking_for_ever(self):
        """Every hold is a thread of the console's server. Bounded in time, like
        every other thing here that waits."""
        bridge = FleetBridge(_StubApp())
        bridge._open_shell_record("ab" * 16, "ee" * 20)
        started = time.monotonic()
        answer = bridge.wait_shell("ab" * 16, 0, 0.2)
        assert 0.15 < time.monotonic() - started < 3.0
        assert answer["data"] == ""

    async def test_a_held_read_of_an_unknown_session_does_not_wait(self):
        """There is nothing to wait for: no session ever produces bytes under a
        sid nobody opened."""
        bridge = FleetBridge(_StubApp())
        started = time.monotonic()
        assert bridge.wait_shell("ff" * 16, 0, 5.0) is None
        assert time.monotonic() - started < 1.0

    async def test_waiting_for_a_shell_to_open_answers_when_it_does(self):
        """Opening answers asynchronously over the mesh; the page would
        otherwise spend several requests discovering that."""
        bridge = FleetBridge(_StubApp())

        def opened():
            time.sleep(0.05)
            bridge._open_shell_record("ab" * 16, "ee" * 20)

        threading.Thread(target=opened, daemon=True).start()
        assert bridge.wait_shell_open("ee" * 20, 5.0) == "ab" * 16
        assert bridge.wait_shell_open("11" * 20, 0.2) == ""

    async def test_a_shell_is_found_by_the_request_that_opened_it(self):
        """Reading by node picked up whichever shell on that machine was newest
        — a forgotten one from another tab as readily as the one just asked
        for. The request's own id names exactly one."""
        bridge = FleetBridge(_StubApp())
        bridge._open_shell_record("aa" * 16, "ee" * 20, "rid-old")

        def opened():
            time.sleep(0.05)
            bridge._open_shell_record("ab" * 16, "ee" * 20, "rid-new")

        threading.Thread(target=opened, daemon=True).start()
        assert bridge.wait_shell_rid("rid-new", 5.0) == ("ab" * 16, "")
        assert bridge.wait_shell_rid("rid-none", 0.2) == ("", "")

    async def test_a_refused_shell_says_why_instead_of_timing_out(self):
        """A refusal from the far node used to be invisible: the page read by
        node, found nothing, and tried twenty times before saying the session
        was gone. The reason was in the job all along."""
        bridge = FleetBridge(_StubApp())
        bridge._job("rid-1", "shell", "ee" * 20)

        def refused():
            time.sleep(0.05)
            bridge._finish("rid-1", "failed", "too many open shells")

        threading.Thread(target=refused, daemon=True).start()
        started = time.monotonic()
        assert bridge.wait_shell_rid("rid-1", 5.0) == ("", "too many open shells")
        assert time.monotonic() - started < 2.0

    async def test_the_route_answers_a_refused_open_with_its_reason(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            bridge = host.bridge("fleet")
            bridge._job("rid-2", "shell", "ee" * 20)
            bridge._finish("rid-2", "failed", "that node has not granted a shell")
            status, _, _, data = await _get(
                console, "/api/fleet/shell?rid=rid-2&offset=0&wait=1", token)
            assert status == 409
            assert data == {"error": "that node has not granted a shell",
                            "failed": True}
            bridge._open_shell_record("ab" * 16, "ee" * 20, "rid-3")
            bridge._append_shell("ab" * 16, b"prompt$ ")
            status, _, _, data = await _get(
                console, "/api/fleet/shell?rid=rid-3&offset=0&wait=1", token)
            assert status == 200 and data["sid"] == "ab" * 16
            assert base64.b64decode(data["data"]) == b"prompt$ "
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_the_route_holds_only_when_it_is_asked_to(self):
        """`wait=1` is the page saying it will park. Without it the answer is
        immediate, because something else is driving the cadence."""
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            bridge = host.bridge("fleet")
            bridge._open_shell_record("ab" * 16, "ee" * 20)
            started = time.monotonic()
            status, _, _, data = await _get(
                console, "/api/fleet/shell?sid=" + "ab" * 16, token)
            assert status == 200 and data["data"] == ""
            assert time.monotonic() - started < 2.0
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_docker_on_a_node_that_never_granted_it_is_refused_here(self):
        """A request that can only come back denied is a round trip over the
        mesh for nothing, and "not authorised" read thirty seconds later tells
        an operator less than "that node has not granted docker" read now."""
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, data = await _post(
                console, "/api/fleet/docker", token,
                {"node": "ee" * 20, "op": "containers"})
            assert status == 502 and "granted docker" in data["error"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_docker_request_with_no_operation_is_a_bad_request(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, _ = await _post(
                console, "/api/fleet/docker", token, {"node": "ee" * 20})
            assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_groups_are_kept_here_and_never_sent_anywhere(self):
        """A group is this console's own name for a set of machines. Nothing
        about it travels, so the whole of it is a local write."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            app = built["app"]
            app.state.add_managed("ee" * 20, caps=["update"], label="one")
            status, _, _, data = await _post(
                console, "/api/fleet/groups", token,
                {"op": "set", "group": "prod", "nodes": ["ee" * 20]})
            assert status == 200 and data["nodes"] == ["ee" * 20]
            status, _, _, data = await _get(console, "/api/fleet/state", token)
            assert [group["name"] for group in data["groups"]] == ["prod"]
            status, _, _, data = await _post(
                console, "/api/fleet/groups", token,
                {"op": "node", "node": "ee" * 20, "groups": []})
            assert status == 200 and data["groups"] == []
            status, _, _, _ = await _post(
                console, "/api/fleet/groups", token,
                {"op": "remove", "group": "prod"})
            assert status == 200
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_an_unknown_group_operation_is_a_404(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, _ = await _post(
                console, "/api/fleet/groups", token, {"op": "drop", "group": "x"})
            assert status == 404
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_the_stacks_update_brings_up_are_remembered_per_node(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            built["app"].state.add_managed("ee" * 20, caps=["update", "docker"],
                                           label="one")
            status, _, _, data = await _post(
                console, "/api/fleet/stacks", token,
                {"node": "ee" * 20, "stacks": ["site", "; rm -rf /"]})
            assert status == 200 and data["stacks"] == ["site"]
            status, _, _, state = await _get(console, "/api/fleet/state", token)
            entry = [row for row in state["managed"] if row["id"] == "ee" * 20][0]
            assert entry["update_stacks"] == ["site"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_updating_a_group_says_which_nodes_it_started_on(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            app = built["app"]
            app.state.add_managed("ee" * 20, caps=["update"], label="one")
            app.state.add_managed("dd" * 20, caps=["status"], label="two")
            app.state.set_group("prod", ["ee" * 20, "dd" * 20])
            status, _, _, data = await _post(
                console, "/api/fleet/update-group", token, {"group": "prod"})
            # The one without `update` is refused rather than attempted: a
            # request that can only come back denied is noise.
            assert status == 200
            assert data["started"] == ["ee" * 20]
            assert data["refused"] == ["dd" * 20]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_held_read_always_gives_its_slot_back(self):
        """Each hold is a thread of this server, so there is a ceiling on them.
        A slot that leaks is a terminal that silently stops holding after a
        handful of reads and goes back to being slow."""
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            bridge = host.bridge("fleet")
            bridge._open_shell_record("ab" * 16, "ee" * 20)
            bridge._append_shell("ab" * 16, b"already here")
            for _ in range(3):
                # By node, which is the path that finds the session and then
                # answers without a second wait.
                status, _, _, _ = await _get(
                    console, "/api/fleet/shell?node=" + "ee" * 20 + "&wait=1",
                    token)
                assert status == 200
                status, _, _, _ = await _get(
                    console, "/api/fleet/shell?sid=" + "ab" * 16 + "&wait=1",
                    token)
                assert status == 200
            assert console._shell_holds == 0
            # And the one that really waited, for as long as it did.
            bridge._open_shell_record("cd" * 16, "dd" * 20)
            waiting = asyncio.create_task(_get(
                console, "/api/fleet/shell?sid=" + "cd" * 16 + "&wait=1", token))
            async with asyncio.timeout(10):
                while not console._shell_holds:
                    await asyncio.sleep(0.01)
            assert not waiting.done()
            bridge._append_shell("cd" * 16, b"at last")
            status, _, _, data = await asyncio.wait_for(waiting, 10)
            assert status == 200 and base64.b64decode(data["data"]) == b"at last"
            assert console._shell_holds == 0
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_every_browser_together_has_a_ceiling_of_held_reads(self):
        """One browser's own share is another test's (`test_webconsole.py`)."""
        node, console, host, _ = await _make(enabled=True)
        try:
            sessions = [f"browser {n}" for n in range(webconsole._MAX_SHELL_HOLDS)]
            assert all(console._hold_shell(session) for session in sessions)
            assert console._hold_shell("one more") is False
            console._release_shell(sessions[0])
            assert console._hold_shell("one more") is True
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_shell_data_for_an_unknown_session(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, _ = await _get(console, "/api/fleet/shell?sid=deadbeef",
                                         token)
            assert status == 404
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_provision_requires_targets_and_user(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            for body in ({"targets": [], "username": "root"},
                         {"targets": [{"ip": "10.0.0.1"}]},
                         {"targets": "nope", "username": "root"},
                         {"targets": [{"ip": "10.0.0.1"}], "username": ""}):
                status, _, _, _ = await _post(console, "/api/fleet/provision",
                                              token, body)
                assert status == 400
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_going_on_without_a_network_takes_a_plain_yes(self):
        node, console, host, _ = await _make(enabled=True)
        asked = []

        async def provision(targets, *, alone=False, **_rest):
            asked.append(alone)
            return [{"host": "192.0.2.5", "ok": True}]
        host.bridge("fleet")._app.provision_local = provision
        try:
            _status, token = await _login(console)
            body = {"targets": [{"ip": "192.0.2.5"}], "username": "root"}
            for said in ({}, {"alone": "yes"}, {"alone": True}):
                assert (await _post(console, "/api/fleet/provision", token,
                                    {**body, **said}))[0] == 200
            assert asked == [False, False, True]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_local_keys_never_return_key_material(self, tmp_path, monkeypatch):
        folder = tmp_path / ".ssh"
        folder.mkdir()
        (folder / "id_test").write_text(TestKeyUpload.KEY)
        monkeypatch.setenv("HOME", str(tmp_path))
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            _s, _h, raw, body = await _get(console, "/api/fleet/keys", token)
            assert [key["name"] for key in body["keys"]] == ["id_test"]
            assert b"PRIVATE KEY" not in raw
            assert TestKeyUpload.KEY.splitlines()[1].encode() not in raw
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestInviteRoute:
    """`POST /api/fleet/invite` is the one fleet route that waits for its own
    answer: what comes back *is* the invitation, and a page cannot poll for a
    secret it has to show exactly once."""

    async def test_it_hands_back_the_invitation_the_node_minted(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            app = built["app"]
            target = "cd" * 20
            code = codes.make_short(1, "93.184.216.7", 9000, 5)
            # Stand in for the far node: the reply arrives as if it had come
            # back over the mesh, against the request id the bridge minted.
            original = app.request_invite

            async def _answer(node_id, *, form="long"):
                rid = await original(node_id, form=form)
                app._on_invite_issued(node_id, {
                    "rid": rid, "form": form, "text": code, "expires_at": 1000.0})
                return rid
            app.request_invite = _answer
            status, _, _, body = await _post(
                console, "/api/fleet/invite", token,
                {"node": target, "form": "short"})
            assert status == 200
            assert body["text"] == code and body["form"] == "short"
            assert body["qr_svg"].startswith("<svg")
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_an_invitation_is_handed_over_once(self):
        """It is a single-use secret. A console that re-serves it leaves it on
        the screen of whoever opens the fleet page next."""
        node, console, host, built = await _make(enabled=True)
        try:
            bridge = host.bridge("fleet")
            from src.apps.fleet import InviteIssued
            bridge._record_invite("cd" * 20, InviteIssued(
                NodeID(bytes.fromhex("cd" * 20)), "aa" * 8, "a secret", "long", 0))
            assert bridge.take_invite("cd" * 20)["text"] == "a secret"
            assert bridge.take_invite("cd" * 20) is None
            # And it never rides along in the polled snapshot.
            assert "a secret" not in json.dumps(bridge.snapshot())
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_it_needs_a_session(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            status, _, _, _ = await _post(console, "/api/fleet/invite", None,
                                          {"node": "cd" * 20})
            assert status == 401
        finally:
            console.stop(); await host.stop_all(); await node.stop()


class TestProvisionedPasswordRoute:
    """A provisioned machine's console password reaches the operator who
    installed it, and is forgotten soon after it was read."""

    def _adopted(self, password="generated-password-123"):
        from src.apps.fleet import NodeAdopted
        return NodeAdopted(NodeID(bytes.fromhex("cd" * 20)), "10.0.0.5",
                           "new box", password)

    async def test_it_is_handed_over_then_forgotten_and_never_polled(self, monkeypatch):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            bridge = host.bridge("fleet")
            bridge._on_event(self._adopted())
            snapshot = json.dumps(bridge.snapshot())
            assert "generated-password-123" not in snapshot
            assert [entry["node"] for entry in bridge.waiting_passwords()] == ["cd" * 20]
            assert "generated-password-123" not in json.dumps(list(bridge._log))
            status, _, _, body = await _post(console, "/api/fleet/password", token,
                                             {"node": "cd" * 20})
            assert status == 200 and body["password"] == "generated-password-123"
            # The answer can be lost with the tab: it can be asked for again...
            status, _, _, again = await _post(console, "/api/fleet/password", token,
                                              {"node": "cd" * 20})
            assert status == 200 and again["forget_at"] == body["forget_at"]
            # ...for a while.
            from src.apps import fleet_state
            now = fleet_state.time.time()
            monkeypatch.setattr(fleet_state.time, "time",
                                lambda: now + fleet_state.PASSWORD_GRACE + 1)
            status, _, _, _ = await _post(console, "/api/fleet/password", token,
                                          {"node": "cd" * 20})
            monkeypatch.undo()
            assert status == 404
            assert bridge.waiting_passwords() == []
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_an_adoption_without_one_holds_nothing(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            bridge = host.bridge("fleet")
            bridge._on_event(self._adopted(password=""))
            assert bridge.waiting_passwords() == []
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_what_it_holds_is_bounded(self):
        from src.apps import fleet_state
        node, console, host, _ = await _make(enabled=True)
        try:
            bridge = host.bridge("fleet")
            from src.apps.fleet import NodeAdopted
            for index in range(fleet_state.MAX_PASSWORDS + 5):
                bridge._on_event(NodeAdopted(
                    NodeID(index.to_bytes(20, "big")), "h", "", "password-%06d" % index))
            assert len(bridge.waiting_passwords()) == fleet_state.MAX_PASSWORDS
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_it_needs_a_session(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            host.bridge("fleet")._on_event(self._adopted())
            status, _, _, _ = await _post(console, "/api/fleet/password", None,
                                          {"node": "cd" * 20})
            assert status == 401
            assert host.bridge("fleet").waiting_passwords()
        finally:
            console.stop(); await host.stop_all(); await node.stop()


class TestOperationTracking:
    """A remote action answers asynchronously. With no tracking, the page has
    no way of saying whether it succeeded, failed, or is still running — which
    is exactly what made a remote scan look like it "did nothing"."""

    async def _bridge(self):
        node = MeshNode(transport_manager=make_manager())
        app = FleetApp(StubClient(), node.app_auth(FLEET_APP_ID),
                       state=FleetState(), auto_status=False)
        bridge = FleetBridge(app)
        bridge.start(asyncio.get_running_loop())
        return node, app, bridge

    async def test_a_started_operation_is_visible_as_running(self):
        node, app, bridge = await self._bridge()
        try:
            rid = await asyncio.to_thread(bridge.status, "aa" * 20)
            job = next(j for j in bridge.snapshot()["jobs"] if j["rid"] == rid)
            assert job == {"rid": rid, "kind": "status", "node": "aa" * 20,
                           "state": "running", "detail": "", "why": "", "at": job["at"]}
        finally:
            bridge.stop()
            await node.stop()

    async def test_a_deployment_that_stopped_says_why_by_its_key(self):
        """The page has a sentence for the key; the words are the other node's."""
        node, app, bridge = await self._bridge()
        try:
            for why, shown in (("not_allowed", "not_allowed"), ("<b>", "")):
                rid = await asyncio.to_thread(bridge.status, "aa" * 20)
                bridge._on_event(CommandResult(
                    src=NodeID(bytes.fromhex("aa" * 20)), rid=rid, kind="provision",
                    ok=False, detail={"results": [{"host": "192.0.2.5", "ok": False,
                                                   "error": "no", "why": why}]}))
                job = next(j for j in bridge.snapshot()["jobs"] if j["rid"] == rid)
                assert (job["state"], job.get("why")) == ("failed", shown)
        finally:
            bridge.stop()
            await node.stop()

    async def test_completion_closes_the_job(self):
        node, app, bridge = await self._bridge()
        try:
            rid = await asyncio.to_thread(bridge.status, "aa" * 20)
            app._emit(StatusReceived(NodeID(bytes.fromhex("aa" * 20)),
                                     {"uptime": 1.0}, rid))
            job = next(j for j in bridge.snapshot()["jobs"] if j["rid"] == rid)
            assert job["state"] == "ok"
        finally:
            bridge.stop()
            await node.stop()

    async def test_a_refusal_shows_as_failed(self):
        node, app, bridge = await self._bridge()
        try:
            rid = await asyncio.to_thread(bridge.scan, "aa" * 20, ["10.0.0.1"])
            app._emit(Failure(NodeID(bytes.fromhex("aa" * 20)), rid,
                              "not authorised for scan"))
            job = next(j for j in bridge.snapshot()["jobs"] if j["rid"] == rid)
            assert job["state"] == "failed"
            assert "not authorised" in job["detail"]
        finally:
            bridge.stop()
            await node.stop()

    async def test_an_answer_that_beats_its_registration_still_lands(self):
        """A nearby peer answers in under a millisecond, before the calling
        thread has even noted the rid. Closing must not depend on that order —
        or the operation stays "in progress" forever."""
        node, app, bridge = await self._bridge()
        try:
            rid = "ff" * 8
            bridge._finish(rid, "ok", "arrived early")   # before the _job
            bridge._job(rid, "scan", "aa" * 20)
            job = next(j for j in bridge.snapshot()["jobs"] if j["rid"] == rid)
            assert job["state"] == "ok" and job["detail"] == "arrived early"
        finally:
            bridge.stop()
            await node.stop()

    async def test_job_table_is_bounded(self):
        node, app, bridge = await self._bridge()
        try:
            from src.apps.fleet_web import MAX_JOBS
            for i in range(MAX_JOBS + 40):
                bridge._job(f"{i:016x}", "status", "aa" * 20)
            assert len(bridge.snapshot()["jobs"]) <= MAX_JOBS
        finally:
            bridge.stop()
            await node.stop()

    async def test_early_completions_are_bounded_too(self):
        node, app, bridge = await self._bridge()
        try:
            from src.apps.fleet_web import MAX_JOBS
            for i in range(MAX_JOBS + 40):
                bridge._finish(f"{i:016x}", "ok")
            assert len(bridge._done_early) <= MAX_JOBS
        finally:
            bridge.stop()
            await node.stop()

    async def test_jobs_appear_in_the_console_snapshot(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            _s, _h, _b, snapshot = await _get(console, "/api/fleet/state", token)
            assert "jobs" in snapshot and isinstance(snapshot["jobs"], list)
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestFullOnThePage:
    """What a page is handed about a managed node: the ticked list to show, and
    what it allows — `full` expanded — to decide which actions it offers."""

    async def test_a_node_granting_full_allows_every_action_on_the_page(self):
        from src.apps.fleet_state import CAPABILITIES
        node, console, host, _ = await _make(enabled=True)
        try:
            bridge = host.bridge("fleet")
            bridge._app.state.add_managed("cd" * 20, caps=["full"])
            bridge._app.state.add_managed("ef" * 20, caps=["status"])
            managed = {row["id"]: row for row in bridge.snapshot()["managed"]}
            assert managed["cd" * 20]["caps"] == ["full"]
            assert managed["cd" * 20]["allows"] == list(CAPABILITIES)
            assert managed["ef" * 20]["allows"] == ["status"]
            relation = bridge.api_relation("cd" * 20)
            assert relation["caps"] == ["full"]
            assert relation["allows"] == list(CAPABILITIES)
            assert bridge.api_relation("ab" * 20)["allows"] == []
        finally:
            console.stop(); await host.stop_all(); await node.stop()


class TestKeyUpload:
    """Importing a key from the console — the only way to give one to a node in
    a container, where `~/.ssh` does not exist."""

    KEY = ("-----BEGIN OPENSSH PRIVATE KEY-----\n"
           "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAA\n"
           "-----END OPENSSH PRIVATE KEY-----\n")

    async def test_upload_then_list_then_remove(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, body = await _post(console, "/api/fleet/keys", token,
                                             {"name": "laptop", "data": self.KEY})
            assert status == 200 and body["ok"] is True
            key_id = body["key"]["id"]
            assert body["key"]["name"] == "laptop"

            _s, _h, raw, listing = await _get(console, "/api/fleet/keys", token)
            assert b"PRIVATE KEY" not in raw          # metadata only, ever
            assert any(k["id"] == key_id for k in listing["keys"])

            status, _, _, body = await _post(console, "/api/fleet/keys-remove",
                                             token, {"id": key_id})
            assert status == 200
            assert not any(k["id"] == key_id for k in body["keys"])
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_base64_upload_is_accepted(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            encoded = "b64:" + base64.b64encode(self.KEY.encode()).decode()
            status, _, _, body = await _post(console, "/api/fleet/keys", token,
                                             {"name": "k", "data": encoded})
            assert status == 200 and body["ok"] is True
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_junk_is_refused(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            for data in ("hello", "", None, 42,
                         "ssh-ed25519 AAAAC3Nz me@host"):
                status, _, _, body = await _post(console, "/api/fleet/keys",
                                                 token, {"name": "k", "data": data})
                assert status == 400 and body["ok"] is False
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_upload_requires_a_session(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            status, _, _, _ = await _post(console, "/api/fleet/keys", None,
                                          {"name": "k", "data": self.KEY})
            assert status == 401
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_uploaded_key_is_offered_for_provisioning(self):
        """The bridge has to resolve the chosen id into *material*, since the
        machine that will use it has no path to that file."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            _s, _h, _b, body = await _post(console, "/api/fleet/keys", token,
                                           {"name": "k", "data": self.KEY})
            bridge = host.bridge("fleet")
            path, material = bridge._resolve_key(body["key"]["id"], None)
            assert path is None and material == self.KEY
            # A key from disk travels the other way, by its path.
            path, material = bridge._resolve_key("file:/home/me/.ssh/id", None)
            assert path == "/home/me/.ssh/id" and material is None
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestAppApiOverHttp:
    """The single door, seen from the browser. What matters here is that it is
    still a door: authenticated, only for what an app declared, and no wider
    than the app's own rules."""

    async def test_the_catalogue_needs_a_session(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            status, _, _, _ = await _get(console, "/api/app-api")
            assert status == 401
            status, _, _, _ = await _post(console, "/api/app-call", None,
                                          {"app": "fleet", "op": "relation",
                                           "args": {"node": "ab" * 20}})
            assert status == 401
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_the_catalogue_lists_the_running_apps(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, body = await _get(console, "/api/app-api", token)
            assert status == 200
            apps = {entry["app"]: entry for entry in body["apps"]}
            assert "fleet" in apps
            names = {op["name"] for op in apps["fleet"]["operations"]}
            assert names == {"relation", "enrol", "request", "invite",
                             "logs_policy", "map_targets", "map_overlay",
                             "map_links"}
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_a_disabled_app_offers_nothing_and_answers_nothing(self):
        node, console, host, _ = await _make(enabled=False)
        try:
            _status, token = await _login(console)
            _s, _h, _b, body = await _get(console, "/api/app-api", token)
            assert body["apps"] == []
            status, _, _, body = await _post(console, "/api/app-call", token,
                                             {"app": "fleet", "op": "relation",
                                              "args": {"node": "ab" * 20}})
            # An app that is not running exposes nothing, so the operation does
            # not exist here — which is what the control plane calls a 404
            # (`src/control/modules/apps.py`), and what the catalogue above
            # already said.
            assert status == 404 and body["error"]
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_a_declared_read_answers_with_the_ledger(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, body = await _post(console, "/api/app-call", token,
                                             {"app": "fleet", "op": "relation",
                                              "args": {"node": "ab" * 20}})
            assert status == 200 and body["ok"] is True
            result = body["result"]
            assert result["managed"] is False and result["operator"] is False
            assert any(cap["name"] == "status" and cap["description"]
                       for cap in result["capabilities"])
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_an_undeclared_operation_is_refused(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            # Undeclared is *not there*: the method may exist on the bridge and
            # it is still not an operation, so the answer is that there is no
            # such thing rather than that the arguments were wrong.
            for op in ("revoke", "open_shell", "snapshot", "api_relation",
                       "__init__"):
                status, _, _, body = await _post(
                    console, "/api/app-call", token,
                    {"app": "fleet", "op": op, "args": {"node": "ab" * 20}})
                assert status == 404, op
                assert body["error"]
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_a_malformed_call_is_refused_before_the_app_sees_it(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            for payload in ({}, {"app": "fleet"}, {"op": "relation"},
                            {"app": 7, "op": "relation"},
                            {"app": "fleet", "op": "relation", "args": {"node": "nope"}},
                            {"app": "fleet", "op": "relation",
                             "args": {"node": "ab" * 20, "extra": 1}}):
                status, _, _, _ = await _post(console, "/api/app-call", token, payload)
                assert status == 400, payload
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_asking_for_rights_still_goes_through_the_app(self):
        """`enrol` reached this way is the same `enrol` the fleet page calls: it
        sends a request and a human on the other machine answers. Nothing about
        arriving through the app API grants anything."""
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, body = await _post(
                console, "/api/app-call", token,
                {"app": "fleet", "op": "enrol",
                 "args": {"node": "cd" * 20, "caps": ["status"], "label": "nas"}})
            assert status == 200
            # The ledger records a request, never a granted capability.
            state = built["app"].state
            assert state.managed_one("cd" * 20) is None
            assert any(row["id"] == "cd" * 20 for row in state.pending_out())
        finally:
            console.stop(); await host.stop_all(); await node.stop()

    async def test_a_capability_it_never_asked_for_is_refused(self):
        node, console, host, _ = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            status, _, _, body = await _post(
                console, "/api/app-call", token,
                {"app": "fleet", "op": "enrol",
                 "args": {"node": "cd" * 20, "caps": ["root", "everything"]}})
            # clean_caps drops what is not a capability; nothing was asked.
            assert status == 200 and body["result"]["sent"] is False
        finally:
            console.stop(); await host.stop_all(); await node.stop()


class TestRemoteSessionAcrossARestart:
    """A node restarting onto an update forgets every console session.

    The call answered 401, the page read it as "that node threw us out", and
    an operator driving a machine they provisioned — one with no password
    anybody ever typed — was back on their own node with a password field. The
    grant minted the first session, so it mints the next one."""

    NODE = "ab" * 20

    def _bridge(self, *, passwordless=True, issue=None):
        from src.apps import fleet_web
        from src.apps.fleet import ConsoleProxyError, ConsoleProxyTimeout
        app = _StubApp()
        caps = ["manage"] + (["passwordless"] if passwordless else [])
        app.state.add_managed(self.NODE, caps=caps)
        asked = []

        async def console_session(_node):
            asked.append(1)
            outcome = issue() if issue else "fresh"
            if outcome == "silent":
                raise ConsoleProxyTimeout("that node did not answer in time")
            if outcome == "refused":
                raise ConsoleProxyError("not authorised for passwordless")
            return outcome

        app.console_session = console_session
        bridge = FleetBridge(app)
        bridge._call = lambda coro, timeout=None: asyncio.run(coro)
        calls = []

        def raw(_node, token, method, path, body, then=None):
            calls.append(token)
            if token == "stale":
                return 401, "application/json", b'{"error":"unauthorized"}'
            return 200, "application/json", b'{"ok":true}'

        bridge._remote_raw = raw
        bridge._remote[("s", self.NODE)] = {"token": "stale",
                                            "at": time.monotonic()}
        return bridge, asked, calls, fleet_web

    def test_a_passwordless_node_is_driven_on_after_it_restarts(self):
        bridge, asked, calls, _ = self._bridge()
        status, _ctype, _body = bridge.remote_call("s", self.NODE, "POST",
                                                   "/api/control", b"{}")
        assert status == 200
        assert calls == ["stale", "fresh"] and asked == [1]
        assert bridge._remote[("s", self.NODE)]["token"] == "fresh"

    def test_a_node_that_wants_its_password_still_asks_for_it(self):
        bridge, asked, _calls, _ = self._bridge(passwordless=False)
        status, _ctype, _body = bridge.remote_call("s", self.NODE, "POST",
                                                   "/api/control", b"{}")
        assert status == 401 and asked == []
        assert ("s", self.NODE) not in bridge._remote

    def test_a_node_still_coming_back_is_unavailable_not_lost(self, monkeypatch):
        answers = iter(["silent", "fresh"])
        bridge, asked, calls, fleet_web = self._bridge(
            issue=lambda: next(answers))
        status, _c, _b = bridge.remote_call("s", self.NODE, "GET", "/x", None)
        assert status == 502                       # unavailable: keep the context
        assert ("s", self.NODE) in bridge._remote
        # Asked again on a later call, but not on every one: a page asks a lot.
        status, _c, _b = bridge.remote_call("s", self.NODE, "GET", "/x", None)
        assert status == 502 and len(asked) == 1
        monkeypatch.setattr(fleet_web, "REMOTE_REISSUE_EVERY", 0.0)
        status, _c, _b = bridge.remote_call("s", self.NODE, "GET", "/x", None)
        assert status == 200 and len(asked) == 2 and calls[-1] == "fresh"

    def test_a_node_that_refuses_a_new_session_ends_the_old_one(self):
        bridge, _asked, _calls, _ = self._bridge(issue=lambda: "refused")
        status, _c, _b = bridge.remote_call("s", self.NODE, "GET", "/x", None)
        assert status == 502
        assert ("s", self.NODE) not in bridge._remote
        status, _c, _b = bridge.remote_call("s", self.NODE, "GET", "/x", None)
        assert status == 409                       # gone: connect again

"""
Web console tests.

The console is the node's remote management plane, so these focus on the
security boundary: no access without auth, brute-force lockout, bearer-token
enforcement, request-size cap, and that the management actions actually touch
node state. A real server runs on an ephemeral loopback port; HTTP calls run in
a worker thread so the event loop stays free to service the console's
run_coroutine_threadsafe bridge.
"""
import asyncio
import base64
import http.client
import json
import os
import ssl
import stat
import sys
import tempfile
import threading
import time

import pytest

from src import updater, webconsole
from src.node import MeshNode
from src.node_id import NodeID
from src.webconsole import (WebConsole, _Changes, _MAX_STREAMS,
                            _MAX_STREAMS_PER_SESSION, _Stream)
from src.console_throttle import FREE_FAILURES
from src.apps.fleet_console import REPLAY_HEADER
from tests.conftest import make_manager

PW = "correct-horse-battery-staple"


def _key_store(tmp_path):
    """A key store whose scrypt cost is the test's, not the product's.

    The real cost is deliberately expensive — a fraction of a second an operator
    pays once and a guessing rig pays per attempt — and a suite that pays it per
    key pays it for nothing."""
    from src import publisher_key as pk

    class _Cheap(pk.KeyStore):
        def put(self, public_key, secret_key, passphrase, **kwargs):
            kwargs.setdefault("n", 2 ** 8)
            return super().put(public_key, secret_key, passphrase, **kwargs)

    return _Cheap(str(tmp_path / "publisher-keys"))


async def _make_console(**kwargs):
    node = MeshNode(transport_manager=make_manager())
    await node._inject_peer(_FakeAuthPeerTransport())  # give it one peer to show
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                         password=PW, **kwargs)
    console.start(loop=asyncio.get_running_loop())
    return node, console


class _FakeAuthPeerTransport:
    """Minimal transport that never yields packets (keeps a peer 'connected')."""
    def __init__(self):
        self.on_connect = None
    async def connect(self, a): ...
    async def listen(self, a): ...
    async def send(self, p): ...
    async def close(self): ...
    async def receive(self):
        await asyncio.Event().wait()  # block forever


def _request(console, method, path, token=None, body=None, raw=None, tls=False,
             cookie=None, headers=None):
    """Blocking HTTP request — call via asyncio.to_thread."""
    if tls:
        ctx = ssl._create_unverified_context()
        conn = http.client.HTTPSConnection(console.host, console.port,
                                           timeout=8, context=ctx)
    else:
        conn = http.client.HTTPConnection(console.host, console.port, timeout=8)
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = "Bearer " + token
    if cookie:
        headers["Cookie"] = cookie
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    payload = r.read()
    hdrs = {k.lower(): v for k, v in r.getheaders()}
    conn.close()
    try:
        parsed = json.loads(payload) if payload else None
    except Exception:
        parsed = None
    return r.status, hdrs, payload, parsed


async def _login(console, password=PW):
    status, _, _, j = await asyncio.to_thread(
        _request, console, "POST", "/api/login", None, {"password": password})
    return status, (j or {}).get("token")


# ---------------------------------------------------------------------------

class TestAuth:
    async def test_state_requires_auth(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(_request, console, "GET", "/api/state")
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_wrong_password_rejected(self):
        node, console = await _make_console()
        try:
            status, token = await _login(console, "nope")
            assert status == 401 and token is None
        finally:
            console.stop(); await node.stop()

    async def test_login_lockout(self):
        node, console = await _make_console()
        try:
            for _ in range(FREE_FAILURES):
                await _login(console, "wrong")
            # Locked now — even the correct password is refused with 429.
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/login", None, {"password": PW})
            assert status == 429
        finally:
            console.stop(); await node.stop()

    async def test_login_then_state(self):
        node, console = await _make_console()
        try:
            status, token = await _login(console)
            assert status == 200 and token
            status, hdrs, _, snap = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert status == 200
            for key in ("id", "peers", "total", "load", "routing", "uptime",
                        "advertised", "listen", "local_ips", "transports",
                        "listening", "network", "transport_details",
                        "punch_enabled", "join_status", "reachability",
                        "relay_capable", "pending_seeks", "lan_discovery"):
                assert key in snap
            assert snap["id"] == node.id.raw.hex()
            assert "fake" in snap["transports"]
            assert "content-security-policy" in hdrs
        finally:
            console.stop(); await node.stop()

    async def test_a_session_issued_for_a_grant_is_an_ordinary_session(self):
        """The fleet app mints one for an operator granted `passwordless`. It
        skips the password, nothing else: the console's own session rules still
        decide what it opens and when it stops."""
        node, console = await _make_console()
        try:
            token = console.issue_session_for_grant()
            status, _, _, snap = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert status == 200 and snap["id"] == node.id.raw.hex()
            console.revoke_session_for_grant(token)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_no_route_hands_out_a_grant_session(self):
        """It is minted in-process, by a caller that has already checked the
        mesh session, the ledger and a signature. A route would be a token
        anybody on the machine could ask for."""
        node, console = await _make_console()
        try:
            for path in ("/api/session", "/api/remote/session",
                         "/api/login/grant"):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", path, None, {})
                assert status in (401, 404)
        finally:
            console.stop(); await node.stop()

    async def test_bad_token_rejected(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", "not-a-real-token")
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_logout_revokes_token(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await asyncio.to_thread(_request, console, "POST", "/api/logout", token)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_login_sets_session_cookie(self):
        node, console = await _make_console()
        try:
            status, hdrs, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/login", None, {"password": PW})
            assert status == 200
            sc = hdrs.get("set-cookie", "")
            assert sc.startswith(console.cookie_name + "=")
            assert "HttpOnly" in sc and "SameSite=Strict" in sc
            # No TLS here, so the Secure attribute must be absent (else the
            # browser would drop the cookie on the plain-HTTP console).
            assert "Secure" not in sc
        finally:
            console.stop(); await node.stop()

    async def test_cookie_authenticates_without_bearer(self):
        # A refresh sends only the cookie (no Authorization header). It must be
        # accepted on its own — that is the whole point of the session cookie.
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            cookie = console.cookie_name + "=" + token
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", None, None, None, False, cookie)
            assert status == 200
        finally:
            console.stop(); await node.stop()

    async def test_logout_clears_cookie_and_revokes(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            cookie = console.cookie_name + "=" + token
            _, hdrs, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/logout", None, None, None, False, cookie,
                {"Origin": f"http://{console.host}:{console.port}"})
            assert "max-age=0" in hdrs.get("set-cookie", "").lower()
            # The token behind the cookie is revoked, not just the cookie dropped.
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", None, None, None, False, cookie)
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_secure_cookie_under_tls(self):
        node = MeshNode(transport_manager=make_manager())
        console = WebConsole(node, host="127.0.0.1", port=0, use_tls=True, password=PW)
        console.start(loop=asyncio.get_running_loop())
        try:
            _, hdrs, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/login", None, {"password": PW},
                None, True)
            assert "Secure" in hdrs.get("set-cookie", "")
        finally:
            console.stop(); await node.stop()


class TestAppStore:
    async def test_publish_install_uninstall_via_api(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            files = {"main.py": base64.b64encode(b"print('hi')\n").decode()}
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/store/publish", token,
                {"name": "widget", "version": "1.0.0", "files": files})
            assert status == 200 and j["ok"]
            app_id = j["app_id"]

            # The catalog view (computed in Python) shows it as installable.
            status, _, _, view = await asyncio.to_thread(
                _request, console, "GET", "/api/store", token)
            assert status == 200
            entry = next(a for a in view["catalog"] if a["app_id"] == app_id)
            assert entry["state"] == "install" and entry["action"] == "install"

            # Install, then the view flips to installed with no action.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/store/install", token, {"app_id": app_id})
            assert status == 200 and j["ok"]
            _, _, _, view = await asyncio.to_thread(_request, console, "GET", "/api/store", token)
            entry = next(a for a in view["catalog"] if a["app_id"] == app_id)
            assert entry["state"] == "installed" and entry["action"] is None
            assert any(m["app_id"] == app_id for m in view["installed"])

            # Uninstall.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/store/uninstall", token, {"app_id": app_id})
            assert status == 200 and j["ok"]
            _, _, _, view = await asyncio.to_thread(_request, console, "GET", "/api/store", token)
            assert not view["installed"]
        finally:
            console.stop(); await node.stop()

    async def test_store_requires_auth(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(_request, console, "GET", "/api/store")
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_store_action_needs_app_id(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/store/install", token, {})
            assert status == 400
        finally:
            console.stop(); await node.stop()


class TestListEndpoints:
    @pytest.mark.parametrize("path", [
        "/api/nodes?scope=active",
        "/api/nodes?scope=known",
        "/api/store/catalog",
        "/api/store/installed",
    ])
    async def test_lists_require_auth(self, path):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", path)
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_node_scopes_search_ids_and_routing_addresses(self):
        node, console = await _make_console()
        try:
            direct_id = NodeID(b"\x01" * 20)
            known_id = NodeID(b"\x02" * 20)
            peer = node._peers[0]
            peer.authenticated_id = direct_id
            peer.session = object()
            peer.remote_addr = "fake://direct.example:7"
            peer.dsa_pub = b"direct-key"
            peer.last_rtt = 0.01234
            node._routing.add(
                direct_id, ["tcp://Route-Needle.example:9000"], b"route-key")
            node._routing.add(
                known_id, ["spool:///var/drop/address-match"], b"known-key")

            _, token = await _login(console)
            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                "/api/nodes?scope=active&q=route-needle", token)
            assert status == 200
            assert {"items", "total", "limit", "offset"} == set(page)
            assert page["total"] == 1 and page["limit"] == 20 and page["offset"] == 0
            active = page["items"][0]
            assert active["id"] == direct_id.raw.hex()
            assert active["authenticated_id"] == direct_id.raw.hex()
            assert active["connected"] is True and active["has_session"] is True
            assert active["rtt_ms"] == 12.3 and active["has_key"] is True
            assert active["addresses"] == [
                "fake://direct.example:7", "tcp://Route-Needle.example:9000"]

            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                "/api/nodes?scope=known&q=ADDRESS-MATCH", token)
            assert status == 200 and page["total"] == 1
            assert page["items"][0]["id"] == known_id.raw.hex()
            assert page["items"][0]["addresses"] == [
                "spool:///var/drop/address-match"]

            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                f"/api/nodes?scope=known&q={direct_id.raw.hex()[4:20]}", token)
            assert status == 200 and page["total"] == 1
            assert page["items"][0]["connected"] is True
        finally:
            console.stop(); await node.stop()

    async def test_store_lists_search_paginate_and_keep_fields(self):
        node, console = await _make_console()
        try:
            for i in range(205):
                app_id = i.to_bytes(20, "big")
                node._catalog._apps[app_id] = {
                    "app_id": app_id,
                    "release": b"release",
                    "release_id": (i + 1000).to_bytes(20, "big"),
                    "name": "Needle Suite" if i == 17 else f"App {i:03d}",
                    "version": f"1.0.{i}",
                    "author": (i + 500).to_bytes(20, "big"),
                    "root_key": (i + 2000).to_bytes(20, "big"),
                    "ts": i,
                }
            installed_id = (17).to_bytes(20, "big").hex()
            installed = {
                "app_id": installed_id,
                "name": "Needle Suite",
                "version": "1.0.17",
                "author": (517).to_bytes(20, "big").hex(),
                "release_id": (1017).to_bytes(20, "big").hex(),
                "ts": 17,
                "installed_ts": 123456,
            }
            node._installed._apps[installed_id] = installed
            _, token = await _login(console)

            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                "/api/store/catalog?q=needle", token)
            assert status == 200 and page["total"] == 1
            assert page["items"][0]["state"] == "installed"
            assert page["items"][0]["action"] is None

            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                "/api/store/installed?q=1.0.17", token)
            assert status == 200 and page["items"] == [installed]

            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                "/api/store/catalog?limit=100&offset=100", token)
            assert status == 200
            assert page["total"] == 205 and len(page["items"]) == 100
            assert page["limit"] == 100 and page["offset"] == 100
            assert page["items"][0]["app_id"] == (104).to_bytes(20, "big").hex()

            status, _, _, page = await asyncio.to_thread(
                _request, console, "GET",
                "/api/store/catalog?limit=100&offset=200", token)
            assert status == 200 and len(page["items"]) == 5
        finally:
            console.stop(); await node.stop()

    async def test_malformed_list_queries_are_rejected(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            bad_paths = [
                "/api/nodes",
                "/api/nodes?scope=all",
                "/api/nodes?scope=active&scope=known",
                "/api/nodes?scope=known&q=" + "x" * 129,
                "/api/nodes?scope=known&limit=0",
                "/api/nodes?scope=known&limit=101",
                "/api/nodes?scope=known&limit=-1",
                "/api/nodes?scope=known&limit=1.5",
                "/api/nodes?scope=known&offset=-1",
                "/api/nodes?scope=known&offset=nope",
                "/api/store/catalog?scope=known",
                "/api/store/installed?q=a&q=b",
                "/api/store/installed?q=%ZZ",
            ]
            for path in bad_paths:
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "GET", path, token)
                assert status == 400, path
        finally:
            console.stop(); await node.stop()


class TestManagement:
    async def test_generate_invite(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/invite", token)
            assert status == 200 and j["code"]
            assert node._invite.verify_response  # sanity
            assert j["code"] in node._invite._codes
        finally:
            console.stop(); await node.stop()

    async def test_join_requires_fields(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/join", token, {"uri": "tcp://x:1"})
            assert status == 400
        finally:
            console.stop(); await node.stop()

    async def test_trust_certificate_roundtrip(self):
        node_a, console_a = await _make_console()
        node_b = MeshNode(transport_manager=make_manager())
        try:
            _, token = await _login(console_a)
            cert_hex = node_b.console_root_cert_hex()
            status, _, _, j = await asyncio.to_thread(
                _request, console_a, "POST", "/api/trust", token, {"cert_hex": cert_hex})
            assert status == 200 and j["ok"] is True
            assert node_a._cert_store.is_root(node_b.id)
        finally:
            console_a.stop(); await node_a.stop(); await node_b.stop()

    async def test_trust_rejects_garbage(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/trust", token, {"cert_hex": "deadbeef"})
            # A refusal is one shape on this API now: the status says what kind
            # it was, the sentence says why (`src/control/errors.py`).
            assert status == 400 and j["error"]
        finally:
            console.stop(); await node.stop()

    async def test_invite_block_roundtrip(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/invite/block", token)
            assert status == 200 and j["block"]
            data = json.loads(base64.b64decode(j["block"]))
            assert data["v"] == 1 and data["code"] in node._invite._codes
        finally:
            console.stop(); await node.stop()

    async def test_join_block_rejects_garbage(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for bad in ({"block": "not-base64!!!"}, {"block": ""}, {}):
                status, _, _, j = await asyncio.to_thread(
                    _request, console, "POST", "/api/join/block", token, bad)
                # One shape for every refusal on this API (`control/errors.py`).
                assert status == 400 and j["error"]
        finally:
            console.stop(); await node.stop()

    async def test_connect_request_and_accept(self):
        # host node accepts a request block and returns an invite block
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/connect/request", token)
            assert status == 200 and j["block"]
            # a request block with a fake-supported address is accepted
            from src.node import _encode_conn_block
            req = _encode_conn_block("req", uris=["fake://peer:1"])
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/connect/accept", token,
                {"block": req})
            assert status == 200 and j["ok"] is True and j["block"]
            from src.node import _decode_conn_block
            inv = _decode_conn_block(j["block"], "inv")
            assert inv["code"] in node._invite._codes
        finally:
            console.stop(); await node.stop()

    async def test_connect_endpoints_reject_garbage(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for path in ("/api/connect/accept", "/api/connect/complete"):
                for bad in ({"block": "not-base64!!!"}, {"block": ""}, {}):
                    status, _, _, j = await asyncio.to_thread(
                        _request, console, "POST", path, token, bad)
                    assert status == 400 and j["ok"] is False
        finally:
            console.stop(); await node.stop()

    async def test_relay_invite_and_join_endpoints(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/relay/invite", token)
            assert status == 200 and j["block"]
            import base64 as _b64, json as _json
            data = _json.loads(_b64.b64decode(j["block"]))
            assert data["v"] == 3 and data["kind"] == "relay-inv"
            # join with garbage → validation error surfaced
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/relay/join", token,
                {"block": "not-base64!!!"})
            assert status == 400 and j["ok"] is False
        finally:
            console.stop(); await node.stop()

    async def test_lan_discovery_toggle(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/lan/discovery", token,
                {"enabled": True})
            assert status == 200 and j["enabled"] is True
            assert node._lan_discovery is not None
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/lan/discovery", token,
                {"enabled": False})
            assert status == 200 and node._lan_discovery is None
            # type-checked
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/lan/discovery", token,
                {"enabled": "yes"})
            assert status == 400
        finally:
            await node.stop_lan_discovery()
            console.stop(); await node.stop()

    async def test_punch_toggle(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            assert node._punch_enabled is True  # on by default
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/punch", token, {"enabled": False})
            assert status == 200 and j["enabled"] is False
            assert node._punch_enabled is False
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/punch", token, {"enabled": True})
            assert status == 200 and node._punch_enabled is True
            # type-checked input
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/punch", token, {"enabled": "yes"})
            assert status == 400
        finally:
            console.stop(); await node.stop()

    async def test_punch_keepalive_toggle(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            assert node._punch_keepalive is False
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/punch/keepalive", token,
                {"enabled": True})
            assert status == 200 and j["keepalive"] is True
            assert node._punch_keepalive is True
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/punch/keepalive", token,
                {"enabled": "nope"})
            assert status == 400
        finally:
            node.console_set_punch_keepalive(False)
            console.stop(); await node.stop()

    async def test_open_hole_endpoint(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            # no UDP listener yet → rejected
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/punch/open", token,
                {"endpoint": "93.184.216.91:9001"})
            # One shape for every refusal on this API: the status says what
            # kind, the sentence says why (`src/control/errors.py`).
            assert status == 400 and j["error"]
            await node.start_udp(0, "127.0.0.1")
            node._udp_server._sock.sendto = lambda *a: None  # no real traffic
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/punch/open", token,
                {"endpoint": "93.184.216.91:9001"})
            assert status == 200 and j["ok"] is True
            assert j["host"] == "93.184.216.91" and j["port"] == 9001
            assert ("93.184.216.91", 9001) in node._manual_holes
            # malformed endpoint
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/punch/open", token,
                {"endpoint": "garbage"})
            assert status == 400 and j["error"]
        finally:
            node._cancel_manual_holes()
            console.stop(); await node.stop()

    async def test_punch_requires_auth(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/punch", None, {"enabled": False})
            assert status == 401 and node._punch_enabled is True
        finally:
            console.stop(); await node.stop()

    async def test_udp_start_stop(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/udp", token,
                {"action": "start", "port": 0})
            assert status == 400  # port 0 refused
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/udp", token, {"action": "bogus"})
            assert status == 400
            # pick an ephemeral free port by binding then releasing
            import socket as _socket
            s = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/udp", token,
                {"action": "start", "port": port})
            assert status == 200 and node._udp_server is not None
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/udp", token, {"action": "stop"})
            assert status == 200 and node._udp_server is None
        finally:
            console.stop(); await node.stop()

    async def test_listen_unlisten(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/listen", token, {"uri": "garbage"})
            assert status == 400
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/listen", token,
                {"uri": "tcp://x:1"})
            assert status == 400  # tcp not registered on this test manager
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/listen", token,
                {"uri": "fake://addr:1"})
            assert status == 200
            assert "fake://addr:1" in node._transport_manager.listening_uris()
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/unlisten", token,
                {"uri": "fake://addr:1"})
            assert status == 200 and j["ok"] is True
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/unlisten", token,
                {"uri": "fake://addr:1"})
            assert status == 404  # already gone
        finally:
            console.stop(); await node.stop()

    async def test_net_recheck(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/net/recheck", token)
            assert status == 200 and j["ok"] is False  # monitor not started
        finally:
            console.stop(); await node.stop()

    async def test_ping_endpoints_require_auth_and_respond(self):
        node, console = await _make_console()
        try:
            # No token → unauthorized.
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/ping")
            assert status == 401
            _, token = await _login(console)
            # Ping all peers: fake peer isn't authenticated → nothing sent.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/ping", token)
            assert status == 200 and j["ok"] is True and j["sent"] == 0
            # Ping a node by id: missing id → 400.
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/ping/node", token, {})
            assert status == 400
            # Unknown id → reachable False (no crash).
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/ping/node", token,
                {"id": "aa" * 20})
            assert status == 200 and j["reachable"] is False
        finally:
            console.stop(); await node.stop()

    async def test_forget_node_removes_routing_entry_and_requires_auth(self):
        node, console = await _make_console()
        try:
            known_id = NodeID(b"\x03" * 20)
            node._routing.add(known_id, ["tcp://forget.example:9000"], b"known-key")
            assert node._routing.contains(known_id)

            # No token → unauthorized, and the entry survives.
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", None,
                {"id": known_id.raw.hex()})
            assert status == 401
            assert node._routing.contains(known_id)

            _, token = await _login(console)
            # A refusal from the control plane is one shape wherever it comes
            # from: the code says what kind it was, the sentence says why
            # (`src/control/errors.py`). So these check the status and that
            # something was said, rather than a per-route flag.
            #
            # Missing id → 400.
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", token, {})
            assert status == 400

            # Unknown id → 404, no crash.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", token,
                {"id": "aa" * 20})
            assert status == 404 and j["error"]

            # Malformed hex → 400: not a node identity at all, which is the
            # caller's mistake rather than a node we have never heard of.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", token,
                {"id": "not-hex"})
            assert status == 400 and j["error"]

            # Own id → refused, no crash.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", token,
                {"id": node._id.raw.hex()})
            assert status == 404 and j["error"]

            # Known id → removed from the routing table.
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", token,
                {"id": known_id.raw.hex()})
            assert status == 200 and j["ok"] is True
            assert not node._routing.contains(known_id)
        finally:
            console.stop(); await node.stop()

    async def test_forget_node_disconnects_live_peer(self):
        node, console = await _make_console()
        try:
            direct_id = NodeID(b"\x04" * 20)
            peer = node._peers[0]
            peer.authenticated_id = direct_id
            peer.session = object()
            node._routing.add(direct_id, ["fake://direct.example:7"], b"direct-key")

            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/nodes/forget", token,
                {"id": direct_id.raw.hex()})
            assert status == 200 and j["ok"] is True
            assert not node._routing.contains(direct_id)
            assert peer not in node._peers
        finally:
            console.stop(); await node.stop()


class TestDownloadNames:
    """A filename from a machine somebody else runs decides nothing here."""

    def test_a_name_cannot_end_the_header_it_travels_in(self):
        from src.webconsole import _safe_filename
        assert _safe_filename('a"; drop\r\nX-Evil: 1') == "a dropX-Evil 1"
        # Separators go; dots stay, so `.bashrc` keeps the name it has.
        assert "/" not in _safe_filename("../../etc/passwd")
        assert _safe_filename(".bashrc") == ".bashrc"
        assert _safe_filename("") == "download"
        assert _safe_filename(None) == "None"        # a string, never empty
        assert _safe_filename("notes 2026 (final).txt") == "notes 2026 (final).txt"


class TestHardening:
    async def test_oversized_body_rejected(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/trust", token, None, b"x" * (65 * 1024))
            assert status == 413
        finally:
            console.stop(); await node.stop()

    async def test_a_whole_file_too_big_still_hears_why(self):
        """Answered and closed at once, the connection was reset under a client
        still sending: a page said "the network failed" about a file it could
        have called too big."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/trust", token, None,
                b"x" * (6 * 1024 * 1024))
            assert status == 413
            assert body["cause"] == "too_big" and body["limit"] == 64 * 1024
            assert "too big" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_nor_is_a_stranger_cut_off_mid_sentence(self):
        node, console = await _make_console()
        try:
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/packages/import", None, None,
                b"x" * (6 * 1024 * 1024))
            assert status == 401 and body["error"]
        finally:
            console.stop(); await node.stop()

    @pytest.mark.parametrize("length", ["-1", "ten"])
    async def test_a_length_that_is_not_one_is_refused(self, length):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/trust", token, None, None,
                headers={"Content-Length": length})
            assert status == 400 and body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_static_index_served(self):
        node, console = await _make_console()
        try:
            status, hdrs, body, _ = await asyncio.to_thread(_request, console, "GET", "/")
            assert status == 200
            assert b"NMesh" in body
            assert "content-security-policy" in hdrs
            assert "default-src 'self'" in hdrs["content-security-policy"]
        finally:
            console.stop(); await node.stop()


class TestApps:
    async def test_publish_then_fetch(self):
        # On a lone node the DHT stores locally, so publish + fetch round-trips
        # through the console without needing peers.
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            files = {"main.py": b"print('hi')\n" * 100, "README": b"demo"}
            payload = {"name": "chat", "version": "0.1.0",
                       "files": {p: base64.b64encode(d).decode() for p, d in files.items()}}
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/app/publish", token, payload)
            assert status == 200 and len(j["app_id"]) == 40

            status, _, _, j2 = await asyncio.to_thread(
                _request, console, "POST", "/api/app/fetch", token, {"app_id": j["app_id"]})
            assert status == 200 and j2["found"] is True
            assert j2["name"] == "chat"
            got = {p: base64.b64decode(b) for p, b in j2["files"].items()}
            assert got == files
        finally:
            console.stop(); await node.stop()

    async def test_fetch_unknown(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, j = await asyncio.to_thread(
                _request, console, "POST", "/api/app/fetch", token, {"app_id": "00" * 20})
            assert status == 404 and j["found"] is False
        finally:
            console.stop(); await node.stop()

    async def test_downloads_at_once_are_few(self, monkeypatch):
        """Each is held whole in memory until it is sent."""
        node, console = await _make_console()
        started, go = [], asyncio.Event()

        async def slow(*_args, **_kwargs):
            started.append(1)
            await go.wait()
            return None
        monkeypatch.setattr(node, "fetch_app", slow)
        try:
            _, token = await _login(console)

            def ask():
                return asyncio.create_task(asyncio.to_thread(
                    _request, console, "POST", "/api/app/fetch", token,
                    {"app_id": "ab" * 20}))
            first = [ask(), ask()]
            while len(started) < 2:
                await asyncio.sleep(0.01)
            status, _, _, body = await ask()
            assert status == 503 and "downloads" in body["error"]
            assert len(started) == 2
            go.set()
            assert [(await task)[0] for task in first] == [404, 404]
            assert (await ask())[0] == 404          # and the places came back
        finally:
            go.set(); console.stop(); await node.stop()

    async def test_one_too_big_for_a_page_is_said_to_be(self, monkeypatch):
        node, console = await _make_console()
        monkeypatch.setattr(webconsole, "_MAX_DOWNLOAD", 1000)

        async def big(*_args, **_kwargs):
            return {"name": "big"}, {"a": bytes(600), "b": bytes(600)}
        monkeypatch.setattr(node, "fetch_app", big)
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/app/fetch", token,
                {"app_id": "ab" * 20})
            assert (status, body["cause"], body["limit"]) == (413, "too_big", 1000)
        finally:
            console.stop(); await node.stop()

    async def test_one_nobody_waits_for_is_stopped(self, monkeypatch):
        node, console = await _make_console()
        stopped = asyncio.Event()

        async def endless(*_args, **_kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        monkeypatch.setattr(node, "fetch_app", endless)
        monkeypatch.setattr(webconsole, "_APP_CALL_TIMEOUT", 0.2)
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/app/fetch", token,
                {"app_id": "ab" * 20})
            assert status == 503 and body["cause"] == "too_slow"
            await asyncio.wait_for(stopped.wait(), 2)
        finally:
            console.stop(); await node.stop()

    async def test_publish_requires_auth(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/app/publish", None,
                {"name": "x", "version": "1", "files": {}})
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_publish_bad_request(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/app/publish", token, {"name": "x"})
            assert status == 400
        finally:
            console.stop(); await node.stop()


class TestTLS:
    async def test_tls_end_to_end(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            console = WebConsole(node, host="127.0.0.1", port=0, use_tls=True,
                                 password=PW, state_dir=d)
            console.start(loop=asyncio.get_running_loop())
            try:
                assert console.url.startswith("https://")
                assert console.cert_fingerprint
                status, token = await _tls_login(console)
                assert status == 200 and token
                status, _, _, snap = await asyncio.to_thread(
                    _request, console, "GET", "/api/state", token, tls=True)
                assert status == 200 and snap["id"] == node.id.raw.hex()
                # cert + key persisted with restrictive perms
                assert os.path.exists(os.path.join(d, "console_cert.pem"))
            finally:
                console.stop(); await node.stop()

    async def test_without_a_state_directory_no_key_is_left_behind(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        node = MeshNode(transport_manager=make_manager())
        console = WebConsole(node, host="127.0.0.1", port=0, use_tls=True,
                             password=PW)
        console.start(loop=asyncio.get_running_loop())
        try:
            assert (await _tls_login(console))[0] == 200
            assert list(tmp_path.iterdir()) == []
        finally:
            console.stop(); await node.stop()

    async def test_password_generated_and_persisted(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            c1 = WebConsole(node, host="127.0.0.1", port=0, use_tls=False, state_dir=d)
            assert c1.generated_password  # freshly generated
            pw = c1.generated_password
            assert os.path.exists(os.path.join(d, "console.cred"))
            # Reload: hash is read back, no new password, old one still verifies.
            c2 = WebConsole(node, host="127.0.0.1", port=0, use_tls=False, state_dir=d)
            assert c2.generated_password is None
            assert c2._check_password(pw)
        await node.stop()

    async def test_a_launch_password_seeds_and_never_overrides(self):
        """A caller-supplied password (the NMESH_CONSOLE_PASSWORD path) creates
        the credential of a first start. It used to rewrite the file at every
        start, so a password changed in the console because it had leaked came
        back with the next update."""
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            def start():
                return WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                                  state_dir=d, password="first-password")
            c1 = start()
            assert c1.generated_password is None      # not auto-generated
            assert c1._check_password("first-password")
            assert not start().launch_password_ignored
            c1.set_password("chosen-in-the-console")
            c2 = start()
            assert c2._check_password("chosen-in-the-console")
            assert not c2._check_password("first-password")
            assert c2.launch_password_ignored
        await node.stop()


class TestFirstPassword:
    """A generated password waits in a 0600 file, never only in a log, and
    goes as soon as somebody has shown they have it."""

    def _console(self, node, d, **kw):
        return WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                          state_dir=d, **kw)

    async def test_a_generated_password_waits_in_a_private_file(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            console = self._console(node, d)
            path = os.path.join(d, "console.first-password")
            assert console.first_password_path == path
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
            with open(path) as handle:
                assert handle.read().strip() == console.generated_password
        await node.stop()

    async def test_a_wrong_password_leaves_it_and_the_right_one_takes_it(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            console = self._console(node, d)
            password = console.generated_password
            assert not console._check_password(password + "x")
            assert console.first_password_path is not None
            assert console._check_password(password)
            assert console.first_password_path is None
        await node.stop()

    async def test_a_restart_still_points_at_it_until_it_is_read(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            self._console(node, d)
            again = self._console(node, d)
            assert again.generated_password is None
            assert again.first_password_path is not None
        await node.stop()

    async def test_a_password_change_takes_it(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            console = self._console(node, d)
            console.set_password("a-new-password-123")
            assert console.first_password_path is None
        await node.stop()

    async def test_a_chosen_password_writes_nothing_in_the_clear(self):
        node = MeshNode(transport_manager=make_manager())
        with tempfile.TemporaryDirectory() as d:
            console = self._console(node, d, password="chosen-by-a-person")
            assert console.first_password_path is None
            assert "console.first-password" not in os.listdir(d)
        await node.stop()


async def _tls_login(console, password=PW):
    status, _, _, j = await asyncio.to_thread(
        _request, console, "POST", "/api/login", None, {"password": password}, None, True)
    return status, (j or {}).get("token")


class TestConfiguration:
    """The launch options are editable from the console.

    Two requirements cross here: the console must never write a value the node
    would refuse at startup, and it must never become a way of choosing what the
    node runs."""

    async def test_reading_needs_a_session(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            node, console = await _make_console(config_path=path)
            try:
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "GET", "/api/config")
                assert status == 401
            finally:
                console.stop(); await node.stop()

    async def test_writing_needs_a_session(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            node, console = await _make_console(config_path=path)
            try:
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/config", None,
                    {"settings": {"fleet": True}})
                assert status == 401
                assert not os.path.exists(path)
            finally:
                console.stop(); await node.stop()

    async def test_a_round_trip_through_the_console(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            node, console = await _make_console(config_path=path)
            try:
                _, token = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "GET", "/api/config", token)
                assert status == 200 and body["available"] is True
                names = {s["name"] for s in body["settings"]}
                assert {"listen", "fleet", "console_port"} <= names

                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/config", token,
                    {"settings": {"fleet": True, "console_port": 9443}})
                assert status == 200 and body["restart_required"] is True

                from src import config as node_config
                stored, problems = node_config.load(path)
                assert problems == []
                assert stored["fleet"] is True and stored["console_port"] == 9443
            finally:
                console.stop(); await node.stop()

    async def test_a_refused_value_writes_nothing_at_all(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            node, console = await _make_console(config_path=path)
            try:
                _, token = await _login(console)
                await asyncio.to_thread(
                    _request, console, "POST", "/api/config", token,
                    {"settings": {"fleet": True}})
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/config", token,
                    {"settings": {"console_port": 99999}})
                assert status == 400 and body["rejected"]
                from src import config as node_config
                stored, _ = node_config.load(path)
                # The previous file is intact: one bad field does not carry
                # away what was already set.
                assert stored["fleet"] is True
                assert stored.get("console_port") == 8787
            finally:
                console.stop(); await node.stop()

    async def test_the_console_cannot_choose_what_the_node_runs(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            node, console = await _make_console(config_path=path)
            try:
                _, token = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/config", token,
                    {"settings": {"launch": "/bin/sh -c whatever"}})
                assert status == 400
                assert any("launch" in r for r in body["rejected"])
                from src import config as node_config
                stored, _ = node_config.load(path)
                assert not stored.get("launch")
            finally:
                console.stop(); await node.stop()

    async def test_an_unknown_setting_cannot_be_invented(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            node, console = await _make_console(config_path=path)
            try:
                _, token = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/config", token,
                    {"settings": {"backdoor": "1"}})
                assert status == 400 and body["rejected"]
            finally:
                console.stop(); await node.stop()

    async def test_a_node_without_a_config_file_says_so(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/config", token)
            assert status == 200 and body["available"] is False
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/config", token,
                {"settings": {"fleet": True}})
            assert status == 409
        finally:
            console.stop(); await node.stop()

    async def test_problems_in_the_file_are_surfaced_not_hidden(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nmesh.conf")
            with open(path, "w") as handle:
                handle.write("nonsense\nbackdoor = yes\nfleet = true\n")
            node, console = await _make_console(config_path=path)
            try:
                _, token = await _login(console)
                _, _, _, body = await asyncio.to_thread(
                    _request, console, "GET", "/api/config", token)
                assert len(body["problems"]) == 2
                fleet = [s for s in body["settings"] if s["name"] == "fleet"][0]
                assert fleet["value"] is True
            finally:
                console.stop(); await node.stop()


class TestTrace:
    """The trace is a record of routing metadata: it requires the same session
    as everything else, and must never return a payload."""

    async def test_reading_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/trace")
            assert status == 401
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/trace/export")
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_starting_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/trace", None,
                {"action": "start"})
            assert status == 401
            assert node.trace.status()["running"] is False
        finally:
            console.stop(); await node.stop()

    async def test_start_then_stop(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/trace", token,
                {"action": "start", "seconds": 30})
            assert status == 200 and body["running"] is True
            assert node.trace.status()["running"] is True

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/trace", token,
                {"action": "stop"})
            assert status == 200 and body["running"] is False
        finally:
            console.stop(); await node.stop()

    async def test_a_nonsense_action_is_refused(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/trace", token,
                {"action": "rm -rf"})
            assert status == 400
            assert node.trace.status()["running"] is False
        finally:
            console.stop(); await node.stop()

    async def test_hostile_bounds_are_clamped_not_obeyed(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            _, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/trace", token,
                {"action": "start", "seconds": 10 ** 9, "events": 10 ** 9})
            from src import trace as trace_mod
            assert body["capacity"] <= trace_mod.MAX_EVENTS
            assert body["seconds_left"] <= trace_mod.MAX_SECONDS
        finally:
            console.stop(); await node.stop()

    async def test_non_numeric_bounds_do_not_break_it(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/trace", token,
                {"action": "start", "seconds": "banana", "events": None})
            assert status == 200 and body["running"] is True
        finally:
            console.stop(); await node.stop()

    async def test_the_export_carries_no_payload(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await asyncio.to_thread(_request, console, "POST", "/api/trace",
                                    token, {"action": "start", "seconds": 30})

            class _Packet:
                type = 0x01
                payload = b"PLAINTEXT-MUST-NOT-APPEAR"
                ttl = 64
                src_id = b"\x01" * 20
                dst_id = b"\x02" * 20

            node.trace.record("in", _Packet(), 80)
            _, _, raw, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/trace/export", token)
            assert b"PLAINTEXT-MUST-NOT-APPEAR" not in raw
            assert b"nmesh-trace-1" in raw
        finally:
            console.stop(); await node.stop()

    async def test_message_types_are_named_not_hex(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await asyncio.to_thread(_request, console, "POST", "/api/trace",
                                    token, {"action": "start", "seconds": 30})

            class _Found:
                type = 0x04          # FOUND_NODE
                payload = b""
                ttl = 64
                src_id = b"\x01" * 20
                dst_id = b"\x02" * 20

            node.trace.record("in", _Found(), 15000)
            _, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/trace", token)
            assert body["summary"]["rows"][0]["type"] == "FOUND_NODE"
        finally:
            console.stop(); await node.stop()


class TestPasswordChange:
    """Changing the password from the console.

    The property that matters: a stolen session must not be enough. Without the
    current password, a stolen session would become permanent control of the
    node."""

    async def test_a_session_alone_is_not_enough(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": "not-the-password", "new": "a-new-password-1"})
                assert status == 403
                assert console._check_password(PW)      # unchanged
            finally:
                console.stop(); await node.stop()

    async def test_without_a_session_it_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", None,
                    {"current": PW, "new": "a-new-password-1"})
                assert status == 401
                assert console._check_password(PW)
            finally:
                console.stop(); await node.stop()

    async def test_a_valid_change_takes_effect(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": PW, "new": "a-brand-new-password"})
                assert status == 200 and body["changed"] is True
                assert console._check_password("a-brand-new-password")
                assert not console._check_password(PW)
            finally:
                console.stop(); await node.stop()

    async def test_it_survives_a_restart_of_the_console(self):
        """The new password has to be on disk, not only in RAM."""
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": PW, "new": "a-brand-new-password"})
            finally:
                console.stop()
            try:
                fresh = WebConsole(node, host="127.0.0.1", port=0,
                                   use_tls=False, state_dir=d)
                assert fresh._check_password("a-brand-new-password")
                assert not fresh._check_password(PW)
            finally:
                await node.stop()

    async def test_other_sessions_are_signed_out_but_not_this_one(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, mine = await _login(console)
                _, other = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", mine,
                    {"current": PW, "new": "a-brand-new-password"})
                assert status == 200 and body["sessions_revoked"] == 1
                assert console._valid_token(mine)
                assert not console._valid_token(other)
            finally:
                console.stop(); await node.stop()

    async def test_a_weak_new_password_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": PW, "new": "short"})
                assert status == 400 and "12" in body["error"]
                assert console._check_password(PW)
            finally:
                console.stop(); await node.stop()

    async def test_a_missing_new_password_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": PW})
                assert status == 400
                assert console._check_password(PW)
            finally:
                console.stop(); await node.stop()

    async def test_guessing_the_current_password_hits_the_lockout(self):
        """This endpoint must not be a way of guessing the password faster than
        the login page."""
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                for _ in range(FREE_FAILURES):
                    await asyncio.to_thread(
                        _request, console, "POST", "/api/password", token,
                        {"current": "wrong", "new": "a-brand-new-password"})
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": PW, "new": "a-brand-new-password"})
                assert status == 429
                assert console._check_password(PW)
            finally:
                console.stop(); await node.stop()

    async def test_the_stored_file_never_holds_the_password(self):
        with tempfile.TemporaryDirectory() as d:
            node, console = await _make_console(state_dir=d)
            try:
                _, token = await _login(console)
                await asyncio.to_thread(
                    _request, console, "POST", "/api/password", token,
                    {"current": PW, "new": "a-brand-new-password"})
                with open(os.path.join(d, "console.cred")) as handle:
                    assert "a-brand-new-password" not in handle.read()
            finally:
                console.stop(); await node.stop()


class TestJoinTicket:
    """Issuing a ticket and joining with it, from the console."""

    async def test_issuing_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/ticket", None, {"ttl": 600})
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_a_node_with_no_public_address_is_told_why(self):
        """A 409 with an explanation, not a ticket that cannot work."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/ticket", token, {"ttl": 600})
            assert status == 409
            assert "public" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_a_reachable_node_issues_a_ticket_with_its_qr(self):
        node, console = await _make_console()
        node.reachability = lambda: [
            {"transport": "tcp", "scope": "world", "anchor": "",
             "address": "tcp://203.0.113.7:9000", "confirmed": True}]
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/ticket", token, {"ttl": 600})
            assert status == 200
            from src import join_ticket
            parsed = join_ticket.decode(body["ticket"])
            assert parsed["uri"] == "tcp://203.0.113.7:9000"
            assert body["qr_svg"].startswith("<svg")
            # The code travels inside the ticket; repeating it would put it in
            # one more place.
            assert "code" not in body
        finally:
            console.stop(); await node.stop()

    async def test_a_silly_lifetime_is_clamped_not_obeyed(self):
        node, console = await _make_console()
        node.reachability = lambda: [
            {"transport": "tcp", "scope": "world", "anchor": "",
             "address": "tcp://203.0.113.7:9000", "confirmed": True}]
        try:
            _, token = await _login(console)
            _, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/ticket", token, {"ttl": 10 ** 9})
            from src import join_ticket
            assert body["ttl"] == join_ticket.MAX_TTL
        finally:
            console.stop(); await node.stop()

    async def test_joining_with_a_broken_ticket_is_refused_locally(self):
        """A typo has to fail here, with a clear message, not by dialling some
        random address."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/join", token,
                {"ticket": "NOT-A-REAL-TICKET"})
            assert status == 400
            assert body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_a_join_that_reaches_nothing_is_not_reported_as_success(self):
        """`join` returns as soon as the socket is open, and the endpoint used
        to report that as success — so a join about to be refused for every
        reason there is answered "Joined", and the operator was left with a
        console that showed nothing connected and said nothing about why."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/join", token,
                {"uri": "tcp://127.0.0.1:1", "code": "no-such-code"})
            # A join that reaches nothing is `unavailable` — the node was
            # asked, it tried, and the far end is not there. The sentence
            # beside it names which of the five ways it failed.
            assert status == 503
            assert body["error"] == "that address could not be reached"
        finally:
            console.stop(); await node.stop()

    async def test_joining_still_accepts_a_uri_and_a_code(self):
        """The ticket adds to the full join, it does not replace it."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/join", token, {"uri": "tcp://"})
            assert status == 400          # uri and code required, as before
        finally:
            console.stop(); await node.stop()


class TestTheChangeStream:
    """A console on a timer is either late or wasteful. The node says when
    something structural moved, and the page reads only then.

    What is proved here: the stream needs a session, it coalesces rather than
    reporting every event, it names what moved without describing it, it is
    bounded, and it refuses to pretend it can be relayed to another node."""

    def _open(self, console, token, timeout=8.0, last_id=None):
        """Open the stream. The caller reads the frames it is waiting for."""
        connection = http.client.HTTPConnection(console.host, console.port,
                                                timeout=timeout)
        headers = {"Authorization": "Bearer " + token}
        if last_id is not None:
            headers["Last-Event-ID"] = str(last_id)
        connection.request("GET", "/api/events", headers=headers)
        response = connection.getresponse()
        return connection, response

    async def test_it_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/events")
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_it_reports_what_moved_without_describing_it(self):
        node, console = await _make_console()
        try:
            _status, token = await _login(console)

            def read():
                connection, response = self._open(console, token)
                assert response.status == 200
                assert response.getheader("Content-Type").startswith("text/event-stream")
                lines = []
                # "ready", then the change we are about to cause.
                while len(lines) < 2:
                    line = response.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data:"):
                        lines.append(json.loads(line[5:]))
                connection.close()
                return lines

            job = asyncio.get_running_loop().run_in_executor(None, read)
            await asyncio.sleep(0.2)
            node._note_change("links")
            ready, change = await asyncio.wait_for(job, timeout=8)
            assert "at" in ready
            # The build answering. A page served by one build and answered by
            # another is a page whose assets were replaced under it, and the
            # stream is the first place that shows — it reconnects on its own
            # after the restart an update ends in.
            assert ready["build"] and "proto" in ready and "seq" in ready
            assert change["topics"] == ["links"]
            # Only that it moved. A second description of a node travelling
            # down a second channel is two things to keep in step.
            assert set(change) == {"topics", "at"}
        finally:
            console.stop(); await node.stop()

    async def test_a_reconnecting_page_is_told_what_it_missed(self):
        """The browser reconnects on its own; what it cannot do is notice that
        everything which moved in between was simply dropped. So each change
        carries an id, and a stream that is handed one back resumes from it."""
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            # Something moved while nobody was listening.
            node._note_change("links")
            node._note_change("nodes")

            def read(last_id):
                connection, response = self._open(console, token, last_id=last_id)
                assert response.status == 200
                out = {"ids": [], "data": []}
                while len(out["data"]) < 2:
                    line = response.fp.readline().decode("utf-8", "replace")
                    if line.startswith("id:"):
                        out["ids"].append(int(line[3:].strip()))
                    elif line.startswith("data:"):
                        out["data"].append(json.loads(line[5:]))
                connection.close()
                return out

            # Resuming from the very beginning: the change is delivered without
            # anything further having to happen.
            got = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(None, read, 0),
                timeout=8)
            ready, change = got["data"]
            assert ready["seq"] == 0
            assert set(change["topics"]) == {"links", "nodes"}
            # …and the change says where the page now is, so the next reconnect
            # does not replay it.
            assert got["ids"] and got["ids"][0] > 0
        finally:
            console.stop(); await node.stop()

    async def test_an_id_from_another_run_cannot_send_the_stream_ahead(self):
        """A `Last-Event-ID` naming a sequence this console has never reached
        would leave it waiting for a change it has already passed — a stream
        that never speaks again."""
        node, console = await _make_console()
        try:
            _status, token = await _login(console)

            def read():
                connection, response = self._open(console, token,
                                                  last_id=10 ** 9)
                lines = []
                while len(lines) < 2:
                    line = response.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data:"):
                        lines.append(json.loads(line[5:]))
                connection.close()
                return lines

            job = asyncio.get_running_loop().run_in_executor(None, read)
            await asyncio.sleep(0.2)
            node._note_change("links")
            ready, change = await asyncio.wait_for(job, timeout=8)
            assert ready["seq"] <= 1
            assert change["topics"] == ["links"]
        finally:
            console.stop(); await node.stop()

    async def test_a_page_from_before_a_restart_hears_what_this_run_moved(self):
        """The node restarted — an update ends in exactly that — and a page
        reconnects naming a sequence from the run before. Everything this run
        has noted is news to it; clamping the id to "now" answered "nothing
        moved" about a node that had just rebuilt every link it has."""
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            node._note_change("links")
            node._note_change("names")

            def read():
                connection, response = self._open(console, token,
                                                  last_id=10 ** 9)
                lines = []
                while len(lines) < 2:
                    line = response.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data:"):
                        lines.append(json.loads(line[5:]))
                connection.close()
                return lines

            ready, change = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(None, read),
                timeout=8)
            assert ready["seq"] == 0
            assert {"links", "names"} <= set(change["topics"])
        finally:
            console.stop(); await node.stop()

    async def test_a_burst_is_one_message(self):
        """Forty link events between two reads is one answer naming one topic:
        the page re-reads the same list either way."""
        node, console = await _make_console()
        try:
            _status, token = await _login(console)

            def read():
                connection, response = self._open(console, token)
                payloads = []
                while len(payloads) < 2:
                    line = response.fp.readline().decode("utf-8", "replace")
                    if line.startswith("data:"):
                        payloads.append(json.loads(line[5:]))
                connection.close()
                return payloads

            job = asyncio.get_running_loop().run_in_executor(None, read)
            await asyncio.sleep(0.2)
            for _ in range(40):
                node._note_change("links")
                node._note_change("nodes")
            _ready, change = await asyncio.wait_for(job, timeout=8)
            assert change["topics"] == ["links", "nodes"]
        finally:
            console.stop(); await node.stop()

    async def test_it_is_bounded(self):
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            console._streams = [_Stream(f"browser {n}")
                                for n in range(_MAX_STREAMS)]
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/events", token)
            assert status == 503
            assert "streams" in body["error"]
        finally:
            console._streams = []
            console.stop(); await node.stop()

    async def test_one_browser_too_many_tabs_gives_up_its_oldest(self):
        """Sixteen tabs took every stream, for everybody. Each browser now has
        two, the oldest gives way, and is told when to ask again."""
        node, console = await _make_console()
        opened = []
        try:
            _status, one = await _login(console)
            _status, two = await _login(console)

            def open_and_wait(token):
                connection, response = self._open(console, token)
                opened.append(connection)
                assert response.status == 200
                while not response.fp.readline().startswith(b"data:"):
                    pass
                return response

            other = await asyncio.to_thread(open_and_wait, two)
            mine = [await asyncio.to_thread(open_and_wait, one)
                    for _ in range(_MAX_STREAMS_PER_SESSION + 1)]
            farewell = await asyncio.wait_for(
                asyncio.to_thread(mine[0].fp.read), 5)
            assert farewell.strip() == b"retry: 15000"
            # The rest, and the other browser's, still hear the node.
            node._note_change("links")
            for response in (other, *mine[1:]):
                line = b""
                while not line.startswith(b"event: change"):
                    line = await asyncio.wait_for(
                        asyncio.to_thread(response.fp.readline), 5)
        finally:
            for connection in opened:
                connection.close()
            console.stop(); await node.stop()

    async def test_a_browser_is_told_how_soon_to_come_back(self):
        node, console = await _make_console()
        try:
            _status, token = await _login(console)

            def first():
                connection, response = self._open(console, token)
                try:
                    return response.fp.readline()
                finally:
                    connection.close()
            assert await asyncio.to_thread(first) == b"retry: 3000\n"
        finally:
            console.stop(); await node.stop()

    async def test_terminals_of_one_browser_leave_room_for_another(self):
        node, console = await _make_console()
        try:
            held = [console._hold_shell("one") for _ in range(5)]
            assert held == [True, True, True, False, False]
            assert console._hold_shell("two") is True
            console._release_shell("one")
            assert console._hold_shell("one") is True
        finally:
            console.stop(); await node.stop()

    async def test_it_is_never_relayed_to_another_node(self):
        """The relay moves one bounded request and its answer, not a connection
        held open. Saying so is what lets a page keep its cadence instead of
        waiting on a stream that will never speak."""
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/events", token, None, None,
                False, None, {"X-NMesh-Node": "cd" * 20})
            assert status == 409
            assert "local" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_stopping_the_console_unhooks_the_node(self):
        """A listener left hooked to a node whose console is gone is a
        reference nothing drops."""
        node, console = await _make_console()
        console.stop()
        assert node._on_change is None
        node._note_change("links")      # and it costs nothing
        await node.stop()


class TestChangesCoalescing:
    """The hub on its own, without a socket in the way."""

    def test_nothing_moved_is_an_empty_answer(self):
        changes = _Changes()
        assert changes.since(changes.seq, 0.01) == ([], 0)

    def test_only_what_moved_since_the_caller_looked(self):
        changes = _Changes()
        changes.note("links")
        first, seq = changes.since(0, 0.01)
        assert first == ["links"]
        assert changes.since(seq, 0.01)[0] == []
        changes.note("names")
        assert changes.since(seq, 0.01)[0] == ["names"]

    def test_a_repeated_topic_is_named_once(self):
        changes = _Changes()
        for _ in range(50):
            changes.note("links")
        assert changes.since(0, 0.01)[0] == ["links"]

    def test_the_topic_table_is_bounded(self):
        changes = _Changes()
        for index in range(_Changes.MAX_TOPICS * 3):
            changes.note(f"topic{index}")
        assert len(changes.since(0, 0.01)[0]) == _Changes.MAX_TOPICS

    def test_closing_releases_whoever_is_waiting(self):
        changes = _Changes()
        started = threading.Event()
        result = []

        def wait():
            started.set()
            result.append(changes.since(0, 30.0))
        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        started.wait(2)
        time.sleep(0.05)
        changes.close()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result and result[0][0] == []

    def test_a_closed_hub_takes_nothing_more(self):
        changes = _Changes()
        changes.close()
        changes.note("links")
        assert changes.since(0, 0.01) == ([], 0)


class TestRestartingOnDemand:
    """An operator asking for a restart, rather than an update asking for one.

    Same mechanism, and the same thing decides it: a process cannot restart
    itself, only exit and be started again. So the console must never answer
    "restarting" when nothing would bring the node back — it has to refuse and
    say why, or the operator is left with a node that is simply gone."""

    async def test_it_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/restart", None, {"confirm": True})
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_it_needs_confirmation(self, monkeypatch):
        node, console = await _make_console()
        try:
            monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
            left = []
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: left.append(mode))
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/restart", token, {})
            assert status == 400
            await asyncio.sleep(0.05)
            assert left == []
        finally:
            console.stop(); await node.stop()

    async def test_it_refuses_and_says_why_with_no_way_back(self, monkeypatch):
        node, console = await _make_console()
        try:
            monkeypatch.setattr(updater, "restart_plan",
                                lambda: ("", (), "no interpreter to start again"))
            left = []
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: left.append(mode))
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/restart", token, {"confirm": True})
            assert status == 409
            assert "no interpreter to start again" in body["error"]
            await asyncio.sleep(0.05)
            assert left == []
        finally:
            console.stop(); await node.stop()

    async def test_it_leaves_when_something_will_bring_it_back(self, monkeypatch):
        node, console = await _make_console()
        try:
            monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
            left = []
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: left.append(mode))
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/restart", token, {"confirm": True})
            assert status == 200 and body["restarting"] is True
            for _ in range(50):
                if left:
                    break
                await asyncio.sleep(0.01)
            assert left == [updater.RESTART_SERVICE]
        finally:
            console.stop(); await node.stop()

    async def test_the_state_says_whether_a_restart_would_come_back(self,
                                                                   monkeypatch):
        """The page draws the offer from this, so it has to be in the answer."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
            _, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert body["can_restart"] is True
            monkeypatch.setattr(updater, "restart_plan",
                                lambda: ("", (), "nothing to start again"))
            _, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert body["can_restart"] is False
            assert body["restart_blocked"] == "nothing to start again"
        finally:
            console.stop(); await node.stop()


class TestRestartingOntoNewCode:
    """Replacing the tree changes nothing in a running process: the update only
    takes effect when the node starts again.

    Two ways back — a supervisor that starts it again, or re-execing itself —
    and the console reports which actually happened rather than what it hoped.
    What matters is that it never leaves with *neither* available: exiting with
    nothing to restart it is a worse outcome than running yesterday's code."""

    async def test_it_leaves_when_a_service_manager_will_bring_it_back(
            self, monkeypatch):
        node, console = await _make_console()
        try:
            monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
            left = []
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: left.append(mode))
            assert console.restart() is True
            # The worker runs in its own thread; give it a moment to be seen.
            for _ in range(50):
                if left:
                    break
                await asyncio.sleep(0.01)
            assert left == [updater.RESTART_SERVICE]
        finally:
            console.stop(); await node.stop()

    async def test_it_re_execs_itself_when_nothing_supervises_it(
            self, monkeypatch, tmp_path):
        """Android has no init a package can reach. Without this a phone
        installs an update and sits on it until somebody reopens Termux."""
        node, console = await _make_console()
        try:
            monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
            # The launch is captured at import, so under a test runner it is the
            # runner's. Say what this node was started from instead of asserting
            # on how the suite happens to have been invoked.
            monkeypatch.setattr(updater, "_LAUNCH",
                                (sys.executable, ["scripts/nmesh_node.py"],
                                 str(tmp_path)))
            (tmp_path / "scripts").mkdir()
            (tmp_path / "scripts" / "nmesh_node.py").write_text("")
            left = []
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: left.append(mode))
            assert console.restart() is True
            for _ in range(50):
                if left:
                    break
                await asyncio.sleep(0.01)
            assert left == [updater.RESTART_REEXEC]
        finally:
            console.stop(); await node.stop()

    async def test_it_stays_up_when_nothing_would_restart_it(self, monkeypatch):
        node, console = await _make_console()
        try:
            monkeypatch.setattr(updater, "restart_plan",
                                lambda: ("", (), "no way back"))
            left = []
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: left.append(mode))
            assert console.restart() is False
            await asyncio.sleep(0.05)
            assert left == []
        finally:
            console.stop(); await node.stop()

    @pytest.mark.parametrize("plan, restarting", [
        (("", (), "no way back"), False),
        ((updater.RESTART_REEXEC, ("/usr/bin/python3", ["x.py"], "/"), ""), True),
    ])
    async def test_a_mesh_install_says_whether_it_is_restarting(
            self, monkeypatch, plan, restarting):
        """The page prints the node's answer, so the answer has to be in it —
        and *whether* means both answers, or a constant would pass.

        `restart_plan` is pinned rather than left to the environment. It reads
        `updater._LAUNCH`, captured at import from `sys.argv`, so under a test
        runner it describes the runner: `python -m pytest` leaves an `argv[0]`
        that exists on disk and reads as re-execable, while an xdist worker's
        does not. Asserting on that is asserting on how the suite happened to be
        invoked — the same trap the sibling above pins `_LAUNCH` to avoid."""
        node, console = await _make_console()
        try:
            monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
            monkeypatch.setattr(updater, "restart_plan", lambda: plan)
            monkeypatch.setattr(type(console), "_restart_worker",
                                lambda self, mode: None)
            _, token = await _login(console)

            async def installed(release_key):
                return {"applied": "9.9.9", "version": "9.9.9",
                        "restart_required": True}

            monkeypatch.setattr(node, "install_release", installed)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/releases/install", token,
                {"release": "aa" * 20, "confirm": True})
            assert status == 200 and body["restarting"] is restarting
        finally:
            console.stop(); await node.stop()


class TestNodesAreNotLinks:
    """A node may hold several links at once, so the two are different numbers.

    They were one number under four labels — "Connected to N nodes" printed the
    link count — which is what a name that does not carry its unit costs."""

    async def _two_links_to_one_node(self, node):
        """Give the node two authenticated links to the *same* identity."""
        from src.node_id import NodeID
        from src.crypto import SessionKey
        same = NodeID(b"\x11" * 20)
        for _ in range(2):
            peer = await node._inject_peer(_FakeAuthPeerTransport())
            peer.authenticated_id = same
            peer.session = SessionKey(b"\x00" * 32)
        return same

    async def test_the_snapshot_counts_both_and_names_both(self):
        node, console = await _make_console()
        try:
            await self._two_links_to_one_node(node)
            state = await node.console_snapshot()
            assert state["link_count"] == 2
            assert state["node_count"] == 1
            # The ambiguous name is gone, not merely shadowed.
            assert "authenticated_peers" not in state
        finally:
            console.stop(); await node.stop()

    async def test_a_nodes_links_are_never_split_across_pages(self):
        """Paging by link would show one node twice, once with each half of its
        links, and count links under a heading that says nodes."""
        node, console = await _make_console()
        try:
            await self._two_links_to_one_node(node)
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET",
                "/api/nodes?scope=active&limit=1&offset=0", token)
            assert status == 200
            assert body["total"] == 1                 # one node…
            assert len(body["items"]) == 2            # …carrying both its links
            assert {row["id"] for row in body["items"]} == {"11" * 20}
        finally:
            console.stop(); await node.stop()

    async def test_the_known_table_still_pages_by_row(self):
        """Each known row is already one node, so nothing changes there."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET",
                "/api/nodes?scope=known&limit=5&offset=0", token)
            assert status == 200 and body["total"] == len(body["items"])
        finally:
            console.stop(); await node.stop()


class TestPseudoEndpoints:
    """Naming this node, and finding others by name.

    The console owns no decision here either: the node canonicalises, signs and
    announces. What this layer owns is that a signed-in operator asked, and that
    a refusal comes back as a refusal rather than a half-applied rename."""

    async def test_reading_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/pseudo", None)
            assert status == 401
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/pseudo", None, {"pseudo": "x"})
            assert status == 401
            assert node.pseudo == ""
        finally:
            console.stop(); await node.stop()

    async def test_reading_reports_the_name_the_id_and_the_limit(self):
        node, console = await _make_console()
        node.set_pseudo("Alice Ada")
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/pseudo", token)
            assert status == 200
            assert body["pseudo"] == "Alice Ada"
            assert body["id"] == node.id.raw.hex()
            assert body["max"] == 50
        finally:
            console.stop(); await node.stop()

    async def test_renaming_takes_effect_on_the_node(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/pseudo", token,
                {"pseudo": "  Alice   Ada  "})
            assert status == 200 and body["pseudo"] == "Alice Ada"
            assert node.pseudo == "Alice Ada"
        finally:
            console.stop(); await node.stop()

    async def test_an_empty_name_removes_it(self):
        node, console = await _make_console()
        node.set_pseudo("alice")
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/pseudo", token, {"pseudo": ""})
            assert status == 200 and body["pseudo"] == ""
            assert node.pseudo == "" and node.pseudo_of(node.id) == ""
        finally:
            console.stop(); await node.stop()

    async def test_a_name_the_mesh_would_refuse_is_refused_here(self):
        node, console = await _make_console()
        node.set_pseudo("keep me")
        try:
            _, token = await _login(console)
            for bad in ("x" * 51, "ali\u202ece", "bo\u200bb", 42):
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/pseudo", token, {"pseudo": bad})
                assert status == 400 and body["error"]
            # …and the rename never half-happened.
            assert node.pseudo == "keep me"
        finally:
            console.stop(); await node.stop()

    async def test_searching_is_ranked_and_partial(self):
        node, console = await _make_console()
        node.set_pseudo("Alice Ada")
        try:
            _, token = await _login(console)
            for query in ("ali", "ADA", "alice%20ada"):
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "GET", "/api/pseudo?q=" + query, token)
                assert status == 200
                assert [r["id"] for r in body["results"]] == [node.id.raw.hex()]
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/pseudo?q=nobody", token)
            assert status == 200 and body["results"] == []
        finally:
            console.stop(); await node.stop()

    async def test_the_name_is_reported_beside_every_node(self):
        node, console = await _make_console()
        node.set_pseudo("mine")
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert status == 200 and body["pseudo"] == "mine"
            # Peers, known nodes and the map all carry the field, so no page has
            # to guess where a name comes from.
            assert all("pseudo" in peer for peer in body["peers"])
            assert all("pseudo" in row for row in body["routing"])
            assert all("pseudo" in row for row in body["topology"]["direct"])
        finally:
            console.stop(); await node.stop()


class TestPublisherKeyEndpoints:
    """Making a publisher key, handing one over, and taking one in.

    A passphrase crosses this boundary, so the door is the whole of what this
    layer owns: a session for every route, and an explicit confirmation on the
    two that change what this machine can publish under."""

    async def test_reading_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/keys", None)
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_every_write_needs_a_session(self):
        node, console = await _make_console()
        try:
            for path in ("/api/keys/create", "/api/keys/import",
                         "/api/keys/offer", "/api/keys/accept",
                         "/api/keys/refuse", "/api/keys/forget"):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", path, None, {})
                assert status == 401, path
        finally:
            console.stop(); await node.stop()

    async def test_a_node_with_no_state_has_nowhere_to_keep_a_key(self):
        """Said plainly rather than as a stack trace: a node started without
        ``--data`` cannot hold a key, and that is a configuration answer."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/create", token,
                {"passphrase": "a passphrase"})
            assert status == 400 and "nowhere" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_a_key_is_made_listed_and_forgotten(self, tmp_path):
        node, console = await _make_console(state_dir=str(tmp_path))
        node._publisher_keys = _key_store(tmp_path)
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/create", token,
                {"passphrase": "a passphrase", "label": "release key"})
            assert status == 200
            key_id = body["key"]["id"]

            _, _, _, listed = await asyncio.to_thread(
                _request, console, "GET", "/api/keys", token)
            assert [row["id"] for row in listed["keys"]] == [key_id]
            assert listed["keys"][0]["label"] == "release key"
            assert listed["incoming"] == [] and listed["outgoing"] == []

            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/forget", token,
                {"key_id": key_id})
            assert status == 400          # …not without saying so

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/forget", token,
                {"key_id": key_id, "confirm": True})
            assert status == 200 and body["ok"] is True
        finally:
            console.stop(); await node.stop()

    async def test_offering_needs_a_confirmation_and_a_real_key(self, tmp_path):
        node, console = await _make_console(state_dir=str(tmp_path))
        node._publisher_keys = _key_store(tmp_path)
        try:
            _, token = await _login(console)
            _, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/create", token,
                {"passphrase": "a passphrase"})
            key_id = body["key"]["id"]
            target = NodeID.generate().raw.hex()

            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/offer", token,
                {"node": target, "key_id": key_id, "passphrase": "a passphrase"})
            assert status == 400          # no confirmation

            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/offer", token,
                {"node": target, "key_id": "aa" * 20,
                 "passphrase": "a passphrase", "confirm": True})
            assert status == 404          # no such key

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/keys/offer", token,
                {"node": target, "key_id": key_id, "passphrase": "wrong",
                 "confirm": True})
            assert status == 400 and "passphrase" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_accepting_needs_a_confirmation_and_a_passphrase(self,
                                                                   tmp_path):
        node, console = await _make_console(state_dir=str(tmp_path))
        node._publisher_keys = _key_store(tmp_path)
        try:
            _, token = await _login(console)
            for payload, expected in (
                ({"offer_id": "ab" * 16}, 400),                 # no confirm
                ({"offer_id": "ab" * 16, "confirm": True}, 400),  # no passphrase
                ({"offer_id": "ab" * 16, "passphrase": "x",
                  "confirm": True}, 400),                      # no such offer
            ):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/keys/accept", token, payload)
                assert status == expected, payload
        finally:
            console.stop(); await node.stop()

    async def test_publishing_can_name_a_held_key(self, tmp_path):
        """Named by id, because a key this node was handed has no path its
        operator ever chose."""
        node, console = await _make_console(state_dir=str(tmp_path))
        node._publisher_keys = _key_store(tmp_path)
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/releases/publish", token,
                {"notes": "", "key_id": "aa" * 20, "passphrase": "x"})
            assert status == 404
        finally:
            console.stop(); await node.stop()


class TestTheConsoleAlwaysAnswers:
    """A route that raises must still send something.

    An unhandled exception unwinds through `handle_one_request`, which sends
    nothing and closes the socket. The page that asked sees a dropped
    connection rather than an error, so whatever spinner it drew stays on
    screen — and the bug reads as "it loads for ever", which says nothing about
    where it is. That is exactly how a value that was not JSON-serialisable
    reaching `_json` presented: the package page spun and said nothing."""

    async def test_a_body_that_is_not_json_answers_500(self, monkeypatch):
        """The shape of the original bug: bytes in a response body, on a route
        whose own `try` does not cover the send."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            monkeypatch.setattr(node, "package_entry",
                                lambda record_id: {"id": record_id,
                                                   "release": b"\x00" * 20})
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/packages/" + "aa" * 20, token)
            assert status == 500
        finally:
            console.stop(); await node.stop()

    async def test_the_failure_is_not_described_to_whoever_asked(self,
                                                                 monkeypatch):
        node, console = await _make_console()
        try:
            _, token = await _login(console)

            def boom(record_id):
                raise RuntimeError("a path on this machine")

            monkeypatch.setattr(node, "package_entry", boom)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/packages/" + "aa" * 20, token)
            # 503 from the route's own guard, or 500 from the floor — either is
            # an answer. What matters is that it says nothing about us.
            assert status in (500, 503)
            assert "a path on this machine" not in json.dumps(body)
        finally:
            console.stop(); await node.stop()


class TestPackageEndpoints:
    """Finding, reading, pinning, installing and watching a package.

    The console owns none of the decisions here either — the node does — so
    these check the door: a session is required, an id that is not an id is
    refused, and the two acts that change what this machine runs (pin, install)
    both need an explicit confirmation."""

    def _tree(self, root):
        os.makedirs(os.path.join(root, "src"), exist_ok=True)
        with open(os.path.join(root, "src", "version.py"), "w") as handle:
            handle.write('__version__ = "9.9.9"\n')
        with open(os.path.join(root, "start.sh"), "w") as handle:
            handle.write("#!/bin/sh\n")
        return root

    async def test_reading_needs_a_session(self):
        node, console = await _make_console()
        try:
            for path in ("/api/packages?q=nmesh", "/api/packages/" + "a" * 40):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "GET", path, None)
                assert status == 401, path
        finally:
            console.stop(); await node.stop()

    async def test_every_write_needs_a_session(self):
        node, console = await _make_console()
        try:
            for path in ("/api/packages/install", "/api/packages/trust",
                         "/api/packages/subscribe"):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", path, None, {})
                assert status == 401, path
        finally:
            console.stop(); await node.stop()

    async def test_a_search_with_no_question_is_refused(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/packages", token)
            assert status == 400
        finally:
            console.stop(); await node.stop()

    async def test_an_unknown_package_is_not_found(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/packages/" + "a" * 40, token)
            assert status == 404
        finally:
            console.stop(); await node.stop()

    async def test_a_published_package_is_found_read_and_watched(self, tmp_path):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await node.publish_release(self._tree(str(tmp_path / "tree")),
                                       notes="what changed")

            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/packages?q=nme", token)
            assert status == 200
            found = body["results"]
            assert [row["version"] for row in found] == ["9.9.9"]
            assert found[0]["notes"] == "what changed"
            record_id = found[0]["id"]

            # …and by the id of the node that published it, which is what a
            # details page has to hand.
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET",
                "/api/packages?node=" + node.id.raw.hex(), token)
            assert status == 200 and body["results"][0]["id"] == record_id

            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/packages/" + record_id, token)
            assert status == 200 and body["subscription"] is None

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/packages/subscribe", token,
                {"id": record_id, "on": True, "auto": True, "quorum": 2})
            assert status == 200 and body["subscription"]["quorum"] == 2

            # A subscription is named by the package, not by the record it was
            # pressed on: one package is one row whoever signs or serves it.
            _, _, _, overview = await asyncio.to_thread(
                _request, console, "GET", "/api/releases", token)
            watching = overview["subscriptions"]
            assert [row["name"] for row in watching] == ["NMesh"]
            assert watching[0]["package"]["id"] == record_id

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/packages/subscribe", token,
                {"id": record_id, "on": False})
            assert status == 200 and body["ok"] is True
        finally:
            console.stop(); await node.stop()

    async def test_pinning_and_installing_both_need_confirmation(self, tmp_path):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await node.publish_release(self._tree(str(tmp_path / "tree")))
            _, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/packages?q=nmesh", token)
            record_id = body["results"][0]["id"]
            for path in ("/api/packages/trust", "/api/packages/install"):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", path, token, {"id": record_id})
                assert status == 400, path
        finally:
            console.stop(); await node.stop()

    async def test_the_key_is_pinned_from_the_record_that_carries_it(self, tmp_path):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await node.publish_release(self._tree(str(tmp_path / "tree")))
            _, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/packages?q=nmesh", token)
            record_id = body["results"][0]["id"]

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/packages/trust", token,
                {"id": record_id, "confirm": True, "auto": False})
            assert status == 200
            assert body["publisher"]["key"] == node._identity.dsa_public_key.hex()
            assert body["publisher"]["auto"] is False
        finally:
            console.stop(); await node.stop()

    async def test_a_package_downloads_as_an_opaque_archive(self, tmp_path):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            await node.publish_release(self._tree(str(tmp_path / "tree")))
            _, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/packages?q=nmesh", token)
            record_id = body["results"][0]["id"]
            status, headers, raw, _ = await asyncio.to_thread(
                _request, console, "GET",
                "/api/packages/" + record_id + "/download", token)
            assert status == 200
            assert headers["content-type"] == "application/octet-stream"
            assert headers["x-content-type-options"] == "nosniff"
            from src import core_release as cr
            assert cr.version_of(cr.open_package(raw)) == "9.9.9"
        finally:
            console.stop(); await node.stop()


class TestReleaseEndpoints:
    """Publishing, pinning and installing code over the mesh, from the console.

    The console owns none of the decisions — the node does — so these check the
    door: a session is required, a key that is not a key is refused, and
    installing needs both a pinned publisher and an explicit confirmation."""

    def _tree(self, root):
        os.makedirs(os.path.join(root, "src"), exist_ok=True)
        with open(os.path.join(root, "src", "version.py"), "w") as handle:
            handle.write('__version__ = "9.9.9"\n')
        with open(os.path.join(root, "start.sh"), "w") as handle:
            handle.write("#!/bin/sh\n")
        return root

    async def test_reading_needs_a_session(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/releases", None)
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_every_write_needs_a_session(self):
        node, console = await _make_console()
        try:
            for path in ("/api/releases/publish", "/api/releases/install",
                         "/api/releases/trust", "/api/releases/untrust",
                         "/api/releases/auto"):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", path, None, {})
                assert status == 401, path
        finally:
            console.stop(); await node.stop()

    async def test_the_overview_says_what_this_node_can_do(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "GET", "/api/releases", token)
            assert status == 200
            assert body["publishers"] == [] and body["releases"] == []
            # The key an operator hands to whoever wants to accept our releases.
            assert body["publisher_key"] and body["current"]
        finally:
            console.stop(); await node.stop()

    async def test_pinning_a_publisher_and_taking_it_back(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            key = node._identity.dsa_public_key.hex()
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/releases/trust", token,
                {"key": key, "name": "me", "auto": True})
            assert status == 200 and body["publisher"]["auto"] is True
            publisher_id = body["publisher"]["id"]

            _, _, _, overview = await asyncio.to_thread(
                _request, console, "GET", "/api/releases", token)
            assert [p["name"] for p in overview["publishers"]] == ["me"]

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/releases/auto", token,
                {"publisher_id": publisher_id, "auto": False})
            assert status == 200 and body["ok"] is True

            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/releases/untrust", token,
                {"publisher_id": publisher_id})
            assert status == 200 and body["ok"] is True
        finally:
            console.stop(); await node.stop()

    async def test_a_key_that_is_not_a_key_is_refused_with_a_reason(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for payload in ({}, {"key": ""}, {"key": "zz"}, {"key": 5}):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/releases/trust", token,
                    payload)
                assert status == 400, payload
        finally:
            console.stop(); await node.stop()

    async def test_publishing_signs_the_tree_and_lists_it(self, tmp_path):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            from src import updater
            root = self._tree(str(tmp_path))
            original = updater.install_root
            updater.install_root = lambda: root
            try:
                status, _, _, body = await asyncio.to_thread(
                    _request, console, "POST", "/api/releases/publish", token,
                    {"notes": "hello"})
            finally:
                updater.install_root = original
            assert status == 200 and body["version"] == "9.9.9"
            _, _, _, overview = await asyncio.to_thread(
                _request, console, "GET", "/api/releases", token)
            assert overview["releases"][0]["notes"] == "hello"
            # Publishing is not pinning: our own release is not installable
            # until this operator says that key is one they accept.
            assert overview["releases"][0]["state"] == "untrusted"
        finally:
            console.stop(); await node.stop()

    async def test_installing_needs_a_release_and_a_confirmation(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for payload in ({}, {"release": 5}, {"release": "aa" * 20}):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/releases/install", token,
                    payload)
                assert status == 400, payload
        finally:
            console.stop(); await node.stop()

    async def test_installing_something_nobody_announced_says_so(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/releases/install", token,
                {"release": "aa" * 20, "confirm": True})
            assert status == 400 and "no such release" in body["error"]
        finally:
            console.stop(); await node.stop()


class TestAddressRetryEndpoints:
    """The two routes added for addresses: replaying, and steering on latency.
    They return usable words, and refuse everything else."""

    async def test_retry_needs_an_id(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for payload in ({}, {"id": ""}, {"id": 12}, {"id": "aa", "uri": 5}):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/peers/retry", token, payload)
                assert status == 400, payload
        finally:
            console.stop(); await node.stop()

    async def test_retry_requires_auth(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/peers/retry", None, {"id": "aa" * 20})
            assert status == 401
        finally:
            console.stop(); await node.stop()

    async def test_retrying_an_unknown_node_says_so_and_dials_nothing(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/peers/retry", token,
                {"id": "ab" * 20})
            assert status == 400
            assert "no known address" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_retrying_reports_what_each_address_did(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            target = NodeID(b"\x5a" * 20)
            # A scheme no transport serves: the answer is immediate *and* it
            # names the problem, which is the point of the button.
            node._routing.add(target, ["nope://nowhere:1", "nope://elsewhere:2"])
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/peers/retry", token,
                {"id": target.raw.hex()})
            assert status == 200 and body["ok"] is True
            assert body["connected"] is False
            assert {row["uri"] for row in body["results"]} == {
                "nope://nowhere:1", "nope://elsewhere:2"}
            assert all(row["outcome"] == "no transport" for row in body["results"])
            # And the failure is recorded where the address table reads it.
            assert node._dial_log[target.raw.hex()]
        finally:
            console.stop(); await node.stop()

    async def test_an_address_that_is_not_that_nodes_is_refused(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            target = NodeID(b"\x5b" * 20)
            node._routing.add(target, ["nope://known:1"])
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/peers/retry", token,
                {"id": target.raw.hex(), "uri": "tcp://169.254.169.254:80"})
            assert status == 400
            assert "not an address of that node" in body["error"]
        finally:
            console.stop(); await node.stop()

    async def test_dynamic_addressing_toggles_and_shows_up_in_the_snapshot(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            _, _, _, state = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert state["dynamic_address"] is False
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/addressing/dynamic", token,
                {"enabled": True})
            assert status == 200 and body["enabled"] is True
            assert node.dynamic_address is True
            _, _, _, state = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert state["dynamic_address"] is True
        finally:
            console.stop(); await node.stop()

    async def test_dynamic_addressing_refuses_anything_but_a_boolean(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for payload in ({}, {"enabled": "yes"}, {"enabled": 1}, {"enable": True}):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/addressing/dynamic", token, payload)
                assert status == 400, payload
        finally:
            console.stop(); await node.stop()

    async def test_multi_link_operation_is_settable_and_shows_in_the_snapshot(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            _, _, _, state = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert state["mlo"]["always"] is False
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/mlo", token,
                {"always": True, "skew_ms": 45, "drop_percent": 25})
            assert status == 200
            assert body["mlo"]["always"] is True
            assert body["mlo"]["skew_ms"] == 45
            assert body["mlo"]["drop_percent"] == 25
            _, _, _, state = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert state["mlo"]["active"] is True
        finally:
            console.stop(); await node.stop()

    async def test_multi_link_operation_refuses_what_is_not_a_number(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for payload in ({"skew_ms": "fast"}, {"drop_percent": None}):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/mlo", token, payload)
                assert status == 400, payload
            # …and an out-of-range number is bounded rather than refused: the
            # node owns the bounds, and a slider that can only be wrong is
            # worse than one that saturates.
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/mlo", token, {"drop_percent": 5000})
            assert status == 200 and body["mlo"]["drop_percent"] == 100
        finally:
            console.stop(); await node.stop()

    async def test_the_four_cadence_bounds_are_settable(self):
        """A range per mode, not one window: two numbers leave the ceiling as
        a lever a peer can pull (see `src/mlo.py`)."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/mlo", token,
                {"keepalive_fast_min": 250, "keepalive_slow_max": 45000})
            assert status == 200
            bounds = body["mlo"]["bounds_ms"]
            assert bounds["fast_min"] == 250 and bounds["slow_max"] == 45000
            # The two nobody touched are still what they were.
            assert bounds["fast_max"] == 1000 and bounds["slow_min"] == 15000
            assert node.keepalive_bounds().fast_min == 250
        finally:
            console.stop(); await node.stop()

    async def test_the_balance_is_settable_and_shows_the_resulting_order(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/addressing/balance", token,
                {"value": 100})
            assert status == 200 and body["value"] == 100
            assert node.transport_balance == 100
            # The console receives the order the node computed, not an
            # instruction to recompute it itself.
            assert [entry["scheme"] for entry in body["preference"]]
            _, _, _, state = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert state["transport_balance"] == 100
            assert state["transport_preference"] == body["preference"]
        finally:
            console.stop(); await node.stop()

    async def test_the_balance_refuses_anything_outside_its_range(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for payload in ({}, {"value": -1}, {"value": 101}, {"value": "half"},
                            {"value": None}):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/addressing/balance", token, payload)
                assert status == 400, payload
            assert node.transport_balance == 50
        finally:
            console.stop(); await node.stop()


class TestTheNodePage:
    """`/node` is the node view as a page of its own, for the window and the tab
    a viewer may prefer. In place, chat and fleet mount the same view directly —
    so nothing here has to be frameable, and nothing here is."""

    async def test_it_is_served_with_its_assets(self):
        node, console = await _make_console()
        try:
            for path, kind in (("/node", "text/html"),
                               ("/node.js", "application/javascript"),
                               ("/node.css", "text/css")):
                status, headers, body, _ = await asyncio.to_thread(
                    _request, console, "GET", path)
                assert status == 200, path
                assert headers["content-type"].startswith(kind), path
                assert body
        finally:
            console.stop(); await node.stop()

    async def test_nothing_this_console_serves_may_be_framed(self):
        """Showing a node inside chat is a *mount*, not a frame: the same view,
        in the same document. So there is no reason to let anything here be
        put in a frame, and the answer stays no for every page."""
        node, console = await _make_console()
        try:
            for path in ("/", "/node", "/node.js", "/node.css"):
                _s, headers, _b, _j = await asyncio.to_thread(
                    _request, console, "GET", path)
                policy = headers["content-security-policy"]
                assert "frame-ancestors 'none'" in policy, path
                assert policy.count("frame-ancestors") == 1, path
                assert "default-src 'self'" in policy and "unsafe-inline" not in policy
        finally:
            console.stop(); await node.stop()

    async def test_the_page_is_public_but_says_nothing_without_a_session(self):
        """Same shape as every other page here: the markup is public, and every
        call it makes needs the session."""
        node, console = await _make_console()
        try:
            status, _, body, _ = await asyncio.to_thread(_request, console, "GET", "/node")
            assert status == 200 and b"Sign in" in body
            for path in ("/api/state", "/api/app-api"):
                status, _, _, _ = await asyncio.to_thread(_request, console, "GET", path)
                assert status == 401, path
        finally:
            console.stop(); await node.stop()


class TestSayingSomebodyIsHere:
    """The console is what knows a page is open, and the node needs to know:
    it is what decides whether multi-link operation — a probe ten times a
    second per bundled link — is worth paying for (`MeshNode.awake`).

    Every page counts, not just the dashboard: chat and fleet never ask for
    `/api/state`, so waking on that one route read a console open on chat as an
    empty room. And a page on somebody *else's* machine does not count at all:
    what this node spends on itself must not be something the network turns
    on."""

    async def _awake(self, node, timeout=2.0):
        """The awake book is the node's and is written on its loop, so the
        answer arrives a turn after the request was served."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not node.awake():
            await asyncio.sleep(0.01)
        return node.awake()

    async def test_a_page_asking_for_anything_says_somebody_is_here(self):
        node, console = await _make_console()
        try:
            assert not node.awake()
            _status, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token)
            assert status == 200
            assert await self._awake(node)
            assert node.awake_sources() == ["console"]
        finally:
            console.stop(); await node.stop()

    async def test_a_stranger_is_nobody(self):
        node, console = await _make_console()
        try:
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state")
            assert status == 401
            await asyncio.sleep(0.1)
            assert not node.awake()
        finally:
            console.stop(); await node.stop()

    async def test_a_peer_driving_us_does_not_wake_us(self):
        """A call the fleet app replays on a peer's behalf is a page on their
        machine. It is authorised — and it is still not somebody here."""
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", token, None, None,
                False, None, {REPLAY_HEADER: "1"})
            assert status == 200
            await asyncio.sleep(0.1)
            assert not node.awake()
        finally:
            console.stop(); await node.stop()

    async def test_a_page_holding_the_stream_holds_it_awake(self):
        """A page with its interval turned off asks for nothing until something
        moves. The connection it holds is what says it is still there."""
        node, console = await _make_console()
        connection = None
        try:
            _status, token = await _login(console)
            connection = http.client.HTTPConnection(console.host, console.port,
                                                    timeout=8)
            connection.request("GET", "/api/events",
                               headers={"Authorization": "Bearer " + token})
            response = connection.getresponse()
            assert response.status == 200
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and console.open_streams < 1:
                await asyncio.sleep(0.01)
            # Forget every moment: what is left is the state.
            node._awake_since.clear()
            assert node.awake_sources() == ["console stream"]
        finally:
            if connection is not None:
                connection.close()
            console.stop(); await node.stop()

    async def test_a_console_that_has_stopped_holds_nothing(self):
        node, console = await _make_console()
        try:
            assert "console stream" in node._awake_holds
        finally:
            console.stop(); await node.stop()
        assert "console stream" not in node._awake_holds


class TestTheReplayedGrants:
    """The relay writes the grants it read from its ledger as headers beside
    the replay marker; the console turns them into an origin, and a replayed
    call names a further node only under `full`."""

    async def _catalogue(self, console, token, **headers):
        frame = {"v": 1, "id": "c", "op": "control.catalogue", "params": {}}
        status, _, _, reply = await asyncio.to_thread(
            _request, console, "POST", "/api/control", token, frame,
            headers=headers)
        return status, reply

    @staticmethod
    def _names(reply):
        return {f"{module['module']}.{op['name']}"
                for module in reply["result"]["modules"]
                for op in module["operations"]}

    async def test_full_reaches_what_this_machine_does(self):
        from src.apps.fleet_console import FULL_HEADER
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            _, here = await self._catalogue(console, token)
            _, full = await self._catalogue(console, token, **{
                REPLAY_HEADER: "1", FULL_HEADER: "1"})
            _, remote = await self._catalogue(console, token, **{REPLAY_HEADER: "1"})
            assert self._names(full) == self._names(here)
            assert self._names(remote) < self._names(here)
        finally:
            console.stop(); await node.stop()

    async def test_a_grant_header_alone_grants_nothing(self):
        from src.apps.fleet_console import FULL_HEADER
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            _, here = await self._catalogue(console, token, **{FULL_HEADER: "1"})
            # Without the replay marker it is this machine's own page, which
            # already reaches everything — the header could only ask for less.
            assert here["ok"] is True
        finally:
            console.stop(); await node.stop()

    async def test_a_replayed_call_names_another_node_only_under_full(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, reply = await self._catalogue(console, token, **{
                REPLAY_HEADER: "1", "X-NMesh-Node": "ab" * 20})
            assert reply["ok"] is False and reply["code"] == "bad_request"
        finally:
            console.stop(); await node.stop()


class TestRestartingOnce:
    async def test_a_second_click_is_the_same_restart(self, monkeypatch):
        node, console = await _make_console()
        ran, go = [], threading.Event()

        def worker(mode):
            ran.append(mode)
            go.wait(5)
        monkeypatch.setattr(console, "_restart_worker", worker)
        monkeypatch.setattr(updater, "restart_plan", lambda: ("exec", [], ""))
        try:
            assert [console.restart() for _ in range(3)] == [True] * 3
            await asyncio.sleep(0.05)
            assert len(ran) == 1
        finally:
            go.set(); console.stop(); await node.stop()

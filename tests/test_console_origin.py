"""
Whose page is asking, and whose cookie it is.

`SameSite=Strict` stops another *site*, and a browser's idea of a site ignores
the port: a page served by anything else on the same host could drive the
console of whoever was signed in. And the cookie jar ignores the port too, so
two consoles on one host signed each other out while both called their cookie
the same thing.
"""
import asyncio

import pytest

from src.apps.fleet_console import (FULL_HEADER, GOVERN_HEADER, REPLAY_HEADER,
                                    LocalConsole)
from src.webconsole import WebConsole, _cookie_name, _same_origin
from tests.test_webconsole import PW, _login, _make_console, _request


async def _post(console, headers, *, cookie=None, token=None, path="/api/invite",
                body=None):
    status, _, _, answer = await asyncio.to_thread(
        _request, console, "POST", path, token, body or {}, None, False, cookie,
        headers)
    return status, answer


class TestACookieIsNotAPage:
    @pytest.mark.parametrize("headers,status", [
        # Another port of the same host, another site, a sandboxed frame.
        ({"Origin": "http://127.0.0.1:1"}, 403),
        ({"Origin": "http://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Sec-Fetch-Site": "none"}, 403),
        # The browser's own verdict, whatever the page claims beside it.
        ({"Sec-Fetch-Site": "same-site", "Origin": "HERE"}, 403),
        ({}, 403),
        ({"Origin": "HERE"}, 200),
        ({"Sec-Fetch-Site": "same-origin", "Origin": "HERE"}, 200),
        # Proxies: one that rewrote Host, seen by a browser that says
        # same-origin; and one seen by a browser too old to.
        ({"Sec-Fetch-Site": "same-origin", "Origin": "https://mesh.example"}, 200),
        ({"Origin": "https://mesh.example", "Host": "mesh.example"}, 200),
        ({"Origin": "https://mesh.example",
          "X-Forwarded-Host": "mesh.example"}, 200),
        # A LAN name.
        ({"Origin": "http://nas:8787", "Host": "nas:8787"}, 200),
        ({"Origin": "http://nas:8788", "Host": "nas:8787"}, 403),
    ])
    async def test_a_post_carried_by_the_cookie(self, headers, status):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            headers = {name: value.replace(
                "HERE", f"http://127.0.0.1:{console.port}")
                for name, value in headers.items()}
            got, answer = await _post(console, headers,
                                      cookie=f"{console.cookie_name}={token}")
            assert got == status, answer
            assert ("code" in answer) is (status == 200)
        finally:
            console.stop(); await node.stop()

    async def test_a_token_that_was_put_there_needs_no_origin(self):
        """nmeshctl, the fleet relay, the app surface: no browser involved."""
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            assert (await _post(console, {}, token=token))[0] == 200
            assert (await _post(console, {"Origin": "http://evil.example"},
                                token=token))[0] == 200
            local = LocalConsole()
            local.bind(console)
            status, _, _ = await asyncio.to_thread(
                local.call, "POST", "/api/invite", b"{}", token, govern=True)
            assert status == 200
        finally:
            console.stop(); await node.stop()

    async def test_the_login_form_belongs_to_this_console_too(self):
        node, console = await _make_console()
        try:
            for headers, status in (({"Origin": "http://evil.example"}, 403),
                                    ({"Sec-Fetch-Site": "same-site"}, 403),
                                    ({"Origin": "http://127.0.0.1:"
                                      + str(console.port)}, 200),
                                    ({}, 200)):
                got, _ = await _post(console, headers, path="/api/login",
                                     body={"password": PW})
                assert got == status, headers
        finally:
            console.stop(); await node.stop()

    async def test_nobody_signed_in_is_still_told_that(self):
        node, console = await _make_console()
        try:
            assert (await _post(console, {}))[0] == 401
        finally:
            console.stop(); await node.stop()


class TestSameOrigin:
    @pytest.mark.parametrize("origin,host,secure,same", [
        ("https://mesh.example", "mesh.example:443", True, True),
        ("http://mesh.example", "mesh.example:80", False, True),
        ("https://MESH.example", "mesh.example", True, True),
        ("https://[2001:db8::1]:8787", "[2001:db8::1]:8787", True, True),
        ("https://[2001:db8::1]", "[2001:db8::1]", True, True),
        ("http://[2001:db8::1]", "[2001:db8::1]", True, False),
        ("http://mesh.example", "mesh.example", True, False),
        ("https://mesh.example", "mesh.example", False, True),
        ("https://mesh.example.evil", "mesh.example", True, False),
        ("null", "null", False, False), ("", "", False, False),
        ("mesh.example", "mesh.example", False, False),
        ("file://", "", False, False), ("ftp://a:1", "a:1", False, False),
    ])
    def test_the_two_the_browser_wrote(self, origin, host, secure, same):
        assert _same_origin(origin, host, secure) is same


class TestTwoConsolesOneHost:
    async def test_they_do_not_share_a_cookie(self):
        one_node, one = await _make_console()
        two_node, two = await _make_console()
        try:
            # What a browser holds after signing in to both on 127.0.0.1.
            jar = {}
            for console in (one, two):
                _, headers, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/login", None, {"password": PW})
                name, _, value = headers["set-cookie"].split(";")[0].partition("=")
                jar[name] = value
            cookie = "; ".join(f"{name}={value}" for name, value in jar.items())
            for console in (one, two):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "GET", "/api/state", None, None, None,
                    False, cookie)
                assert status == 200
        finally:
            one.stop(); two.stop()
            await one_node.stop(); await two_node.stop()

    async def test_a_neighbour_cookie_nobody_can_parse_hides_nothing(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            status, _, _, _ = await asyncio.to_thread(
                _request, console, "GET", "/api/state", None, None, None, False,
                f'prefs={{"a": [1, 2]}}; a@b=1; {console.cookie_name}={token}')
            assert status == 200
        finally:
            console.stop(); await node.stop()

    def test_the_name_is_the_nodes_and_keeps_its_promise(self):
        plain, secure = (_cookie_name(b"\x01" * 20, tls) for tls in (False, True))
        assert plain != _cookie_name(b"\x02" * 20, False)
        assert (b"\x01" * 20).hex()[:8] not in plain
        # `__Host-` without Secure is a cookie every browser drops.
        assert not plain.startswith("__") and secure == "__Host-" + plain

    async def test_under_tls_the_cookie_meets_what_its_prefix_demands(self):
        node, _plain = await _make_console()
        _plain.stop()
        console = WebConsole(node, host="127.0.0.1", port=0, password=PW)
        console.start(loop=asyncio.get_running_loop())
        try:
            _, headers, _, _ = await asyncio.to_thread(
                _request, console, "POST", "/api/login", None,
                {"password": PW}, None, True)
            cookie = headers["set-cookie"]
            assert cookie.startswith("__Host-")
            assert "; Secure" in cookie and "; Path=/;" in cookie
            assert "domain" not in cookie.lower()
        finally:
            console.stop(); await node.stop()


class TestTheOlderRoutesAskForTheSameGrant:
    """`join.invite` needs `govern`, and `/api/relay/invite` handed out the
    same thing to a console holding only `manage`."""

    @pytest.mark.parametrize("path", ["/api/relay/invite", "/api/connect/accept",
                                      "/api/app/publish", "/api/store/publish"])
    async def test_govern_and_not_manage(self, path):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            manage = {REPLAY_HEADER: "1"}
            status, answer = await _post(console, manage, token=token, path=path)
            assert status == 403 and "govern" in answer["error"]
            for allowed in ({}, {**manage, GOVERN_HEADER: "1"},
                            {**manage, FULL_HEADER: "1"}):
                status, _ = await _post(console, allowed, token=token, path=path)
                assert status != 403, allowed
        finally:
            console.stop(); await node.stop()


class TestNoRightChosenIsNotEveryRight:
    """What the page sent reaches the fleet app as it was: nothing at all is
    the default, an empty list is an empty list — the app refuses that one."""

    class _Fleet:
        me = "ab" * 20

        def __init__(self):
            self.caps = []

        def approve(self, node, caps=None):
            self.caps.append(caps)
            return True

        def provision_local(self, targets, *, caps=None, **_rest):
            self.caps.append(caps)
            return []

        def provision(self, node, targets, *, caps=None, **_rest):
            self.caps.append(caps)
            return "rid"

        def remote_drop_session(self, session):
            pass

    @pytest.mark.parametrize("path,body", [
        ("/api/fleet/approve", {"node": "cd" * 20}),
        ("/api/fleet/provision", {"targets": [{"host": "192.0.2.1"}],
                                  "username": "root"}),
        ("/api/fleet/provision", {"node": "cd" * 20, "username": "root",
                                  "targets": [{"host": "192.0.2.1"}]}),
    ])
    async def test_through_the_route(self, path, body, monkeypatch):
        fleet = self._Fleet()
        monkeypatch.setattr(WebConsole, "_fleet", property(lambda _self: fleet))
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for extra in ({}, {"caps": []}, {"caps": ["statut"]},
                          {"caps": ["status"]}):
                status, _ = await _post(console, {}, token=token, path=path,
                                        body={**body, **extra})
                assert status == 200
            assert fleet.caps == [None, [], ["statut"], ["status"]]
        finally:
            console.stop(); await node.stop()

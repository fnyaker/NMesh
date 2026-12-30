"""
A client that connects and says nothing must not be able to stop the console.

The console listens on a socket wrapped for TLS, and a wrapped listening socket
handshakes inside ``accept()``: one silent connection held the only accepting
thread, and every other request waited behind it for as long as it stayed. These
tests are written from what an unauthenticated client can do, not from the code
that handles it — connect and be silent, connect in numbers, hang up mid-request.
"""
import asyncio
import http.server
import pathlib
import re
import socket
import sys
import threading
import time

import pytest

import src.http_server as http_server
import src.webconsole as webconsole
from src.http_server import HardenedServer
from src.node import MeshNode
from src.webconsole import WebConsole
from tests.conftest import make_manager
from tests.test_webconsole import PW, _request


async def _tls_console():
    node = MeshNode(transport_manager=make_manager())
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=True, password=PW)
    console.start(loop=asyncio.get_running_loop())
    return node, console


async def _page(console, wait: float = 5.0):
    return await asyncio.wait_for(
        asyncio.to_thread(_request, console, "GET", "/", None, tls=True), wait)


def _silent(console) -> socket.socket:
    return socket.create_connection(("127.0.0.1", console.port), timeout=5)


def _closed_within(sock: socket.socket, seconds: float) -> bool:
    sock.settimeout(seconds)
    try:
        return sock.recv(1) == b""
    except ConnectionError:
        return True
    except OSError:
        return False


class TestASilentClient:
    async def test_does_not_stop_anybody_else_being_served(self):
        node, console = await _tls_console()
        held = [_silent(console) for _ in range(3)]
        try:
            status, *_ = await _page(console)
            assert status == 200
        finally:
            for sock in held:
                sock.close()
            console.stop()
            await node.stop()

    async def test_is_let_go_after_the_timeout(self, monkeypatch):
        monkeypatch.setattr(webconsole, "CONNECTION_TIMEOUT", 0.4)
        node, console = await _tls_console()
        sock = _silent(console)
        try:
            assert await asyncio.to_thread(_closed_within, sock, 5.0)
        finally:
            sock.close()
            console.stop()
            await node.stop()


class TestManyClients:
    async def test_past_the_ceiling_a_new_connection_is_closed_unserved(self, monkeypatch):
        monkeypatch.setattr(http_server, "MAX_CONNECTIONS", 3)
        node, console = await _tls_console()
        held = [_silent(console) for _ in range(3)]
        try:
            await asyncio.sleep(0.3)             # let each one take its slot
            extra = _silent(console)
            assert await asyncio.to_thread(_closed_within, extra, 3.0)
            extra.close()
        finally:
            for sock in held:
                sock.close()
        try:
            await asyncio.sleep(0.5)             # their slots come back
            status, *_ = await _page(console)
            assert status == 200
        finally:
            console.stop()
            await node.stop()


@pytest.mark.skipif(sys.platform != "linux",
                    reason="only Linux answers on all of 127.0.0.0/8")
class TestOneClientCannotTakeEverySlot:
    async def test_the_others_are_still_served(self, monkeypatch):
        """The whole point of a per-address bound: the total ceiling alone turns
        one client's unfinished requests into the console being down."""
        import http.client
        import ssl
        monkeypatch.setattr(http_server, "MAX_PER_ADDRESS", 3)
        node, console = await _tls_console()
        held = [_silent(console) for _ in range(3)]
        try:
            await asyncio.sleep(0.3)
            extra = _silent(console)             # a fourth from the same address
            assert await asyncio.to_thread(_closed_within, extra, 3.0)
            extra.close()

            def from_another_address():
                ctx = ssl._create_unverified_context()
                conn = http.client.HTTPSConnection(
                    "127.0.0.1", console.port, timeout=5, context=ctx,
                    source_address=("127.0.0.2", 0))
                conn.request("GET", "/")
                return conn.getresponse().status
            status = await asyncio.wait_for(asyncio.to_thread(from_another_address), 6)
            assert status == 200
        finally:
            for sock in held:
                sock.close()
            console.stop()
            await node.stop()


class TestAClientThatHangsUp:
    def _raise(self, server, exc):
        try:
            raise exc
        except Exception:
            server.handle_error(None, ("127.0.0.1", 1))

    def test_is_not_written_to_stderr(self, capsys):
        server = HardenedServer(("127.0.0.1", 0), webconsole.BaseHTTPRequestHandler)
        try:
            for exc in (ConnectionResetError(), BrokenPipeError(), TimeoutError(),
                        EOFError()):
                self._raise(server, exc)
        finally:
            server.server_close()
        assert capsys.readouterr().err == ""

    def test_a_real_fault_still_is(self, capsys):
        server = HardenedServer(("127.0.0.1", 0), webconsole.BaseHTTPRequestHandler)
        try:
            self._raise(server, ValueError("a bug"))
        finally:
            server.server_close()
        assert "ValueError" in capsys.readouterr().err


def test_every_http_server_in_the_tree_is_the_hardened_one():
    """The three servers share what is above. A fourth, or a return to the bare
    class, would bring the silent client back."""
    root = pathlib.Path(__file__).resolve().parent.parent / "src"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "http_server.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"ThreadingHTTPServer\s*\(|ThreadingHTTPServer,", text) \
                or re.search(r"import[^\n]*ThreadingHTTPServer", text):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []


def test_every_handler_sets_a_timeout():
    root = pathlib.Path(__file__).resolve().parent.parent / "src"
    for name in ("webconsole.py", "apps/mcp.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "timeout = CONNECTION_TIMEOUT" in text, name


class TestTheCiphersOffered:
    async def _handshake(self, console, version, ciphers):
        import ssl

        def connect():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.maximum_version = version
            if ciphers:
                ctx.set_ciphers(ciphers)
            with socket.create_connection(("127.0.0.1", console.port), timeout=5) as raw:
                with ctx.wrap_socket(raw) as tls:
                    return tls.cipher()[0]
        return await asyncio.to_thread(connect)

    async def test_tls_1_2_offers_forward_secrecy_with_an_aead_and_nothing_else(self):
        import ssl
        node, console = await _tls_console()
        try:
            assert "GCM" in await self._handshake(console, ssl.TLSVersion.TLSv1_2,
                                                  "ECDHE+AESGCM")
            for weak in ("AES256-SHA", "ECDHE+AES256+SHA", "AES128-SHA256", "AES256-GCM-SHA384"):
                with pytest.raises(ssl.SSLError):
                    await self._handshake(console, ssl.TLSVersion.TLSv1_2,
                                          weak + ":@SECLEVEL=0")
        finally:
            console.stop()
            await node.stop()

    async def test_tls_1_3_is_still_served(self):
        import ssl
        node, console = await _tls_console()
        try:
            assert await self._handshake(console, ssl.TLSVersion.TLSv1_3, None)
        finally:
            console.stop()
            await node.stop()


def _speak(sock: socket.socket, text: str) -> None:
    sock.sendall(text.encode("ascii"))


async def _plain_console():
    node = MeshNode(transport_manager=make_manager())
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False, password=PW)
    console.start(loop=asyncio.get_running_loop())
    return node, console


def _drip(sock: socket.socket, piece: bytes, seconds: float) -> bool:
    """Send ``piece`` again and again; did the other end hang up in time?"""
    end = time.monotonic() + seconds
    sock.settimeout(0.05)
    while time.monotonic() < end:
        try:
            sock.sendall(piece)
            if sock.recv(4096) == b"":
                return True
        except TimeoutError:
            continue
        except OSError:
            return True
    return False


class TestAClientThatSpeaksSlowly:
    """A socket timeout starts again at every byte: one byte now and then held
    a connection for ever, and thirty-two of them the whole address."""

    async def test_a_head_that_never_ends_is_let_go(self, monkeypatch):
        monkeypatch.setattr(webconsole, "CONNECTION_TIMEOUT", 0.6)
        node, console = await _plain_console()
        sock = _silent(console)
        try:
            _speak(sock, "GET / HTTP/1.1\r\nX-Pad: ")
            assert await asyncio.to_thread(_drip, sock, b"a", 5.0)
        finally:
            sock.close()
            console.stop()
            await node.stop()

    async def test_a_body_under_the_slowest_link_is_let_go(self, monkeypatch):
        monkeypatch.setattr(webconsole, "CONNECTION_TIMEOUT", 0.6)
        monkeypatch.setattr(http_server, "MIN_RATE", 100_000)
        node, console = await _plain_console()
        sock = _silent(console)
        try:
            _speak(sock, "POST /api/login HTTP/1.1\r\nHost: x\r\n"
                         "Content-Type: application/json\r\n"
                         "Content-Length: 4000\r\n\r\n{")
            assert await asyncio.to_thread(_drip, sock, b" ", 5.0)
        finally:
            sock.close()
            console.stop()
            await node.stop()

    async def test_a_big_body_has_the_time_its_size_needs(self, monkeypatch):
        monkeypatch.setattr(webconsole, "CONNECTION_TIMEOUT", 0.4)
        node, console = await _plain_console()
        sock = _silent(console)
        body = b'{"password":"%s"}' % PW.encode()
        body = body + b" " * (4096 - len(body))

        def ask() -> bytes:
            _speak(sock, "POST /api/login HTTP/1.1\r\nHost: x\r\n"
                         "Content-Type: application/json\r\n"
                         f"Content-Length: {len(body)}\r\n\r\n")
            for at in range(0, len(body), 512):         # 0.8 s in all
                sock.sendall(body[at:at + 512])
                time.sleep(0.1)
            sock.settimeout(5)
            return sock.recv(4096)
        try:
            assert (await asyncio.to_thread(ask)).startswith(b"HTTP/1.1 200")
        finally:
            sock.close()
            console.stop()
            await node.stop()


async def _all_waiting(console, count: int) -> None:
    """Each connection's own thread has taken its place."""
    for _ in range(500):
        if len(console._server._waiting) == count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{len(console._server._waiting)} of {count} came in")


class TestRoomForTheNextOne:
    async def test_the_longest_silent_gives_its_place(self, monkeypatch):
        monkeypatch.setattr(http_server, "MAX_PER_ADDRESS", 3)
        monkeypatch.setattr(http_server, "IDLE_BEFORE_YIELD", 0.2)
        node, console = await _plain_console()
        held = [_silent(console) for _ in range(3)]
        try:
            await _all_waiting(console, 3)
            await asyncio.sleep(0.3)
            status, *_ = await asyncio.to_thread(_request, console, "GET", "/")
            assert status == 200
            closed = [await asyncio.to_thread(_closed_within, sock, 0.5)
                      for sock in held]
            assert closed.count(True) == 1
        finally:
            for sock in held:
                sock.close()
            console.stop()
            await node.stop()

    async def test_one_that_has_just_come_keeps_it(self, monkeypatch):
        monkeypatch.setattr(http_server, "MAX_PER_ADDRESS", 2)
        node, console = await _plain_console()
        monkeypatch.setattr(http_server, "IDLE_BEFORE_YIELD", 60)
        held = [_silent(console) for _ in range(2)]
        try:
            await _all_waiting(console, 2)
            extra = _silent(console)
            assert await asyncio.to_thread(_closed_within, extra, 2.0)
            extra.close()
            assert not await asyncio.to_thread(_closed_within, held[0], 0.3)
        finally:
            for sock in held:
                sock.close()
            console.stop()
            await node.stop()


    async def test_one_being_served_is_never_the_one_to_go(self, monkeypatch):
        """A page's change stream is quiet for long, and is not idle."""
        monkeypatch.setattr(http_server, "MAX_PER_ADDRESS", 1)
        monkeypatch.setattr(http_server, "IDLE_BEFORE_YIELD", 0.0)
        node, console = await _plain_console()
        sock = _silent(console)
        try:
            token = console._issue_token()
            _speak(sock, "GET /api/events HTTP/1.1\r\nHost: x\r\n"
                         f"Authorization: Bearer {token}\r\n\r\n")
            sock.settimeout(5)
            got = b""
            while b"event: ready" not in got:
                got += await asyncio.to_thread(sock.recv, 4096)
            extra = _silent(console)
            assert await asyncio.to_thread(_closed_within, extra, 2.0)
            extra.close()
            node._note_change("links")
            while b"event: change" not in got:
                piece = await asyncio.to_thread(sock.recv, 4096)
                assert piece
                got += piece
        finally:
            sock.close()
            console.stop()
            await node.stop()

    async def test_an_answer_nobody_reads_is_given_up(self, monkeypatch):
        monkeypatch.setattr(http_server, "MIN_RATE", 10 ** 9)
        gone = threading.Event()

        class Big(http.server.BaseHTTPRequestHandler):
            timeout = 0.5

            def do_GET(self):
                try:
                    self.wfile.write(bytes(50_000_000))
                except TimeoutError as exc:
                    assert "too slowly" in str(exc)
                    gone.set()
                    raise

            def log_message(self, *_args):
                pass
        server = HardenedServer(("127.0.0.1", 0), Big)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        sock = socket.create_connection(server.server_address, timeout=5)
        try:
            _speak(sock, "GET / HTTP/1.0\r\n\r\n")

            def sip():
                # Never silent for the socket's timeout, never fast either.
                while not gone.is_set() and time.monotonic() < end:
                    sock.recv(256 * 1024)
                    time.sleep(0.02)
            end = time.monotonic() + 10
            await asyncio.to_thread(sip)
            assert gone.is_set()
        finally:
            sock.close()
            server.shutdown()
            server.server_close()


class TestIPv6:
    async def test_the_console_answers_there(self):
        if not _has_ipv6():
            pytest.skip("no IPv6 loopback on this machine")
        node = MeshNode(transport_manager=make_manager())
        console = WebConsole(node, host="::1", port=0, use_tls=False, password=PW)
        console.start(loop=asyncio.get_running_loop())
        try:
            assert console.url == f"http://[::1]:{console.port}/"
            status, *_ = await asyncio.to_thread(_request, console, "GET", "/")
            assert status == 200
        finally:
            console.stop()
            await node.stop()


def _has_ipv6() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
        return True
    except OSError:
        return False

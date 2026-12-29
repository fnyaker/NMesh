"""
What an address means before a socket sees it: what is refused, how one remote
is spelled whichever socket it was seen on, and which answers of a resolver are
used. Tables, and no lookup that leaves the machine.
"""
import asyncio
import os
import socket
import threading

import pytest

from src.transports import resolve as R
from src.transports.tcp import TCPServer

V4, V6 = socket.AF_INET, socket.AF_INET6
NAME = "node-a.example"
MULTICAST = socket.inet_ntoa(b"\xe0\0\0\1")


# ---------------------------------------------------------------------------
# host:port
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("address, expected", [
    ("192.0.2.1:1", ("192.0.2.1", 1)),
    ("192.0.2.1:65535", ("192.0.2.1", 65535)),
    ("[2001:db8::1]:80", ("2001:db8::1", 80)),
    (f"{NAME}:00080", (NAME, 80))])
@pytest.mark.parametrize("listening", [False, True])
def test_host_port_takes(address, expected, listening):
    assert R.host_port(address, listening=listening) == expected


@pytest.mark.parametrize("address, expected", [
    ("192.0.2.1:0", ("192.0.2.1", 0)), (":80", ("", 80)), (":0", ("", 0))])
def test_only_a_listener_may_leave_the_host_or_the_port_open(address, expected):
    assert R.host_port(address, listening=True) == expected
    with pytest.raises(ValueError, match="no host|invalid port"):
        R.host_port(address)


@pytest.mark.parametrize("address, why", [
    ("192.0.2.1", "invalid address"), ("2001:db8::1", "invalid address"),
    ("[2001:db8::1]", "invalid address"), ("", "invalid address"),
    # int() would take each of these, or most of them.
    *((f"192.0.2.1:{port}", "invalid port") for port in (
        "", "http", "-1", "+80", " 80", "8_0", "000080", "65536", "99999",
        "\u0668\u0660", "\u00b2"))])
@pytest.mark.parametrize("listening", [False, True])
def test_host_port_refuses(address, why, listening):
    with pytest.raises(ValueError, match=why):
        R.host_port(address, listening=listening)


# ---------------------------------------------------------------------------
# A literal address, one spelling per remote
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("host, port, expected", [
    ("192.0.2.1", 1, (V4, ("192.0.2.1", 1))),
    ("192.0.2.1", 65535, (V4, ("192.0.2.1", 65535))),
    ("::ffff:192.0.2.1", 9, (V4, ("192.0.2.1", 9))),
    ("2001:DB8:0::1", 9, (V6, ("2001:db8::1", 9, 0, 0))),
    ("fe80::1%1", 9, (V6, ("fe80::1", 9, 0, 1))),
    ("fe80::1%4294967295", 9, (V6, ("fe80::1", 9, 0, 2 ** 32 - 1))),
    ("fe80::1%wlan7", 9, (V6, ("fe80::1", 9, 0, 7))),
    *((host, 9, None) for host in (
        None, b"192.0.2.1", "", NAME, "0.0.0.0", "::", MULTICAST, "ff02::1",
        "255.255.255.255", "::ffff:255.255.255.255", "::ffff:0.0.0.0",
        "192.0.2.1%1", "::ffff:192.0.2.1%1", "fe80::1%0", "fe80::1%4294967296",
        "fe80::1%nosuch", "fe80::1%\u0663", "fe80::1%\u00b2")),
    *(("192.0.2.1", port, None) for port in (0, -1, 65536, True, "9", None, 9.0))])
def test_numeric(monkeypatch, host, port, expected):
    def index(name):
        if name == "wlan7":
            return 7
        raise OSError(19, "No such device")
    monkeypatch.setattr(socket, "if_nametoindex", index)
    assert R.numeric(host, port) == expected


@pytest.mark.parametrize("seen, expected", [
    (("192.0.2.1", 9), "192.0.2.1"),
    (("::ffff:192.0.2.1", 9, 0, 0), "192.0.2.1"),
    (("2001:DB8:0::1", 9, 0, 0), "2001:db8::1"),
    (("2001:db8::1", 9, 0, 3), "2001:db8::1"),
    (("2001:db8::1%3", 9), "2001:db8::1"),
    (("fe80::1", 9), "fe80::1"),
    (("fe80::1", 9, 0, 0), "fe80::1"),
    (("fe80::1", 9, 0, 3), "fe80::1%3"),
    (("fe80::1%wlan7", 9), "fe80::1%wlan7"),
    (("fe80::1%wlan7", 9, 0, 0), "fe80::1%wlan7"),
    (("not:an:address", 9), "not:an:address")])
def test_canonical(seen, expected):
    assert R.canonical(seen) == (expected, 9)


@pytest.mark.parametrize("sockaddr, expected", [
    (("192.0.2.1", 9), "192.0.2.1"),
    (("2001:db8::1", 9, 0, 0), "2001:db8::1"),
    (("fe80::1", 9, 0, 3), "fe80::1%3"),
    (("fe80::1%wlan7", 9, 0, 3), "fe80::1%wlan7")])
def test_literal(sockaddr, expected):
    assert R.literal(sockaddr) == expected


@pytest.mark.parametrize("host, expected", [
    ("192.0.2.1", "192.0.2.1"), ("::ffff:192.0.2.1", "192.0.2.1"),
    ("2001:db8:0:1:2::3", "2001:db8:0:1::/64"),
    ("fe80::1%wlan7", "fe80::/64"), (NAME, NAME)])
def test_source_key(host, expected):
    assert R.source_key(host) == expected


# ---------------------------------------------------------------------------
# What a resolver answers
# ---------------------------------------------------------------------------

def _entry(kind, *sockaddr):
    return kind, socket.SOCK_STREAM, 6, "", sockaddr


@pytest.fixture
def answers(monkeypatch):
    """The answers to every name; an exception is raised. Literals are real."""
    found, real = [], socket.getaddrinfo

    def fake(host, port, family=0, type=0, proto=0, flags=0):
        if flags & socket.AI_NUMERICHOST:
            if host == NAME:
                raise socket.gaierror(socket.EAI_NONAME, "not an address")
            return real(host, port, family, type, proto, flags)
        if isinstance(found[0], Exception):
            raise found[0]
        return list(found)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return found


async def test_the_answers_keep_their_order_scope_and_our_port(answers):
    answers += [_entry(V6, "fe80::1", 0, 0, 3), _entry(V4, "192.0.2.1", 0),
                _entry(V6, "fe80::1", 0, 0, 3)]
    assert await R.resolve(NAME, 9) == [
        (V6, ("fe80::1", 9, 0, 3)), (V4, ("192.0.2.1", 9))]


async def test_a_family_no_socket_here_speaks_is_passed_over(answers):
    answers += [_entry(socket.AF_UNIX, "/x"), _entry(V4, "192.0.2.1", 0)]
    assert await R.resolve(NAME, 9) == [(V4, ("192.0.2.1", 9))]
    del answers[1]
    with pytest.raises(R.ResolveError, match="no usable address"):
        await R.resolve(NAME, 9)


async def test_a_name_with_many_addresses_gives_the_first_few(answers):
    answers += [_entry(V4, f"192.0.2.{i}", 0) for i in range(100)]
    found = await R.resolve(NAME, 9)
    assert [sockaddr[0] for _kind, sockaddr in found] == [
        f"192.0.2.{i}" for i in range(R.DNS_ADDRESSES_MAX)]


@pytest.mark.parametrize("error, said", [
    (socket.gaierror(socket.EAI_NONAME, "Name or service not known"),
     ": Name or service not known$"),
    (UnicodeError("label too long"), ": label too long$"),
    (OSError("bare"), ": bare$")])
async def test_a_failed_lookup_says_why(answers, error, said):
    answers.append(error)
    with pytest.raises(R.ResolveError, match=said):
        await R.resolve(NAME, 9)
    assert not R._lookups, "its place is given back"


async def test_no_thread_to_be_had_is_a_failed_lookup(answers, monkeypatch):
    answers.append(_entry(V4, "192.0.2.1", 0))
    with monkeypatch.context() as patch:
        def refuse(_thread):
            raise RuntimeError("can't start new thread")
        patch.setattr(threading.Thread, "start", refuse)
        with pytest.raises(R.ResolveError, match="can't start new thread"):
            await R.resolve(NAME, 9, timeout=2)
    assert await R.resolve(NAME, 9), "its place is given back"


async def test_a_literal_is_answered_without_a_lookup(answers):
    answers.append(AssertionError("looked up"))
    assert await R.resolve("192.0.2.1", 9) == [(V4, ("192.0.2.1", 9))]
    assert await R.resolve("", 9, family=V4) == [(V4, ("0.0.0.0", 9))]


# ---------------------------------------------------------------------------
# A listener's port
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.name != "posix", reason="Windows means another thing by it")
async def test_a_port_with_a_connection_winding_down_can_be_listened_on():
    """The side that closes first keeps the port in TIME_WAIT for a minute."""
    server, accepted = TCPServer(), asyncio.Queue()
    server.on_new_connection = accepted.put
    await server.listen("127.0.0.1:0")
    port = server._server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await (await asyncio.wait_for(accepted.get(), 5)).close()
    assert await asyncio.wait_for(reader.read(), 5) == b""
    writer.close()
    await writer.wait_closed()
    await server.close()
    again = TCPServer()
    await again.listen(f"127.0.0.1:{port}")
    await again.close()

"""
Protocol v2 (`src/proto2`): the exchange, sealed links and sessions.

``Refused`` is the only way out allowed. What a peer that passed the exchange can
send is fuzzed under its own seal (``_sealed``), or every mutation would stop at
the tag; and a refusal must leave no session, exchange or window behind.
"""
from __future__ import annotations

import copy
import functools
from types import SimpleNamespace

from src.crypto import CryptoIdentity
from src.proto2 import exchange as x, sealed, sessions as s
from src.proto2.wire import Refused, lp, node_id, seal, u8

from .engine import Target

_C = bytes(24) + b"NMESH2\x00\x01"
_CREDENTIAL = u8(3) + lp(b"authority")
_ROOT = b"r" * 32
_KEY = b"k" * 32


def _params() -> bytes:
    return x.encode_params({"core", "e2e"}, "tcp://192.0.2.1:9000", b"m" * 32)


@functools.lru_cache(maxsize=None)
def _identity(name: str) -> CryptoIdentity:
    return CryptoIdentity()


def _id(name: str) -> bytes:
    return node_id(_identity(name).dsa_public_key)


@functools.lru_cache(maxsize=None)
def _exchange(join: bool):
    """``(client, server, RESP, FIN)``, the two ends still waiting."""
    client = x.Client(_identity("a"), x.LINK, _C, join=(b"\x03", _KEY) if join else None)
    server = x.Server(_identity("b"), x.LINK, _C)
    server.on_init(client.init, _id("b"))
    resp = server.respond(_CREDENTIAL, _params(), _KEY if join else None)
    other = copy.copy(client)
    other.on_resp(resp)
    return client, server, resp, other.finish(b"\xff" if join else _CREDENTIAL, _params())


def _init(data: bytes) -> None:
    server = x.Server(_identity("b"), x.LINK, _C)
    try:
        server.on_init(data, _id("b"))
    except Refused:
        assert server._info is None, "a refused INIT left something"
        raise


def _resp(data: bytes) -> None:
    for join in (False, True):
        client = copy.copy(_exchange(join)[0])
        before = dict(client.__dict__)
        try:
            client.on_resp(data)
        except Refused:
            assert client.__dict__ == before, "a refused RESP left something"
            if join:
                raise


def _fin(data: bytes) -> None:
    server = copy.copy(_exchange(False)[1])
    before = dict(server.__dict__)
    try:
        server.on_fin(data)
    except Refused:
        assert server.__dict__ == before, "a refused FIN left something"
        raise


def _sealed(data: bytes) -> None:
    """What the box holds, from somebody able to make one that opens."""
    server = copy.copy(_exchange(False)[1])
    _, k_c, th3 = server._wait
    server.on_fin(b"\x03" + seal(k_c, bytes(12), th3, data))


def _body() -> bytes:
    _, server, _, fin = _exchange(False)
    _, k_c, th3 = server._wait
    return x.unseal(k_c, bytes(12), th3, fin[1:])


def _welcome(data: bytes) -> None:
    x.parse_welcome(data, bool(len(data) & 1))


def _links(ordered: bool):
    return (sealed.SealedLink(_ROOT, True, ordered),
            sealed.SealedLink(_ROOT, False, ordered))


def _frame(data: bytes) -> None:
    for ordered in (False, True):
        _, server = _links(ordered)
        try:
            server.open(data, 0.0)
        except Refused:
            assert server._rx.window.top == -1, "a refused frame moved the window"
            if ordered:
                raise


def _frame_seeds():
    return [_links(True)[0].seal(b"packet" * n, 0.0) for n in (0, 1, 20)]


@functools.lru_cache(maxsize=1)
def _rekeying():
    client, server = _links(False)
    client.tick(0.0)
    [rekey] = client.tick(3600.0)
    [ack] = copy.copy(server).on_link2(rekey, 3600.0)
    return client, server, rekey, ack


def _link2(data: bytes) -> None:
    client, server, _, _ = _rekeying()
    try:
        copy.copy(client).on_link2(data, 3600.0)
    except Refused:
        copy.copy(server).on_link2(data, 3600.0)


def _table(name: str) -> s.SessionTable:
    return s.SessionTable(_identity(name), lambda *_: SimpleNamespace(ok=True, expires_at=None),
                          lambda: _CREDENTIAL, _params, lambda _: True)


@functools.lru_cache(maxsize=1)
def _handshakes():
    """The exchange each end waits on, and the four payloads that make it."""
    a, b = _table("a"), _table("b")
    [init] = a.connect(_id("b"), 0.0)
    [retry] = b.on_handshake(_id("a"), init.payload, "l", 0.0).out
    [resp] = b.on_handshake(_id("a"), init.payload, "l", 0.0, direct=True).out
    [dial], [answer] = a._dials.values(), b._answers.values()
    client, server = copy.copy(dial.client), copy.copy(answer.server)
    client._inits = tuple(client._inits)
    fin = a.on_handshake(_id("b"), resp.payload, "l", 0.0).out[0]
    dial.client, answer.server = client, server
    return dial, answer, [out.payload for out in (init, retry, resp, fin)]


def _handshake(data: bytes) -> None:
    waiting_for_resp, waiting_for_fin, _ = _handshakes()
    a, b = _table("a"), _table("b")
    dial, answer = copy.copy(waiting_for_resp), copy.copy(waiting_for_fin)
    dial.client, answer.server = copy.copy(dial.client), copy.copy(answer.server)
    dial.client._inits = list(dial.client._inits)
    a._dials[dial.peer] = a._by_sid[dial.sid] = dial
    b._answers[answer.peer, answer.their_sid] = b._by_sid[answer.sid] = answer
    refused = None
    for table, src, direct in ((a, "b", False), (b, "a", False), (_table("b"), "a", True)):
        try:
            table.on_handshake(_id(src), data, "l", 0.0, direct)
        except Refused as exc:
            refused = exc
            assert not table._sessions, "a refused step made a session"
    if refused is not None:
        raise refused


def _session(name: str, peer: str, is_client: bool) -> s.SessionTable:
    table, sids = _table(name), (b"sidc", b"sids")
    mine, theirs = sids if is_client else reversed(sids)
    table._install(s._Session(None, _id(peer), _id(name), mine, theirs, _ROOT,
                              is_client, 0.0, 0.0))
    return table


def _data(data: bytes) -> None:
    """The header fields, then what the session carries."""
    server = _session("b", "a", False)
    try:
        server.on_data(_id("a"), data[:12], data[12:28], data[28:], 0.0)
    except Refused:
        one, = server._sessions[_id("a")]
        assert one.window.top == -1, "a refused message counted"
    plain = data[28:] or b"\0"             # and what whoever holds the keys can say
    sealed_ = _session("a", "b", True).encrypt(_id("b"), plain[0], plain[1:], 0.0)
    _session("b", "a", False).on_data(_id("a"), *sealed_, 0.0)


def _data_seeds():
    return [b"".join(_session("a", "b", True).encrypt(_id("b"), content, b"n" * 8, 0.0))
            for content in range(6)] + [bytes(28) + bytes([n]) + b"data" for n in range(7)]


TARGETS = [
    Target("v2_init", _init, (Refused,),
           lambda: [_exchange(False)[0].init, _exchange(True)[0].init]),
    Target("v2_resp", _resp, (Refused,),
           lambda: [_exchange(False)[2], _exchange(True)[2]], max_len=8192),
    Target("v2_fin", _fin, (Refused,), lambda: [_exchange(False)[3]], max_len=8192),
    Target("v2_body", _sealed, (Refused,), lambda: [_body()], max_len=8192),
    Target("v2_params", x.parse_params, (Refused,),
           lambda: [_params(), x.encode_params({"core"}), x.encode_params(
               (), version=("1.2.3", bytes(16)))]),
    Target("v2_welcome", _welcome, (Refused,),
           lambda: [
               x.encode_welcome(_params(), b"update"),
               x.encode_welcome(x.SILENT, b"", b"bundle!")]),
    Target("v2_refuse", x.parse_refuse, (Refused,), lambda: [x.encode_refuse(1)]),
    Target("v2_retry", x.parse_retry, (Refused,), lambda: [x.encode_retry(_KEY)]),
    Target("v2_frame", _frame, (Refused,), _frame_seeds),
    Target("v2_link2", _link2, (Refused,), lambda: [*_rekeying()[2:], b"\x09"]),
    Target("v2_session_handshake", _handshake, (Refused,),
           lambda: _handshakes()[2], max_len=8192),
    Target("v2_session_data", _data, (Refused,), _data_seeds),
]

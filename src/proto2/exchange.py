"""The key exchange (§3 and §5), for links and for end-to-end sessions alike.

Two state machines, :class:`Client` and :class:`Server`. A message they refuse
changes nothing in them, so one forged datagram never aborts an exchange: the
caller decides whether to close (a stream) or to go on waiting (a datagram
medium, a session). Which of the two it may do is in the exception:

* :class:`Denied`: the exchange cannot succeed. The box opened and what it held
  is refused, or somebody else is wanted. ``code`` is the reason of §8.6 to
  answer with, when there is one;
* any other ``Refused``, :class:`Dropped` among them: malformed, out of order, or
  the box does not open. Anybody can cause it.

Whether the peer is a *member* is not decided here: the credential is handed to
the caller, which must judge it before calling :meth:`Client.finish` or using
:attr:`Server.root_key`.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from .. import features
from ..crypto import CryptoIdentity, verify_signature
from . import cpace
from .wire import (CT, EK, H, ID_LEN, L, PUB, SIG, Reader, Refused, check_kem_key,
                   expand, extract, lp, node_id, random, same, seal, u8, u16, unseal)

LINK, SESSION = 1, 2                # context
MEMBER, JOIN = 0, 1                 # mode
VERSION = 2

# The first byte of a LINK2 payload, or of a session message.
S_INIT, S_RESP, S_FIN, S_WELCOME, S_REFUSE = 1, 2, 3, 4, 5
S_REKEY, S_REKEY_ACK, S_JOINED, S_EMPTY, S_RETRY = 6, 7, 8, 9, 10

(R_BUSY, R_NOT_EXPECTED, R_NO_INVITE, R_USED, R_BANNED, R_NOT_MEMBER,
 R_TOO_OLD, R_REFUSED) = range(1, 9)           # §8.6

JOINED = u8(S_JOINED)
RELEASE_LEN = 16                    # of the 32 bytes of a release's id
KIND_JOINING = 255                  # the credential of who has none yet

_MARK = b"NMESH2"
_ZERO_NONCE = bytes(12)             # each handshake key seals one message
_ANYBODY = bytes(ID_LEN)
_P_FEATURES, _P_ADDRESS, _P_JOINER_MAC, _P_VERSION = 1, 3, 4, 5
_VERSION = re.compile(rb"[0-9A-Za-z.+-]{1,64}")
_WHO = {LINK: (b"nmesh2 server", b"nmesh2 client"),
        SESSION: (b"nmesh2 e2e server", b"nmesh2 e2e client")}

# The KEM needs no key of ours: in `crypto.py` it is a method by habit only, and
# this object holds no identity.
kem = CryptoIdentity.__new__(CryptoIdentity)


class Dropped(Refused):
    """Proves nothing about anybody: whoever can write to us can cause it."""


class Denied(Refused):
    """This exchange cannot succeed."""

    def __init__(self, text: str, code: int | None = None) -> None:
        super().__init__(text)
        self.code = code


class Params(NamedTuple):
    features: frozenset
    address: str | None = None      # where the sender sees us; only a claim
    joiner_mac: bytes | None = None
    version: str = ""               # of the program it says it runs
    release: bytes = b""            # and which release that is, when it knows


class Peer(NamedTuple):
    """Who proved to hold ``pub``. Not a member until its credential is judged."""
    pub: bytes
    credential: bytes
    params: Params


class InitInfo(NamedTuple):
    context: int
    mode: int
    echo: bytes
    client_random: bytes
    expected: bytes | None
    ek: bytes
    ref: bytes
    ya: bytes


# -- §3 ----------------------------------------------------------------------

def make_challenge() -> bytes:
    return random(24) + _MARK + u16(1)


def speaks_v2(c: bytes) -> bool:
    return len(c) == 32 and c[24:30] == _MARK and bool(c[31] & 1)


# -- the messages ------------------------------------------------------------

def encode_params(names, address: str | None = None,
                  joiner_mac: bytes | None = None,
                  version: tuple[str, bytes] | None = None) -> bytes:
    """``names`` are the features announced; see ``src/features.py``. ``version``
    is ``(version, first bytes of the release's id, or nothing)``."""
    out = _param(_P_FEATURES, features.encode(names))
    if address is not None:
        out += _param(_P_ADDRESS, address.encode("utf-8"))
    if joiner_mac is not None:
        if len(joiner_mac) != 32:
            raise ValueError("joiner_mac is 32 bytes")
        out += _param(_P_JOINER_MAC, joiner_mac)
    if version is not None:
        text, release = version[0].encode("ascii"), version[1][:RELEASE_LEN]
        if not _VERSION.fullmatch(text) or len(release) not in (0, RELEASE_LEN):
            raise ValueError("not a version to announce")
        out += _param(_P_VERSION, u8(len(release)) + release + text)
    return out


def _param(kind: int, value: bytes) -> bytes:
    return u8(kind) + u16(len(value)) + value


# What a server says before it knows who asks: nothing.
SILENT = encode_params(())


def parse_params(data: bytes) -> Params:
    r, seen = Reader(data), {}
    while r.left():
        kind = r.u8()
        if kind in seen:
            raise Refused("a parameter given twice")
        size = r.u16()
        seen[kind] = r.text(size) if kind == _P_ADDRESS else r.take(size)
    names = features.decode(seen.get(_P_FEATURES))
    if names is None:
        raise Refused("no usable feature record")
    mac = seen.get(_P_JOINER_MAC)
    if mac is not None and len(mac) != 32:
        raise Refused("joiner_mac of the wrong size")
    version, release = "", b""
    if _P_VERSION in seen:
        r = Reader(seen[_P_VERSION])
        size = r.u8()
        if size not in (0, RELEASE_LEN):
            raise Refused("not the name of a release")
        release, text = r.take(size), r.take(r.left())
        if not _VERSION.fullmatch(text):
            raise Refused("not a version")
        version = text.decode("ascii")
    return Params(names, seen.get(_P_ADDRESS), mac, version, release)


def parse_init(msg: bytes) -> InitInfo:
    """Structure only; :meth:`Server.on_init` says whether it is for us."""
    r = _step(msg, S_INIT)
    r.version(VERSION)
    context, mode = r.u8(), r.u8()
    if context not in (LINK, SESSION) or mode not in (MEMBER, JOIN):
        raise Dropped("unknown context or mode")
    if mode == JOIN and context != LINK:
        raise Dropped("an invitation is redeemed on a link only")
    echo, client_random, expected, ek = (r.take(32), r.take(32), r.take(ID_LEN),
                                         r.take(EK))
    ref = ya = b""
    if mode == JOIN:
        size = r.u8()
        if size not in (1, 16):
            raise Dropped("not a reference to an invitation")
        ref, ya = r.take(size), r.take(32)
    r.end()
    return InitInfo(context, mode, echo, client_random,
                    None if expected == _ANYBODY else expected, ek, ref, ya)


def encode_welcome(params: bytes, update: bytes = b"",
                   bundle: bytes | None = None) -> bytes:
    """``params`` are the server's, which RESP does not carry: whoever dials
    reads RESP. ``bundle`` in a join and only there."""
    return (u8(S_WELCOME) + lp(params) + lp(update)
            + (lp(bundle) if bundle is not None else b""))


def parse_welcome(msg: bytes, join: bool) -> tuple[Params, bytes, bytes | None]:
    r = _step(msg, S_WELCOME)
    params, update, bundle = parse_params(r.lp()), r.lp(), r.lp() if join else None
    r.end()
    return params, update, bundle


def encode_refuse(code: int) -> bytes:
    if not R_BUSY <= code <= R_REFUSED:
        raise ValueError("no such reason")
    return u8(S_REFUSE) + u8(code)


def parse_refuse(msg: bytes) -> int:
    """Outside the sealed link this is a hint for the display, nothing more."""
    r = _step(msg, S_REFUSE)
    code = r.u8()
    r.end()
    if not R_BUSY <= code <= R_REFUSED:
        raise Refused("unknown reason")
    return code


def encode_retry(cookie: bytes) -> bytes:
    return u8(S_RETRY) + cookie


def parse_retry(msg: bytes) -> bytes:
    r = _step(msg, S_RETRY)
    cookie = r.take(32)
    r.end()
    return cookie


def _step(msg: bytes, wanted: int) -> Reader:
    r = Reader(msg)
    if r.u8() != wanted:
        raise Dropped("not the step expected")
    return r


# -- the transcript ----------------------------------------------------------

def _th1(context: int, c: bytes, init: bytes) -> bytes:
    return H(L + b"th1" + u8(context) + lp(c) + lp(init))


def _th2(th1: bytes, clear: bytes, server_sid: bytes) -> bytes:
    return H(L + b"th2" + th1 + lp(clear + server_sid))


def _th3(th2: bytes, box_s: bytes) -> bytes:
    return H(L + b"th3" + th2 + lp(box_s))


def _keys(th2: bytes, ss: bytes, isk: bytes) -> tuple[bytes, bytes, bytes]:
    """``(PRK, k_s, k_c)``"""
    prk = extract(th2, lp(ss) + lp(isk))
    return prk, expand(prk, L + b"hs server", 32), expand(prk, L + b"hs client", 32)


def _root(prk: bytes, th3: bytes, box_c: bytes) -> bytes:
    return expand(prk, L + b"root" + H(L + b"th4" + th3 + lp(box_c)), 32)


def _make_box(identity, who: bytes, key: bytes, transcript: bytes,
              credential: bytes, params: bytes) -> bytes:
    said = identity.dsa_public_key + lp(credential) + lp(params)
    signature = identity.sign_as(who, H(transcript + said))
    return seal(key, _ZERO_NONCE, transcript, said + signature)


def _parse_body(body: bytes) -> tuple[bytes, bytes, bytes, bytes]:
    """``(pub, credential, params, signature)``"""
    r = Reader(body)
    out = r.take(PUB), r.lp(), r.lp(), r.take(SIG)
    r.end()
    return out


def _read_body(body: bytes, who: bytes, transcript: bytes, own_id: bytes,
               expected: bytes | None, joining: bool) -> Peer:
    """Who wrote a box that opened, in the order the document gives."""
    try:
        pub, credential, params, signature = _parse_body(body)
        peer = Peer(pub, credential, parse_params(params))
    except Refused as exc:
        raise Denied(str(exc)) from None
    their_id = node_id(pub)
    if their_id == own_id:
        raise Denied("this is our own identity")
    if expected is not None and their_id != expected:
        raise Denied("not the node expected", R_NOT_EXPECTED)
    if not verify_signature(H(transcript + body[:-SIG]), signature, pub, who):
        raise Denied("bad signature")
    # Kind 255 says "no credential yet": from a joiner always, else never.
    if (credential == u8(KIND_JOINING)) != joining:
        raise Denied("a credential that does not belong here", R_NOT_MEMBER)
    return peer


def _check_sid(context: int, sid: bytes) -> None:
    if len(sid) != (4 if context == SESSION else 0):
        raise ValueError("the server's sid belongs in a session, and only there")


# -- the two ends ------------------------------------------------------------

class Client:
    """Who dialled. ``init`` → :meth:`on_resp` → *judge* → :meth:`finish`.

    ``join`` is ``(ref, K_inv)``. ``echo`` defaults to ``C`` on a link and to
    zeros in a session, where a cookie comes later (:meth:`retry`)."""

    # A cookie changes INIT, and so the transcript; the answer may be to any of
    # those sent. Bounds the cookies one exchange takes as well.
    MAX_INITS = 4

    def __init__(self, identity, context: int, c: bytes, *,
                 expected: bytes | None = None,
                 join: tuple[bytes, bytes] | None = None,
                 echo: bytes | None = None) -> None:
        if join is not None and context != LINK:
            raise ValueError("an invitation is redeemed on a link only")
        if context == SESSION and expected is None:
            raise ValueError("a session is always with somebody")
        if echo is None:
            echo = c if context == LINK else bytes(32)
        self._identity, self._context, self._c = identity, context, c
        self._expected, self._k_inv = expected, join[1] if join else None
        self._random = random(32)
        ek, self._dk = kem.generate_kem_keypair()
        tail, self._pake = b"", None
        if join is not None:
            sid = cpace.sid(c, self._random)
            scalar, ya = cpace.start(join[1], sid)
            self._pake, tail = (sid, scalar, ya), u8(len(join[0])) + join[0] + ya
        self._head = u8(S_INIT) + u8(VERSION) + u8(context) + u8(1 if join else 0)
        self._tail = self._random + (expected or _ANYBODY) + ek + tail
        self._inits = [self._head + echo + self._tail]
        self._open = None                   # (PRK, k_c, th3) once RESP passed
        self.root_key: bytes | None = None

    @property
    def init(self) -> bytes:
        return self._inits[-1]

    @property
    def client_random(self) -> bytes:
        return self._random

    def retry(self, cookie: bytes) -> bytes:
        """The same INIT with a server's cookie as its echo."""
        init = self._head + cookie + self._tail
        if self._open is not None or init in self._inits:
            raise Dropped("nothing asks for this cookie")
        if len(self._inits) >= self.MAX_INITS:
            raise Dropped("too many cookies")
        self._inits.append(init)
        return init

    def on_resp(self, msg: bytes, server_sid: bytes = b"") -> Peer:
        _check_sid(self._context, server_sid)
        if self._open is not None or self._dk is None:
            raise Dropped("already answered")
        r = _step(msg, S_RESP)
        r.take(32)
        ct = r.take(CT)
        yb = r.take(32) if self._pake else b""
        clear, box_s = msg[:r.at], msg[r.at:]
        ss, isk = kem.kem_decapsulate(ct, self._dk), b""
        if self._pake:
            isk = self._finish_pake(yb)
        for init in reversed(self._inits):
            th2 = _th2(_th1(self._context, self._c, init), clear, server_sid)
            prk, k_s, k_c = _keys(th2, ss, isk)
            try:
                body = unseal(k_s, _ZERO_NONCE, th2, box_s)
                break
            except Refused:
                continue
        else:
            raise Dropped("the box does not open")
        peer = _read_body(body, _WHO[self._context][0], th2,
                          node_id(self._identity.dsa_public_key), self._expected,
                          joining=False)
        self._open = prk, k_c, _th3(th2, box_s)
        self._dk = self._pake = self._k_inv = None
        return peer

    def _finish_pake(self, yb: bytes) -> bytes:
        sid, scalar, ya = self._pake
        try:
            return cpace.finish(sid, scalar, yb, ya, yb)
        except Refused as exc:
            raise Denied(str(exc)) from None

    def finish(self, credential: bytes, params: bytes) -> bytes:
        """FIN, once the server's credential has been judged; not before, or a
        stranger learns who called."""
        if self._open is None:
            raise ValueError("no server has proved itself, or FIN is made already")
        prk, k_c, th3 = self._open
        box_c = _make_box(self._identity, _WHO[self._context][1], k_c, th3,
                          credential, params)
        self.root_key, self._open = _root(prk, th3, box_c), None
        return u8(S_FIN) + box_c


class Server:
    """Who was dialled. :meth:`on_init` → :meth:`respond` → :meth:`on_fin` →
    *judge* → ``root_key``."""

    def __init__(self, identity, context: int, c: bytes) -> None:
        self._identity, self._context, self._c = identity, context, c
        self._init: bytes | None = None
        self._info: InitInfo | None = None
        self._wait = None                   # (PRK, k_c, th3) once RESP is made
        self.root_key: bytes | None = None

    def on_init(self, msg: bytes, own_id: bytes) -> InitInfo:
        """No cryptography, and on a link nothing at all before the echo.

        The cookie of a session is the caller's to check, first
        (:func:`parse_init`)."""
        if self._info is not None:
            raise Dropped("INIT was received already")
        info = parse_init(msg)
        if info.context != self._context:
            raise Dropped("this exchange belongs to another carrier")
        if self._context == LINK:
            if not same(info.echo, self._c):
                raise Dropped("not the echo of our challenge")
            if info.expected not in (None, own_id):
                raise Denied("somebody else is wanted", R_NOT_EXPECTED)
        elif info.expected != own_id:
            raise Dropped("somebody else is wanted")
        check_kem_key(info.ek)
        self._init, self._info = msg, info
        return info

    def respond(self, credential: bytes, params: bytes,
                k_inv: bytes | None = None, *, server_sid: bytes = b"") -> bytes:
        _check_sid(self._context, server_sid)
        info = self._info
        if info is None or self._wait is not None or self.root_key is not None:
            raise ValueError("no INIT waits for an answer")
        if (info.mode == JOIN) != (k_inv is not None):
            raise ValueError("K_inv is for a join, and a join needs it")
        ct, ss = kem.kem_encapsulate(info.ek)
        yb = isk = b""
        if k_inv is not None:
            sid = cpace.sid(self._c, info.client_random)
            scalar, yb = cpace.start(k_inv, sid)
            try:
                isk = cpace.finish(sid, scalar, info.ya, info.ya, yb)
            except Refused as exc:
                raise Denied(str(exc)) from None
        clear = u8(S_RESP) + random(32) + ct + yb
        th2 = _th2(_th1(self._context, self._c, self._init), clear, server_sid)
        prk, k_s, k_c = _keys(th2, ss, isk)
        box_s = _make_box(self._identity, _WHO[self._context][0], k_s, th2,
                          credential, params)
        self._wait = prk, k_c, _th3(th2, box_s)
        return clear + box_s

    def on_fin(self, msg: bytes, expected: bytes | None = None) -> Peer:
        """``expected``: the packet's source, in a session."""
        if self._wait is None:
            raise Dropped("no FIN is expected")
        _step(msg, S_FIN)
        prk, k_c, th3 = self._wait
        box_c = msg[1:]
        try:
            body = unseal(k_c, _ZERO_NONCE, th3, box_c)
        except Refused as exc:
            raise Dropped(str(exc)) from None
        peer = _read_body(body, _WHO[self._context][1], th3,
                          node_id(self._identity.dsa_public_key), expected,
                          joining=self._info.mode == JOIN)
        self.root_key, self._wait = _root(prk, th3, box_c), None
        return peer

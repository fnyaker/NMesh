"""End-to-end sessions (§7): the exchange of §5, carried by relays.

:class:`SessionTable` holds every session of a node and the exchanges that make
them. It sends nothing and has no clock: it returns :class:`Out`, and is given
``now``, which must not go back. Nothing in it is ever written to disk but the
list of NodeIDs it once had a session with (:meth:`SessionTable.known`).
"""
from __future__ import annotations

import hashlib
import hmac
from collections import deque
from typing import NamedTuple

from cryptography.exceptions import InvalidTag

from ..mesh.constants import (V2_APP_MAX, V2_REKEY_BYTES, V2_REKEY_FRAMES,
                              V2_REKEY_HARD, V2_REPAIR_KNOWN, V2_REPAIR_PER_LINK,
                              V2_REPAIR_PER_SOURCE, V2_REPAIR_TOTAL,
                              V2_SESSION_ECHO_MISSES, V2_SESSION_EXCHANGES,
                              V2_SESSION_EXCHANGES_PER_SOURCE,
                              V2_SESSION_INIT_PER_LINK, V2_SESSION_INIT_PER_SOURCE,
                              V2_SESSION_OVERLAP, V2_SESSION_SECONDS,
                              V2_SESSION_WAIT, V2_SESSION_WINDOW, V2_SESSIONS,
                              V2_SESSIONS_PER_PEER)
from .exchange import (S_FIN, S_INIT, S_RESP, S_RETRY, SESSION, Client, Denied,
                       Dropped, Peer, Server, encode_retry, parse_init, parse_retry)
from .sealed import Window, direction_keys
from .wire import ID_LEN, Reader, Refused, node_id, random, same, u64

# What `kind` an Out has: the packet type that carries it.
HANDSHAKE, DATA = "handshake", "data"

# The first byte of what a session carries.
(APPLICATION, ECHO_REQUEST, ECHO_REPLY, CLOSE, GOV, INVITATION, MEETING) = range(7)

# A v1 node reads three lengths past the end in it, and drops it uncharged.
ENVELOPE = b"NMESH2E2" + bytes(24) + b"\xff" * 6
_NO_SID = bytes(4)
_ECHO_MAX = 64                      # bytes of a request we send back
_MINUTE = 60


class UnknownSession(Dropped):
    """The other end holds a session we do not."""


class NoSession(Refused):
    """Nothing to encrypt with: :meth:`SessionTable.connect` first."""


class Out(NamedTuple):
    """One packet to send. ``nonce`` and ``tag`` are its header fields, for DATA."""
    dst: bytes
    kind: str
    payload: bytes
    nonce: bytes = b""
    tag: bytes = b""


class Handled(NamedTuple):
    """What a packet led to. Send ``out`` first, in order, then use the session."""
    out: list[Out]
    opened: Peer | None = None      # a session with its owner is up
    content: int | None = None      # of DATA, when it is for the caller
    data: bytes = b""


def wrap(to_sid: bytes, from_sid: bytes, message: bytes) -> bytes:
    return ENVELOPE + to_sid + from_sid + message


def is_session_message(payload: bytes) -> bool:
    return payload.startswith(ENVELOPE)


def unwrap(payload: bytes) -> tuple[bytes, bytes, bytes]:
    """``(sid of the receiver, sid of the sender, message)``"""
    if not payload.startswith(ENVELOPE):
        raise Refused("not a session message")
    r = Reader(payload)
    r.take(len(ENVELOPE))
    to_sid, from_sid, message = r.take(4), r.take(4), r.take(r.left())
    step = message[0] if message else 0
    if step not in (S_INIT, S_RESP, S_FIN, S_RETRY):
        raise Refused("not a step of a session")
    if (to_sid == _NO_SID) != (step == S_INIT) or \
            (from_sid == _NO_SID) != (step == S_RETRY):
        raise Refused("a sid that this step does not have")
    return to_sid, from_sid, message


def _aad(src: bytes, dst: bytes, nonce: bytes) -> bytes:
    return b"\x01\x00" + src + dst + nonce


class _Rate:
    """At most ``limit`` in any ``window`` seconds, per key."""

    def __init__(self, limit: int, window: float) -> None:
        self._limit, self._window = limit, window
        self._at: dict = {}

    def full(self, key, now: float) -> bool:
        times = self._at.get(key)
        if times is None:
            return False
        while times and now - times[0] >= self._window:
            times.popleft()
        if not times:
            del self._at[key]
        return len(times) >= self._limit

    def add(self, key, now: float) -> None:
        self._at.setdefault(key, deque()).append(now)

    def purge(self, now: float) -> None:
        for key in [k for k, t in self._at.items() if now - t[-1] >= self._window]:
            del self._at[key]


class _Dial:
    """An exchange we started."""

    __slots__ = ("peer", "sid", "client", "started", "sent_at")

    def __init__(self, peer: bytes, sid: bytes, client: Client, now: float) -> None:
        self.peer, self.sid, self.client = peer, sid, client
        self.started = self.sent_at = now


class _Answer:
    """An exchange somebody else started."""

    __slots__ = ("peer", "sid", "their_sid", "client_random", "link", "server",
                 "started", "resp")

    def __init__(self, peer, sid, their_sid, client_random, link, server, now) -> None:
        self.peer, self.sid, self.their_sid = peer, sid, their_sid
        self.client_random, self.link, self.server = client_random, link, server
        self.started, self.resp = now, b""


class _Session:
    __slots__ = ("peer", "who", "sid", "their_sid", "is_client", "tx_aead", "tx_iv",
                 "tx_seq", "tx_bytes", "tx_aad", "rx_aead", "rx_iv", "rx_aad",
                 "rx_bytes", "window", "born", "last_rx", "heard", "fin", "due",
                 "asked", "echoes", "rtt", "retire_at",
                 "judge_at")

    def __init__(self, who: Peer, peer: bytes, own_id: bytes, sid: bytes,
                 their_sid: bytes, root: bytes, is_client: bool, rtt: float,
                 now: float) -> None:
        out, into = (b"c2s", b"s2c") if is_client else (b"s2c", b"c2s")
        self.who, self.peer, self.sid, self.their_sid = who, peer, sid, their_sid
        self.is_client = is_client
        self.tx_aead, self.tx_iv = direction_keys(root, out)
        self.rx_aead, self.rx_iv = direction_keys(root, into)
        self.tx_seq = self.tx_bytes = self.rx_bytes = 0
        self.tx_aad = _aad(own_id, peer, their_sid)
        self.rx_aad = _aad(peer, own_id, sid)
        self.window = Window(V2_SESSION_WINDOW)
        self.born = self.last_rx = now      # completing counts as receiving
        self.heard = not is_client          # FIN told the server, nothing yet us
        self.fin = b""                      # sent again until something is heard
        self.due: float | None = None       # next echo; None: nothing unanswered
        self.asked = 0                      # echoes in a row without a sign
        self.echoes: dict[bytes, float] = {}    # the last ones, to time the reply
        self.rtt = rtt
        self.retire_at: float | None = None
        self.judge_at: int | None = None    # the date its owner's credential ends

    def reached(self, times: int, now: float) -> bool:
        return (now - self.born >= V2_SESSION_SECONDS * times
                or max(self.tx_seq, self.window.top + 1) >= V2_REKEY_FRAMES * times
                or max(self.tx_bytes, self.rx_bytes) >= V2_REKEY_BYTES * times)


class SessionTable:
    """
    ``judge(pub, credential, now)`` says with ``.ok`` whether the bearer is a
    member (§4.3), and with ``.expires_at`` until which date; it is given the ``now`` of the call, so a caller whose clock
    here is not the date must take the date itself. ``credential()`` and
    ``params()`` are what we show; ``is_member(node_id)`` is asked before a repair.

    ``wait`` is how long an exchange may take. The cookies, the repeats and the
    echoes follow it, for networks where a packet travels for hours.
    """

    def __init__(self, identity, judge, credential, params, is_member, *,
                 wait: float = V2_SESSION_WAIT, known=()) -> None:
        self._identity, self._own_id = identity, node_id(identity.dsa_public_key)
        self._judge, self._credential, self._params = judge, credential, params
        self._is_member, self._wait = is_member, wait
        self._cookie_key = random(32)
        self._by_sid: dict[bytes, _Dial | _Answer | _Session] = {}
        self._dials: dict[bytes, _Dial] = {}                    # by peer
        self._answers: dict[tuple[bytes, bytes], _Answer] = {}  # by source, their sid
        # By peer, the one to send on last: the last received on, see `_heard`.
        self._sessions: dict[bytes, list[_Session]] = {}
        self._count = 0
        self._known: dict[bytes, None] = dict.fromkeys(list(known)[-V2_REPAIR_KNOWN:])
        self._init_source = _Rate(V2_SESSION_INIT_PER_SOURCE, _MINUTE)
        self._init_link = _Rate(V2_SESSION_INIT_PER_LINK, _MINUTE)
        self._repair_source = _Rate(1, V2_REPAIR_PER_SOURCE)
        # Each limit twice: for all, and for those we never had a session with,
        # who may take half of it.
        self._repairs = (_Rate(V2_REPAIR_PER_LINK, _MINUTE), _Rate(V2_REPAIR_TOTAL, _MINUTE))
        self._repairs_new = (_Rate(V2_REPAIR_PER_LINK // 2, _MINUTE),
                             _Rate(V2_REPAIR_TOTAL // 2, _MINUTE))

    # -- what is there -------------------------------------------------------

    def has(self, peer_id: bytes) -> bool:
        return peer_id in self._sessions

    def peers(self) -> list[bytes]:
        return list(self._sessions)

    def key_of(self, peer_id: bytes) -> bytes | None:
        """The public key proved by whoever holds a session under this id."""
        mine = self._sessions.get(peer_id)
        return mine[-1].who.pub if mine else None

    def connecting(self, peer_id: bytes) -> bool:
        return peer_id in self._dials

    def known(self) -> list[bytes]:
        """The NodeIDs to keep on disk and give back as ``known``, oldest first."""
        return list(self._known)

    # -- exchanges -----------------------------------------------------------

    def connect(self, peer_id: bytes, now: float) -> list[Out]:
        """Start an exchange, unless one towards this node is under way. Nothing
        comes out when no place can be freed."""
        if peer_id == self._own_id or len(peer_id) != ID_LEN:
            raise ValueError("a session is with another node")
        if peer_id in self._dials or not self._make_room():
            return []
        sid = self._new_sid()
        client = Client(self._identity, SESSION, self._own_id + peer_id + sid,
                        expected=peer_id)
        dial = _Dial(peer_id, sid, client, now)
        self._dials[peer_id] = self._by_sid[sid] = dial
        return [self._init(dial)]

    def _init(self, dial: _Dial) -> Out:
        return Out(dial.peer, HANDSHAKE, wrap(_NO_SID, dial.sid, dial.client.init))

    def _new_sid(self) -> bytes:
        while True:
            sid = random(4)
            if sid != _NO_SID and sid not in self._by_sid:
                return sid

    def _make_room(self) -> bool:
        """At the ceiling, drop the oldest exchange that came by the link holding
        most of them: a flood pays for itself, and never with one of ours."""
        if len(self._dials) + len(self._answers) < V2_SESSION_EXCHANGES:
            return True
        held: dict = {}
        for answer in self._answers.values():
            held.setdefault(answer.link, []).append(answer)
        if not held:
            return False
        self._forget_answer(min(max(held.values(), key=len), key=lambda a: a.started))
        return True

    def _forget_answer(self, answer: _Answer) -> None:
        del self._answers[answer.peer, answer.their_sid], self._by_sid[answer.sid]

    def _forget_dial(self, dial: _Dial) -> None:
        del self._dials[dial.peer], self._by_sid[dial.sid]

    def on_handshake(self, src: bytes, payload: bytes, link, now: float,
                     direct: bool = False) -> Handled:
        """A handshake packet from ``src``, which came by ``link`` (any hashable
        name of it). ``direct``: that link is sealed and is with ``src`` itself.

        ``Refused`` means the packet is dropped, and never that the sender did it:
        the source of a routed packet is only a claim."""
        to_sid, from_sid, message = unwrap(payload)
        if src == self._own_id:
            raise Dropped("from ourselves")
        if message[0] == S_INIT:
            return Handled([self._on_init(src, from_sid, message, link, direct, now)])
        found = self._by_sid.get(to_sid)
        if found is None or found.peer != src:
            raise Dropped("no exchange has this sid")
        if message[0] == S_FIN and isinstance(found, _Answer):
            return self._on_fin(found, from_sid, message, now)
        if message[0] != S_FIN and isinstance(found, _Dial):
            if message[0] == S_RESP:
                return self._on_resp(found, from_sid, message, now)
            found.client.retry(parse_retry(message))
            found.sent_at = now
            return Handled([self._init(found)])
        raise Dropped("a step out of order")

    def _cookie(self, src: bytes, sid: bytes, client_random: bytes, period: int) -> bytes:
        return hmac.new(self._cookie_key, src + sid + client_random + u64(period),
                        hashlib.sha256).digest()

    def _on_init(self, src: bytes, their_sid: bytes, message: bytes, link,
                 direct: bool, now: float) -> Out:
        info = parse_init(message)
        if info.context != SESSION or info.expected != self._own_id:
            raise Dropped("somebody else is wanted")
        if not direct:
            period = int(now / (self._wait / 2))
            good = [self._cookie(src, their_sid, info.client_random, p)
                    for p in (period, period - 1) if p >= 0]
            if not any([same(info.echo, cookie) for cookie in good]):
                return Out(src, HANDSHAKE, wrap(their_sid, _NO_SID, encode_retry(good[0])))
        if self._init_source.full(src, now) or self._init_link.full(link, now):
            raise Dropped("too many exchanges asked for")
        self._init_source.add(src, now)
        self._init_link.add(link, now)
        answer = self._answers.get((src, their_sid))
        if answer is not None:
            if answer.client_random == info.client_random:
                return self._resp(answer)       # our answer was lost, or is late
            raise Dropped("this sid is in another exchange")
        server = Server(self._identity, SESSION, src + self._own_id + their_sid)
        server.on_init(message, self._own_id)
        theirs = [a for a in self._answers.values() if a.peer == src]
        if len(theirs) >= V2_SESSION_EXCHANGES_PER_SOURCE:
            self._forget_answer(min(theirs, key=lambda a: a.started))
        elif not self._make_room():
            raise Dropped("no place for another exchange")
        answer = _Answer(src, self._new_sid(), their_sid, info.client_random, link,
                         server, now)
        answer.resp = server.respond(self._credential(), self._params(),
                                     server_sid=answer.sid)
        self._answers[src, their_sid] = self._by_sid[answer.sid] = answer
        return self._resp(answer)

    @staticmethod
    def _resp(answer: _Answer) -> Out:
        return Out(answer.peer, HANDSHAKE, wrap(answer.their_sid, answer.sid, answer.resp))

    def _on_resp(self, dial: _Dial, server_sid: bytes, message: bytes,
                 now: float) -> Handled:
        # Whoever saw INIT can make a box that opens, so even a `Denied` leaves
        # the exchange waiting for the node it was meant for.
        who = dial.client.on_resp(message, server_sid)
        self._forget_dial(dial)
        ends = self._check(who, now)
        fin = dial.client.finish(self._credential(), self._params())
        session = _Session(who, dial.peer, self._own_id, dial.sid, server_sid,
                           dial.client.root_key, True, now - dial.sent_at, now)
        session.fin, session.asked = wrap(server_sid, dial.sid, fin), 1
        session.judge_at = ends
        self._install(session)
        return Handled([Out(dial.peer, HANDSHAKE, session.fin),
                        self._echo(session, now)], who)

    def _on_fin(self, answer: _Answer, their_sid: bytes, message: bytes,
                now: float) -> Handled:
        if their_sid != answer.their_sid:
            raise Dropped("not the sid of this exchange")
        try:
            who = answer.server.on_fin(message, answer.peer)
        except Denied:
            self._forget_answer(answer)     # only who sent INIT makes that box
            raise
        self._forget_answer(answer)
        ends = self._check(who, now)
        session = _Session(who, answer.peer, self._own_id, answer.sid, their_sid,
                           answer.server.root_key, False, now - answer.started, now)
        session.judge_at = ends
        self._install(session)
        return Handled([], who)

    def _check(self, who: Peer, now: float) -> int | None:
        verdict = self._judge(who.pub, who.credential, now)
        if not verdict.ok:
            raise Denied("not a member")
        return verdict.expires_at

    # -- sessions ------------------------------------------------------------

    def _install(self, session: _Session) -> None:
        mine = self._sessions.get(session.peer, [])
        if len(mine) >= V2_SESSIONS_PER_PEER:
            self._drop(min(mine, key=lambda s: s.last_rx))
        elif self._count >= V2_SESSIONS:
            self._drop(min((s for each in self._sessions.values() for s in each),
                           key=lambda s: s.last_rx))
        self._sessions.setdefault(session.peer, []).append(session)
        self._by_sid[session.sid] = session
        self._count += 1
        self._known.pop(session.peer, None)
        self._known[session.peer] = None
        if len(self._known) > V2_REPAIR_KNOWN:
            del self._known[next(iter(self._known))]

    def _drop(self, session: _Session) -> None:
        mine = self._sessions[session.peer]
        mine.remove(session)
        if not mine:
            del self._sessions[session.peer]
        del self._by_sid[session.sid]
        self._count -= 1

    def forget(self, peer_id: bytes) -> None:
        """Every session and exchange with this node, at once and in silence."""
        for session in list(self._sessions.get(peer_id, ())):
            self._drop(session)
        if peer_id in self._dials:
            self._forget_dial(self._dials[peer_id])
        for answer in [a for a in self._answers.values() if a.peer == peer_id]:
            self._forget_answer(answer)

    def close(self, peer_id: bytes, now: float) -> list[Out]:
        """The same, and tell the other end."""
        out = [self._send(s, CLOSE, b"", now) for s in self._sessions.get(peer_id, ())]
        self.forget(peer_id)
        return out

    def rejudge(self, now: float) -> list[bytes]:
        """Judge everybody again, as §4.3 asks when an ``AUTHORITY``, a ban or a
        date changes something. The nodes left without a session."""
        before = self.peers()
        for session in [s for each in self._sessions.values() for s in each]:
            verdict = self._judge(session.who.pub, session.who.credential, now)
            session.judge_at = verdict.expires_at
            if not verdict.ok:
                self._drop(session)
        return [peer for peer in before if peer not in self._sessions]

    def expired(self, date: int) -> bool:
        """Does a session rest on a credential that ended by this date?"""
        return any(s.judge_at is not None and date >= s.judge_at
                   for each in self._sessions.values() for s in each)

    def encrypt(self, peer_id: bytes, content: int, data: bytes,
                now: float) -> tuple[bytes, bytes, bytes]:
        """``(header nonce, header tag, payload)`` of a DATA packet."""
        if len(data) > V2_APP_MAX:
            raise ValueError("too long for one packet")
        mine = self._sessions.get(peer_id)
        if mine is None:
            raise NoSession("no session with this node")
        return self._encrypt(mine[-1], content, data, now)

    def _encrypt(self, session: _Session, content: int, data: bytes,
                 now: float) -> tuple[bytes, bytes, bytes]:
        seq = session.tx_seq
        number = seq.to_bytes(8, "big")
        sealed = session.tx_aead.encrypt(
            (session.tx_iv ^ seq).to_bytes(12, "big"),
            content.to_bytes(1, "big") + data, session.tx_aad + number)
        session.tx_seq = seq + 1
        session.tx_bytes += len(sealed)
        if session.due is None and content != ECHO_REPLY:
            session.due = now + self._spacing(session)
        return session.their_sid + number, sealed[-16:], sealed[:-16]

    def _send(self, session: _Session, content: int, data: bytes, now: float) -> Out:
        nonce, tag, payload = self._encrypt(session, content, data, now)
        return Out(session.peer, DATA, payload, nonce, tag)

    def decrypt(self, src_id: bytes, nonce: bytes, tag: bytes, ciphertext: bytes,
                now: float) -> tuple[int, bytes]:
        """``(content, data)``. :meth:`on_data` also does what they ask for."""
        return self._decrypt(src_id, nonce, tag, ciphertext, now)[1:]

    def _decrypt(self, src: bytes, nonce: bytes, tag: bytes, ciphertext: bytes,
                 now: float) -> tuple[_Session, int, bytes]:
        if len(nonce) != 12 or len(tag) != 16:
            raise Refused("not a DATA header")
        session = self._by_sid.get(nonce[:4])
        if session is None or session.peer != src:
            raise UnknownSession("no session has this sid")
        if not isinstance(session, _Session):
            raise Dropped("data ahead of the end of its exchange")
        seq = int.from_bytes(nonce[4:], "big")
        if not session.window.fresh(seq):
            raise Dropped("seen already, or too old")
        try:
            plain = session.rx_aead.decrypt((session.rx_iv ^ seq).to_bytes(12, "big"),
                                            ciphertext + tag, session.rx_aad + nonce[4:])
        except InvalidTag:
            raise Dropped("the message does not verify") from None
        session.window.mark(seq)
        session.rx_bytes += len(ciphertext)
        self._heard(session, now)
        if not plain or plain[0] > MEETING:
            raise Refused("unknown content")
        return session, plain[0], plain[1:]

    def _heard(self, session: _Session, now: float) -> None:
        session.last_rx, session.heard, session.fin = now, True, b""
        session.due, session.asked = None, 0
        mine = self._sessions[session.peer]
        if mine[-1] is not session and session.retire_at is None:
            mine.remove(session)
            mine.append(session)

    def on_data(self, src: bytes, nonce: bytes, tag: bytes, ciphertext: bytes,
                now: float) -> Handled:
        """A DATA packet, decrypted, echoes and closes dealt with. On
        ``UnknownSession``, try the v1 session if there may be one, then
        :meth:`repair`."""
        session, content, data = self._decrypt(src, nonce, tag, ciphertext, now)
        if content == ECHO_REQUEST:
            if len(data) > _ECHO_MAX:
                raise Refused("too long for an echo")
            return Handled([self._send(session, ECHO_REPLY, data, now)])
        if content == ECHO_REPLY:
            sent = session.echoes.get(data)
            if sent is not None:
                session.rtt = now - sent
            session.echoes.clear()
            return Handled([])
        if content == CLOSE:
            self._drop(session)
            return Handled([])
        return Handled([], None, content, data)

    def repair(self, src: bytes, link, now: float) -> list[Out]:
        """Data for a session we lost: make a new one with the node it names. The
        name is only a claim, hence the quotas, and hence no answer to it."""
        if src == self._own_id or self._repair_source.full(src, now):
            return []
        rates = self._repairs
        if src not in self._known:
            rates += self._repairs_new
        keys = [link, None] * 2
        if any(rate.full(key, now) for rate, key in zip(rates, keys)) \
                or not self._is_member(src):
            return []
        out = self.connect(src, now)
        if out:
            self._repair_source.add(src, now)
            for rate, key in zip(rates, keys):
                rate.add(key, now)
        return out

    # -- time ----------------------------------------------------------------

    def _spacing(self, session: _Session) -> float:
        return max(self._wait / 6, 2 * session.rtt)

    def _echo(self, session: _Session, now: float) -> Out:
        """Asks for a sign of life. The number is what tells the round trip."""
        name = u64(session.tx_seq)
        if len(session.echoes) >= V2_SESSION_ECHO_MISSES:
            del session.echoes[next(iter(session.echoes))]
        session.echoes[name] = now
        return self._send(session, ECHO_REQUEST, name, now)

    def probe(self, peer_id: bytes, now: float) -> list[Out]:
        """An echo now, on the session in use. Silence is dealt with by itself."""
        mine = self._sessions.get(peer_id)
        return [self._echo(mine[-1], now)] if mine else []

    def tick(self, now: float) -> list[Out]:
        """Call about once a second."""
        out: list[Out] = []
        for answer in [a for a in self._answers.values()
                       if now - a.started >= self._wait]:
            self._forget_answer(answer)
        for dial in list(self._dials.values()):
            if now - dial.started >= self._wait:
                self._give_up(dial, now)
            elif now - dial.sent_at >= self._wait / 6:
                dial.sent_at = now          # the packet may have been lost
                out.append(self._init(dial))
        for session in [s for each in self._sessions.values() for s in each]:
            out += self._tend(session, now)
        for rate in (self._init_source, self._init_link, self._repair_source,
                     *self._repairs, *self._repairs_new):
            rate.purge(now)
        return out

    def _give_up(self, dial: _Dial, now: float) -> None:
        self._forget_dial(dial)
        # It was to replace an old session. If that one is silent too, the node is
        # gone, and asking for ever would tell nobody anything.
        for session in list(self._sessions.get(dial.peer, ())):
            if session.reached(1, now) and session.last_rx < dial.started:
                self._drop(session)

    def _tend(self, session: _Session, now: float) -> list[Out]:
        out: list[Out] = []
        if session.retire_at is not None:
            if now >= session.retire_at:
                self._drop(session)
            return out
        # Allowing for the time an exchange may take where that is days.
        if session.reached(V2_REKEY_HARD, now - self._wait):
            self._drop(session)
            return out
        if session.due is not None and now >= session.due:
            if session.asked >= V2_SESSION_ECHO_MISSES:
                self._drop(session)
                return out
            session.asked, session.due = session.asked + 1, None
            if session.fin:                 # nothing heard yet: FIN may be lost
                out.append(Out(session.peer, HANDSHAKE, session.fin))
            out.append(self._echo(session, now))
        if session.reached(1, now):
            mine = self._sessions[session.peer]
            newer = [s for s in mine if s.born > session.born]
            if any(s.heard for s in newer):
                session.retire_at = now + max(V2_SESSION_OVERLAP, self._wait)
                mine.remove(session)
                mine.insert(0, session)     # both ends have the new one: send on it
            # The client of the old one asks; at a date, the other gives it time to.
            elif not newer and (session.is_client
                                or session.reached(1, now - self._wait)):
                out += self.connect(session.peer, now)
        return out

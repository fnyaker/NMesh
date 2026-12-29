"""Two nodes behind boxes that let nobody in agree where to find each other.

The **messages** travel inside an end-to-end session, so whoever relays them reads
nothing and can change nothing. The **datagrams** travel in the clear between two
addresses that have never spoken: 38 bytes, a MAC under a secret the messages
carried, no signature and no date.

Pure: :class:`Probing` is told what arrived and when, and says what to send. What
one meeting can make a node send is bounded here, whatever the other end says."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import IntEnum

from ..ip_utils import port_worth_dialling
from ..mesh.constants import (V2_MEET_ANSWERS, V2_MEET_CANDIDATES,
                              V2_MEET_FAR_LOCAL, V2_MEET_LEARNED, V2_MEET_PREDICTED,
                              V2_MEET_PREDICT_STEP, V2_MEET_ROUNDS)
from . import wire
from .wire import L, Refused, u8, u16

ID_LEN = 8
SECRET_LEN = 32
Address = tuple[str, int]

# Both are handed over by the UDP listener: the first four bytes say whose it is.
# Version 1 put them in front of longer datagrams; no length is common to the two.
PROBE_MAGIC = b"NPPB"
OUTSIDE_MAGIC = b"NPAK"


class Kind(IntEnum):
    OUTSIDE = 1                   # what others see us come from
    GLOBAL6 = 2                   # an IPv6 address of the machine itself
    LOCAL = 3                     # good on one local network only


class Role(IntEnum):
    ASKER = 1
    ANSWERER = 2


@dataclass(frozen=True)
class Candidate:
    kind: Kind
    ip: str
    port: int

    @property
    def address(self) -> Address:
        return self.ip, self.port

    def pack(self) -> bytes:
        ip = ipaddress.ip_address(self.ip)
        return u8(self.kind) + u8(ip.version) + ip.packed + u16(self.port)


# -- messages, inside a session ----------------------------------------------

@dataclass(frozen=True)
class Meet:
    meeting: bytes
    secret: bytes = field(repr=False)
    candidates: tuple[Candidate, ...]

    def pack(self) -> bytes:
        return u8(1) + self.meeting + self.secret + _pack_all(self.candidates)


@dataclass(frozen=True)
class MeetReply:
    meeting: bytes
    candidates: tuple[Candidate, ...]

    def pack(self) -> bytes:
        return u8(2) + self.meeting + _pack_all(self.candidates)


def read_message(data: bytes) -> Meet | MeetReply:
    r = wire.Reader(data)
    kind = r.u8()
    if kind == 1:
        out = Meet(r.take(ID_LEN), r.take(SECRET_LEN), _read_all(r))
    elif kind == 2:
        out = MeetReply(r.take(ID_LEN), _read_all(r))
    else:
        raise Refused("unknown message")
    r.end()
    return out


def _pack_all(candidates: Iterable[Candidate]) -> bytes:
    rows = tuple(candidates)
    if len(rows) > V2_MEET_CANDIDATES:
        raise Refused("too many candidates")
    return u8(len(rows)) + b"".join(c.pack() for c in rows)


def _read_all(r: wire.Reader) -> tuple[Candidate, ...]:
    count = r.u8()
    if count > V2_MEET_CANDIDATES:
        raise Refused("too many candidates")
    found = tuple(_read_one(r) for _ in range(count))
    if len({c.address for c in found}) != count:
        raise Refused("one address twice")
    return found


def _read_one(r: wire.Reader) -> Candidate:
    try:
        kind = Kind(r.u8())
    except ValueError:
        raise Refused("unknown kind of address") from None
    ip, port = _read_address(r)
    if kind == Kind.GLOBAL6 and ip.version != 6:
        raise Refused("not an IPv6 address")
    if is_never_one_host(ip):
        raise Refused("not the address of one machine")
    return Candidate(kind, str(ip), port)


def _read_address(r: wire.Reader):
    version = r.u8()
    if version == 4:
        ip = ipaddress.IPv4Address(r.take(4))
    elif version == 6:
        ip = ipaddress.IPv6Address(r.take(16))
        if ip.ipv4_mapped is not None:
            raise Refused("an IPv4 address spelled as IPv6")
    else:
        raise Refused("unknown family")
    port = r.u16()
    if not port:
        raise Refused("not a port")
    return ip, port


def is_never_one_host(ip) -> bool:
    """Loopback, a crowd, a cable, or nothing: nobody has a use for being sent
    there. A private ``.255`` is nearly always everybody on that network."""
    return (ip.is_loopback or ip.is_multicast or ip.is_link_local
            or ip.is_unspecified
            or ip.version == 4 and (ip.is_reserved or (
                ip.packed[3] == 255 and not ip.is_global)))


# -- choosing addresses -------------------------------------------------------

def ours(outside: Iterable[Address], global6: Iterable[str],
         local: Iterable[str], port: int) -> tuple[Candidate, ...]:
    """What to tell the other node. ``outside`` is what each place we asked saw,
    in the order we asked; ``port`` is the listener's own."""
    seen = list(dict.fromkeys(outside))
    rows = [Candidate(Kind.OUTSIDE, *a) for a in seen[-2:]]
    rows += [Candidate(Kind.OUTSIDE, *a) for a in predicted(seen)]
    rows += [Candidate(Kind.GLOBAL6, ip, port) for ip in list(global6)[:2]]
    rows += [Candidate(Kind.LOCAL, ip, port) for ip in local]
    kept: dict[Address, Candidate] = {}
    for row in rows:
        if not is_never_one_host(ipaddress.ip_address(row.ip)):
            kept.setdefault(row.address, row)
    return tuple(kept.values())[:V2_MEET_CANDIDATES]


def allocates_per_destination(outside: Iterable[Address]) -> bool:
    """Two places saw one socket on two ports: the box gives every conversation
    its own, and what anybody saw says little about the next one."""
    ports: dict[str, set[int]] = {}
    for ip, port in outside:
        ports.setdefault(ip, set()).add(port)
    return any(len(found) > 1 for found in ports.values())


def predicted(outside: Iterable[Address]) -> list[Address]:
    """The next ports of a box that counts. One that draws them at random cannot
    be followed, and nothing is guessed for it."""
    seen = list(dict.fromkeys(outside))
    if len(seen) < 2 or seen[-1][0] != seen[-2][0]:
        return []
    (_, before), (ip, last) = seen[-2:]
    step = last - before
    if not 0 < abs(step) <= V2_MEET_PREDICT_STEP:
        return []
    return [(ip, last + step * n) for n in range(1, V2_MEET_PREDICTED + 1)
            if 0 < last + step * n < 65536]


def worth_trying(theirs: Iterable[Candidate], mine: Iterable[Candidate], *,
                 is_global: Callable[[str], bool],
                 is_near: Callable[[str], bool]) -> list[Address]:
    """The addresses of the other node that may be ours to reach. One that the
    internet does not route is tried when it is on a network we stand on
    (``is_near``), and when both of us are seen at one outside address: that is
    the other's own claim, so then two at most. No port that a mesh never uses."""
    mine = tuple(mine)
    outside = {c.ip for c in mine if c.kind == Kind.OUTSIDE}
    theirs = tuple(theirs)[:V2_MEET_CANDIDATES]
    one_box = any(c.kind == Kind.OUTSIDE and c.ip in outside for c in theirs)
    own = {c.address for c in mine}
    guesses = V2_MEET_FAR_LOCAL if one_box else 0
    out = []
    for c in theirs:
        if (not port_worth_dialling(c.port)
                or c.kind == Kind.LOCAL and c.address in own):
            continue
        if not (is_global(c.ip) or is_near(c.ip)):
            if not guesses:
                continue
            guesses -= 1
        out.append(c.address)
    return out


# -- datagrams between the two ------------------------------------------------

_PROBE_LEN = len(PROBE_MAGIC) + ID_LEN + 1 + 1 + 8 + 16


def _key(secret: bytes, meeting: bytes) -> bytes:
    return hmac.new(secret, L + b"meeting" + meeting, hashlib.sha256).digest()


def meeting_of(data: bytes) -> bytes | None:
    """Which meeting a datagram claims to be about. Nothing is proved yet."""
    if len(data) != _PROBE_LEN or data[:4] != PROBE_MAGIC:
        return None
    return data[4:4 + ID_LEN]


class Probing:
    """One side of a meeting, once it knows where to look.

    A probe carries a number drawn for it, and the answer repeats the number: only
    somebody at the address we wrote to can have read it. So :attr:`way` is an
    address that receives us and that we receive, whoever copied, delayed or sent
    again what passed.

    At most ``(V2_MEET_CANDIDATES + V2_MEET_LEARNED) * len(V2_MEET_ROUNDS)``
    probes, and ``V2_MEET_ANSWERS`` answers, each to one authentic datagram of the
    same size."""

    def __init__(self, meeting: bytes, secret: bytes, role: Role) -> None:
        self.meeting, self._role = meeting, role
        self._mac_key = _key(secret, meeting)
        self._targets: dict[Address, list] = {}     # address -> [since, round]
        self._numbers: dict[bytes, Address] = {}
        self._learned = 0
        self._answers = 0
        self.way: Address | None = None

    def aim(self, addresses: Iterable[Address], now: float) -> None:
        for address in list(addresses)[:V2_MEET_CANDIDATES]:
            if len(self._targets) < V2_MEET_CANDIDATES + self._learned:
                self._targets.setdefault(address, [now, 0])

    @property
    def tried(self) -> int:
        """Addresses, not datagrams."""
        return len(self._targets)

    @property
    def probes(self) -> int:
        return len(self._numbers)

    def due(self, now: float) -> list[tuple[Address, bytes]]:
        """What to send now. Late, one datagram for each address and not all
        those it missed."""
        out = []
        if self.way is not None:
            return out
        for address, state in self._targets.items():
            since, turn = state
            if turn < len(V2_MEET_ROUNDS) and now - since >= V2_MEET_ROUNDS[turn]:
                while (turn < len(V2_MEET_ROUNDS)
                       and now - since >= V2_MEET_ROUNDS[turn]):
                    turn += 1
                state[1] = turn
                number = wire.random(8)
                self._numbers[number] = address
                out.append((address, self._seal(self._role, False, number)))
        return out

    def next_at(self) -> float | None:
        """When :meth:`due` has something again, or None: it never will."""
        if self.way is not None:
            return None
        return min((since + V2_MEET_ROUNDS[turn]
                    for since, turn in self._targets.values()
                    if turn < len(V2_MEET_ROUNDS)), default=None)

    def on_datagram(self, data: bytes, source: Address, now: float) -> bytes | None:
        """The answer to send back to ``source``, if it was a question."""
        seen, number = self._open(data)
        if seen:
            if self._numbers.get(number) == source and self.way is None:
                self.way = source
            return None
        if source not in self._targets and self._learned < V2_MEET_LEARNED:
            # Its box gave it an address nobody could announce.
            self._learned += 1
            self._targets[source] = [now, 0]
        if self._answers >= V2_MEET_ANSWERS:
            return None
        self._answers += 1
        return self._seal(self._role, True, number)

    def _seal(self, role: Role, seen: bool, number: bytes) -> bytes:
        body = PROBE_MAGIC + self.meeting + u8(role) + u8(seen) + number
        return body + self._tag(body)

    def _tag(self, body: bytes) -> bytes:
        return hmac.new(self._mac_key, body, hashlib.sha256).digest()[:16]

    def _open(self, data: bytes) -> tuple[bool, bytes]:
        if meeting_of(data) != self.meeting:
            raise Refused("not of this meeting")
        if not wire.same(self._tag(data[:-16]), data[-16:]):
            raise Refused("the tag is wrong")
        role, seen, number = data[12], data[13], data[14:22]
        if role != 3 - self._role or seen > 1:
            raise Refused("our own datagram, or no such one")
        return bool(seen), number


# -- "where do you see me?", asked of any node ---------------------------------
#
# The answer is never longer than the question, so a forged source gains nothing.
# Nothing is signed: whoever is on the path can lie, as with STUN, and then the
# meeting fails. The address is sent inverted, because some boxes rewrite the
# addresses they recognise inside a datagram.

NUMBER_LEN = 12
_ASK_LEN = len(OUTSIDE_MAGIC) + 1 + NUMBER_LEN + 1 + 16 + 2
_ASK_PAD = bytes(_ASK_LEN - len(OUTSIDE_MAGIC) - 1 - NUMBER_LEN)


def ask_outside(number: bytes) -> bytes:
    return OUTSIDE_MAGIC + u8(1) + number + _ASK_PAD


def read_ask(data: bytes) -> bytes:
    r = _outside_reader(data, 1)
    number = r.take(NUMBER_LEN)
    if r.take(len(_ASK_PAD)) != _ASK_PAD:
        raise Refused("not a question")
    r.end()
    return number


def tell_outside(number: bytes, address: Address) -> bytes:
    ip = ipaddress.ip_address(address[0])
    return (OUTSIDE_MAGIC + u8(2) + number + u8(ip.version)
            + _inverted(ip.packed + u16(address[1])))


def read_outside(data: bytes) -> tuple[bytes, Address]:
    r = _outside_reader(data, 2)
    number, version = r.take(NUMBER_LEN), r.take(1)
    ip, port = _read_address(wire.Reader(version + _inverted(r.take(r.left()))))
    if len(data) != _ASK_LEN - (12 if ip.version == 4 else 0):
        raise Refused("trailing bytes")
    return number, (str(ip), port)


def is_ask(data: bytes) -> bool:
    return data[4:5] == b"\x01"


def _inverted(data: bytes) -> bytes:
    return bytes(b ^ 255 for b in data)


def _outside_reader(data: bytes, step: int) -> wire.Reader:
    if len(data) > _ASK_LEN:
        raise Refused("too long")
    r = wire.Reader(data)
    if r.take(4) != OUTSIDE_MAGIC or r.u8() != step:
        raise Refused("not about an outside address")
    return r

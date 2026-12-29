"""What inviting nodes, hosts and joiners tell each other, and what they keep
(§8.4, §8.5).

Pure: the caller holds the clock, the disk and the signatures. A ``GRANT`` or an
``ADMIT`` inside a message is opaque bytes: ``documents.py`` reads it."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import IntEnum

from ..mesh.constants import (V2_CLOCK_TOLERANCE, V2_HOSTED_INVITES,
                              V2_HOSTED_PER_ISSUER, V2_INVITE_HOSTS, V2_LONG_SECONDS_MAX,
                              V2_PROVISIONAL_SECONDS, V2_SHORT_PER_ISSUER,
                              V2_SHORT_SECONDS_MAX, V2_SHORT_SLOTS)
from . import wire
from .codes import Host, check_uri, encode_hosts, joiner_mac, read_hosts
from .documents import Admit, Grant
from .wire import KH_LEN, Refused, lp, u8, u16, u64

INVITE_ID_LEN = 16
TOKEN_LEN = 8
NO_SLOT = 255
ISSUED_MAX = 1024                 # invitations an inviter remembers
LABEL_MAX = 128                   # bytes


class Form(IntEnum):
    SHORT = 1
    LONG = 2


class PlaceStatus(IntEnum):
    OK = 0
    CLOCK = 1                     # the host's clock is not the issuer's
    FULL = 2                      # no room, or no free slot
    REFUSED = 3


class ProbeResult(IntEnum):
    PROVED = 0
    UNREACHABLE = 1
    SOMEBODY_ELSE = 2
    REFUSED = 3                   # not an address this witness dials, or too many


class NoInvitation(Refused):
    code = 3                      # of REFUSE, §8.6


class AlreadyUsed(Refused):
    code = 4


class SecondSubject(Refused):
    """Two keys proved one invitation to its issuer: raise an alert."""


# -- messages (§8.4) ---------------------------------------------------------

@dataclass(frozen=True)
class Place:
    grant: bytes
    form: Form
    k_inv: bytes = field(repr=False)

    def pack(self) -> bytes:
        return u8(1) + lp(self.grant) + u8(self.form) + self.k_inv


@dataclass(frozen=True)
class Placed:
    invite_id: bytes
    status: PlaceStatus
    slot: int = NO_SLOT           # a short code that was placed, only

    def pack(self) -> bytes:
        return u8(2) + self.invite_id + u8(self.status) + u8(self.slot)


@dataclass(frozen=True)
class Withdraw:
    invite_id: bytes

    def pack(self) -> bytes:
        return u8(3) + self.invite_id


@dataclass(frozen=True)
class Used:
    grant: bytes
    admit: bytes

    def pack(self) -> bytes:
        return u8(4) + lp(self.grant) + lp(self.admit)


@dataclass(frozen=True)
class Probe:
    token: bytes
    node_id: bytes
    uri: str

    def pack(self) -> bytes:
        return u8(5) + self.token + self.node_id + lp(check_uri(self.uri))


@dataclass(frozen=True)
class Probed:
    token: bytes
    result: ProbeResult

    def pack(self) -> bytes:
        return u8(6) + self.token + u8(self.result)


def read_message(data: bytes) -> Place | Placed | Withdraw | Used | Probe | Probed:
    r = wire.Reader(data)
    kind = r.u8()
    if kind == 1:
        out = Place(r.lp(Grant.MOST), _one_of(Form, r.u8()), r.take(32))
    elif kind == 2:
        out = Placed(r.take(INVITE_ID_LEN), _one_of(PlaceStatus, r.u8()), r.u8())
        if out.slot != NO_SLOT and (out.status or out.slot >= V2_SHORT_SLOTS):
            raise Refused("not a slot")
    elif kind == 3:
        out = Withdraw(r.take(INVITE_ID_LEN))
    elif kind == 4:
        out = Used(r.lp(Grant.MOST), r.lp(Admit.MOST))
    elif kind == 5:
        token, node_id = r.take(TOKEN_LEN), r.take(wire.ID_LEN)
        out = Probe(token, node_id, r.text(r.u32()))
        check_uri(out.uri)
    elif kind == 6:
        out = Probed(r.take(TOKEN_LEN), _one_of(ProbeResult, r.u8()))
    else:
        raise Refused("unknown message")
    r.end()
    return out


def _one_of(enum, value: int):
    try:
        return enum(value)
    except ValueError:
        raise Refused(f"unknown {enum.__name__}") from None


# -- the join bundle (§8.5) --------------------------------------------------

@dataclass(frozen=True)
class Bundle:
    grant: bytes
    admit: bytes
    entry_points: tuple[Host, ...]
    v1_cert: bytes = b""          # both empty once version 1 is closed
    v1_chain: bytes = b""

    def pack(self) -> bytes:
        return b"".join(map(lp, (self.grant, self.admit,
                                 encode_hosts(self.entry_points),
                                 self.v1_cert, self.v1_chain)))


def read_bundle(data: bytes) -> Bundle:
    r = wire.Reader(data)
    grant, admit, points = r.lp(Grant.MOST), r.lp(Admit.MOST), wire.Reader(r.lp())
    out = Bundle(grant, admit, read_hosts(points), r.lp(), r.lp())
    points.end()
    r.end()
    return out


# -- what a host keeps -------------------------------------------------------

@dataclass(frozen=True)
class Hosted:
    """One invitation placed here, and the one key it is good for."""
    grant: bytes = field(repr=False)
    invite_id: bytes
    issuer: bytes
    issued_at: int
    expires_at: int
    form: Form
    k_inv: bytes = field(repr=False)
    slot: int                     # NO_SLOT for a long one
    holder: bytes = b""           # KH of the joiner it is reserved to
    admit: bytes = field(default=b"", repr=False)
    admitted_at: int = 0
    used: bool = False


class HostBook:
    """Write :meth:`dump` to disk after every change and before answering: a
    reservation forgotten by a crash would let a second key in. The bytes hold
    each ``K_inv`` in the clear."""

    def __init__(self) -> None:
        self._held: dict[bytes, Hosted] = {}

    def place(self, message: Place, grant: Grant, *, peer: bytes, own: bytes,
              office: bool, now: int) -> Placed:
        """Take an invitation in. ``grant`` is ``message.grant`` parsed, its
        signature checked and its issuer authorised; ``peer`` and ``own`` are key
        hashes; ``office`` says this node is the root or an active designated one.

        The same message twice gives the same answer: the first may be lost."""
        def answer(status: PlaceStatus, slot: int = NO_SLOT) -> Placed:
            return Placed(grant.invite_id, status, slot)

        self._purge(now)
        short = message.form == Form.SHORT
        most = V2_SHORT_SECONDS_MAX if short else V2_LONG_SECONDS_MAX
        if (peer != grant.issuer or own not in grant.hosts or short and not office
                or not 0 < grant.expires_at - grant.issued_at <= most):
            return answer(PlaceStatus.REFUSED)
        held = self._held.get(grant.invite_id)
        if held is not None:
            again = (held.issuer == peer and held.form == message.form
                     and held.grant[:-wire.SIG] == message.grant[:-wire.SIG]
                     and wire.same(held.k_inv, message.k_inv))
            return answer(PlaceStatus.OK, held.slot) if again else answer(
                PlaceStatus.REFUSED)
        if (abs(now - grant.issued_at) > V2_CLOCK_TOLERANCE
                or now >= grant.expires_at):
            return answer(PlaceStatus.CLOCK)
        taken = {h.slot for h in self._held.values()}
        slot = next((s for s in range(V2_SHORT_SLOTS) if s not in taken),
                    None) if short else NO_SLOT
        theirs = [h.form for h in self._held.values() if h.issuer == peer]
        if (slot is None or len(self._held) >= V2_HOSTED_INVITES
                or peer != own and (        # nobody else takes every place
                    len(theirs) >= V2_HOSTED_PER_ISSUER or short
                    and theirs.count(Form.SHORT) >= V2_SHORT_PER_ISSUER)):
            return answer(PlaceStatus.FULL)
        self._held[grant.invite_id] = Hosted(
            message.grant, grant.invite_id, grant.issuer, grant.issued_at,
            grant.expires_at, message.form, message.k_inv, slot)
        return answer(PlaceStatus.OK, slot)

    def lookup(self, ref: bytes, now: int) -> Hosted | None:
        """By the reference of ``INIT``: a slot (1 byte) or an ``invite_id``.

        A short code is found by its slot alone, a long one by its id alone."""
        self._purge(now)
        if len(ref) == 1:
            return next((h for h in self._held.values()
                         if h.slot == ref[0] != NO_SLOT), None)
        held = self._held.get(ref)
        return held if held is not None and held.form == Form.LONG else None

    def reserve(self, invite_id: bytes, joiner: bytes, now: int) -> Hosted:
        """Bind it to the key that proved it. The caller has judged the issuer
        and the joiner (§8.5, first step). ``admit`` in the answer is the one
        already signed for this key, or empty: sign one and :meth:`keep_admit`."""
        self._purge(now)
        held = self._held.get(invite_id)
        if held is None:
            raise NoInvitation("no such invitation")
        if held.holder not in (b"", joiner):
            raise AlreadyUsed("reserved to another key")
        held = replace(held, holder=joiner)
        if held.admit and not (
                held.issued_at - V2_CLOCK_TOLERANCE <= held.admitted_at
                <= held.expires_at + V2_CLOCK_TOLERANCE):
            held = replace(held, admit=b"", admitted_at=0)
        self._held[invite_id] = held
        return held

    def keep_admit(self, invite_id: bytes, joiner: bytes, admit: bytes,
                   admitted_at: int) -> None:
        held = self._held.get(invite_id)
        if held is None or held.holder != joiner:
            raise NoInvitation("not reserved to this key")
        if not 0 < len(admit) <= Admit.MOST:
            raise Refused("not an ADMIT")
        self._held[invite_id] = replace(held, admit=admit, admitted_at=admitted_at)

    def mark_used(self, invite_id: bytes, joiner: bytes) -> bool:
        """On ``JOINED``, or on another host's ``USED`` once its ``ADMIT`` is
        verified. True the first time. The same key may still come again."""
        held = self._held.get(invite_id)
        if held is None or held.used or held.holder not in (b"", joiner):
            return False
        self._held[invite_id] = replace(held, holder=joiner, used=True)
        return True

    def withdraw(self, invite_id: bytes, peer: bytes) -> bool:
        """Only for the issuer."""
        held = self._held.get(invite_id)
        if held is None or held.issuer != peer:
            return False
        del self._held[invite_id]
        return True

    def entries(self, now: int) -> tuple[Hosted, ...]:
        self._purge(now)
        return tuple(self._held.values())

    def _purge(self, now: int) -> None:
        for invite_id in [i for i, h in self._held.items() if now >= h.expires_at]:
            del self._held[invite_id]

    def dump(self) -> bytes:
        return u8(1) + u16(len(self._held)) + b"".join(
            lp(h.grant) + h.invite_id + h.issuer + u64(h.issued_at)
            + u64(h.expires_at) + u8(h.form) + h.k_inv + u8(h.slot)
            + lp(h.holder) + lp(h.admit) + u64(h.admitted_at) + u8(h.used)
            for h in self._held.values())

    @classmethod
    def load(cls, data: bytes) -> HostBook:
        r, book, slots = wire.Reader(data), cls(), set()
        r.version()
        count = r.u16()
        if count > V2_HOSTED_INVITES:
            raise Refused("too many invitations")
        for _ in range(count):
            h = Hosted(r.lp(Grant.MOST), r.take(INVITE_ID_LEN), r.take(KH_LEN),
                       r.u64(), r.u64(), _one_of(Form, r.u8()), r.take(32), r.u8(),
                       _hash_or_none(r), r.lp(Admit.MOST), r.u64(), _flag(r))
            if (h.form == Form.SHORT) != (h.slot < V2_SHORT_SLOTS) or (
                    h.form == Form.LONG and h.slot != NO_SLOT):
                raise Refused("not a slot")
            if (h.invite_id in book._held or h.slot in slots
                    or not h.holder and (h.admit or h.used)
                    or h.admitted_at and not h.admit):
                raise Refused("inconsistent")
            if h.slot != NO_SLOT:
                slots.add(h.slot)
            book._held[h.invite_id] = h
        r.end()
        return book


def _hash_or_none(r: wire.Reader) -> bytes:
    value = r.lp(KH_LEN)
    if len(value) not in (0, KH_LEN):
        raise Refused("not a key hash")
    return value


def _flag(r: wire.Reader) -> bool:
    value = r.u8()
    if value > 1:
        raise Refused("not a flag")
    return bool(value)


# -- what the inviter keeps --------------------------------------------------

class Status(IntEnum):
    PLACED = 1                    # hosts have it, nobody used it
    USED = 2                      # a host let one key in
    COMPLETED = 3                 # and that key has its MEMBER
    WITHDRAWN = 4


@dataclass(frozen=True)
class Issued:
    invite_id: bytes
    form: Form
    k_admit: bytes = field(repr=False)
    expires_at: int
    hosts: tuple[bytes, ...]      # key hashes of those that confirmed
    label: str
    status: Status = Status.PLACED
    subject: bytes = b""          # the only key ever to get a MEMBER from it


class IssuerBook:
    """Kept until 30 days after each grant ends, which is as long as an ``ADMIT``
    is worth something. Same rule as :class:`HostBook` for the disk."""

    def __init__(self, net: bytes) -> None:
        self._net = net
        self._issued: dict[bytes, Issued] = {}

    def add(self, invite_id: bytes, form: Form, k_admit: bytes, expires_at: int,
            hosts, label: str, now: int) -> Issued:
        self._purge(now)
        entry = Issued(invite_id, Form(form), k_admit, expires_at, tuple(hosts), label)
        _label(label)
        if (len(invite_id) != INVITE_ID_LEN or len(k_admit) != 32
                or not _hosts_fit(entry.hosts)):
            raise Refused("not an invitation")
        if invite_id in self._issued or len(self._issued) >= ISSUED_MAX:
            raise Refused("already there, or no room for another")
        self._issued[invite_id] = entry
        return entry

    def accept(self, invite_id: bytes, subject: bytes, mac: bytes,
               now: int) -> Issued:
        """The ``joiner_mac`` of an ``ADMIT``: may ``subject`` get a ``MEMBER``?

        One subject per invitation, ever: write :meth:`dump` before signing. The
        caller has judged the ``ADMIT`` itself, and for a short code that its
        host still holds an office."""
        self._purge(now)
        entry = self._issued.get(invite_id)
        if entry is None:
            raise NoInvitation("no such invitation")
        if not wire.same(joiner_mac(entry.k_admit, self._net, subject), mac):
            raise Refused("whoever had the code did not ask for this key")
        if entry.status == Status.WITHDRAWN:
            raise NoInvitation("withdrawn")
        if entry.subject not in (b"", subject):
            raise SecondSubject("a second key proved this invitation")
        if not entry.subject:
            entry = self._issued[invite_id] = replace(
                entry, status=Status.USED, subject=subject)
        return entry

    def complete(self, invite_id: bytes) -> None:
        """Its subject has a ``MEMBER``."""
        entry = self._issued.get(invite_id)
        if entry is not None and entry.status == Status.USED:
            self._issued[invite_id] = replace(entry, status=Status.COMPLETED)

    def withdraw(self, invite_id: bytes) -> bool:
        """False once somebody is in: that takes a ban."""
        entry = self._issued.get(invite_id)
        if entry is None or entry.subject:
            return False
        self._issued[invite_id] = replace(entry, status=Status.WITHDRAWN)
        return True

    def entries(self, now: int) -> tuple[Issued, ...]:
        self._purge(now)
        return tuple(self._issued.values())

    def _purge(self, now: int) -> None:
        for invite_id in [i for i, e in self._issued.items()
                          if now >= e.expires_at + V2_PROVISIONAL_SECONDS]:
            del self._issued[invite_id]

    def dump(self) -> bytes:
        return u8(1) + self._net + u16(len(self._issued)) + b"".join(
            e.invite_id + u8(e.form) + e.k_admit + u64(e.expires_at)
            + u8(len(e.hosts)) + b"".join(e.hosts) + lp(_label(e.label))
            + u8(e.status) + lp(e.subject) for e in self._issued.values())

    @classmethod
    def load(cls, data: bytes) -> IssuerBook:
        r = wire.Reader(data)
        r.version()
        book, count = cls(r.take(KH_LEN)), r.u16()
        if count > ISSUED_MAX:
            raise Refused("too many invitations")
        for _ in range(count):
            invite_id, form = r.take(INVITE_ID_LEN), _one_of(Form, r.u8())
            k_admit, expires_at = r.take(32), r.u64()
            hosts = tuple(r.take(KH_LEN) for _ in range(r.u8()))
            entry = Issued(invite_id, form, k_admit, expires_at, hosts,
                           r.text(r.u32()), _one_of(Status, r.u8()), _hash_or_none(r))
            _label(entry.label)
            if (invite_id in book._issued or not _hosts_fit(hosts)
                    or bool(entry.subject) != (entry.status in (Status.USED,
                                                                Status.COMPLETED))):
                raise Refused("inconsistent")
            book._issued[invite_id] = entry
        r.end()
        return book


def _hosts_fit(hosts: tuple[bytes, ...]) -> bool:
    return (1 <= len(hosts) <= V2_INVITE_HOSTS and len(set(hosts)) == len(hosts)
            and all(len(h) == KH_LEN for h in hosts))


def _label(label: str) -> bytes:
    try:
        raw = label.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("not UTF-8") from None
    if len(raw) > LABEL_MAX:
        raise Refused("the label is too long")
    return raw

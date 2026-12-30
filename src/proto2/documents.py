"""The signed documents, the credential and the ``GOV`` message (§4).

Pure: bytes in, frozen objects out. Whatever the bytes, a parser raises
``wire.Refused`` and nothing else, and it raises before any cryptography: a
signature is only checked by :meth:`Document.verify`, on something already
known to have the right shape. Whether a document *counts* — its issuer, its
dates, the bans — is not decided here but in ``registry``.

There is one encoding per document, so ``raw`` is rebuilt from the fields: what
is hashed and verified is what was understood, never what was received.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field, replace
from functools import cached_property

from ..crypto import verify_signature
from ..mesh.constants import (
    V2_ADMITS, V2_BANS, V2_COMMITS, V2_DESIGNATED, V2_INVITE_HOSTS, V2_LIFTS,
    V2_MEMBER_DAYS_MAX, V2_MEMBERS, V2_PROOFS_WHOLE)
from .wire import H, KH_LEN, PUB, SIG, Later, Reader, Refused, key_hash, lp, u8, u16, u64

# What a `GOV` message calls each document. A GRANT travels with its ADMIT.
AUTHORITY, MEMBER, BAN, ADMIT, LIFT, COMMIT = 1, 2, 3, 4, 5, 6
# Not signed by an authority but by its subject, against its will: `proofs.py`
# reads it, here it is only bytes to carry.
PROOF, PROOF_MOST = 7, 12_000

ACTIVE, RETIRED = 1, 2                  # status of a designated node
BANNED, LIFTED = 1, 0                   # state of a BAN
UNSPECIFIED, STOLEN, REPLACED, LEFT = 0, 1, 2, 3    # reason of a BAN, displayed

INVITE_LEN = 16
NO_INVITE = bytes(INVITE_LEN)
NAME_MAX = 64
_LIFT_PAIRS = 16


def _flag(r: Reader) -> bool:
    value = r.u8()
    if value > 1:
        raise Refused("unknown state")
    return value == 1


def _count(r: Reader, least: int, most: int) -> int:
    n = r.u8()
    if not least <= n <= most:
        raise Refused("too many or too few entries")
    return n


def _distinct(items) -> None:
    items = list(items)
    if len(set(items)) != len(items):
        raise Refused("a repeated entry")


class Document:
    """``body ‖ signature``, the signature being over ``H(body)``."""

    CONTEXT: bytes
    MOST: int                           # bytes, signature included
    signature: bytes

    @classmethod
    def parse(cls, data: bytes):
        if len(data) > cls.MOST:
            raise Refused("a document is too long")
        r = Reader(data)
        r.version()
        values = cls._read(r)
        out = cls(**values, signature=r.take(SIG))
        r.end()
        return out

    @classmethod
    def make(cls, identity, **values):
        """Sign one. What our own parser would refuse is never signed."""
        draft = cls(**values, signature=bytes(SIG))
        try:
            fine = cls.parse(draft.raw) == draft
        except struct.error:
            fine = False
        if not fine:
            raise Refused("a value does not fit the document")
        if draft.signer != key_hash(identity.dsa_public_key):
            raise Refused("this key cannot sign that document")
        return replace(draft, signature=identity.sign_as(cls.CONTEXT, draft.name))

    @classmethod
    def _read(cls, r: Reader) -> dict:
        raise NotImplementedError

    def _body(self) -> bytes:
        raise NotImplementedError

    @property
    def signer(self) -> bytes:
        """``KH`` of the only key that may have signed it."""
        raise NotImplementedError

    @cached_property
    def body(self) -> bytes:
        return u8(1) + self._body()

    @cached_property
    def name(self) -> bytes:
        return H(self.body)

    @property
    def raw(self) -> bytes:
        return self.body + self.signature

    def verify(self, pub: bytes) -> bool:
        """Signed by ``pub``, and ``pub`` is the key the body names."""
        return (key_hash(pub) == self.signer
                and verify_signature(self.name, self.signature, pub, self.CONTEXT))


@dataclass(frozen=True)
class Designated:
    pub: bytes = field(repr=False)
    status: int = ACTIVE
    retired_at: int = 0


@dataclass(frozen=True)
class Authority(Document):
    """Who may invite and ban, said by the root."""

    root_pub: bytes = field(repr=False)
    epoch: int
    issued_at: int
    legacy_allowed: bool
    member_days: int
    network_name: str
    listed: tuple[Designated, ...]
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 authority"
    MOST = 1 + PUB + 8 + 8 + 1 + 2 + 1 + NAME_MAX + 1 + V2_DESIGNATED * (PUB + 9) + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        root_pub, epoch, issued_at = r.take(PUB), r.u64(), r.u64()
        legacy_allowed, member_days = _flag(r), r.u16()
        if not 1 <= member_days <= V2_MEMBER_DAYS_MAX:
            raise Refused("member_days out of range")
        length = r.u8()
        if length > NAME_MAX:
            raise Refused("the name is too long")
        network_name = r.text(length)
        listed = tuple(cls._read_designated(r)
                       for _ in range(_count(r, 0, V2_DESIGNATED)))
        _distinct([root_pub, *(d.pub for d in listed)])
        return dict(root_pub=root_pub, epoch=epoch, issued_at=issued_at,
                    legacy_allowed=legacy_allowed, member_days=member_days,
                    network_name=network_name, listed=listed)

    @staticmethod
    def _read_designated(r: Reader) -> Designated:
        out = Designated(r.take(PUB), r.u8(), r.u64())
        if out.status not in (ACTIVE, RETIRED) or (
                out.status == ACTIVE and out.retired_at):
            raise Refused("unknown status")
        return out

    def _body(self) -> bytes:
        text = self.network_name.encode()
        return (self.root_pub + u64(self.epoch) + u64(self.issued_at)
                + u8(self.legacy_allowed) + u16(self.member_days)
                + u8(len(text)) + text + u8(len(self.listed))
                + b"".join(d.pub + u8(d.status) + u64(d.retired_at)
                           for d in self.listed))

    @cached_property
    def net(self) -> bytes:
        return key_hash(self.root_pub)

    @property
    def signer(self) -> bytes:
        return self.net

    @cached_property
    def by_hash(self) -> dict[bytes, Designated]:
        return {key_hash(d.pub): d for d in self.listed}

    def in_office(self, kh: bytes) -> bool:
        """The root or an active designated node."""
        listed = self.by_hash.get(kh)
        return kh == self.net or (listed is not None and listed.status == ACTIVE)

    def issuer(self, kh: bytes, date: int) -> bytes | None:
        """The key of ``kh`` if what it signed at ``date`` counts (§4.3)."""
        if kh == self.net:
            return self.root_pub
        listed = self.by_hash.get(kh)
        if listed is None or (listed.status == RETIRED and date > listed.retired_at):
            return None
        return listed.pub


@dataclass(frozen=True)
class Member(Document):
    net: bytes
    issuer: bytes
    subject: bytes
    invite_id: bytes
    issued_at: int
    expires_at: int
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 member"
    MOST = 1 + 3 * KH_LEN + INVITE_LEN + 16 + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        return dict(net=r.take(KH_LEN), issuer=r.take(KH_LEN), subject=r.take(KH_LEN),
                    invite_id=r.take(INVITE_LEN), issued_at=r.u64(),
                    expires_at=r.u64())

    def _body(self) -> bytes:
        return (self.net + self.issuer + self.subject + self.invite_id
                + u64(self.issued_at) + u64(self.expires_at))

    @property
    def signer(self) -> bytes:
        return self.issuer


@dataclass(frozen=True)
class Grant(Document):
    net: bytes
    issuer: bytes
    invite_id: bytes
    issued_at: int
    expires_at: int
    hosts: tuple[bytes, ...]
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 grant"
    MOST = 1 + 2 * KH_LEN + INVITE_LEN + 17 + V2_INVITE_HOSTS * KH_LEN + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        out = dict(net=r.take(KH_LEN), issuer=r.take(KH_LEN),
                   invite_id=r.take(INVITE_LEN), issued_at=r.u64(), expires_at=r.u64(),
                   hosts=tuple(r.take(KH_LEN)
                               for _ in range(_count(r, 1, V2_INVITE_HOSTS))))
        _distinct(out["hosts"])
        return out

    def _body(self) -> bytes:
        return (self.net + self.issuer + self.invite_id + u64(self.issued_at)
                + u64(self.expires_at) + u8(len(self.hosts)) + b"".join(self.hosts))

    @property
    def signer(self) -> bytes:
        return self.issuer


@dataclass(frozen=True)
class Admit(Document):
    net: bytes
    grant: bytes                        # name of the GRANT it was made under
    host_pub: bytes = field(repr=False)
    subject: bytes
    admitted_at: int
    joiner_mac: bytes = field(repr=False)
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 admit"
    MOST = 1 + 2 * KH_LEN + PUB + KH_LEN + 8 + 32 + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        return dict(net=r.take(KH_LEN), grant=r.take(32), host_pub=r.take(PUB),
                    subject=r.take(KH_LEN), admitted_at=r.u64(), joiner_mac=r.take(32))

    def _body(self) -> bytes:
        return (self.net + self.grant + self.host_pub + self.subject
                + u64(self.admitted_at) + self.joiner_mac)

    @cached_property
    def host(self) -> bytes:
        return key_hash(self.host_pub)

    @property
    def signer(self) -> bytes:
        return self.host


@dataclass(frozen=True)
class Ban(Document):
    net: bytes
    issuer: bytes
    subject: bytes
    seq: int
    state: int
    reason: int                         # displayed only, so an unknown one is kept
    at: int
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 ban"
    MOST = 1 + 3 * KH_LEN + 18 + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        return dict(net=r.take(KH_LEN), issuer=r.take(KH_LEN), subject=r.take(KH_LEN),
                    seq=r.u64(), state=int(_flag(r)), reason=r.u8(), at=r.u64())

    def _body(self) -> bytes:
        return (self.net + self.issuer + self.subject + u64(self.seq)
                + u8(self.state) + u8(self.reason) + u64(self.at))

    @property
    def signer(self) -> bytes:
        return self.issuer


@dataclass(frozen=True)
class Lift(Document):
    net: bytes
    subject: bytes
    seq: int
    pairs: tuple[tuple[bytes, int], ...]        # (issuer, seq) cancelled
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 lift"
    MOST = 1 + 2 * KH_LEN + 9 + _LIFT_PAIRS * (KH_LEN + 8) + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        out = dict(net=r.take(KH_LEN), subject=r.take(KH_LEN), seq=r.u64(),
                   pairs=tuple((r.take(KH_LEN), r.u64())
                               for _ in range(_count(r, 1, _LIFT_PAIRS))))
        # One entry per issuer: a pair cancels the lower ones already.
        _distinct(issuer for issuer, _seq in out["pairs"])
        return out

    def _body(self) -> bytes:
        return (self.net + self.subject + u64(self.seq) + u8(len(self.pairs))
                + b"".join(issuer + u64(seq) for issuer, seq in self.pairs))

    @property
    def signer(self) -> bytes:
        return self.net                 # the root, and NET is its hash

    def cancels(self, issuer: bytes) -> int:
        """The highest ``seq`` of ``issuer`` it cancels, or -1."""
        return dict(self.pairs).get(issuer, -1)


@dataclass(frozen=True)
class Commit(Document):
    net: bytes
    node_pub: bytes = field(repr=False)
    seq: int
    on: bool
    signature: bytes = field(repr=False)

    CONTEXT = b"nmesh2 commit"
    MOST = 1 + KH_LEN + PUB + 9 + SIG

    @classmethod
    def _read(cls, r: Reader) -> dict:
        return dict(net=r.take(KH_LEN), node_pub=r.take(PUB), seq=r.u64(), on=_flag(r))

    def _body(self) -> bytes:
        return self.net + self.node_pub + u64(self.seq) + u8(self.on)

    @cached_property
    def node(self) -> bytes:
        return key_hash(self.node_pub)

    @property
    def signer(self) -> bytes:
        return self.node


# -- credentials (§4.3) -------------------------------------------------------

LEGACY, DIRECT, PROVISIONAL, OFFICE, JOINING = 0, 1, 2, 3, 255

_CHAIN_MOST = 48 * 1024                 # six v1 certificates take 44 KiB
_CREDENTIAL = {
    LEGACY: (("chain", None),),
    DIRECT: (("authority", Authority), ("member", Member)),
    PROVISIONAL: (("authority", Authority), ("grant", Grant), ("admit", Admit)),
    OFFICE: (("authority", Authority),),
    JOINING: (),
}


@dataclass(frozen=True)
class Credential:
    """What a bearer presents. The v1 chain of kind 0 stays opaque here."""

    kind: int
    authority: Authority | None = None
    member: Member | None = None
    grant: Grant | None = None
    admit: Admit | None = None
    chain: bytes = field(default=b"", repr=False)

    @classmethod
    def parse(cls, data: bytes) -> Credential:
        r = Reader(data)
        kind = r.u8()
        if kind not in _CREDENTIAL:
            raise Refused("unknown credential")
        found = {name: r.lp(_CHAIN_MOST) if doc is None else doc.parse(r.lp(doc.MOST))
                 for name, doc in _CREDENTIAL[kind]}
        r.end()
        return cls(kind, **found)

    def encode(self) -> bytes:
        return u8(self.kind) + b"".join(
            lp(self.chain if doc is None else getattr(self, name).raw)
            for name, doc in _CREDENTIAL[self.kind])


# -- GOV (§4.5) ---------------------------------------------------------------

_HAVE, _PUT, _RENEW, _SUM = 1, 2, 3, 4
SHORT_NAME = 8
DIGEST = 16                 # bytes: a forger would have to make two lists agree
PARTS_BITS_MAX = 10         # 1024 parts, 16 kB of digests

_KINDS = {AUTHORITY: Authority, MEMBER: Member, BAN: Ban, LIFT: Lift, COMMIT: Commit}
# A table cannot hold more than this, so a list naming more is not honest.
_HELD = {AUTHORITY: 1, MEMBER: V2_MEMBERS, BAN: V2_BANS, ADMIT: V2_ADMITS,
         LIFT: V2_LIFTS, COMMIT: V2_COMMITS, PROOF: V2_PROOFS_WHOLE}


def pack_admission(grant: Grant, admit: Admit) -> bytes:
    """The two documents of kind ``ADMIT``, as `PUT` and `USED` carry them."""
    return lp(grant.raw) + lp(admit.raw)


def _admission_fields(r: Reader) -> tuple[bytes, bytes]:
    return r.lp(Grant.MOST), r.lp(Admit.MOST)


def parse_admission(data: bytes) -> tuple[Grant, Admit]:
    r = Reader(data)
    grant, admit = _admission_fields(r)
    r.end()
    return Grant.parse(grant), Admit.parse(admit)


def parse_document(kind: int, data: bytes) -> Document:
    """One document by its `GOV` kind, all but ``ADMIT`` which is two."""
    if kind not in _KINDS:
        raise Later("unknown document")
    return _KINDS[kind].parse(data)


def in_part(name: bytes, bits: int) -> int:
    """Which of the ``2 ** bits`` parts of a list a name is in."""
    return int.from_bytes(name[:2], "big") >> (16 - bits)


@dataclass(frozen=True)
class Have:
    """The names held in ``parts`` of the ``2 ** bits`` a list is cut into: what
    is held there and not named is lacking. ``answer``: said in answer to one."""

    kind: int
    names: tuple[bytes, ...]
    bits: int = 0
    parts: frozenset[int] = frozenset((0,))
    answer: bool = False

    def covers(self, name: bytes) -> bool:
        return in_part(name, self.bits) in self.parts

    def encode(self) -> bytes:
        marks = bytearray(_mark_bytes(self.bits))
        for part in self.parts:
            marks[part >> 3] |= 0x80 >> (part & 7)
        return (u8(_HAVE) + u8(self.kind) + u8(self.answer) + u8(self.bits)
                + bytes(marks) + u16(len(self.names)) + b"".join(self.names))


@dataclass(frozen=True)
class Sum:
    """One digest for each of the ``2 ** bits`` parts of a list."""

    kind: int
    digests: tuple[bytes, ...]

    @property
    def bits(self) -> int:
        return len(self.digests).bit_length() - 1

    def encode(self) -> bytes:
        return u8(_SUM) + u8(self.kind) + u8(self.bits) + b"".join(self.digests)


@dataclass(frozen=True)
class Put:
    """``document`` is a document's ``raw``, or :func:`pack_admission`. It is
    delimited here and parsed by whoever takes it in."""

    kind: int
    document: bytes

    def encode(self) -> bytes:
        body = self.document if self.kind == ADMIT else lp(self.document)
        return u8(_PUT) + u8(self.kind) + body


@dataclass(frozen=True)
class Renew:
    def encode(self) -> bytes:
        return u8(_RENEW)


def _mark_bytes(bits: int) -> int:
    return ((1 << bits) + 7) >> 3


def _bits(r: Reader) -> int:
    bits = r.u8()
    if bits > PARTS_BITS_MAX:
        raise Refused("a list cut too fine")
    return bits


def _have(r: Reader, kind: int) -> Have:
    answer, bits = _flag(r), _bits(r)
    marks = r.take(_mark_bytes(bits))
    parts = frozenset(part for part in range(len(marks) * 8)
                      if marks[part >> 3] & 0x80 >> (part & 7))
    if not parts or max(parts) >> bits:
        raise Refused("no part, or one that is not there")
    n = r.u16()
    if n > _HELD[kind]:
        raise Refused("more names than a table holds")
    names = tuple(r.take(SHORT_NAME) for _ in range(n))
    r.end()
    _distinct(names)
    have = Have(kind, names, bits, parts, answer)
    if not all(map(have.covers, names)):
        raise Refused("a name outside its parts")
    return have


def _sum(r: Reader, kind: int) -> Sum:
    digests = tuple(r.take(DIGEST) for _ in range(1 << _bits(r)))
    r.end()
    return Sum(kind, digests)


def parse_gov(data: bytes) -> Have | Sum | Put | Renew:
    r = Reader(data)
    op = r.u8()
    if op == _RENEW:
        r.end()
        return Renew()
    kind = r.u8()
    if op not in (_HAVE, _PUT, _SUM) or kind not in _HELD:
        raise Later("unknown GOV message")
    if op == _HAVE:
        return _have(r, kind)
    if op == _SUM:
        return _sum(r, kind)
    document = (b"".join(map(lp, _admission_fields(r))) if kind == ADMIT
                else r.lp(PROOF_MOST if kind == PROOF else _KINDS[kind].MOST))
    r.end()
    return Put(kind, document)

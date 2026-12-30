"""
What a node publishes to everybody, signed so that it cannot be denied, and
numbered so that saying too much proves itself.

A day has :data:`PLACES` places for each kind of publication. A record names its
day and its place, and one with a place that does not exist, or a day that is not
now, is dropped: nobody has to count. To say more, a node must sign two records for
one place, and those two are the proof against it: whoever holds them can check it,
and only the node itself can have made it. See ``Docs/Architecture/updates.md``
("What a node publishes").

The number of places belongs to the version of the format. Changing it takes another
version, which older nodes do not know, and what they do not know is never held
against anybody.

Pure but for :class:`Desk`, the one place that signs.
"""
from __future__ import annotations

import base64
import json
import re
from collections import OrderedDict
from typing import NamedTuple

from . import safe_file
from .crypto import verify_signature
from .proto2.wire import (KH_LEN, PUB, SIG, H, L, Later, Reader, Refused, key_hash,
                          same, u8, u16, u32)

VERSION = 1
PLACES = 4                      # a day, for each kind: part of version 1
DAY = 86400
MAX_BODY = 512
CONTEXT = b"nmesh2 publication"

# Closed, and signed: another kind has places of its own.
PROGRAM = 1                     # a release of the node's program
KINDS = (PROGRAM,)

MAX_RECORD = 1 + KH_LEN + PUB + 1 + 4 + 1 + 2 + MAX_BODY + SIG
KEPT_DAYS = 30                  # a record is worth showing that long
MAX_SHELF = 1024                # records held of others
MAX_SIGNERS = 4

_RELEASE = re.compile(r"[0-9A-Za-z.+-]{1,64}")


class Publication(NamedTuple):
    net: bytes
    pub: bytes                  # the identity of the node that signed it
    kind: int
    day: int                    # since 1970, UTC
    place: int
    body: bytes
    digest: bytes               # of all that was signed
    raw: bytes

    @property
    def author(self) -> bytes:
        return key_hash(self.pub)

    @property
    def slot(self) -> tuple:
        """What its author may sign once."""
        return self.author, self.net, self.kind, self.day, self.place


class Program(NamedTuple):
    """The body of a :data:`PROGRAM`: enough to choose, and to fetch the rest."""
    version: str
    release: bytes              # the release's id, 32 bytes
    envelope: bytes             # sha256 of the signed envelope
    signers: tuple              # key hashes of who signed it; a claim, until read


class Full(Exception):
    """No place is left today."""


def today(now: float) -> int:
    return int(now // DAY)


def _signed(net: bytes, pub: bytes, kind: int, day: int, place: int, body: bytes) -> bytes:
    return (u8(VERSION) + net + pub + u8(kind) + u32(day) + u8(place)
            + u16(len(body)) + body)


def parse(raw: bytes) -> Publication:
    """A record whose signature holds, or ``Refused`` (``Later``: of a version or a
    kind this one does not know). Whether its day is now is :func:`current`'s to say,
    and none of these is a fault of whoever passed it on."""
    if len(raw) > MAX_RECORD:
        raise Refused("a publication is too long")
    r = Reader(raw)
    r.version(VERSION)
    net, pub, kind, day, place = r.take(KH_LEN), r.take(PUB), r.u8(), r.u32(), r.u8()
    if kind not in KINDS:
        raise (Later if kind > max(KINDS) else Refused)("unknown kind of publication")
    if place >= PLACES:
        raise Refused("a day has no such place")
    size = r.u16()
    if size > MAX_BODY:
        raise Refused("a publication is too long")
    body = r.take(size)
    digest = H(L + b"publication" + raw[:r.at])
    signature = r.take(SIG)
    r.end()
    if kind == PROGRAM:
        program(body)
    if not verify_signature(digest, signature, pub, CONTEXT):
        raise Refused("bad signature")
    return Publication(net, pub, kind, day, place, body, digest, bytes(raw))


def current(record: Publication, now: float) -> bool:
    """Said now, or near enough for clocks and for midnight."""
    return abs(record.day - today(now)) <= 1


def contradict(one: Publication, other: Publication) -> bool:
    """Two different things signed for one place: a proof against their author."""
    return one.slot == other.slot and one.digest != other.digest


def program_body(version: str, release: bytes, envelope: bytes, signers) -> bytes:
    signers = sorted(set(signers))
    if not _RELEASE.fullmatch(version) or not 0 < len(signers) <= MAX_SIGNERS \
            or any(len(each) != KH_LEN for each in (release, envelope, *signers)):
        raise ValueError("not a release to publish")
    text = version.encode("ascii")
    return (u8(len(text)) + text + release + envelope + u8(len(signers))
            + b"".join(signers))


def program(body: bytes) -> Program:
    r = Reader(body)
    version = r.text(r.u8())
    if not _RELEASE.fullmatch(version):
        raise Refused("not a version")
    release, envelope, count = r.take(KH_LEN), r.take(KH_LEN), r.u8()
    if not 0 < count <= MAX_SIGNERS:
        raise Refused("too many signers, or none")
    signers = tuple(r.take(KH_LEN) for _ in range(count))
    if any(a >= b for a, b in zip(signers, signers[1:])):
        raise Refused("the signers are not in order")
    r.end()
    return Program(version, release, envelope, signers)


class Shelf:
    """What others published, for :data:`KEPT_DAYS`, and what contradicts it."""

    def __init__(self, net: bytes) -> None:
        self.net = net
        self._slots: OrderedDict[tuple, Publication] = OrderedDict()

    def offer(self, record: Publication, now: float) -> tuple[bool, Publication | None]:
        """``(news, contradicted)``. The second is the record held for the same
        place that says something else: with this one, the proof."""
        day = today(now)
        if record.net != self.net or not day - KEPT_DAYS < record.day <= day + 1:
            return False, None
        # First, whatever is newer: a proof must not depend on who came last.
        held = self._slots.get(record.slot)
        if held is not None:
            return False, held if contradict(held, record) else None
        self._slots[record.slot] = record
        for slot in [slot for slot, each in self._slots.items()
                     if each.day <= day - KEPT_DAYS]:
            del self._slots[slot]
        if len(self._slots) > MAX_SHELF:
            # Whoever takes most room gives some back: a flood pays for itself.
            count: dict[bytes, int] = {}
            for each in self._slots.values():
                count[each.pub] = count.get(each.pub, 0) + 1
            most = max(count.values())
            slot = min((slot for slot, each in self._slots.items()
                        if count[each.pub] == most),
                       key=lambda slot: self._slots[slot].day)
            del self._slots[slot]
        return record.slot in self._slots, None

    def records(self, kind: int) -> list[Publication]:
        """The latest first."""
        return sorted((each for each in self._slots.values() if each.kind == kind),
                      key=lambda each: (-each.day, -each.place, each.author))


class Desk:
    """The one place that signs publications. What it signed is on the disk before
    it is given to anybody, so that a crash never makes it sign a place twice."""

    def __init__(self, path: str | None, identity, net) -> None:
        self._path, self._identity, self._net = path, identity, net
        self._mine: list[Publication] | None = None
        self._not_before = 0            # a day; earlier ones cannot be known any more

    def _load(self, now: float) -> list[Publication]:
        if self._mine is not None:
            return self._mine
        mine: list[Publication] = []
        try:
            with open(self._path, "rb") as handle:
                kept = json.loads(handle.read(4 << 20))
            self._not_before = int(kept["not_before"])
            for text in kept["records"]:
                record = parse(base64.b64decode(text, validate=True))
                if not same(record.pub, self._identity.dsa_public_key):
                    raise ValueError("somebody else's")
                mine.append(record)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError, Refused):
            # What was signed lately is forgotten: nothing more until no place it
            # may have used can be used again.
            mine, self._not_before = [], today(now) + 2
        self._mine = mine
        return mine

    def _write(self, mine: list[Publication], now: float) -> None:
        mine = [each for each in mine if each.day > today(now) - KEPT_DAYS]
        if self._path:
            safe_file.write_atomic(self._path, json.dumps({
                "not_before": self._not_before,
                "records": [base64.b64encode(each.raw).decode() for each in mine]}))
        self._mine = mine

    def mine(self, now: float) -> list[Publication]:
        return list(self._load(now)) if self._path else list(self._mine or ())

    def adopt(self, raw: bytes, now: float) -> None:
        """One of ours that somebody else kept: a node restored from a copy of its
        disk learns the places it used since. Signed, so nobody can invent one."""
        record = parse(raw)
        if not same(record.pub, self._identity.dsa_public_key):
            raise Refused("not ours")
        mine = self.mine(now)
        if record.slot not in {each.slot for each in mine}:
            self._write([*mine, record], now)

    def publish(self, kind: int, body: bytes, now: float) -> bytes:
        """The signed record. The same thing said twice in a day is the same bytes.
        Raises :class:`Full`, or ``OSError`` when it cannot be written down."""
        if kind not in KINDS or not 0 < len(body) <= MAX_BODY:
            raise ValueError("not a publication")
        mine, net, day = self.mine(now), self._net(), today(now)
        ours = [each for each in mine
                if (each.net, each.kind, each.day) == (net, kind, day)]
        for each in ours:
            if each.body == body:
                return each.raw
        used = {each.place for each in ours}
        free = [place for place in range(PLACES) if place not in used]
        if not free or day < self._not_before:
            raise Full("this node has published all it may today")
        signed = _signed(net, self._identity.dsa_public_key, kind, day, free[0], body)
        signature = self._identity.sign_as(CONTEXT, H(L + b"publication" + signed))
        record = parse(signed + signature)
        self._write([*mine, record], now)
        return record.raw


__all__ = ["DAY", "KINDS", "MAX_RECORD", "PLACES", "PROGRAM", "Desk", "Full", "Program",
           "Publication", "Shelf", "contradict", "current", "parse", "program",
           "program_body", "today"]

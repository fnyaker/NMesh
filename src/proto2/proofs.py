"""Proofs that a node broke the rules, and whom they make us refuse.

A proof is made of what its subject signed, and of nothing else. So it names its
subject by itself, whoever carries it adds only transport, and no node's word about
another ever counts (``AGENTS.md``: hearsay is never authority).

Every node checks a proof alone and refuses the subject for ``V2_PROOF_SECONDS``
from the date **in the proof**: all of them stop at the same moment, and an old
proof cannot be brought back.

Nobody approves any of it, so the safeguard is here too: when the same fault takes a
quarter of our neighbours at once, that is a bug of ours and not a quarter of the
network turning bad (:meth:`Book.cuts`).

Pure: no socket, no clock, and nothing raises on what a peer sent but ``Refused``.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace

from .. import publication
from ..mesh.constants import (
    V2_CLOCK_TOLERANCE, V2_PROOF_BREAKER_SECONDS, V2_PROOF_BREAKER_SHARE,
    V2_PROOF_FRESH_SECONDS, V2_PROOF_SECONDS, V2_PROOFS, V2_PROOFS_WHOLE)
from .contract import CALLED, LABEL, TERMS_MOST, Breach, Terms, label_holds
from .documents import PROOF_MOST, SHORT_NAME
from .wire import (H, ID_LEN, KH_LEN, PUB, SIG, Later, Reader, Refused, lp, u8, u16,
                   u32, u64)

# What a proof is made of: a label on a breach, or two publications (`publication.py`)
# signed for one place.
CONTRACT, PLACE = 1, 2

_BREACH_MOST = 2 + PUB + 1 + 4 + TERMS_MOST + SIG + 2 + 4 + KH_LEN + LABEL
_PLACE_MOST = 2 + 2 * (4 + publication.MAX_RECORD)
assert max(_BREACH_MOST, _PLACE_MOST) <= PROOF_MOST
_NEWER = 86400          # seconds: a later fault is news once it adds a day
_SEEN = 1024            # proofs not to be checked twice


@dataclass(frozen=True)
class Fault:
    """What a proof says, once checked."""
    subject: bytes                      # KH
    net: bytes
    at: int                             # the date its subject signed
    what: tuple[int, int, int]          # proof kind, reason, message kind
    raw: bytes = field(repr=False)      # empty once nobody needs it any more

    @property
    def ends(self) -> int:
        return self.at + V2_PROOF_SECONDS

    @property
    def fresh_until(self) -> int:
        """Past it, it is not taken any more. A label is signed with a key that a
        quantum computer would forge; two publications are not."""
        return self.at + V2_PROOF_FRESH_SECONDS if self.what[0] == CONTRACT else self.ends


def prove_breach(terms: Terms, side: int, pub: bytes, signature: bytes,
                 breach: Breach) -> bytes:
    """The proof of a breach by that end. ``signature`` is its own, on the contract."""
    return b"".join((
        u8(1), u8(CONTRACT), pub, u8(side), lp(terms.raw), signature,
        u16(breach.kind), u32(breach.size), breach.digest, breach.label))


def prove_place(one: publication.Publication, other: publication.Publication) -> bytes:
    """The proof that its author signed two different things for one place."""
    first, second = sorted((one, other), key=lambda each: each.digest)
    return u8(1) + u8(PLACE) + lp(first.raw) + lp(second.raw)


def parse(data: bytes) -> Fault:
    """Check a proof whole. ``Later`` if it is of a kind this version does not know:
    not taken, and not held against who passed it on."""
    if len(data) > PROOF_MOST:
        raise Refused("a proof is too long")
    r = Reader(data)
    r.version()
    kind = r.u8()
    if kind == PLACE:
        return _parse_place(r, bytes(data))
    if kind != CONTRACT:
        raise (Later if kind > PLACE else Refused)("unknown kind of proof")
    pub, side = r.take(PUB), r.u8()
    if side > CALLED:
        raise Refused("not an end")
    terms = Terms.parse(r.lp(TERMS_MOST))
    signature = r.take(SIG)
    message, size, digest, label = r.u16(), r.u32(), r.take(KH_LEN), r.take(LABEL)
    r.end()
    # Cheapest first: what proves nothing costs no signature check.
    why = terms.breach(message, size)
    if why is None:
        raise Refused("the contract allows it")
    rule = terms.rule(message)
    if rule is not None and not rule.labelled:
        raise Refused("a kind that has no label")
    if not label_holds(terms, side, message, size, digest, label):
        raise Refused("a false label")
    if not terms.signed_by(side, pub, signature):
        raise Refused("a contract its subject did not sign")
    return Fault(terms.ends[side], terms.net, terms.starts,
                 (CONTRACT, why, message), bytes(data))


def _parse_place(r: Reader, raw: bytes) -> Fault:
    records = r.lp(publication.MAX_RECORD), r.lp(publication.MAX_RECORD)
    r.end()
    if records[0] == records[1]:
        raise Refused("one publication, shown twice")
    one, other = map(publication.parse, records)
    if one.digest >= other.digest or not publication.contradict(one, other):
        raise Refused("the two do not contradict each other")
    return Fault(one.author, one.net, one.day * publication.DAY,
                 (PLACE, one.kind, 0), raw)


class Book:
    """Whom proofs make us refuse, and until when."""

    def __init__(self, net: bytes, own: bytes) -> None:
        self._net, self._own = net, own
        self._faults: dict[bytes, Fault] = {}       # by subject, the latest
        self._lifts: dict[bytes, int] = {}
        self._seen: OrderedDict[bytes, None] = OrderedDict()

    def absorb(self, data: bytes, now: int, is_member) -> Fault | None:
        """Take one proof. The fault if it is **news**, to be passed on; None if it
        adds nothing. Raises ``Refused`` for a false one."""
        digest = H(data)
        if digest in self._seen:
            return None                 # every neighbour brings the same one
        fault = parse(data)
        if fault.net != self._net:
            raise Later("a proof about another network")
        if fault.at > now + V2_CLOCK_TOLERANCE:
            raise Later("dated ahead of our clock")
        if fault.subject != self._own and not is_member(fault.subject):
            return None                 # identities are free: a stranger's fill the book
        self._seen[digest] = None
        if len(self._seen) > _SEEN:
            self._seen.popitem(last=False)
        if now >= fault.fresh_until:
            return None
        if fault.at <= self._lifts.get(fault.subject, -1):
            return None
        held = self._faults.get(fault.subject)
        # One subject can sign breaches for ever. Each would go round the network.
        if held is not None and fault.at < held.at + _NEWER:
            return None
        self._faults[fault.subject] = fault
        self._make_room(now)
        if fault.subject not in self._faults:
            return None
        # Against ourselves too: the others refuse us by now, and our own person
        # has to be told why.
        return fault

    def _make_room(self, now: int) -> None:
        for kh in [kh for kh, fault in self._faults.items() if now >= fault.ends]:
            del self._faults[kh]
        while len(self._faults) > V2_PROOFS:
            del self._faults[min(self._faults, key=lambda kh: (self._faults[kh].at, kh))]
        whole = set(self._whole(now))
        for kh, fault in self._faults.items():
            if fault.raw and kh not in whole:
                self._faults[kh] = replace(fault, raw=b"")

    def lift(self, subject: bytes, at: int, now: int) -> bool:
        """Forgive every fault up to that date. The caller checked who signed it.
        Never one to come: that would be a licence."""
        if at > now + V2_CLOCK_TOLERANCE or at <= self._lifts.get(subject, -1):
            return False
        for kh in [kh for kh, date in self._lifts.items() if now >= date + V2_PROOF_SECONDS]:
            del self._lifts[kh]
        if subject not in self._lifts and len(self._lifts) >= V2_PROOFS:
            return False
        self._lifts[subject] = at
        held = self._faults.get(subject)
        if held is not None and held.at <= at:
            del self._faults[subject]
        return True

    def fault(self, subject: bytes, now: int) -> Fault | None:
        """What is proved against a node and still counts: its announcements are
        ignored, whatever :meth:`cuts` says."""
        held = self._faults.get(subject)
        return held if held is not None and now < held.ends else None

    def cut(self, now: int, neighbours) -> frozenset[bytes]:
        """The NodeIDs whose links and traffic to refuse.

        ``neighbours``: every node we had a link with lately, the refused ones
        included. When the same fault struck two of them or more, and a quarter,
        within a day of another, nobody is cut for that one. The day is counted
        between the faults and not back from now: otherwise they would all be cut
        a day later."""
        near = set(neighbours)
        struck: dict[tuple, list[int]] = {}
        for kh in near:
            fault = self.fault(kh, now)
            if fault is not None:
                struck.setdefault(fault.what, []).append(fault.at)
        out = set()
        for kh, fault in self._faults.items():
            if now >= fault.ends or kh == self._own:
                continue
            alike = sum(abs(at - fault.at) < V2_PROOF_BREAKER_SECONDS
                        for at in struck.get(fault.what, ()))
            if alike < 2 or alike * V2_PROOF_BREAKER_SHARE < len(near):
                out.add(kh[:ID_LEN])
        return frozenset(out)

    # -- passing them on, and keeping them ------------------------------------

    def _whole(self, now: int) -> list[bytes]:
        """Whose proof is still worth passing to who lacks it, the latest first."""
        live = [fault for fault in self._faults.values()
                if fault.raw and now < fault.fresh_until]
        live.sort(key=lambda fault: (-fault.at, fault.subject))
        return [fault.subject for fault in live[:V2_PROOFS_WHOLE]]

    def names(self, now: int) -> list[bytes]:
        """What to compare with a neighbour's. By subject and not by proof: thirty
        neighbours of one cheat hold thirty proofs, and one is enough."""
        return [subject[:SHORT_NAME] for subject in self._whole(now)]

    def missing_from(self, theirs, now: int) -> list[bytes]:
        return [self._faults[subject].raw for subject in self._whole(now)
                if subject[:SHORT_NAME] not in theirs]

    def dump(self) -> bytes:
        return b"".join((
            u8(1), self._net, u32(len(self._faults)),
            *(kh + u64(fault.at) + u8(fault.what[0]) + u8(fault.what[1])
              + u16(fault.what[2]) + lp(fault.raw) for kh, fault in self._faults.items()),
            u32(len(self._lifts)), *(kh + u64(at) for kh, at in self._lifts.items())))

    def load(self, data: bytes) -> None:
        """What :meth:`dump` wrote, of this network. Our own file: not checked again."""
        r = Reader(data)
        r.version()
        ours = r.take(KH_LEN) == self._net
        faults, lifts = {}, {}
        for _ in range(r.u32()):
            kh, at, what = r.take(KH_LEN), r.u64(), (r.u8(), r.u8(), r.u16())
            faults[kh] = Fault(kh, self._net, at, what, r.lp(PROOF_MOST))
        for _ in range(r.u32()):
            kh = r.take(KH_LEN)
            lifts[kh] = r.u64()
        r.end()
        if ours:
            self._faults, self._lifts = faults, lifts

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

from dataclasses import dataclass, field

from ..mesh.constants import (
    V2_CLOCK_TOLERANCE, V2_PROOF_BREAKER_SECONDS, V2_PROOF_BREAKER_SHARE,
    V2_PROOF_FRESH_SECONDS, V2_PROOF_SECONDS, V2_PROOFS, V2_PROOFS_WHOLE)
from .contract import CALLED, LABEL, TERMS_MOST, Breach, Terms, label_holds
from .wire import KH_LEN, PUB, SIG, Later, Reader, Refused, lp, u8, u16, u32

# What a proof is made of. 2 is kept for two announcements under one place.
CONTRACT = 1

PROOF_MOST = 2 + PUB + 1 + 4 + TERMS_MOST + SIG + 2 + 4 + KH_LEN + LABEL
_NEWER = 86400          # seconds: a later fault is news once it adds a day


@dataclass(frozen=True)
class Fault:
    """What a proof says, once checked."""
    subject: bytes                      # KH
    net: bytes
    at: int                             # the date its subject signed
    what: tuple[int, int, int]          # proof kind, reason, message kind
    raw: bytes = field(repr=False)

    @property
    def ends(self) -> int:
        return self.at + V2_PROOF_SECONDS


def prove_breach(terms: Terms, side: int, pub: bytes, signature: bytes,
                 breach: Breach) -> bytes:
    """The proof of a breach by that end. ``signature`` is its own, on the contract."""
    return b"".join((
        u8(1), u8(CONTRACT), pub, u8(side), lp(terms.raw), signature,
        u16(breach.kind), u32(breach.size), breach.digest, breach.label))


def parse(data: bytes) -> Fault:
    """Check a proof whole. ``Later`` if it is of a kind this version does not know:
    not taken, and not held against who passed it on."""
    if len(data) > PROOF_MOST:
        raise Refused("a proof is too long")
    r = Reader(data)
    r.version()
    kind = r.u8()
    if kind != CONTRACT:
        raise (Later if kind > CONTRACT else Refused)("unknown kind of proof")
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


class Book:
    """Whom proofs make us refuse, and until when."""

    def __init__(self, net: bytes, own: bytes) -> None:
        self._net, self._own = net, own
        self._faults: dict[bytes, Fault] = {}       # by subject, the latest
        self._lifts: dict[bytes, int] = {}

    def absorb(self, data: bytes, now: int, is_member) -> Fault | None:
        """Take one proof. The fault if it is **news**, to be passed on; None if it
        adds nothing. Raises ``Refused`` for a false one."""
        fault = parse(data)
        if fault.net != self._net:
            raise Later("a proof about another network")
        if fault.at > now + V2_CLOCK_TOLERANCE:
            raise Later("dated ahead of our clock")
        if now >= fault.at + V2_PROOF_FRESH_SECONDS:
            return None                 # its light key may have been forged since
        if fault.subject == self._own or not is_member(fault.subject):
            return None                 # identities are free: a stranger's fill the book
        if fault.at <= self._lifts.get(fault.subject, -1):
            return None
        held = self._faults.get(fault.subject)
        # One subject can sign breaches for ever. Each would go round the network.
        if held is not None and fault.at < held.at + _NEWER:
            return None
        self._faults[fault.subject] = fault
        self._make_room(now)
        return fault if fault.subject in self._faults else None

    def _make_room(self, now: int) -> None:
        for kh in [kh for kh, fault in self._faults.items() if now >= fault.ends]:
            del self._faults[kh]
        while len(self._faults) > V2_PROOFS:
            del self._faults[min(self._faults, key=lambda kh: (self._faults[kh].at, kh))]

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

    def cuts(self, subject: bytes, now: int, neighbours) -> bool:
        """Whether to refuse its links and its traffic.

        ``neighbours``: every node we had a link with lately, the refused ones
        included. When the same fault struck two of them or more, and a quarter,
        within a day of this one, none is cut for it. The day is counted between
        the faults and not back from now: otherwise they would all be cut a day
        later."""
        held = self.fault(subject, now)
        if held is None:
            return False
        near = set(neighbours)
        struck = 0
        for kh in near:
            other = self.fault(kh, now)
            struck += (other is not None and other.what == held.what
                       and abs(other.at - held.at) < V2_PROOF_BREAKER_SECONDS)
        return struck < 2 or struck * V2_PROOF_BREAKER_SHARE < len(near)

    def whole(self, now: int) -> list[bytes]:
        """The proofs still worth passing to who lacks them, the latest first."""
        live = [fault for fault in self._faults.values()
                if now < fault.at + V2_PROOF_FRESH_SECONDS]
        live.sort(key=lambda fault: (-fault.at, fault.subject))
        return [fault.raw for fault in live[:V2_PROOFS_WHOLE]]

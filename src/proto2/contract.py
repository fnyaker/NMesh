"""What two nodes agreed to say to each other, in a form a third one can check.

A sealed link proves to each end what the other sent, and proves it to nobody else:
both hold the key, so either could have written the frame it shows. Two things here
make a breach provable:

:class:`Terms`
    The contract: which kinds of message, how long each may be, how much each end
    accepts to receive, and one light key for each end, made for this contract alone. Each end signs it with its identity.

a *label*
    The light key's signature over the contract, the kind, the length and the hash
    of one control message. It is checked **before the message is read**, so a
    message without one never reaches a parser, and one that breaks the contract
    comes with its author's signature on the breach.

What a person writes is never labelled: the one they wrote to could show it to
anybody. Those kinds are listed with ``labelled=False``, and only their length is
held to the contract, between the two ends.

Pure: no socket, no clock. The light key is Ed25519, which a quantum computer would
forge; that is why a contract is short (``V2_CONTRACT_SECONDS``) and a proof made
from one has to be known soon after (:mod:`.proofs`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey)

from ..crypto import verify_signature
from ..mesh.constants import (
    V2_CLOCK_TOLERANCE, V2_CONTRACT_RULES, V2_CONTRACT_SECONDS)
from .wire import H, KH_LEN, L, SIG, Reader, Refused, key_hash, u8, u16, u32, u64

CALLER, CALLED = 0, 1                   # the two ends; index into `ends` and `keys`
LIGHT_KEY = 32
LABEL = 64                              # bytes a label adds to a message
CONTEXT = b"nmesh2 contract"

UNLISTED, TOO_LONG = 1, 2               # what a label can prove

_RULE = 2 + 4 + 1
_FIXED = 1 + KH_LEN * 3 + LIGHT_KEY * 2 + 8 + 8 + 8 * 2 + 2
TERMS_MOST = _FIXED + V2_CONTRACT_RULES * _RULE


class OutsideContract(Refused):
    """We were about to sign something the contract does not allow."""


@dataclass(frozen=True)
class Rule:
    kind: int                           # below 256 a packet type; above, anybody's own
    most: int                           # bytes
    labelled: bool = True


@dataclass(frozen=True)
class Terms:
    net: bytes
    ends: tuple[bytes, bytes]           # KH of the caller, of the called
    keys: tuple[bytes, bytes] = field(repr=False)       # their light keys
    starts: int
    until: int
    # The most each end accepts to receive, in bytes a second. Going over it is
    # dropped and proves nothing: a crowded path can deliver in one second what
    # was sent in ten.
    accepts: tuple[int, int]
    rules: tuple[Rule, ...]

    def __post_init__(self) -> None:
        if (len(self.net) != KH_LEN or len(self.ends) != 2 or len(self.keys) != 2
                or any(len(end) != KH_LEN for end in self.ends)
                or any(len(key) != LIGHT_KEY for key in self.keys)):
            raise Refused("not two ends of a network")
        if self.ends[0] == self.ends[1] or self.keys[0] == self.keys[1]:
            raise Refused("both ends are the same")
        if not 0 < self.until - self.starts <= V2_CONTRACT_SECONDS:
            raise Refused("a contract too long")
        if not 0 <= self.starts <= self.until < 1 << 64:
            raise Refused("not a date")
        if len(self.accepts) != 2 or not all(0 < n < 1 << 64 for n in self.accepts):
            raise Refused("not a rate")
        if not 0 < len(self.rules) <= V2_CONTRACT_RULES:
            raise Refused("too many or too few rules")
        kinds = [rule.kind for rule in self.rules]
        if any(a >= b for a, b in zip(kinds, kinds[1:])):
            raise Refused("the rules are not in order")
        if not all(0 <= rule.kind < 1 << 16 and 0 <= rule.most < 1 << 32
                   for rule in self.rules):
            raise Refused("not a rule")

    @classmethod
    def parse(cls, data: bytes) -> Terms:
        if len(data) > TERMS_MOST:
            raise Refused("a contract is too long")
        r = Reader(data)
        r.version()
        net = r.take(KH_LEN)
        ends = (r.take(KH_LEN), r.take(KH_LEN))
        keys = (r.take(LIGHT_KEY), r.take(LIGHT_KEY))
        starts, until = r.u64(), r.u64()
        accepts = (r.u64(), r.u64())
        rules = []
        for _ in range(r.u16()):
            kind, most, labelled = r.u16(), r.u32(), r.u8()
            if labelled > 1:
                raise Refused("unknown state")
            rules.append(Rule(kind, most, labelled == 1))
        r.end()
        return cls(net, ends, keys, starts, until, accepts, tuple(rules))

    @cached_property
    def raw(self) -> bytes:
        return b"".join((
            u8(1), self.net, *self.ends, *self.keys, u64(self.starts), u64(self.until),
            *map(u64, self.accepts), u16(len(self.rules)),
            *(u16(rule.kind) + u32(rule.most) + u8(rule.labelled) for rule in self.rules)))

    @cached_property
    def name(self) -> bytes:
        return H(self.raw)

    @cached_property
    def _by_kind(self) -> dict[int, Rule]:
        return {rule.kind: rule for rule in self.rules}

    def rule(self, kind: int) -> Rule | None:
        return self._by_kind.get(kind)

    def breach(self, kind: int, size: int) -> int | None:
        """What is wrong with a message of this kind and length: two comparisons,
        so that every node, whatever its version, answers the same."""
        rule = self.rule(kind)
        if rule is None:
            return UNLISTED
        return TOO_LONG if size > rule.most else None

    def current(self, now: int) -> bool:
        """Whether to sign it, or go on under it, now."""
        return self.starts - V2_CLOCK_TOLERANCE <= now < self.until

    # -- the identity's signature -------------------------------------------

    def sign(self, identity) -> bytes:
        if key_hash(identity.dsa_public_key) not in self.ends:
            raise Refused("this key is not an end of the contract")
        return identity.sign_as(CONTEXT, self.name)

    def signed_by(self, side: int, pub: bytes, signature: bytes) -> bool:
        return (len(signature) == SIG and key_hash(pub) == self.ends[side]
                and verify_signature(self.name, signature, pub, CONTEXT))


# -- labels -------------------------------------------------------------------

def _labelled(name: bytes, side: int, kind: int, size: int, digest: bytes) -> bytes:
    return L + b"label" + name + u8(side) + u16(kind) + u32(size) + digest


def label_holds(terms: Terms, side: int, kind: int, size: int, digest: bytes,
                label: bytes) -> bool:
    """Whether this end's light key signed that. A key that is not a point, or one
    chosen so that anybody can sign for it, is its owner's doing: the identity
    signed the contract that names it."""
    if len(label) != LABEL:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(terms.keys[side]).verify(
            label, _labelled(terms.name, side, kind, size, digest))
    except (InvalidSignature, ValueError):
        return False
    return True


def light_key() -> tuple[Ed25519PrivateKey, bytes]:
    """A key for one contract: never on disk, never used for another."""
    key = Ed25519PrivateKey.generate()
    return key, key.public_key().public_bytes_raw()


class Speaker:
    """Our end: labels what we send, and refuses to label a breach.

    That refusal is what keeps a bug of ours from becoming a proof against us."""

    __slots__ = ("terms", "side", "_key")

    def __init__(self, terms: Terms, side: int, key: Ed25519PrivateKey) -> None:
        if key.public_key().public_bytes_raw() != terms.keys[side]:
            raise Refused("not the key this contract names")
        self.terms, self.side, self._key = terms, side, key

    def label(self, kind: int, message: bytes) -> bytes:
        """What goes with the message: a label, or nothing if its kind has none."""
        if self.terms.breach(kind, len(message)) is not None:
            raise OutsideContract(f"kind {kind:#x}, {len(message)} bytes")
        if not self.terms.rule(kind).labelled:
            return b""
        return self._key.sign(_labelled(self.terms.name, self.side, kind,
                                        len(message), H(message)))


@dataclass(frozen=True)
class Breach:
    """One label on something the contract does not allow. The message itself is not
    kept: it may be an exploit, and a proof goes to everybody."""
    why: int
    kind: int
    size: int
    digest: bytes
    label: bytes


def hear(terms: Terms, side: int, kind: int, message: bytes, label: bytes) -> Breach | None:
    """Judge what the other end (``side``) sent, before anything reads it.

    None: it may be read. A :class:`Breach`: it must not be, and its author signed
    it. Raises ``Refused`` for what must not be read either and proves nothing."""
    why = terms.breach(kind, len(message))
    rule = terms.rule(kind)
    if rule is not None and not rule.labelled:
        if label:
            raise Refused("a label where there is none")
        if why is not None:
            raise Refused("longer than agreed")
        return None
    digest = H(message)
    if not label_holds(terms, side, kind, len(message), digest, label):
        raise Refused("no label, or a false one")
    return None if why is None else Breach(why, kind, len(message), digest, label)

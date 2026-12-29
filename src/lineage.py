"""
Who vouched for whom, where a root signed a member directly.

In version 1 a member's certificate is signed by the node that invited it, so a
chain grew by one certificate per generation of invitations. Earlier versions let
the root shorten it, by signing a member whose chain proved it belonged. Signing
directly loses one thing the long chain gave for free: revoking a member voided
every chain running through it, so everyone it had invited went with it. This is
what keeps that property: for each member it signed that way, the root remembers
the issuers the chain ran through, and a revocation of any of them is passed on
(``node._cascade_revocation``).

The shortening itself is gone: a version-2 membership is one document. What earlier
versions recorded is still read from ``node.certs`` and still used, and nothing else
adds to it.

A file read back is checked for shape like any other input. Bounded, and **full
refuses rather than evicts**: forgetting a lineage would silently make a member
unrevocable by its inviter.
"""
from __future__ import annotations

MAX_ENTRIES = 65_536          # members a root keeps the lineage of
MAX_ANCESTORS = 8             # issuers between a member and the root
_ID_LEN = 20


class Lineage:
    """``subject id -> the issuers its chain ran through``, nearest first."""

    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self._by_subject: dict[bytes, tuple[bytes, ...]] = {}
        self._max = max_entries

    def __len__(self) -> int:
        return len(self._by_subject)

    def record(self, subject: bytes, ancestors) -> bool:
        """Remember that ``subject``'s chain ran through ``ancestors``. False
        when refused: the book is full, or the input is not a lineage."""
        ancestors = tuple(ancestors)
        if (len(subject) != _ID_LEN or not ancestors
                or len(ancestors) > MAX_ANCESTORS
                or any(len(a) != _ID_LEN for a in ancestors)
                or subject in ancestors):
            return False
        if subject not in self._by_subject and len(self._by_subject) >= self._max:
            return False
        self._by_subject[subject] = ancestors
        return True

    def ancestors(self, subject: bytes) -> tuple[bytes, ...]:
        return self._by_subject.get(subject, ())

    def descendants(self, ancestor: bytes) -> list[bytes]:
        """Every member whose original chain ran through ``ancestor``. A scan:
        asked once per revocation, which is rare, and kept off every hot path."""
        return [subject for subject, chain in self._by_subject.items()
                if ancestor in chain]

    def vouched(self, issuer: bytes, subject: bytes) -> bool:
        """Did ``issuer`` stand above ``subject`` on a chain we recorded? Asked
        before a revocation is passed on: the signature says who speaks, not
        that they ever had a say about this member."""
        if issuer in self.ancestors(subject):
            return True
        return any(subject in chain and issuer in chain[chain.index(subject):]
                   for chain in self._by_subject.values())

    def forget(self, subject: bytes) -> None:
        self._by_subject.pop(subject, None)

    def items(self) -> list[tuple[bytes, tuple[bytes, ...]]]:
        return list(self._by_subject.items())

    def to_json(self) -> dict:
        return {subject.hex(): [a.hex() for a in chain]
                for subject, chain in self.items()}

    @classmethod
    def from_json(cls, data, max_entries: int = MAX_ENTRIES) -> 'Lineage':
        """Read back defensively: anything that is not a lineage is skipped."""
        book = cls(max_entries)
        if not isinstance(data, dict):
            return book
        for subject_hex, chain in data.items():
            if not isinstance(subject_hex, str) or not isinstance(chain, list):
                continue
            try:
                subject = bytes.fromhex(subject_hex)
                ancestors = [bytes.fromhex(a) for a in chain if isinstance(a, str)]
            except ValueError:
                continue
            if len(ancestors) == len(chain):
                book.record(subject, ancestors)
        return book

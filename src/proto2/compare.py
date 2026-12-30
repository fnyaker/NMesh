"""Two nodes finding out where their lists differ, without sending them (§4.5).

A list is cut into ``2 ** bits`` parts by the leading bits of its names, and a
``SUM`` carries one digest for each. Equal digests end it there. Otherwise the
names are sent, of the parts that differ and of no other.

Pure: names in, messages out. The names are the first eight bytes of a hash.
"""
from __future__ import annotations

import hashlib
import random
from functools import cached_property

from .documents import DIGEST, PARTS_BITS_MAX, SHORT_NAME, Have, Sum, in_part

_PER_PART = 32          # names a part holds, about: 256 bytes when one differs
# Names of one HAVE. A frame carries 60 000 bytes on every medium; the parts left
# out come the next time the lists are compared.
NAMES_MAX = 4096


class Names:
    """The names held of one kind, at one moment."""

    def __init__(self, kind: int, names) -> None:
        self.kind = kind
        self.names = tuple(sorted(set(names)))

    @cached_property
    def bits(self) -> int:
        """The cut that leaves a few names in each part."""
        bits = 0
        while bits < PARTS_BITS_MAX and len(self.names) > _PER_PART << bits:
            bits += 1
        return bits

    def parts(self, bits: int) -> list[list[bytes]]:
        out: list[list[bytes]] = [[] for _ in range(1 << bits)]
        for name in self.names:
            out[in_part(name, bits)].append(name)
        return out

    def sum(self, bits: int = 0) -> Sum:
        found = self._sums.get(bits)
        if found is None:
            found = self._sums[bits] = Sum(self.kind, tuple(
                hashlib.blake2b(b"".join(part), digest_size=DIGEST).digest()
                for part in self.parts(bits)))
        return found

    @cached_property
    def _sums(self) -> dict[int, Sum]:
        return {}

    def opening(self) -> Sum | Have:
        """What starts a comparison: whichever is the shorter."""
        if len(self.names) * SHORT_NAME <= DIGEST:
            return self.whole()
        return self.sum()

    def whole(self) -> Have:
        """Every name, up to what one message holds."""
        return self.have(self.bits, range(1 << self.bits))

    def have(self, bits: int, parts, *, answer: bool = False) -> Have:
        """Our names in these parts, as many whole parts as one message holds.
        Not always the same ones, or those that never agree would hide the rest."""
        cut, parts = self.parts(bits), list(parts)
        if sum(len(cut[part]) for part in parts) > NAMES_MAX:
            random.shuffle(parts)
        chosen, names = [], []
        for part in parts:
            if chosen and len(names) + len(cut[part]) > NAMES_MAX:
                continue
            chosen.append(part)
            names += cut[part]
        return Have(self.kind, tuple(sorted(names)[:NAMES_MAX]), bits,
                    frozenset(chosen), answer)

    def answer_sum(self, theirs: Sum) -> Sum | Have | None:
        """``None`` when the lists are the same. A finer cut when theirs is too
        coarse for our list: finer each time, so it ends."""
        bits = theirs.bits
        ours = self.sum(bits)
        if ours.digests == theirs.digests:
            return None
        if self.bits > bits:
            return self.sum(self.bits)
        return self.have(bits, [part for part, (a, b) in enumerate(
            zip(ours.digests, theirs.digests)) if a != b])

    def answer_have(self, theirs: Have) -> Have | None:
        """Our own names in the same parts, when they name something we lack: one
        comparison then repairs both lists. Never an answer to an answer."""
        if theirs.answer or set(theirs.names) <= set(self.names):
            return None
        return self.have(theirs.bits, theirs.parts, answer=True)


__all__ = ["NAMES_MAX", "Names"]

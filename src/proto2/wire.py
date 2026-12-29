"""What every part of protocol v2 is written with (§2 of the document)."""
from __future__ import annotations

import hashlib
import hmac
import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

L = b"nmesh2 "
PUB, SIG, EK, CT = 1952, 3309, 1184, 1088
KH_LEN, ID_LEN = 32, 20

_KYBER_Q = 3329


class Refused(Exception):
    """The input is not what the document allows. The text is for the log."""


class Later(Refused):
    """It says it is of a version or of a kind this one does not know: not
    taken, and not a lie of whoever sent it either."""


def H(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def u8(n: int) -> bytes:
    return struct.pack("!B", n)


def u16(n: int) -> bytes:
    return struct.pack("!H", n)


def u32(n: int) -> bytes:
    return struct.pack("!I", n)


def u64(n: int) -> bytes:
    return struct.pack("!Q", n)


def lp(data: bytes) -> bytes:
    return struct.pack("!I", len(data)) + data


def key_hash(pub: bytes) -> bytes:
    """``KH(pub)``: a key's full name."""
    return H(pub)


def node_id(pub: bytes) -> bytes:
    """``ID(pub)``: the 20-byte NodeID, as in v1."""
    return H(pub)[:ID_LEN]


def extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def expand(prk: bytes, info: bytes, n: int) -> bytes:
    out, block, i = b"", b"", 1
    while len(out) < n:
        block = hmac.new(prk, block + info + bytes((i,)), hashlib.sha256).digest()
        out, i = out + block, i + 1
    return out[:n]


def seal(key: bytes, nonce: bytes, aad: bytes, plain: bytes) -> bytes:
    return AESGCM(key).encrypt(nonce, plain, aad)


def unseal(key: bytes, nonce: bytes, aad: bytes, box: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(nonce, box, aad)
    except (InvalidTag, ValueError):
        raise Refused("the box does not open") from None


def same(a: bytes, b: bytes) -> bool:
    """Constant-time comparison, for anything derived from a secret."""
    return hmac.compare_digest(a, b)


def random(n: int) -> bytes:
    return os.urandom(n)


def check_kem_key(ek: bytes) -> None:
    """The FIPS 203 modulus check: 768 pairs of 12-bit coefficients below q."""
    if len(ek) != EK:
        raise Refused("not an ML-KEM-768 key")
    for i in range(0, EK - 32, 3):
        b0, b1, b2 = ek[i], ek[i + 1], ek[i + 2]
        if (b0 | (b1 & 15) << 8) >= _KYBER_Q or (b1 >> 4 | b2 << 4) >= _KYBER_Q:
            raise Refused("not an ML-KEM-768 key")


class Reader:
    """Reads one message and refuses what the document does not allow.

    Always finish with :meth:`end`: trailing bytes are a refusal, not a detail."""

    __slots__ = ("_data", "_at")

    def __init__(self, data: bytes) -> None:
        self._data, self._at = data, 0

    def take(self, n: int) -> bytes:
        end = self._at + n
        if n < 0 or end > len(self._data):
            raise Refused("cut short")
        out = self._data[self._at:end]
        self._at = end
        return out

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "big")

    def u32(self) -> int:
        return int.from_bytes(self.take(4), "big")

    def u64(self) -> int:
        return int.from_bytes(self.take(8), "big")

    def lp(self, most: int | None = None) -> bytes:
        n = self.u32()
        if most is not None and n > most:
            raise Refused("a field is too long")
        return self.take(n)

    def text(self, n: int) -> str:
        try:
            return self.take(n).decode("utf-8")
        except UnicodeDecodeError:
            raise Refused("not UTF-8") from None

    def version(self, expected: int = 1) -> None:
        said = self.u8()
        if said != expected:
            raise (Later if said > expected else Refused)("unknown version")

    @property
    def at(self) -> int:
        """How far the reading has gone, to slice what was read."""
        return self._at

    def left(self) -> int:
        return len(self._data) - self._at

    def end(self) -> None:
        if self._at != len(self._data):
            raise Refused("trailing bytes")

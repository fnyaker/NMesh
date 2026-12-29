"""CPace, draft-irtf-cfrg-cpace-21, G_X25519 with SHA-512 (§8.5).

Both ends prove they hold the same ``K_inv`` and learn nothing else: a wrong
guess costs one exchange and tells one guess wrong."""
from __future__ import annotations

import hashlib

from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey)

from . import wire

CI = b"nmesh2-join"
_DSI, _DSI_ISK = b"CPace255", b"CPace255_ISK"
_P = 2 ** 255 - 19
_A = 486662
_BLOCK = 128                      # SHA-512 input block, for the zero padding


def sid(c: bytes, client_random: bytes) -> bytes:
    """Fresh on both sides: ``c`` from the server, the rest from the client."""
    return wire.H(wire.L + b"pake sid" + c + client_random)[:16]


def start(prs: bytes, sid: bytes) -> tuple[bytes, bytes]:
    """``(scalar, public_Y)``. The scalar serves one exchange, never two."""
    return _start_with(wire.random(32), prs, sid)


def finish(sid: bytes, scalar: bytes, their_y: bytes,
           ya_pub: bytes, yb_pub: bytes) -> bytes:
    """The 64-byte ``isk``. ``ya_pub`` is the client's, whichever end we are."""
    k = _x25519(scalar, their_y)
    return hashlib.sha512(b"".join(map(_lv, (
        _DSI_ISK, sid, k, ya_pub, b"", yb_pub, b"")))).digest()


def _start_with(scalar: bytes, prs: bytes, sid: bytes,
                ci: bytes = CI) -> tuple[bytes, bytes]:
    return scalar, _x25519(scalar, _generator(prs, ci, sid))


def _x25519(scalar: bytes, point: bytes) -> bytes:
    try:
        return X25519PrivateKey.from_private_bytes(scalar).exchange(
            X25519PublicKey.from_public_bytes(point))
    except ValueError:            # wrong size, or the all-zero result
        raise wire.Refused("not a usable CPace share") from None


def _lv(data: bytes) -> bytes:
    """The draft's ``prepend_len``: LEB128 length, then the bytes."""
    n, head = len(data), bytearray()
    while n > 127:
        head.append(n & 127 | 128)
        n >>= 7
    head.append(n)
    return bytes(head) + data


def _generator(prs: bytes, ci: bytes, sid: bytes) -> bytes:
    pad = max(0, _BLOCK - 1 - len(_lv(prs)) - len(_lv(_DSI)))
    text = b"".join(map(_lv, (_DSI, prs, bytes(pad), ci, sid)))
    r = int.from_bytes(hashlib.sha512(text).digest()[:32], "little")
    return _elligator2((r & (1 << 255) - 1) % _P).to_bytes(32, "little")


def _elligator2(r: int) -> int:
    v = -_A * pow(1 + 2 * r * r, -1, _P) % _P
    square = pow(v * (v * v + _A * v + 1), (_P - 1) // 2, _P)
    return (-v - _A) % _P if square == _P - 1 else v

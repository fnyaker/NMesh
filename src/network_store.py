"""What a node must remember of its network, in one sealed file (protocol v2).

The signed documents are public. The invitations are not: ``K_inv`` lets anybody
in for as long as an invitation lives, so the whole goes under the same key as
the session store (:mod:`src.session_store`), at the identity file's own trust
boundary. No session key is ever written here.
"""
from __future__ import annotations

import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .proto2.wire import Reader, lp, u8
from .state_file import StateFile

_INFO = b"nmesh-network-store-v1"
_NONCE = 12
# Every table of the registry full is 58 MiB (`tests/test_v2_network.py` counts
# it): below that, a network within its bounds would stop being written.
MAX_FILE = 80 * 1024 * 1024
#: The registry, the invitations we host, those we made, the NodeIDs we had a
#: session with, and the node's own notes about them (JSON).
PARTS = ("registry", "hosted", "issued", "known", "notes")


class NetworkStore:
    def __init__(self, path: str, identity) -> None:
        self._file = StateFile(path, MAX_FILE)
        self._key = identity.derive_secret(_INFO, 32)

    def save(self, parts: dict[str, bytes]) -> None:
        nonce = os.urandom(_NONCE)
        body = u8(1) + b"".join(lp(parts.get(name, b"")) for name in PARTS)
        self._file.write(nonce + AESGCM(self._key).encrypt(nonce, body, _INFO))

    def load(self) -> dict[str, bytes]:
        """Empty when there is nothing usable. A damaged file is kept aside."""
        try:
            blob = self._file.read()
        except OSError:
            return {}
        if blob is None:
            return {}
        try:
            body = AESGCM(self._key).decrypt(blob[:_NONCE], blob[_NONCE:], _INFO)
            r = Reader(body)
            r.version()
            parts = {name: r.lp() for name in PARTS}
            r.end()
        except Exception:                       # noqa: BLE001 — any damage
            self._file.set_aside("truncated, altered, or of another identity")
            return {}
        return parts

    def set_aside(self, why: str) -> None:
        self._file.set_aside(why)




"""
Opt-in persistence of E2E session state, encrypted at rest.

Delay-tolerant delivery and node restarts need session state to survive on disk:
the established E2E keys, any handshake still in flight (so a reply that comes
back days later still completes), and data queued for a peer not yet reachable.

Security (see AGENTS.md): keys in RAM is the default; this is only active when a
``session_store_path`` is given. The blob is encrypted with AES-256-GCM under a
key derived from the node's long-term identity, so its confidentiality sits at
the *same* trust boundary as the identity file already on disk — no new secret
is exposed to the medium. Persisting session keys does trade away some forward
secrecy (disk + identity ⇒ past traffic), which is inherent to resuming sessions
across restarts; that is why it is opt-in.

:class:`PseudoStore` sits beside it and keeps the *names* this node has learned.
Separate on purpose, and not because the bytes are different: the session blob is
rewritten every couple of seconds while data flows, and a book of ~5 kB claims
folded into it would put a megabyte through ``fsync`` on the hot path. Names
change once in a blue moon, so they get their own file and their own cadence.

The load path treats the file as hostile: any corruption, truncation, tamper
(GCM auth failure), or malformed field yields an empty state and a fresh start,
never a crash. A damaged file is moved aside, not destroyed, and a file that
could not be read is not written over (:mod:`src.state_file`).
"""
from __future__ import annotations

import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .node_id import NodeID
from .crypto import SessionKey
from .state_file import StateFile

_INFO = b"nmesh-session-store-v1"
_NAMES_INFO = b"nmesh-pseudo-store-v1"
_NONCE_LEN = 12
_TAG_LEN = 16
_MAX_FILE = 16 * 1024 * 1024   # 16 MiB ceiling on the on-disk blob
# Claims are ~5.3 kB each (an ML-DSA-65 public key and signature). This many is
# a neighbourhood's worth of names and a file of about 1.5 MiB, which is what a
# cache of display names is worth spending.
MAX_STORED_CLAIMS = 256
_MAX_NAMES_FILE = 4 * 1024 * 1024


class SessionState:
    """Plain container for the persisted pieces of E2E + routing state."""

    __slots__ = ("e2e_sessions", "pending_kem", "pending_nonce", "pending_data",
                 "routing")

    def __init__(self) -> None:
        self.e2e_sessions: dict[NodeID, SessionKey] = {}
        self.pending_kem: dict[NodeID, bytes] = {}
        self.pending_nonce: dict[NodeID, bytes] = {}
        self.pending_data: dict[NodeID, list[bytes]] = {}
        self.routing: list[dict] = []


class SessionStore:
    def __init__(self, path: str, identity) -> None:
        self._file = StateFile(path, _MAX_FILE)
        self._key = identity.derive_secret(_INFO, 32)

    # -- save -------------------------------------------------------------

    def save(self, e2e_sessions, pending_kem, pending_nonce, pending_data,
             routing=None) -> None:
        """Write everything, or the newest part of it that can be read back.

        Runs on a writer thread while the tables it is handed keep changing:
        each is copied in one step first, never walked."""
        e2e_sessions = list(e2e_sessions.items())
        pending_kem = list(pending_kem.items())
        pending_nonce = list(pending_nonce.items())
        pending_data = [(n, list(lst)) for n, lst in list(pending_data.items())]
        doc = {
            "e2e_sessions": {n.raw.hex(): s.key_bytes.hex()
                             for n, s in e2e_sessions},
            "pending_kem": {n.raw.hex(): v.hex() for n, v in pending_kem},
            "pending_nonce": {n.raw.hex(): v.hex() for n, v in pending_nonce},
            "pending_data": {n.raw.hex(): [p.hex() for p in lst]
                             for n, lst in pending_data},
            "routing": list(routing or []),
        }
        blob = _seal(self._key, doc)
        if len(blob) > _MAX_FILE:
            blob = _seal(self._key, _fit(doc, _MAX_FILE - _NONCE_LEN - _TAG_LEN))
        self._file.write(blob)

    # -- load -------------------------------------------------------------

    def load(self) -> SessionState:
        state = SessionState()
        doc = _read_sealed(self._file, self._key)
        if doc is None:
            return state
        _load_map(doc.get("e2e_sessions"), state.e2e_sessions, _as_session)
        _load_map(doc.get("pending_kem"), state.pending_kem, _as_bytes)
        _load_map(doc.get("pending_nonce"), state.pending_nonce, _as_bytes)
        _load_map(doc.get("pending_data"), state.pending_data, _as_byte_list)
        routing = doc.get("routing")
        if isinstance(routing, list):
            state.routing = [r for r in routing if isinstance(r, dict)]
        return state


class PseudoStore:
    """The names this node has learned, kept across a restart.

    Only raw claims are stored — never the name as text. A claim carries its own
    public key and signature, so what comes back off disk is re-verified exactly
    like a claim arriving from a stranger (:func:`src.pseudo_dir.parse_claim`),
    and a tampered file buys an attacker nothing but an empty cache. That is why
    a *name* is safe to keep on disk at all: it is not believed, it is checked.
    """

    def __init__(self, path: str, identity) -> None:
        self._file = StateFile(path, _MAX_NAMES_FILE)
        self._key = identity.derive_secret(_NAMES_INFO, 32)

    def save(self, claims) -> None:
        """``claims`` is an iterable of raw claim bytes, most valuable last (the
        book hands them over least-recently-touched first). The tail is what
        survives the cap, so the names most recently in use are the ones kept."""
        kept = [bytes(c).hex() for c in list(claims)[-MAX_STORED_CLAIMS:]]
        self._file.write(_seal(self._key, {"claims": kept}))

    def load(self) -> list[bytes]:
        doc = _read_sealed(self._file, self._key)
        if doc is None:
            return []
        raw = doc.get("claims")
        if not isinstance(raw, list):
            return []
        out: list[bytes] = []
        for item in raw[:MAX_STORED_CLAIMS]:
            decoded = _as_bytes(item)
            if decoded:
                out.append(decoded)
        return out


# ---------------------------------------------------------------------------
# Sealed files — one encrypt/decrypt idiom for both stores above.
# ---------------------------------------------------------------------------

def _seal(key: bytes, doc: dict) -> bytes:
    nonce = os.urandom(_NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, json.dumps(doc).encode("utf-8"), None)


def _read_sealed(file: StateFile, key: bytes) -> dict | None:
    """The document, or ``None`` when there is none to use. Never raises: a
    damaged file is moved aside and means "start fresh"; one that cannot be
    read means the same for this run, and is then not written over."""
    try:
        blob = file.read()
    except OSError:
        return None
    if blob is None:
        return None
    try:
        plaintext = AESGCM(key).decrypt(blob[:_NONCE_LEN], blob[_NONCE_LEN:], None)
        doc = json.loads(plaintext.decode("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("not a sealed document")
    except Exception:
        file.set_aside("truncated, altered, or written under another identity")
        return None
    return doc


def _json_size(value) -> int:
    """Bytes ``value`` takes inside the document, separator included."""
    return len(json.dumps(value)) + 2


def _newest(entries, room: int, size) -> tuple[list, int]:
    """The tail of ``entries`` that fits in ``room``, and the room left."""
    kept: list = []
    for entry in reversed(entries):
        cost = size(entry)
        if cost > room:
            break
        room -= cost
        kept.append(entry)
    kept.reverse()
    return kept, room


def _fit(doc: dict, room: int) -> dict:
    """``doc`` cut to ``room`` bytes, oldest first and what matters least
    first: queued data, then peers, then handshakes, then the sessions."""
    out = {name: type(value)() for name, value in doc.items()}
    room -= _json_size(out)
    for name in ("e2e_sessions", "pending_nonce", "pending_kem"):
        kept, room = _newest(list(doc[name].items()), room,
                             lambda item: _json_size(item[0]) + _json_size(item[1]))
        out[name] = dict(kept)
    out["routing"], room = _newest(doc["routing"], room, _json_size)
    queued = []
    for node, packets in reversed(doc["pending_data"].items()):
        head = _json_size(node) + _json_size([])
        kept, left = _newest(packets, room - head, _json_size)
        if kept:
            room = left
            queued.append((node, kept))
        if len(kept) < len(packets):
            break
    out["pending_data"] = dict(reversed(queued))
    return out


# ---------------------------------------------------------------------------
# Defensive field decoders — any bad value drops just that entry.
# ---------------------------------------------------------------------------

def _node_id(hex_str: str) -> NodeID | None:
    try:
        raw = bytes.fromhex(hex_str)
    except (ValueError, TypeError):
        return None
    return NodeID(raw) if len(raw) == 20 else None


def _as_session(value):
    if not isinstance(value, str):
        return None
    try:
        return SessionKey.from_key(bytes.fromhex(value))
    except (ValueError, TypeError):
        return None


def _as_bytes(value):
    if not isinstance(value, str):
        return None
    try:
        return bytes.fromhex(value)
    except (ValueError, TypeError):
        return None


def _as_byte_list(value):
    if not isinstance(value, list):
        return None
    out: list[bytes] = []
    for item in value:
        b = _as_bytes(item)
        if b is not None:
            out.append(b)
    return out


def _load_map(raw, target: dict, decode) -> None:
    if not isinstance(raw, dict):
        return
    for k, v in raw.items():
        node = _node_id(k)
        if node is None:
            continue
        decoded = decode(v)
        if decoded is not None:
            target[node] = decoded

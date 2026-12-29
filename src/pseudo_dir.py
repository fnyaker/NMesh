"""
The pseudo directory — who is called what, network-wide.

A pseudo is chosen by whoever runs the node, so it cannot be trusted the way an
id can. What makes it usable anyway is that it never travels bare: it travels as
a **claim**, signed by the very identity it names.

    claim = version ‖ ts ‖ pubkey ‖ pseudo ‖ ML-DSA signature
    signed over  DOMAIN ‖ node_id ‖ ts ‖ pseudo

Three properties fall out of that shape, and together they are the whole
security argument:

  - the **node id is derived from the pubkey inside the claim**
    (:meth:`NodeID.from_public_key`), and the signature is checked under that
    same pubkey — so a claim can only ever bind a pseudo to the *claimant's own*
    id. Nobody can file "alice" against a victim's id, which is what makes it
    safe to accept claims from strangers and re-serve them.
  - the **pseudo must already be canonical** (:mod:`src.pseudo`). The sender
    does not get to send a name we then tidy up: a receiver re-derives the form
    and refuses anything else, because the difference between what was sent and
    what renders is precisely where impersonation lives.
  - the **timestamp only moves forward** for a given id, so an old claim
    replayed by a relay cannot roll somebody's name back to one they abandoned.

Pseudos are **not unique** and are **not identities**: several nodes may claim
"alice", and a lookup returns them all with their ids. The caller — a human
reading the console, or an app — picks; the id is what it then talks to.

:class:`PseudoBook` holds what we have learned. It is bounded twice over, in
entries and in bytes, because claims are large (an ML-DSA-65 pubkey and
signature are ~5.3 kB together) and arrive from anyone: without a byte budget a
flood of signed claims is a memory-exhaustion vector, which is the same bug as
an unbounded queue. Whose claims go when it is full is decided in
:class:`src.dht.SignedBook`: identities are free, so a flood of them pushes out
itself before anybody the node knows.
"""
from __future__ import annotations

import hashlib
import struct
import time

from . import equivocation
from .dht import SignedBook
from .node_id import NodeID
from .pseudo import (MAX_PSEUDO, fold, from_a_later_unicode, is_canonical, key_terms,
                     rank_folded)

_DOMAIN = b"nmesh-pseudo-v2"
KEY_LEN = 20
CLAIM_VERSION = 2

# claim = version(B) ‖ ts(Q) ‖ pubkey_len(H) ‖ pseudo_len(H) ‖ sig_len(H)
#         ‖ pubkey ‖ pseudo ‖ sig
_HDR = struct.Struct("!BQHHH")
_MAX_PSEUDO_BYTES = MAX_PSEUDO * 4   # 50 characters, worst case in UTF-8
_MAX_PUBKEY = 4096                   # ML-DSA-65 public key ~1952 B — generous ceiling
_MAX_SIG = 5000                      # ML-DSA-65 signature ~3309 B
MAX_CLAIM = _HDR.size + _MAX_PUBKEY + _MAX_PSEUDO_BYTES + _MAX_SIG

_MAX_NODES = 1024              # distinct nodes we remember a pseudo for
_MAX_BOOK_BYTES = 4 * 1024 * 1024
# Claims one DIR_FOUND answers with: they are large, and it must fit one packet.
_MAX_PER_KEY = 8


class PseudoDirError(Exception):
    pass


def _term_key(term: str) -> bytes:
    h = hashlib.sha256()
    h.update(_DOMAIN)
    h.update(b":")
    h.update(term.encode("utf-8"))
    return h.digest()[:KEY_LEN]


def dir_key(pseudo: str) -> bytes:
    """The directory key a lookup can compute from the pseudo alone. Derived
    from the *folded* pseudo, so ``José`` and ``jose`` land on the same key.

    This is the **query** side: whatever was typed, folded, hashed once."""
    return _term_key(fold(pseudo))


def dir_keys(pseudo: str) -> list[bytes]:
    """Every key a claim is filed under — the **publishing** side.

    The whole folded name and each word's prefixes (:func:`src.pseudo.key_terms`),
    so a lookup for ``ali`` lands on a key ``Alice Ada`` was stored under. A
    reader derives these from the pseudo *inside the signed claim*, never from
    anything the sender says, so nobody can file themselves under a name they
    did not claim — the same argument that makes the exact key safe."""
    return [_term_key(term) for term in key_terms(pseudo)]


def _signing_input(node_id: bytes, pseudo: str, ts: int) -> bytes:
    return _DOMAIN + node_id + struct.pack("!Q", ts) + pseudo.encode("utf-8")


def build_claim(pseudo: str, pubkey: bytes, sign, ts: int | None = None) -> bytes:
    """Sign a claim that ``pseudo`` names this node. ``sign(msg) -> signature``
    uses the node's ML-DSA identity, of which ``pubkey`` is the public half.

    The pseudo is checked here too: signing a name we would refuse on receipt
    would only produce a claim the whole network drops."""
    if not is_canonical(pseudo):
        raise PseudoDirError("pseudo is not in canonical form")
    ts = int(ts if ts is not None else time.time())
    if ts < 0 or ts > 0xFFFFFFFFFFFFFFFF:
        raise PseudoDirError("bad timestamp")
    node_id = NodeID.from_public_key(pubkey).raw
    encoded = pseudo.encode("utf-8")
    sig = sign(_signing_input(node_id, pseudo, ts))
    if len(pubkey) > _MAX_PUBKEY or len(sig) > _MAX_SIG:
        raise PseudoDirError("claim field too large")
    return (_HDR.pack(CLAIM_VERSION, ts, len(pubkey), len(encoded), len(sig))
            + pubkey + encoded + sig)


def parse_claim(data: bytes, verify) -> dict | None:
    """Parse and cryptographically verify a claim. ``verify(msg, sig, pubkey)``.

    Returns ``{node_id, pubkey, pseudo, ts, key, keys}`` (``node_id`` and the
    keys as bytes; ``keys`` is every term the claim is filed under, ``key`` the
    exact one), or ``None`` for anything malformed, oversized, non-canonical or
    badly signed. Never raises on hostile input: this is the gate, and a gate
    that can throw is a gate that can be used to kill a receive loop."""
    if not isinstance(data, (bytes, bytearray)) or not (_HDR.size <= len(data) <= MAX_CLAIM):
        return None
    data = bytes(data)
    version, ts, pk_len, ps_len, sig_len = _HDR.unpack_from(data, 0)
    if version != CLAIM_VERSION:
        return None
    if pk_len > _MAX_PUBKEY or ps_len > _MAX_PSEUDO_BYTES or sig_len > _MAX_SIG:
        return None
    off = _HDR.size
    if len(data) != off + pk_len + ps_len + sig_len:
        return None
    pubkey = data[off:off + pk_len]
    pseudo_bytes = data[off + pk_len:off + pk_len + ps_len]
    sig = data[off + pk_len + ps_len:]
    try:
        pseudo = pseudo_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # Before spending an ML-DSA verification on it: a name that is not in the
    # canonical form is refused outright, however well it is signed.
    if not is_canonical(pseudo):
        return None
    try:
        node_id = NodeID.from_public_key(pubkey).raw
        if not verify(_signing_input(node_id, pseudo, ts), sig, pubkey):
            return None
    except Exception:
        return None
    return {"node_id": node_id, "pubkey": pubkey, "pseudo": pseudo, "ts": ts,
            "key": dir_key(pseudo), "keys": dir_keys(pseudo)}


def is_later(data: bytes) -> bool:
    """Refused only for being newer than this node: another version of the
    record, or a name in a character its Unicode tables do not know. Whoever
    passed it on may have verified it."""
    try:
        version, _ts, pk_len, ps_len, _sig_len = _HDR.unpack_from(data, 0)
        start = _HDR.size + pk_len
        return version > CLAIM_VERSION or from_a_later_unicode(
            bytes(data[start:start + ps_len]).decode("utf-8"))
    except (struct.error, ValueError):
        return False


# Wire encoding of a claim list in a DIR_FOUND reply: length-prefixed claims,
# capped to a byte budget so the reply always fits one packet payload.
_CLAIM_LEN = struct.Struct("!H")
_FOUND_BUDGET = 56 * 1024


def encode_claims(claims: list[bytes]) -> bytes:
    out = bytearray()
    for c in claims:
        if len(c) > MAX_CLAIM:
            continue
        if len(out) + _CLAIM_LEN.size + len(c) > _FOUND_BUDGET:
            continue          # a smaller one may still fit
        out += _CLAIM_LEN.pack(len(c)) + c
    return bytes(out)


def decode_claims(blob: bytes) -> list[bytes]:
    out: list[bytes] = []
    off = 0
    n = len(blob)
    while off + _CLAIM_LEN.size <= n and len(out) < _MAX_PER_KEY:
        (ln,) = _CLAIM_LEN.unpack_from(blob, off)
        off += _CLAIM_LEN.size
        if ln == 0 or ln > MAX_CLAIM or off + ln > n:
            break
        out.append(blob[off:off + ln])
        off += ln
    return out


class PseudoBook(SignedBook):
    """Every pseudo we have learned, one entry per node id.

    Answers two questions from one set of entries: "what is this node called?"
    by node id, and "who is called this?" by directory key — the exact name
    **and** each of its prefixes (:func:`dir_keys`), which is what lets a
    ``DIR_FIND`` answer a partial name. Who is kept, and who is answered with,
    is :class:`~src.dht.SignedBook`'s."""

    def __init__(self, max_nodes: int = _MAX_NODES,
                 max_bytes: int = _MAX_BOOK_BYTES,
                 max_per_key: int = _MAX_PER_KEY, **options) -> None:
        super().__init__(max_nodes, max_bytes, max_per_key,
                         max_record=MAX_CLAIM,
                         proof_kind=equivocation.KIND_PSEUDO, **options)

    def offer(self, claim: dict, raw: bytes, source: bytes | None = None, *,
              asked: bool = False) -> bool:
        """Take an already-verified claim (from :func:`parse_claim`).

        ``source`` is the node whose link (or answer) brought it; ``asked`` says
        this node went looking for it. Returns True only when it **changed our
        view** — new node, or a strictly newer timestamp for one we knew."""
        # `folded` is computed here, once, because `search` runs `rank` over
        # every entry and `rank` folds both sides — NFC, casefold, NFD, filter,
        # NFC — so a console field searching as somebody types was ~2 000
        # Unicode normalisations a keystroke.
        return self._file(
            {"id": claim["node_id"], "node_id": claim["node_id"],
             "ts": claim["ts"], "pseudo": claim["pseudo"], "key": claim["key"],
             "keys": list(claim.get("keys") or [claim["key"]]),
             "raw": bytes(raw), "folded": fold(claim["pseudo"])},
            lambda held, new: held["pseudo"] != new["pseudo"], source, asked)

    def forget(self, node_id: bytes) -> None:
        """Drop what this node is called. The proof that it contradicted itself
        stays: it is about the key, not about the name we happened to hold, and
        a node able to make us forget it by renaming twice more could clear its
        own record."""
        self._forget(node_id)

    def _tier(self, key: bytes, entry: dict):
        # The whole name before a prefix: a hash that is this name's own.
        return (self._rank(entry), entry["key"] == key)

    # -- reading ----------------------------------------------------------

    def pseudo_of(self, node_id: bytes):
        entry = self._entries.get(bytes(node_id))
        return entry["pseudo"] if entry is not None else None

    def ts_of(self, node_id: bytes):
        entry = self._entries.get(bytes(node_id))
        return entry["ts"] if entry is not None else None

    def recent(self, limit: int) -> list[bytes]:
        """The claims worth telling first: whom the node knows, then the most
        recently heard — what a peer joining now is told before gossip fills in
        the rest."""
        claims = self.claims()
        claims.reverse()
        return claims[:max(0, int(limit))]

    def claim_of(self, node_id: bytes):
        entry = self._entries.get(bytes(node_id))
        return entry["raw"] if entry is not None else None

    def claims(self) -> list[bytes]:
        """Every claim we hold, the most valuable last: strangers before whom
        the node knows, then in the order they were last heard. A store that
        keeps only the end of it keeps the right ones."""
        return [entry["raw"] for entry in self._ranked()]

    def search(self, query: str, limit: int = 20) -> list[dict]:
        """Nodes whose pseudo matches ``query``, whole or partial, best first.

        Ranked by how the match was found (exact, then prefix, then a word
        inside the pseudo, then anywhere), then by whether the node knows them,
        then by the shortest pseudo — the closest thing to what was typed."""
        folded_query = fold(query)
        if not folded_query:
            return []
        hits = []
        matched = {}
        for entry in self._entries.values():
            score = rank_folded(folded_query, entry["folded"])
            if score is None:
                continue
            matched[entry["id"]] = score
            hits.append((score, (len(entry["pseudo"]), entry["pseudo"]), entry))
        return [{"id": entry["id"].hex(), "pseudo": entry["pseudo"],
                 "ts": entry["ts"], "match": matched[entry["id"]]}
                for entry in self._best(hits, limit)]

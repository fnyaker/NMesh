"""
The package directory — what a node holds, findable by name, by node, by release.

A node's own code and a third-party app are the same problem twice: somebody
signed some bytes, and somebody else has to find them, judge them and install
them. This module is the *finding* half.

One statement, and only one
---------------------------
A node says exactly one thing here, about itself::

    "I hold release R, and I serve it."

    record = version ‖ kind ‖ flags ‖ ts ‖ node_pub ‖ name ‖ pkg_version
             ‖ notes ‖ release_key ‖ src ‖ node_sig
             [‖ signer_pub ‖ signer_sig]     when FLAG_PUBLISHED is set

Everything else follows from that sentence. **Recommending is holding**: a node
files a record only for a release whose bytes it actually has, so the set of
records under a release is the set of machines that can serve it. There is no
separate "who has this" mechanism, and no node to fall back on when nobody does.

The record is **self-authenticating**, so it is safe to accept from a stranger,
cache and re-serve:

  - the **node id is derived from the pubkey inside the record**, and the
    signature is checked under that same key — so a record can only ever say
    what its own author holds. Nobody can file a package against somebody
    else's identity, which is what makes a directory of strangers usable.
  - the **name is canonical** (:mod:`src.pseudo`, the same form a pseudo takes)
    and the keys it is filed under are **derived from it**, never declared.
  - the **timestamp only moves forward** per (node, kind, name), so a relay
    replaying an old record cannot walk anybody back to a stale version.

Publishing is holding, plus a proof
-----------------------------------
There is no separate kind of record for "I published this". A publication is a
node holding a release *and* being able to prove it holds the key that signed
the descriptor — ``FLAG_PUBLISHED``, carrying a second signature by that key::

    node   signs   DOMAIN ‖ ":hold:" ‖ node_id ‖ kind ‖ flags ‖ ts ‖ name
                   ‖ version ‖ notes ‖ release_key ‖ src
    signer signs   DOMAIN ‖ ":sign:" ‖ node_id ‖ signer_id ‖ release_key

The second statement names **the node**, which is what makes it non-transferable:
lifting somebody else's proof onto your own record produces a signature over a
node id that is not yours, and it fails. A record whose flag is set and whose
proof does not verify is **refused entirely** — a claim that comes with its own
broken evidence is not a weaker claim, it is a malformed one.

This is deliberately the only place a package and a node are joined. A release
is bytes and a signature; who *serves* it is a separate, local, revocable fact
that each node states about itself and nobody states about anybody else.

What a record is not
--------------------
It is **not authority to install anything**. It names a release, a version and a
content reference; what the bytes are is decided by hashes, and whether they may
replace this node's code is decided by the pinned signing keys the operator
holds. A record from an unpinned signer is carried, displayed and never acted
on. This is the charter's "hearsay is never authority", applied to the one
payload that replaces a program.

The source digest
-----------------
``src`` is a digest over the package's **code**, with documentation left out
(:func:`source_digest`). Two publishers who build the same source with different
release notes produce different packages and the same ``src``, so "do these
parties agree on the code?" can be answered *before* anything is downloaded.
It never replaces the content hash: what gets installed is still verified byte
for byte against the descriptor the operator chose.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import struct
import tarfile
import time

from . import equivocation
from .dht import SignedBook, fair_order
from .pseudo import (MAX_PSEUDO, canonical, fold, from_a_later_unicode, is_canonical,
                     key_terms, rank_folded)

# Version 2 of this plane. Version 1 filed records under a *publisher key* and
# needed a second artefact (a two-halved pairing) to get from a node to the code
# it published. Both are gone: the record is signed by the node, so the link is
# in the thing itself. Old records are refused rather than translated — a format
# that means two things is worse than one nobody can read.
_DOMAIN = b"nmesh-package-dir-v2"
KEY_LEN = 20
ID_LEN = 20
RECORD_VERSION = 2

KIND_CORE = 1          # the node's own program, in version 1: read, never kept
KIND_APP = 2           # a third-party application (see src/app_package.py)
KINDS = (KIND_CORE, KIND_APP)

# "…and the key that signed this release is one I hold." Proved, never asserted:
# see the second signature above.
FLAG_PUBLISHED = 0x01
_KNOWN_FLAGS = FLAG_PUBLISHED

MAX_NAME = MAX_PSEUDO              # one definition of what a displayed name is
MAX_VERSION = 64
MAX_NOTES = 600                    # the few lines shown before anything is fetched
RELEASE_KEY_LEN = 20               # a DHT content key: the signed descriptor
SRC_LEN = 32                       # a SHA-256

# record = version(B) ‖ kind(B) ‖ flags(B) ‖ ts(Q) ‖ node_len(H) ‖ name_len(H)
#          ‖ version_len(H) ‖ notes_len(H) ‖ node_sig_len(H) ‖ signer_len(H)
#          ‖ signer_sig_len(H)
_HDR = struct.Struct("!BBBQHHHHHHH")
_MAX_PUBKEY = 4096                 # ML-DSA-65 public key ~1952 B
_MAX_SIG = 5000                    # ML-DSA-65 signature ~3309 B
_MAX_NAME_BYTES = MAX_NAME * 4     # 50 characters, worst case in UTF-8
MAX_RECORD = (_HDR.size + 2 * _MAX_PUBKEY + _MAX_NAME_BYTES + MAX_VERSION
              + MAX_NOTES * 4 + RELEASE_KEY_LEN + SRC_LEN + 2 * _MAX_SIG)

_MAX_ENTRIES = 512                 # records this node remembers at all
_MAX_BOOK_BYTES = 8 * 1024 * 1024  # two keys and two signatures fit in a record
_MAX_PER_KEY = 8                   # records one PKG_FOUND answers with
_MAX_EQUIVOCATIONS = 8             # nodes we keep a self-contradiction proof about
_MAX_PER_NODE = 32                 # records one node may have here: what it re-files
MAX_STORED_RECORDS = 128           # …and what survives a restart
_MAX_STORE_FILE = 8 * 1024 * 1024

# Documentation a source digest deliberately ignores. Nothing here is executed
# by anything — which is the whole test for what may be excluded. A file that
# runs must change the digest, or "the parties agree on the code" would be a
# sentence about nothing.
_DOC_PREFIXES = ("docs/", "doc/", ".github/")
_DOC_NAMES = ("readme", "readme.md", "readme.txt", "readme.rst", "changelog",
              "changelog.md", "license", "licence", "license.md", "licence.md",
              "notice", "claude.md", "contributing.md", "code_of_conduct.md")


class PackageDirError(Exception):
    pass


# ---------------------------------------------------------------------------
# Keys: one derivation, three questions
# ---------------------------------------------------------------------------

def _key(prefix: bytes, material: bytes) -> bytes:
    h = hashlib.sha256()
    h.update(_DOMAIN)
    h.update(prefix)
    h.update(material)
    return h.digest()[:KEY_LEN]


def node_key(node_id: bytes) -> bytes:
    """The directory key holding what this node offers.

    Takes a **node id**, which is what the details page for a machine already
    has on screen. It used to be a publisher id — a key hash that names a
    machine only by coincidence, and names nothing at all once the key is
    detached or shared."""
    if not isinstance(node_id, (bytes, bytearray)):
        raise PackageDirError("node id must be bytes")
    return _key(b":node:", bytes(node_id))


def release_key(release: bytes) -> bytes:
    """The directory key holding **who can serve this release**.

    Derived from the release's own content key, so every node computes the same
    one from the thing itself. This is what makes a fetch work through routing
    with nobody to fall back on: ask the directory who holds it, then ask
    them."""
    if (not isinstance(release, (bytes, bytearray))
            or len(release) != RELEASE_KEY_LEN):
        raise PackageDirError("release key must be 20 bytes")
    return _key(b":rel:", bytes(release))


def name_key(name) -> bytes:
    """The directory key a lookup computes from what was typed — the query
    side. Folded, so ``Chat`` and ``chat`` land together."""
    return _key(b":name:", fold(name).encode("utf-8"))


def name_keys(name) -> list[bytes]:
    """Every key a record is filed under by name — the publishing side.

    The whole folded name and each word's prefixes, so typing three letters
    finds a package on a node that has never heard of it. Derived from the name
    inside the signed record, never from anything the sender says."""
    return [_key(b":name:", term.encode("utf-8")) for term in key_terms(name)]


def identity_id(public_key: bytes) -> bytes:
    """The id of any ML-DSA identity: the hash of its key, like a ``NodeID``.

    One function for both ids a record carries — the node that signed it and the
    key that signed the release — because they are the same derivation, and two
    spellings of one quantity is two chances to disagree. What each *means* is
    carried by the field name (``node_id``, ``signer_id``), never by a second
    copy of this."""
    return hashlib.sha256(public_key).digest()[:ID_LEN]


# ---------------------------------------------------------------------------
# The source digest — "do these two publish the same code?"
# ---------------------------------------------------------------------------

def is_documentation(path: str) -> bool:
    """Is this file documentation, and therefore outside the source digest?

    Narrow on purpose: only files nothing executes. Widening this is widening
    what two publishers may differ on while still counting as agreeing."""
    if not isinstance(path, str) or not path:
        return False
    lowered = path.replace("\\", "/").lstrip("./").lower()
    if lowered.startswith(_DOC_PREFIXES):
        return True
    return lowered.rsplit("/", 1)[-1] in _DOC_NAMES


def source_digest(files: dict) -> bytes:
    """A digest over a package's code, ignoring its documentation.

    Two publishers building the same tree with different release notes ship
    different bytes and the same digest, so an operator can ask whether several
    parties agree on the *code* without downloading anything from any of them.

    This is a comparison key, never a trust decision: an install still verifies
    every byte against the content hash the chosen key signed."""
    parts = {}
    for path, content in files.items():
        if not isinstance(path, str) or is_documentation(path):
            continue
        parts[path] = hashlib.sha256(bytes(content)).hexdigest()
    material = json.dumps(parts, sort_keys=True).encode("utf-8")
    return hashlib.sha256(_DOMAIN + b":src:" + material).digest()


def tarball(files: dict) -> bytes:
    """An app's verified files as one ``tar.gz``, the same bytes everywhere: for
    whoever wants to open a package by hand. Nothing here reads one."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(files):
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(files[path]), 0o644
            tar.addfile(info, io.BytesIO(files[path]))
    return gzip.compress(buffer.getvalue(), mtime=0)


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------

def _hold_input(node_id: bytes, kind: int, flags: int, ts: int, name: str,
                version: str, notes: str, release: bytes, src: bytes) -> bytes:
    """What the **node** signs: everything it is saying, bound to itself."""
    return (_DOMAIN + b":hold:" + node_id + bytes([kind, flags])
            + struct.pack("!Q", ts)
            + name.encode("utf-8") + b"\x00" + version.encode("utf-8") + b"\x00"
            + notes.encode("utf-8") + b"\x00" + release + src)


def _publisher_input(node_id: bytes, signer_id: bytes, release: bytes) -> bytes:
    """What the **release's signing key** signs to let one node claim it
    published: this node, this key, this release.

    Deliberately short, and deliberately naming the node. It says nothing about
    the version, the name or the notes — those are the node's own words, and a
    signing key that had to re-sign them would be re-signing a sentence it did
    not write. What it does say cannot be lifted: a proof carries the node id it
    was made for, so copying it onto another record verifies a different node
    id and fails."""
    return _DOMAIN + b":sign:" + node_id + signer_id + release


def build_record(kind: int, name: str, version: str, release: bytes,
                 src: bytes, node_pub: bytes, sign, *, notes: str = "",
                 ts: int | None = None, signer_pub: bytes | None = None,
                 signer_sign=None) -> bytes:
    """Sign a record saying this node holds and serves a release.

    ``release`` is the DHT content key of the signed descriptor — a core release
    descriptor or an app release descriptor. ``src`` is :func:`source_digest`
    over the package's code, or 32 zero bytes when the signer has not read it
    (holding somebody else's bytes may honestly say nothing about them).

    Pass ``signer_pub`` **and** ``signer_sign`` to add the proof that this node
    also holds the key which signed that descriptor; the record then carries
    ``FLAG_PUBLISHED``. Passing one without the other is refused rather than
    silently downgraded — half a proof is a mistake, not an intention.

    The name is checked here too: signing a form we would refuse on receipt only
    produces a record the whole network drops."""
    if kind not in KINDS:
        raise PackageDirError("unknown package kind")
    if not is_canonical(name):
        raise PackageDirError("package name is not in canonical form")
    if not isinstance(version, str) or not 0 < len(version) <= MAX_VERSION:
        raise PackageDirError("package version invalid")
    if (not isinstance(release, (bytes, bytearray))
            or len(release) != RELEASE_KEY_LEN):
        raise PackageDirError("release key invalid")
    if not isinstance(src, (bytes, bytearray)) or len(src) != SRC_LEN:
        raise PackageDirError("source digest invalid")
    if (signer_pub is None) != (signer_sign is None):
        raise PackageDirError("a publication proof needs both key and signer")
    notes = str(notes or "")[:MAX_NOTES]
    ts = int(ts if ts is not None else time.time())
    if ts < 0 or ts > 0xFFFFFFFFFFFFFFFF:
        raise PackageDirError("bad timestamp")
    flags = FLAG_PUBLISHED if signer_pub is not None else 0
    node_id = identity_id(node_pub)
    release, src = bytes(release), bytes(src)
    node_sig = sign(_hold_input(node_id, kind, flags, ts, name, version, notes,
                                release, src))
    if signer_pub is not None:
        signer_pub = bytes(signer_pub)
        signer_sig = signer_sign(_publisher_input(
            node_id, identity_id(signer_pub), release))
    else:
        signer_pub = signer_sig = b""
    encoded_name = name.encode("utf-8")
    encoded_version = version.encode("utf-8")
    encoded_notes = notes.encode("utf-8")
    if (len(node_pub) > _MAX_PUBKEY or len(node_sig) > _MAX_SIG
            or len(signer_pub) > _MAX_PUBKEY or len(signer_sig) > _MAX_SIG
            or len(encoded_name) > _MAX_NAME_BYTES
            or len(encoded_notes) > MAX_NOTES * 4):
        raise PackageDirError("record field too large")
    return (_HDR.pack(RECORD_VERSION, kind, flags, ts, len(node_pub),
                      len(encoded_name), len(encoded_version),
                      len(encoded_notes), len(node_sig), len(signer_pub),
                      len(signer_sig))
            + node_pub + encoded_name + encoded_version + encoded_notes
            + release + src + node_sig + signer_pub + signer_sig)


def parse_record(data: bytes, verify) -> dict | None:
    """Parse and cryptographically verify a record.

    Returns the record, or ``None`` for anything malformed, oversized,
    non-canonical, carrying a flag we do not know, or badly signed — including a
    ``FLAG_PUBLISHED`` whose proof does not check. Never raises on hostile
    input: this is the gate, and a gate that can throw is a gate that can be
    used to kill a receive loop."""
    if not isinstance(data, (bytes, bytearray)):
        return None
    if not (_HDR.size <= len(data) <= MAX_RECORD):
        return None
    data = bytes(data)
    (version, kind, flags, ts, node_len, name_len, ver_len, notes_len,
     nsig_len, signer_len, ssig_len) = _HDR.unpack_from(data, 0)
    if version != RECORD_VERSION or kind not in KINDS:
        return None
    if flags & ~_KNOWN_FLAGS:
        return None            # a flag we do not know is a meaning we cannot honour
    published = bool(flags & FLAG_PUBLISHED)
    # The proof and the flag are one statement: a proof nobody claimed is as
    # wrong as a claim with no proof, and letting either through would leave two
    # spellings of "published" for a reader to disagree about.
    if published == (signer_len == 0 or ssig_len == 0):
        return None
    if (node_len > _MAX_PUBKEY or nsig_len > _MAX_SIG
            or signer_len > _MAX_PUBKEY or ssig_len > _MAX_SIG
            or name_len > _MAX_NAME_BYTES or ver_len > MAX_VERSION
            or notes_len > MAX_NOTES * 4):
        return None
    off = _HDR.size
    expected = (off + node_len + name_len + ver_len + notes_len
                + RELEASE_KEY_LEN + SRC_LEN + nsig_len + signer_len + ssig_len)
    if len(data) != expected:
        return None
    node_pub = data[off:off + node_len]
    off += node_len
    name_bytes = data[off:off + name_len]
    off += name_len
    version_bytes = data[off:off + ver_len]
    off += ver_len
    notes_bytes = data[off:off + notes_len]
    off += notes_len
    release = data[off:off + RELEASE_KEY_LEN]
    off += RELEASE_KEY_LEN
    src = data[off:off + SRC_LEN]
    off += SRC_LEN
    node_sig = data[off:off + nsig_len]
    off += nsig_len
    signer_pub = data[off:off + signer_len]
    off += signer_len
    signer_sig = data[off:off + ssig_len]
    try:
        name = name_bytes.decode("utf-8")
        pkg_version = version_bytes.decode("utf-8")
        notes = notes_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # Before spending an ML-DSA verification on it: a name in any form other
    # than the canonical one is refused outright, however well it is signed.
    if not is_canonical(name) or not pkg_version:
        return None
    if len(notes) > MAX_NOTES:
        return None
    try:
        node_id = identity_id(node_pub)
        if not verify(_hold_input(node_id, kind, flags, ts, name, pkg_version,
                                  notes, release, src), node_sig, node_pub):
            return None
        signer_id = None
        if published:
            signer_id = identity_id(signer_pub)
            if not verify(_publisher_input(node_id, signer_id, release),
                          signer_sig, signer_pub):
                return None
    except Exception:
        return None
    return {
        "node_id": node_id,
        "node": node_pub,
        "kind": kind,
        "flags": flags,
        "published": published,
        "signer_id": signer_id,
        "signer": signer_pub if published else None,
        "name": name,
        "version": pkg_version,
        "notes": notes,
        "release": release,
        "src": src,
        "ts": ts,
        "keys": ([node_key(node_id), release_key(release)] + name_keys(name)),
    }


def is_later(data: bytes) -> bool:
    """Refused only for being newer than this node (see `pseudo_dir.is_later`):
    a version, a kind, a flag or a character it does not know."""
    try:
        version, kind, flags, _ts, node_len, name_len, *_ = _HDR.unpack_from(data, 0)
        start = _HDR.size + node_len
        return (version > RECORD_VERSION or kind > max(KINDS)
                or bool(flags & ~_KNOWN_FLAGS) or from_a_later_unicode(
                    bytes(data[start:start + name_len]).decode("utf-8")))
    except (struct.error, ValueError):
        return False


def entry_key(record: dict) -> bytes:
    """What one record supersedes: this node, this kind, this name.

    A node may hold several apps, and both a core release and an app — so the
    identity of an entry is the three together, never the node alone. One
    statement per package per node is also what "recommending is holding" means
    in practice: a node says which version of a thing it runs, not every version
    it has ever seen."""
    return hashlib.sha256(
        record["node_id"] + bytes([record["kind"]])
        + fold(record["name"]).encode("utf-8")).digest()[:KEY_LEN]


# Wire encoding of a record list in a PKG_FOUND reply: length-prefixed records,
# capped to a byte budget so the reply always fits one packet payload. The
# budget matters more than the count now that a record may carry two keys and
# two signatures.
_REC_LEN = struct.Struct("!H")
_FOUND_BUDGET = 56 * 1024


def encode_records(records: list[bytes]) -> bytes:
    out = bytearray()
    for record in records:
        if len(record) > MAX_RECORD:
            continue
        if len(out) + _REC_LEN.size + len(record) > _FOUND_BUDGET:
            continue          # a smaller one may still fit
        out += _REC_LEN.pack(len(record)) + record
    return bytes(out)


def decode_records(blob: bytes) -> list[bytes]:
    out: list[bytes] = []
    off = 0
    total = len(blob)
    while off + _REC_LEN.size <= total and len(out) < _MAX_PER_KEY:
        (length,) = _REC_LEN.unpack_from(blob, off)
        off += _REC_LEN.size
        if length == 0 or length > MAX_RECORD or off + length > total:
            break
        out.append(blob[off:off + length])
        off += length
    return out


class PackageBook(SignedBook):
    """Every record we have learned, one entry per node-kind-name.

    Indexed from a single set of entries: by node key (to answer "what does this
    machine offer?"), by release key (to answer "who can serve this?" — the
    swarm, which is what makes a fetch work through routing), and by name key —
    the whole name and each of its prefixes — to answer a search for a package
    nobody here has installed. Who is kept, and who is answered with, is
    :class:`~src.dht.SignedBook`'s; one node holds at most ``_MAX_PER_NODE``."""

    def __init__(self, max_entries: int = _MAX_ENTRIES,
                 max_bytes: int = _MAX_BOOK_BYTES,
                 max_per_key: int = _MAX_PER_KEY, **options) -> None:
        options.setdefault("max_per_node", _MAX_PER_NODE)
        super().__init__(max_entries, max_bytes, max_per_key,
                         max_record=MAX_RECORD,
                         proof_kind=equivocation.KIND_PACKAGE,
                         max_proofs=_MAX_EQUIVOCATIONS, **options)

    # -- mutation ---------------------------------------------------------

    def offer(self, record: dict, raw: bytes, source: bytes | None = None, *,
              asked: bool = False) -> bool:
        """Take an already-verified record (from :func:`parse_record`).

        ``source`` is the node whose link (or answer) brought it; ``asked`` says
        this node went looking for it. Returns True only when it **changed our
        view** — new, or a strictly newer timestamp for one we knew."""
        return self._file(
            {"id": entry_key(record),
             **{field: record[field] for field in (
                 "node_id", "node", "kind", "published", "signer_id", "signer",
                 "name", "version", "notes", "release", "src", "ts")},
             "folded": fold(record["name"]),
             "raw": bytes(raw),
             "keys": list(record["keys"])},
            lambda held, new: (held["release"] != new["release"]
                               or held["version"] != new["version"]),
            source, asked)

    def forget(self, ident: bytes) -> None:
        self._forget(ident)

    # -- reading ----------------------------------------------------------

    def _tier(self, key: bytes, entry: dict):
        # The whole name before a prefix, when the key is a name's at all.
        return (self._rank(entry), entry["keys"][2:3] == [key])

    def _kind_of(self, key: bytes, entry: dict):
        # Under a release key everybody offers the same release: it is the
        # holders that differ. Anywhere else, one release is one answer.
        return (entry["node_id"] if entry["keys"][1] == key
                else (entry["kind"], entry["release"]))

    def entry(self, ident: bytes) -> dict | None:
        return self._entries.get(bytes(ident))

    def by_source(self, src: bytes) -> list[dict]:
        """Every entry whose package carries the same code, whatever its
        documentation or who built it. This is what corroboration counts."""
        src = bytes(src)
        if src == b"\x00" * SRC_LEN:
            return []        # "I did not read the package" is not agreement
        return [entry for entry in self._entries.values() if entry["src"] == src]

    def named(self, kind: int, folded: str) -> list[dict]:
        """Every entry of this kind under exactly this name. All of them: a
        list cut before it is judged is one a stranger can fill."""
        return [entry for entry in self._entries.values()
                if entry["kind"] == kind and entry["folded"] == folded]

    def of_node(self, node_id: bytes) -> list[dict]:
        """What one machine says it holds — the only join between a package and
        a node, and one the node makes about itself."""
        node_id = bytes(node_id)
        return [entry for entry in self._entries.values()
                if entry["node_id"] == node_id]

    def holders(self, release: bytes) -> list[dict]:
        """Every node that says it holds these bytes and will serve them, the
        ones to ask first in front.

        A recommendation *is* the offer to serve, so this is the swarm. It is a
        claim, not a fact: a node that lies costs the asker one round trip,
        because the hash decides what the bytes are. A fetch asks only the first
        few, so whom the node knows comes first and the rest is shared between
        sources: a crowd of liars is one source's crowd."""
        release = bytes(release)
        return list(fair_order(
            [entry for entry in self._entries.values()
             if entry["release"] == release], self._rank))

    def records(self) -> list[bytes]:
        """Every record we hold, the most valuable last: strangers' before
        those of whom the node knows, then in the order they were last heard."""
        return [entry["raw"] for entry in self._ranked()]

    def recent(self, limit: int) -> list[bytes]:
        records = self.records()
        records.reverse()
        return records[:max(0, int(limit))]

    def search(self, query: str, limit: int = 20) -> list[dict]:
        """Packages whose name matches ``query``, whole or partial, best first.

        Ranked exactly like a pseudo search — exact, then prefix, then a word
        inside the name — because it is the same question about a different
        thing, and two rankings would disagree the moment one changed."""
        folded_query = fold(query)
        if not folded_query:
            return []
        hits = []
        for entry in self._entries.values():
            score = rank_folded(folded_query, entry["folded"])
            if score is not None:
                hits.append((score, (len(entry["name"]), entry["name"]), entry))
        return self._best(hits, limit)


class PackageStore:
    """The package records worth having again after a restart: this node's own,
    then the best of the rest.

    Raw records only, each verified again on the way back
    (:func:`parse_record`), sealed under the node's identity like the names
    beside it: which packages a machine offers is nobody's business on a disk
    that was lifted out of it."""

    def __init__(self, path: str, identity) -> None:
        from .state_file import StateFile
        self._file = StateFile(path, _MAX_STORE_FILE)
        self._key = identity.derive_secret(b"nmesh-package-store-v1", 32)

    def save(self, records) -> None:
        """``records`` is raw records, the most valuable last. Raises
        ``OSError`` when the disk refuses."""
        from .session_store import _seal
        kept = [bytes(raw).hex() for raw in list(records)[-MAX_STORED_RECORDS:]]
        self._file.write(_seal(self._key, {"records": kept}))

    def load(self) -> list[bytes]:
        """What was saved, unverified. Never raises: a damaged file is moved
        aside and means none."""
        from .session_store import _read_sealed
        doc = _read_sealed(self._file, self._key)
        kept = doc.get("records") if doc is not None else None
        out: list[bytes] = []
        for item in kept[:MAX_STORED_RECORDS] if isinstance(kept, list) else ():
            try:
                raw = bytes.fromhex(item)
            except (TypeError, ValueError):
                continue
            if 0 < len(raw) <= MAX_RECORD:
                out.append(raw)
        return out


def canonical_name(name) -> str:
    """The one accepted form of a package name — the same rule a pseudo takes,
    because it is displayed in the same places and impersonation lives in the
    same difference between what was sent and what renders."""
    return canonical(name)

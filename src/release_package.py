"""
A release: one artifact, and an envelope that says who vouches for it.

The format, its limits and the reasons are in
``Docs/Architecture/updates.md`` ("The package"). Everything read here is
presumed hostile, and :class:`PackageError` is the only thing that comes out.

Standard library only, and loadable **by path**, outside the ``src`` package:
the step that installs a version runs as root and imports nothing else of the
tree. Signature checks are handed in as ``verify(message, signature,
public_key) -> bool``; :func:`oqs_verify` is one, and loads liboqs on first use.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import io
import json
import os
import platform as _platform
import re
import stat
import sys
import zlib
from typing import NamedTuple

NAME = "nmesh"
FORMAT = 2
DOMAIN = b"nmesh-release-v2\0"
DSA_ALG = "ML-DSA-65"
KEY_LEN = 1952
SIGNATURE_LEN = 3309

MAX_ENVELOPE = 48 * 1024
MAX_SIGNATURES = 4
MAX_ARTIFACTS = 16
MAX_ARTIFACT = 64 * 1024 * 1024
MAX_UNPACKED = 256 * 1024 * 1024
MAX_FILES = 16384
MAX_DEPTH = 16
MAX_NOTES = 4000
MIN_PIECE = 64 * 1024
MAX_PIECES = 128
MAX_KEYS = 32
_MAX_KEYS_FILE = 256 * 1024
_MAX_TS = 1 << 53

# Names that mean something in an installation, so no package may bring one.
RESERVED = frozenset({"data", "versions", "envs", "current", "previous",
                      "keys.json", "state.json", "nmesh.conf"})
# What a checkout or an installed tree holds that is not the program.
_LEFT_OUT_TOP = RESERVED | {"nmesh.conf.lock", "tests", "todo"}
_LEFT_OUT_NAMES = frozenset({"__pycache__", "node_modules", "_oqs", "venv"})
_LEFT_OUT_SUFFIXES = (".pyc", ".pyo", ".pyd", ".egg-info", ".pyz", ".nmpkg",
                      ".key", ".certs", ".sessions", ".id")

# ASCII only: two spellings of one accented name are one file on some systems.
_PART = re.compile(r"[A-Za-z0-9._+@=,~()\[\] -]{1,100}")
_VERSION = re.compile(
    r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(?:[A-Za-z.+-][0-9A-Za-z.+-]{0,31})?")
_VERSION_LINE = re.compile(rb"^__version__\s*=\s*[\"']([^\"'\r\n]{1,64})[\"']", re.M)
_PLATFORM = re.compile(r"any|[a-z0-9_]{1,32}-[a-z0-9_]{1,32}")
_PYTHON = re.compile(r"3\.[0-9]{1,3}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Control characters but tab and newline, and direction overrides: notes and
# names reach a terminal.
_UNPRINTABLE = re.compile(
    "(?![\t\n])[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


class PackageError(Exception):
    """This is not a package, or not one to accept. The text says why."""


# -- the artifact -------------------------------------------------------------

def _check_path(path: str) -> None:
    """Refuse a path that is unsafe anywhere, rather than trim it into shape."""
    parts = path.split("/")
    if len(parts) > MAX_DEPTH:
        raise PackageError(f"path too deep {path!r}")
    for part in parts:
        if (not _PART.fullmatch(part) or part in (".", "..")
                or part[-1] in ". " or part[0] == " "):
            raise PackageError(f"unusable path {path!r}")
    if parts[0][0] == "." or parts[0].casefold() in RESERVED:
        raise PackageError(f"reserved name {parts[0]!r}")


def _header(path: str, size: int, executable: bool) -> bytes:
    """The only ustar header a package holds: a regular file, no owner, no time."""
    name, prefix = path, ""
    while len(name) > 100:
        head, slash, name = name.partition("/")
        if not slash:
            raise PackageError(f"path too long {path!r}")
        prefix = f"{prefix}/{head}" if prefix else head
    if len(prefix) > 155:
        raise PackageError(f"path too long {path!r}")
    mode = b"0000755\0" if executable else b"0000644\0"
    start = (name.encode("ascii").ljust(100, b"\0") + mode + b"0000000\0" * 2
             + b"%011o\0" % size + b"%011o\0" % 0)
    end = b"0" + bytes(100) + b"ustar\00000" + bytes(80) + prefix.encode("ascii")
    end = end.ljust(512 - 156, b"\0")
    total = sum(start) + 8 * 0x20 + sum(end)
    return start + b"%06o\0 " % total + end


class _Inflater:
    """Reads a gzip stream by exact amounts, never holding more than asked."""

    def __init__(self, data: bytes) -> None:
        self._data = memoryview(data)
        self._at = 0
        self._zlib = zlib.decompressobj(31)
        self._pending = b""
        self._out = bytearray()

    def _more(self) -> bool:
        if self._zlib.eof:
            return False
        if not self._pending:
            self._pending = bytes(self._data[self._at:self._at + 65536])
            self._at += len(self._pending)
        starved = not self._pending
        try:
            self._out += self._zlib.decompress(self._pending, 65536)
        except zlib.error as exc:
            raise PackageError(f"the artifact is damaged ({exc})") from None
        self._pending = self._zlib.unconsumed_tail
        if starved and not self._zlib.eof:
            raise PackageError("the artifact is cut short")
        return True

    def read(self, size: int) -> bytes:
        while len(self._out) < size:
            if not self._more():
                raise PackageError("the artifact is cut short")
        taken = bytes(self._out[:size])
        del self._out[:size]
        return taken

    def finish(self) -> None:
        while not self._out and self._more():
            pass
        if self._out or self._zlib.unused_data or self._at < len(self._data):
            raise PackageError("the artifact has something after its end")


def _entries(artifact: bytes):
    """Yield ``(path, content, executable)``, each checked before it is yielded.

    Each header must be byte for byte the one :func:`build_artifact` writes, so
    links, devices, owners, times and every tar extension are refused at once.
    """
    if not isinstance(artifact, (bytes, bytearray)):
        raise PackageError("the artifact is not bytes")
    if not 0 < len(artifact) <= MAX_ARTIFACT:
        raise PackageError("the artifact's size is out of bounds")
    stream = _Inflater(bytes(artifact))
    seen: dict[str, tuple[str, bool]] = {}      # folded path -> (as written, is a file)
    files = total = 0
    while True:
        header = stream.read(512)
        if header == bytes(512):
            if stream.read(512) != bytes(512):
                raise PackageError("the artifact has a broken end")
            stream.finish()
            if not files:
                raise PackageError("the artifact is empty")
            return
        try:
            name = header[:100].rstrip(b"\0").decode("ascii")
            prefix = header[345:500].rstrip(b"\0").decode("ascii")
            size = int(header[124:135].decode("ascii"), 8)
        except ValueError:
            raise PackageError("the artifact has a broken header") from None
        path = f"{prefix}/{name}" if prefix else name
        _check_path(path)
        executable = header[100:108] == b"0000755\0"
        if size < 0 or header != _header(path, size, executable):
            raise PackageError(f"{path!r} is not a plain file entry")
        files += 1
        total += size
        if files > MAX_FILES or total > MAX_UNPACKED:
            raise PackageError("the artifact unpacks to more than is accepted")
        # One name per place, also where case does not count, and no file that
        # is somebody else's directory.
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            here = "/".join(parts[:depth])
            is_file = depth == len(parts)
            known = seen.get(here.casefold())
            if known is not None and (is_file or known != (here, False)):
                raise PackageError(f"{path!r} collides with another entry")
            seen[here.casefold()] = (here, is_file)
        content = stream.read(size)
        if any(stream.read(-size % 512)):
            raise PackageError(f"{path!r} has bytes after its end")
        yield path, content, executable


def _tree(root: str) -> dict[str, tuple[bytes, bool]]:
    files: dict[str, tuple[bytes, bool]] = {}
    total = 0

    def visit(directory: str, inside: str) -> None:
        nonlocal total
        for name in sorted(os.listdir(directory)):
            source = os.path.join(directory, name)
            path = f"{inside}/{name}" if inside else name
            if (name.startswith(".") or name in _LEFT_OUT_NAMES
                    or name.endswith(_LEFT_OUT_SUFFIXES)
                    or not inside and (name.casefold() in _LEFT_OUT_TOP
                                       or name.startswith("invite_"))):
                continue
            found = os.lstat(source)
            if stat.S_ISDIR(found.st_mode):
                if not os.path.lexists(os.path.join(source, "pyvenv.cfg")):
                    visit(source, path)
                continue
            if not stat.S_ISREG(found.st_mode):
                raise PackageError(f"{path!r} is not a regular file")
            _check_path(path)
            total += found.st_size
            if len(files) >= MAX_FILES or total > MAX_UNPACKED:
                raise PackageError("this tree is too large to package")
            with open(source, "rb") as handle:
                files[path] = (handle.read(), bool(found.st_mode & 0o100))

    try:
        visit(os.fspath(root), "")
    except (OSError, RecursionError) as exc:
        raise PackageError(f"the tree cannot be read ({exc})") from None
    return files


def build_artifact(root) -> bytes:
    """The program in ``root`` as one deterministic ``tar.gz``.

    Everything there is shipped except what an installation adds and what only
    development needs (``_LEFT_OUT_*``, dotfiles, virtualenvs). A link is an
    error, not an omission. The tar is the same everywhere; its compression is
    the same for one zlib."""
    files = _tree(root)
    if "src/version.py" not in files:
        raise PackageError("not an NMesh tree: no src/version.py")
    tar = io.BytesIO()
    for path in sorted(files):
        content, executable = files[path]
        tar.write(_header(path, len(content), executable))
        tar.write(content)
        tar.write(bytes(-len(content) % 512))
    tar.write(bytes(1024))
    packed = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=packed, mode="wb", mtime=0) as stream:
        stream.write(tar.getvalue())
    artifact = packed.getvalue()
    if version_of(artifact) is None:         # also proves it reads back
        raise PackageError("the tree does not make a readable package")
    return artifact


def unpack(artifact: bytes, dest: str) -> None:
    """Write the tree into ``dest``, an empty directory (made when missing).

    The whole artifact is read and checked first, so a refusal has written
    nothing. The caller has already checked the bytes against a manifest, and
    is the one to flush to disk before declaring the directory complete."""
    for _entry in _entries(artifact):
        pass
    try:
        os.makedirs(dest, exist_ok=True)
        if os.path.islink(dest) or os.listdir(dest):
            raise PackageError(f"{dest} is not an empty directory")
        os.chmod(dest, 0o755)
        made = {""}
        for path, content, executable in _entries(artifact):
            parts = path.split("/")
            for depth in range(1, len(parts)):
                directory = "/".join(parts[:depth])
                if directory not in made:
                    made.add(directory)
                    os.mkdir(os.path.join(dest, directory))
                    os.chmod(os.path.join(dest, directory), 0o755)
            target = os.path.join(dest, path)
            with open(target, "xb") as handle:
                handle.write(content)
            os.chmod(target, 0o755 if executable else 0o644)
    except (OSError, ValueError) as exc:
        raise PackageError(f"the package could not be unpacked ({exc})") from None


def version_of(artifact: bytes) -> str | None:
    """What the artifact's own ``src/version.py`` says, read and never run."""
    try:
        for path, content, _executable in _entries(artifact):
            if path == "src/version.py":
                found = _VERSION_LINE.findall(content)
                version = found[0].decode("ascii") if len(found) == 1 else ""
                return version if _VERSION.fullmatch(version) else None
    except (PackageError, UnicodeDecodeError):
        pass
    return None


# -- the manifest and its envelope --------------------------------------------

class ArtifactInfo(NamedTuple):
    platform: str
    size: int
    sha256: str
    piece: int
    pieces: tuple


class Release(NamedTuple):
    """A verified envelope. ``signers`` are the keys that signed it, accepted
    here or not; ``id`` names what was signed, whoever signed it."""
    version: str
    notes: str
    ts: int
    python: str
    artifacts: tuple
    signers: tuple
    id: str

    def artifact_for(self, platform: str) -> ArtifactInfo | None:
        """That platform's own artifact, else the one for ``any``, else None."""
        by_name = {info.platform: info for info in self.artifacts}
        return by_name.get(platform) or by_name.get("any")


def this_platform() -> str:
    # Android's C library is not Linux's, and Python before 3.13 says "Linux".
    system = "android" if hasattr(sys, "getandroidapilevel") else _platform.system()
    return f"{system}-{_platform.machine()}".lower()


def _piece_size(size: int) -> int:
    piece = MIN_PIECE
    while size > piece * MAX_PIECES:
        piece *= 2
    return piece


def _sha256(data) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(text: str):
    """JSON with one reading: no key twice, no NaN."""
    def once(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("a key is there twice")
        return out

    def refuse(name):
        raise ValueError(f"{name} is not JSON")

    try:
        return json.loads(text, object_pairs_hook=once, parse_constant=refuse)
    except (ValueError, RecursionError) as exc:
        raise PackageError(f"not valid JSON ({exc})") from None


def _text(doc: dict, key: str, pattern) -> str:
    value = doc.get(key)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise PackageError(f"bad {key}")
    return value


def _integer(doc: dict, key: str, low: int, high: int) -> int:
    value = doc.get(key)
    if type(value) is not int or not low <= value <= high:
        raise PackageError(f"bad {key}")
    return value


def _artifact_info(doc) -> ArtifactInfo:
    if not isinstance(doc, dict):
        raise PackageError("bad artifact")
    size = _integer(doc, "size", 1, MAX_ARTIFACT)
    piece = _piece_size(size)
    pieces = doc.get("pieces")
    if doc.get("piece") != piece or type(doc["piece"]) is not int:
        raise PackageError("bad piece")
    if (not isinstance(pieces, list) or len(pieces) != -(-size // piece)
            or not all(isinstance(p, str) and _SHA256.fullmatch(p) for p in pieces)):
        raise PackageError("bad pieces")
    return ArtifactInfo(_text(doc, "platform", _PLATFORM), size,
                        _text(doc, "sha256", _SHA256), piece, tuple(pieces))


def _parse_manifest(text: str, signers: tuple = ()) -> Release:
    doc = _json(text)
    if not isinstance(doc, dict):
        raise PackageError("the manifest is not an object")
    if type(doc.get("format")) is not int or doc["format"] != FORMAT:
        raise PackageError("a release format this version does not know")
    if doc.get("name") != NAME:
        raise PackageError("this is not a release of NMesh")
    notes = doc.get("notes")
    if (not isinstance(notes, str) or len(notes) > MAX_NOTES
            or _UNPRINTABLE.search(notes)):
        raise PackageError("bad notes")
    listed = doc.get("artifacts")
    if not isinstance(listed, list) or not 0 < len(listed) <= MAX_ARTIFACTS:
        raise PackageError("bad artifacts")
    artifacts = tuple(_artifact_info(entry) for entry in listed)
    if len({info.platform for info in artifacts}) != len(artifacts):
        raise PackageError("a platform is there twice")
    return Release(_text(doc, "version", _VERSION), notes,
                   _integer(doc, "ts", 0, _MAX_TS), _text(doc, "python", _PYTHON),
                   artifacts, signers, _sha256(_signed_bytes(text)))


def _signed_bytes(text: str) -> bytes:
    try:
        return DOMAIN + text.encode("utf-8")
    except UnicodeEncodeError:
        raise PackageError("the manifest is not text") from None


def build_manifest(version: str, notes: str, artifacts: dict, ts: int,
                   python: str = "3.10") -> str:
    """The text people sign. ``artifacts`` maps a platform to its bytes."""
    listed = []
    for platform, data in sorted(artifacts.items()):
        declared = version_of(data)
        if declared != version:
            raise PackageError(f"the {platform} artifact is version {declared}, "
                               f"not {version}")
        piece = _piece_size(len(data))
        listed.append({
            "platform": platform, "size": len(data), "sha256": _sha256(data),
            "piece": piece,
            "pieces": [_sha256(data[at:at + piece])
                       for at in range(0, len(data), piece)]})
    text = json.dumps({"format": FORMAT, "name": NAME, "version": version,
                       "ts": ts, "notes": notes, "python": python,
                       "artifacts": listed},
                      ensure_ascii=False, separators=(",", ":"))
    _parse_manifest(text)
    _envelope(text, [])
    return text


def _envelope(text: str, signatures: list) -> bytes:
    try:
        envelope = json.dumps(
            {"manifest": text,
             "signatures": [{"key": key.hex(), "sig": sig.hex()}
                            for key, sig in signatures]},
            ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:
        raise PackageError("the manifest is not text") from None
    if len(envelope) > MAX_ENVELOPE:
        raise PackageError(f"the envelope would be over {MAX_ENVELOPE} bytes")
    return envelope


def _open(envelope) -> tuple[str, list]:
    """``(manifest text, [(key, signature)])``: the shape, nothing verified."""
    if not isinstance(envelope, (bytes, bytearray)) or len(envelope) > MAX_ENVELOPE:
        raise PackageError("the envelope's size is out of bounds")
    try:
        doc = _json(bytes(envelope).decode("utf-8"))
    except UnicodeDecodeError:
        raise PackageError("the envelope is not text") from None
    if not isinstance(doc, dict) or set(doc) != {"manifest", "signatures"}:
        raise PackageError("this is not a release envelope")
    text, listed = doc["manifest"], doc["signatures"]
    if not isinstance(text, str) or not isinstance(listed, list):
        raise PackageError("this is not a release envelope")
    if len(listed) > MAX_SIGNATURES:
        raise PackageError("too many signatures")
    signatures = []
    for entry in listed:
        if not isinstance(entry, dict) or set(entry) != {"key", "sig"}:
            raise PackageError("bad signature")
        signatures.append((_unhex(entry["key"], KEY_LEN),
                           _unhex(entry["sig"], SIGNATURE_LEN)))
    return text, signatures


def _unhex(value, length: int) -> bytes:
    if (not isinstance(value, str) or len(value) != 2 * length
            or not re.fullmatch("[0-9a-f]+", value)):
        raise PackageError("bad key or signature")
    return bytes.fromhex(value)


def sign(envelope_or_manifest, key: bytes, signer) -> bytes:
    """The envelope with ``key``'s signature added, or renewed if it had one.

    Takes a manifest's text or an envelope somebody already signed. ``signer``
    is ``message -> signature``. The signatures already there are carried, not
    judged: :func:`parse` first, to know whose they are."""
    raw = envelope_or_manifest
    if isinstance(raw, str):
        raw = _signed_bytes(raw)[len(DOMAIN):]
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_ENVELOPE:
        raise PackageError("nothing here to sign")
    try:
        text, signatures = bytes(raw).decode("utf-8"), []
    except UnicodeDecodeError:
        raise PackageError("the manifest is not text") from None
    doc = _json(text)
    if isinstance(doc, dict) and "signatures" in doc:
        text, signatures = _open(raw)
    _parse_manifest(text)
    signature = signer(_signed_bytes(text))
    if len(key) != KEY_LEN or len(signature) != SIGNATURE_LEN:
        raise PackageError("not an ML-DSA-65 key or signature")
    signatures = [pair for pair in signatures if pair[0] != key]
    if len(signatures) >= MAX_SIGNATURES:
        raise PackageError("this envelope is full")
    return _envelope(text, signatures + [(bytes(key), bytes(signature))])


def parse(envelope: bytes, verify) -> Release:
    """Read an envelope whose every signature verifies.

    An envelope nobody signed is readable, with no ``signers``: whether anyone
    who counts signed it is :func:`accepted_signers`' question, always asked."""
    text, signatures = _open(envelope)
    message = _signed_bytes(text)
    for key, signature in signatures:
        try:
            good = verify(message, signature, key) is True
        except PackageError:
            raise
        except Exception as exc:
            raise PackageError(f"a signature cannot be checked ({exc})") from None
        if not good:
            raise PackageError("a signature does not verify")
    return _parse_manifest(text, tuple(dict.fromkeys(key for key, _ in signatures)))


def check_artifact(artifact_info: ArtifactInfo, data: bytes) -> None:
    """Raise unless ``data`` is exactly the artifact that was signed."""
    if (len(data) != artifact_info.size
            or not hmac.compare_digest(_sha256(data), artifact_info.sha256)):
        raise PackageError("these are not the bytes that were signed")


def check_piece(info: ArtifactInfo, index: int, data: bytes) -> None:
    """Raise unless ``data`` is piece number ``index`` of the artifact."""
    if type(index) is not int or not 0 <= index < len(info.pieces):
        raise PackageError("no such piece")
    expected = min(info.piece, info.size - index * info.piece)
    if (len(data) != expected
            or not hmac.compare_digest(_sha256(data), info.pieces[index])):
        raise PackageError(f"piece {index} is not the one that was signed")


# -- whose signature counts ---------------------------------------------------

def load_keys(path: str) -> dict:
    """``{public key: name}`` from a keys file. Never raises.

    What cannot be read accepts nobody: no file, a damaged one, an entry that
    is not a key. A link or a pipe is not followed or waited on."""
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        with open(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return {}
            raw = handle.read(_MAX_KEYS_FILE + 1)
        if len(raw) > _MAX_KEYS_FILE:
            return {}
        doc = _json(raw.decode("utf-8"))
    except (OSError, ValueError, TypeError, PackageError):
        return {}
    keys: dict[bytes, str] = {}
    listed = doc.get("keys") if isinstance(doc, dict) else None
    for entry in listed if isinstance(listed, list) else ():
        if len(keys) >= MAX_KEYS:
            break
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        try:
            key = _unhex(entry.get("key"), KEY_LEN)
        except PackageError:
            continue
        name = name if isinstance(name, str) else ""
        keys.setdefault(key, " ".join(_UNPRINTABLE.sub("", name).split())[:64])
    return keys


def accepted_signers(release: Release, keys: dict) -> list:
    """The keys that signed this release *and* are in ``keys``, each once."""
    return [key for key in dict.fromkeys(release.signers) if key in keys]


# -- which version is newer ---------------------------------------------------

_ORDER = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)$")


def _order(text) -> tuple | None:
    match = _ORDER.match(text.strip()) if isinstance(text, str) else None
    if match is None:
        return None
    major, minor, patch, suffix = match.groups()
    try:
        numbers = (int(major), int(minor or 0), int(patch or 0))
    except ValueError:
        return None
    # 1.2.0-rc1 comes before 1.2.0.
    return (*numbers, not suffix, suffix)


def newer(a, b) -> bool:
    """Is ``a`` strictly newer than ``b``? The rule of ``version.is_newer``,
    held to it by a test; False when either cannot be read."""
    left, right = _order(a), _order(b)
    return left is not None and right is not None and left > right


# -- ML-DSA through liboqs, for callers that have nothing else ----------------

def _oqs():
    """liboqs-python, behind the guard that stops it fetching a library."""
    try:
        if __package__:
            from . import liboqs_guard as guard
        else:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "nmesh_liboqs_guard",
                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "liboqs_guard.py"))
            guard = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(guard)
        guard.ensure()
        import oqs
    except (Exception, SystemExit) as exc:
        raise PackageError(f"signatures cannot be checked here ({exc})") from None
    return oqs


def oqs_verify(message: bytes, signature: bytes, public_key: bytes) -> bool:
    if len(public_key) != KEY_LEN or len(signature) != SIGNATURE_LEN:
        return False
    with _oqs().Signature(DSA_ALG) as verifier:
        return bool(verifier.verify(message, signature, public_key))


def oqs_sign(message: bytes, secret_key: bytes) -> bytes:
    with _oqs().Signature(DSA_ALG, secret_key) as signer:
        return signer.sign(message)

"""
The console credential: hashing it, storing it, checking it.

Split out of ``webconsole.py`` so the installer's password-reset script can use
exactly the same code without importing the mesh node (and, with it, liboqs).
One implementation of how a console password is stored — a second one that
drifted would be a silent authentication bug.

The password itself is never stored: only a scrypt hash and its salt. The file
is created 0600 from the first byte rather than tightened afterwards, because
"afterwards" is a window in which anyone on the machine can read it.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets


def _safe_file():
    """``src/safe_file.py``, whichever way this module was loaded.

    ``scripts/nmesh_password.py`` loads this file on its own — importing the
    package would pull in the node and liboqs — and a relative import then has
    no package to start from."""
    try:
        from . import safe_file as module
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "nmesh_safe_file", os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "safe_file.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


safe_file = _safe_file()

FILENAME = "console.cred"
# A generated password, kept for whoever installed the node to read once. The
# alternative is the service log, which keeps it for as long as the journal
# does and lets everyone who reads the journal in.
FIRST_FILENAME = "console.first-password"

# scrypt, not a plain hash: the console password is typed by a human and is the
# only thing between the network and a node's management surface.
SCRYPT = dict(n=16384, r=8, p=1, dklen=32)

# Long enough to be worth the scrypt work, short enough that hashing it can
# never become the attack. A generated one sits comfortably between the two.
MIN_LENGTH = 12
MAX_LENGTH = 256
GENERATED_BYTES = 18


class CredentialError(Exception):
    """A password that cannot be used, phrased for whoever typed it."""


def path_for(state_dir: str | None) -> str | None:
    return os.path.join(state_dir, FILENAME) if state_dir else None


def first_path_for(state_dir: str | None) -> str | None:
    return os.path.join(state_dir, FIRST_FILENAME) if state_dir else None


def write_first(path: str, password: str) -> None:
    """Keep a generated password where its owner alone can read it, 0600 from
    the first byte."""
    safe_file.write_atomic(path, password + "\n")


def forget_first(path: str | None) -> bool:
    """Remove the generated password's file. ``True`` when it is gone."""
    if not path:
        return True
    try:
        os.unlink(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def generate() -> str:
    """A password nobody has to invent, and nobody will reuse elsewhere."""
    return secrets.token_urlsafe(GENERATED_BYTES)


def hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, **SCRYPT)


def check(password: str, salt: bytes, expected: bytes) -> bool:
    """Constant-time — the comparison must not leak how much of it matched."""
    if not isinstance(password, str):
        return False
    if len(password) > MAX_LENGTH:
        # Refused before hashing: scrypt on an unbounded input is the cheapest
        # denial of service there is, and no real password is this long.
        return False
    return hmac.compare_digest(hash_password(password, salt), expected)


def validate(password) -> str:
    """Check a password a human just chose. Raises ``CredentialError``."""
    if not isinstance(password, str):
        raise CredentialError("the password must be text")
    if len(password) < MIN_LENGTH:
        raise CredentialError(f"at least {MIN_LENGTH} characters, please")
    if len(password) > MAX_LENGTH:
        raise CredentialError(f"at most {MAX_LENGTH} characters")
    if password.strip() != password:
        # A leading or trailing space is invisible in a form and impossible to
        # debug later. Refuse it rather than store a password nobody can retype.
        raise CredentialError("no leading or trailing whitespace")
    return password


def read(path: str | None):
    """``(salt, hash)`` for a stored credential, or ``None`` when there is none.

    Raises :class:`CredentialError` when a file **is** there and cannot be read.
    The two are different answers and the caller acts on them differently: "no
    credential" is first run and means generate one, while "unreadable
    credential" is a disk fault — and answering that with a fresh random
    password silently locks the operator out of their own console, with the new
    one printed once to a log nobody may be watching."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path) as handle:
            tag, salt_hex, hash_hex = handle.read(4096).strip().split("$")
        if tag != "scrypt":
            raise ValueError("unknown credential format")
        salt, digest = bytes.fromhex(salt_hex), bytes.fromhex(hash_hex)
        if len(salt) < 8 or len(digest) != SCRYPT["dklen"]:
            raise ValueError("truncated credential")
        return salt, digest
    except CredentialError:
        raise
    except Exception as exc:
        raise CredentialError(
            f"{path} exists but cannot be read ({exc}). Refusing to replace it "
            f"— reset the password deliberately if that is what you want."
        ) from None


def write(path: str, password: str) -> tuple[bytes, bytes]:
    """Store ``password``'s hash atomically, readable only by its owner."""
    salt = secrets.token_bytes(16)
    digest = hash_password(password, salt)
    # Synced before the rename: a power cut used to leave an empty file here,
    # which is a credential nobody can present.
    safe_file.write_atomic(path, f"scrypt${salt.hex()}${digest.hex()}")
    return salt, digest

import hmac
import os
import threading
import time

from . import liboqs_guard, safe_file

liboqs_guard.ensure()
import oqs  # noqa: E402 — only once the guard has found a library to load
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
from .node_id import NodeID
from .cert import Certificate

KEM_ALG = "ML-KEM-768"
DSA_ALG = "ML-DSA-65"
_HKDF_INFO = b"nmesh-session-key"
_MAX_IDENTITY_FILE = 1024 * 1024

# Exact sizes, FIPS 203 and 204.
_KEM_PUBLIC, _KEM_CIPHERTEXT = 1184, 1088
_DSA_PUBLIC, _DSA_SIGNATURE = 1952, 3309


class CryptoError(Exception):
    pass


# A small pool of verifiers, reused. Constructing an `oqs.Signature` allocates
# liboqs state, and a verification happens per certificate parsed, per pseudo
# claim, per release descriptor, per app-auth assertion — decoding one
# FOUND_NODE with a full pool is 32 of them.
#
# A pool and not a `threading.local`: liboqs-python defines **no `__del__`** on
# `Signature`, only `free()`, so a context nobody frees is native memory gone
# for the life of the process (85 bytes, measured). Per-thread caching leaks one
# per thread that ever verifies, and `ThreadingHTTPServer` makes a thread per
# request — a bound that holds only because no console path verifies *today*.
# The pool caps the native contexts outright: a verifier is checked out by one
# thread at a time (so this is as re-entrant as thread-local was), and one that
# comes back to a full pool is freed rather than kept.
_VERIFIER_POOL_MAX = 8
_verifier_pool: list = []
_verifier_lock = threading.Lock()


def verify_signature(message: bytes, signature: bytes, public_key: bytes,
                     context: bytes = b"") -> bool:
    """Verify an ML-DSA signature, borrowing a verifier from the pool.

    ``context`` is the FIPS 204 context string. v1 signs with the empty one, so
    a signature made under one is never good under another."""
    # The wrapper copies into fixed buffers and pads what is short, so without
    # this two different inputs could be one to the library.
    if len(public_key) != _DSA_PUBLIC or len(signature) != _DSA_SIGNATURE:
        return False
    with _verifier_lock:
        verifier = _verifier_pool.pop() if _verifier_pool else None
    if verifier is None:
        verifier = oqs.Signature(DSA_ALG)
    try:
        if context:
            return verifier.verify_with_ctx_str(message, signature, context,
                                                public_key)
        return verifier.verify(message, signature, public_key)
    finally:
        with _verifier_lock:
            if len(_verifier_pool) < _VERIFIER_POOL_MAX:
                _verifier_pool.append(verifier)
                verifier = None
        if verifier is not None:
            try:
                verifier.free()
            except Exception:
                pass


class CryptoIdentity:

    def __init__(self) -> None:
        self._signer = oqs.Signature(DSA_ALG)
        self._dsa_public: bytes = self._signer.generate_keypair()

    @classmethod
    def from_pair(cls, public_key: bytes, secret_key: bytes) -> 'CryptoIdentity':
        """An identity from a key pair held elsewhere — a publisher key just
        unlocked from disk, not the node's own.

        The pair is checked against itself, as `load` does, and for the same
        reason: a mismatched pair signs things nobody can verify, and the only
        symptom is a release the whole network quietly refuses. `close` gives
        the native state back; liboqs frees nothing on collection."""
        identity = cls.__new__(cls)
        identity._signer = oqs.Signature(DSA_ALG, bytes(secret_key))
        identity._dsa_public = bytes(public_key)
        probe = identity.sign(b"nmesh-publisher-self-test")
        if not identity.verify(b"nmesh-publisher-self-test", probe, public_key):
            identity.close()
            raise CryptoError("the public key does not match the secret")
        return identity

    def close(self) -> None:
        """Give the liboqs context back, and with it the secret-key buffer.

        Not optional for a key that was unlocked on purpose: nothing frees it on
        collection, so an identity dropped without this leaves the secret in
        native memory for the life of the process — which is the whole thing a
        passphrase-locked key exists to avoid."""
        signer = getattr(self, "_signer", None)
        if signer is not None:
            try:
                signer.free()
            except Exception:
                pass
            self._signer = None

    @property
    def dsa_public_key(self) -> bytes:
        return self._dsa_public

    def sign(self, message: bytes) -> bytes:
        return self._signer.sign(message)

    def sign_as(self, context: bytes, message: bytes) -> bytes:
        """Sign under a FIPS 204 context string: every v2 signature has one."""
        if not context:
            raise ValueError("a context string is what separates v2 from v1")
        return self._signer.sign_with_ctx_str(message, context)

    def verify(self, message: bytes, signature: bytes, public_key: bytes) -> bool:
        return verify_signature(message, signature, public_key)

    def generate_kem_keypair(self) -> tuple[bytes, bytes]:
        # `with`, like both sibling methods: liboqs-python frees nothing on
        # garbage collection (no `__del__`, only `free()`), so a context dropped
        # without it is 268 bytes of native memory gone for good — and this runs
        # once per handshake, which a peer chooses how often to ask for. `free()`
        # also cleanses the secret key buffer, which is the whole reason the
        # library offers it.
        with oqs.KeyEncapsulation(KEM_ALG) as kem:
            public_key = kem.generate_keypair()
            return public_key, kem.export_secret_key()

    def kem_encapsulate(self, their_public_key: bytes) -> tuple[bytes, bytes]:
        if len(their_public_key) != _KEM_PUBLIC:
            raise ValueError("not an ML-KEM-768 public key")
        with oqs.KeyEncapsulation(KEM_ALG) as kem:
            ciphertext, shared_secret = kem.encap_secret(their_public_key)
        return ciphertext, shared_secret

    def kem_decapsulate(self, ciphertext: bytes, secret_key: bytes) -> bytes:
        if len(ciphertext) != _KEM_CIPHERTEXT:
            raise ValueError("not an ML-KEM-768 ciphertext")
        with oqs.KeyEncapsulation(KEM_ALG, secret_key) as kem:
            return kem.decap_secret(ciphertext)

    def derive_secret(self, info: bytes, length: int = 32) -> bytes:
        """Derive an independent symmetric subkey from the long-term identity
        secret (HKDF). Used to encrypt at-rest state under the same trust
        boundary as the identity file. One-way: never exposes the signing key."""
        return HKDF(
            algorithm=hashes.SHA256(),
            length=length,
            salt=None,
            info=info,
        ).derive(self._signer.export_secret_key())

    def save(self, path: str) -> None:
        """Persist the DSA key pair on disk (raw binary format).

        Not rewritten when the file already says exactly this: the node saves
        at every start, and a full disk is no reason not to start."""
        import struct
        pub = self._dsa_public
        secret = self._signer.export_secret_key()
        data = struct.pack('!HH', len(pub), len(secret)) + pub + secret
        try:
            current = safe_file.read(path, _MAX_IDENTITY_FILE)
        except (OSError, ValueError):
            current = None
        if current is not None and hmac.compare_digest(current, data):
            try:
                if os.stat(path).st_mode & 0o077:
                    os.chmod(path, 0o600)     # written by an earlier version
                return
            except OSError:
                pass                          # not ours to chmod: write our own
        # The node's private key *is* its identity on the mesh: 0600 from its
        # first byte, and on the platter before it takes the name.
        safe_file.write_atomic(path, data)

    @classmethod
    def load(cls, path: str) -> 'CryptoIdentity':
        """Load an identity from disk, or make one if there is none.

        A file that is **there and unreadable** raises. It used to generate a
        fresh key pair instead — and the caller writes what it gets straight
        back over the file, so one truncated write, one bad sector, one
        half-restored backup destroyed the node's identity permanently: its
        certificates, its memberships, its place in every peer's routing table,
        all gone, and the symptom looks like a network fault. It is also a
        destruction primitive for anyone who can touch the state directory.

        The pair is checked against itself before it is trusted. Nothing
        verified that the stored public half belonged to the stored secret, so a
        mismatched file produced a node whose signatures nobody could verify and
        whose id nobody would accept — with no diagnostic anywhere."""
        import struct
        identity = cls.__new__(cls)
        try:
            data = safe_file.read(path, _MAX_IDENTITY_FILE)
            # Only a file that is truly absent makes a new identity. A link to
            # a disk that is not mounted is an identity we cannot reach.
            if data is None and os.path.islink(path):
                raise OSError("it links to a file that is not there")
        except (OSError, ValueError) as exc:
            raise CryptoError(
                f"{path} exists but cannot be read ({exc}). Refusing to make a "
                f"new identity in its place — nothing was changed.") from None
        if data is None:
            identity._signer = oqs.Signature(DSA_ALG)
            identity._dsa_public = identity._signer.generate_keypair()
            return identity
        try:
            if len(data) < 4:
                raise ValueError("identity file too short")
            pub_len, secret_len = struct.unpack_from('!HH', data, 0)
            if not pub_len or not secret_len:
                raise ValueError("identity file has an empty key")
            if 4 + pub_len + secret_len > len(data):
                raise ValueError("identity file truncated")
            pub    = data[4:4 + pub_len]
            secret = data[4 + pub_len:4 + pub_len + secret_len]
            identity._signer = oqs.Signature(DSA_ALG, secret)
            identity._dsa_public = pub
            probe = identity.sign(b"nmesh-identity-self-test")
            if not identity.verify(b"nmesh-identity-self-test", probe, pub):
                raise ValueError("the stored public key does not match the secret")
        except Exception as exc:
            # The signer may already hold liboqs state and a secret-key buffer,
            # and nothing frees either on collection. Give it back before the
            # identity is thrown away.
            signer = getattr(identity, "_signer", None)
            if signer is not None:
                try:
                    signer.free()
                except Exception:
                    pass
                identity._signer = None
            raise CryptoError(
                f"{path} exists but is not a usable identity ({exc}). Refusing "
                f"to replace it — move it aside deliberately to start fresh."
            ) from None
        return identity

    def self_signed_cert(self) -> Certificate:
        """Issue a self-signed certificate (a root identity)."""
        own_id = NodeID.from_public_key(self._dsa_public)
        now = int(time.time())
        cert = Certificate(own_id, self._dsa_public,
                           own_id, self._dsa_public,
                           now, 0, b"")
        sig = self._signer.sign(cert.signed_body())
        return Certificate(own_id, self._dsa_public,
                           own_id, self._dsa_public,
                           now, 0, sig)

    def issue_cert(self, subject_id: NodeID, subject_pub: bytes,
                   ttl_seconds: int = 365 * 86400) -> Certificate:
        """Issue a certificate for a subject, signed by this identity."""
        own_id = NodeID.from_public_key(self._dsa_public)
        now = int(time.time())
        expires = now + ttl_seconds
        cert = Certificate(subject_id, subject_pub,
                           own_id, self._dsa_public,
                           now, expires, b"")
        sig = self._signer.sign(cert.signed_body())
        return Certificate(subject_id, subject_pub,
                           own_id, self._dsa_public,
                           now, expires, sig)


class SessionKey:
    """An AES-256-GCM key, and the cipher built from it.

    The cipher is built **once**. It used to be constructed per call, so the key
    schedule was rebuilt for every packet in and out — on a link whose key is
    fixed for its whole life."""

    __slots__ = ("_key", "_aead")

    def __init__(self, shared_secret: bytes) -> None:
        self._key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=_HKDF_INFO,
        ).derive(shared_secret)
        self._aead = AESGCM(self._key)

    @classmethod
    def from_key(cls, key: bytes) -> "SessionKey":
        """Rebuild a session from its already-derived 32-byte key (for
        persistence). Bypasses HKDF — the key is stored, not the raw secret."""
        if len(key) != 32:
            raise ValueError("session key must be 32 bytes")
        obj = cls.__new__(cls)
        obj._key = key
        obj._aead = AESGCM(key)
        return obj

    @property
    def key_bytes(self) -> bytes:
        return self._key

    def encrypt(self, plaintext: bytes, nonce: bytes, aad: bytes) -> tuple[bytes, bytes]:
        raw = self._aead.encrypt(nonce, plaintext, aad)
        return raw[:-16], raw[-16:]

    def decrypt(self, ciphertext: bytes, nonce: bytes, gcm_tag: bytes, aad: bytes) -> bytes:
        try:
            return self._aead.decrypt(nonce, ciphertext + gcm_tag, aad)
        except Exception as e:
            raise CryptoError("decryption failed") from e

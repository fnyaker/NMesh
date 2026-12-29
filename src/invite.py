"""
Invitation codes: who may still present one, and who already did.

A code is proved by challenge/response and never sent. What this module keeps is
the pool of live codes, the identity each one is **reserved** to, and how many
wrong answers each source has given.

Nothing here can be used by one party to shut out another. The limits are kept
per link (`_Peer`, in the node) and per source; the only node-wide figure is a
work budget, and running out of it slows an answer down without ever changing
it.
"""
import hmac
import hashlib
import ipaddress
import os
import secrets
import string
import time as _time_module
from collections import OrderedDict

from .mesh.constants import (
    _INVITE_CODES_MAX, _INVITE_HOLD_GRACE, _INVITE_MAX_TTL,
    _INVITE_SLOW_AFTER, _INVITE_SLOW_DELAY, _INVITE_SOURCE_FAILURES,
    _INVITE_SOURCE_WINDOW, _INVITE_SOURCES_MAX,
)

_ALPHABET     = string.ascii_letters + string.digits
_CODE_TTL     = 300  # 5 minutes — a human typing a code into another console
_RESPONSE_LEN = hashlib.sha256().digest_size

# Why an INVITE was refused, as the byte that follows `_ACK_REJECTED`. A node
# from before it existed sends one byte and reads one byte, so both directions
# keep working. The last two say something about a code and are only ever
# answered to somebody who has just proved that code.
WHY_UNKNOWN    = 1
WHY_BUSY       = 2
WHY_MEMBERSHIP = 3
WHY_TAKEN      = 4

REFUSALS = {
    WHY_UNKNOWN: "the other node does not know this code: it was used, "
                 "it expired, or it was mistyped; ask for a new one",
    WHY_BUSY: "too many wrong codes came from your network address; "
              "wait a minute and try again",
    WHY_MEMBERSHIP: "the node that invited you is no longer a member of its "
                    "own network; it has to rejoin before it can invite",
    WHY_TAKEN: "another machine already used this code; ask for a new one",
}
# What is said when the far end gave no reason: every node before this one.
REFUSED_UNSAID = "a code is good for one use and expires; ask for a new one"


def time() -> float:
    return _time_module.time()


def compute_response(code: str, challenge: bytes) -> bytes:
    return hmac.new(code.encode(), challenge, hashlib.sha256).digest()


def refusal_text(payload: bytes) -> str:
    """The sentence behind a rejected INVITE_ACK. Peer input: any length, any
    byte, and a value nobody defined reads as "no reason given"."""
    return (REFUSALS.get(payload[1], REFUSED_UNSAID) if len(payload) > 1
            else REFUSED_UNSAID)


def source_key(remote_ip: str | None) -> bytes | None:
    """What wrong answers from one address are counted against.

    An IPv6 /64 is one source: it is what a single customer is handed, and
    counting single addresses would give each of them 2^64 fresh budgets."""
    try:
        address = ipaddress.ip_address(str(remote_ip).split("%", 1)[0])
    except ValueError:
        return None
    if address.version == 6:
        mapped = address.ipv4_mapped
        if mapped is None:
            return b"net6:" + address.packed[:8]
        address = mapped
    return b"ip:" + address.packed


class _Code:
    __slots__ = ("created", "window", "holder", "cert")

    def __init__(self, created: float, window: float) -> None:
        self.created = created
        self.window = window
        # The identity that proved this code *and* its own key. From then on
        # the code is worth something to that identity alone.
        self.holder: bytes | None = None
        # The certificate it was issued, so a retry is answered with the same
        # one instead of minting another.
        self.cert = None


class InviteManager:
    """
    Manages a pool of active invitation codes.
    Several codes can be live at once (for star networks).
    """

    def __init__(self) -> None:
        # The TTL is per code: an invitation typed by hand lives 5 minutes,
        # while one left on a machine being provisioned has to survive the
        # dependency install (tens of minutes) before that machine uses it.
        self._codes: dict[str, _Code] = {}
        # source -> [wrong answers, when the first of them came]
        self._failures: OrderedDict[bytes, list] = OrderedDict()
        self._recent: list = [0, 0.0]        # the same, over every source

    # -- issuing -----------------------------------------------------------

    def _keep(self, code: str, ttl: float | None) -> None:
        window = (_CODE_TTL if ttl is None
                  else max(1.0, min(float(ttl), _INVITE_MAX_TTL)))
        if len(self.live_codes()) >= _INVITE_CODES_MAX:
            # Refused rather than evicting one: dropping the oldest would kill
            # an invitation somebody is already holding.
            raise ValueError("too many invitations are waiting to be used; "
                             "let some expire first")
        self._codes[code] = _Code(time(), window)

    def generate_code(self, ttl: float | None = None) -> str:
        """Issue a code. ``ttl`` (seconds) is bounded: widening the window is
        an explicit choice by the caller, never unlimited."""
        code = ''.join(secrets.choice(_ALPHABET) for _ in range(10))
        self._keep(code, ttl)
        return code

    def generate_seeded_code(self, ttl: float | None = None) -> tuple[str, bytes]:
        """Issue a code derived from 8 random bytes, and return both.

        Exactly the same code as ``generate_code`` as far as the protocol is
        concerned. The only difference is that a join ticket can carry it as 8
        bytes instead of its characters, which decides the QR code's size."""
        from .join_ticket import SEED_BYTES, code_from_seed
        seed = secrets.token_bytes(SEED_BYTES)
        code = code_from_seed(seed)
        self._keep(code, ttl)
        return code, seed

    def generate_challenge(self) -> bytes:
        return os.urandom(32)

    # -- the pool ----------------------------------------------------------

    def live_codes(self) -> list[str]:
        """Codes that have not expired, purging the rest on the way.

        The pool was only ever pruned inside `verify_response`, so expired
        entries accumulated for the life of the process and anything else that
        looked at `_codes` saw them as live."""
        now = time()
        return [code for code in list(self._codes)
                if not self._expire(code, now)]

    def _expire(self, code: str, now: float) -> bool:
        """True (and forgotten) if ``code`` has run out. A reserved one lasts a
        little longer, for its holder alone: a link cut in the last second of
        the window is not a reason to start over."""
        entry = self._codes.get(code)
        if entry is None:
            return True
        grace = _INVITE_HOLD_GRACE if entry.holder is not None else 0.0
        if (now - entry.created) > entry.window + grace:
            del self._codes[code]
            return True
        return False

    def has_code(self) -> bool:
        return bool(self.live_codes())

    def match(self, challenge: bytes, response: bytes) -> str | None:
        """The live code this response proves, if any."""
        if len(response) != _RESPONSE_LEN:
            return None
        for code in self.live_codes():
            if hmac.compare_digest(compute_response(code, challenge), response):
                return code
        return None

    def verify_response(self, challenge: bytes, response: bytes) -> bool:
        return self.match(challenge, response) is not None

    def consume(self, challenge: bytes | None = None,
                response: bytes | None = None) -> None:
        """Consume the code matching (challenge, response).
        With no arguments, clears every code (legacy use, or a reset)."""
        if challenge is None or response is None:
            self._codes.clear()
            return
        self.spend(self.match(challenge, response))

    # -- reservation -------------------------------------------------------

    def held_by_another(self, code: str, identity: bytes) -> bool:
        entry = self._codes.get(code)
        return (entry is not None and entry.holder is not None
                and entry.holder != identity)

    def reserve(self, code: str, identity: bytes) -> bool:
        """Bind ``code`` to an identity that has **proved its key**.

        False when the code is gone or somebody else holds it. The reservation
        ends with the code and is never handed on: from the moment a holder may
        have received a certificate, letting a second identity in on the same
        code would make one invitation admit two."""
        if self._expire(code, time()):
            return False
        entry = self._codes[code]
        if entry.holder is None:
            entry.holder = identity
        return entry.holder == identity

    def certificate(self, code: str):
        entry = self._codes.get(code)
        return entry.cert if entry is not None else None

    def keep_certificate(self, code: str, cert) -> None:
        entry = self._codes.get(code)
        if entry is not None:
            entry.cert = cert

    def spend(self, code: str | None) -> None:
        """The join it was for is complete: the code is worth nothing now."""
        self._codes.pop(code, None)

    def forget_holder(self, identity: bytes) -> None:
        """Drop what an identity still holds — its membership was taken back,
        and a half-used code must not be its way in again."""
        for code in [c for c, entry in self._codes.items()
                     if entry.holder == identity]:
            del self._codes[code]

    # -- limits ------------------------------------------------------------

    def record_failure(self, source: bytes) -> None:
        """One wrong answer from ``source``.

        The window runs from the *first* failure and nothing extends it, so a
        source that keeps trying is let back in on time — and a right answer is
        never counted at all."""
        now = time()
        for key in [k for k, (_, since) in self._failures.items()
                    if not 0 <= now - since < _INVITE_SOURCE_WINDOW]:
            del self._failures[key]
        entry = self._failures.get(source)
        if entry is None:
            while len(self._failures) >= _INVITE_SOURCES_MAX:
                self._failures.popitem(last=False)
            entry = self._failures[source] = [0, now]
        entry[0] += 1
        if not 0 <= now - self._recent[1] < _INVITE_SOURCE_WINDOW:
            self._recent = [0, now]
        self._recent[0] += 1

    def is_locked_out(self, source: bytes) -> bool:
        entry = self._failures.get(source)
        return (entry is not None and entry[0] >= _INVITE_SOURCE_FAILURES
                and 0 <= time() - entry[1] < _INVITE_SOURCE_WINDOW)

    def work_delay(self) -> float:
        """How long to hold the next answer, given what every source together
        has been sending. A delay and never a refusal: a node-wide *refusal* is
        a switch anybody can throw against everybody."""
        count, since = self._recent
        busy = (count >= _INVITE_SLOW_AFTER
                and 0 <= time() - since < _INVITE_SOURCE_WINDOW)
        return _INVITE_SLOW_DELAY if busy else 0.0

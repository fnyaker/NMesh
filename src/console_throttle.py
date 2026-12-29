"""
How fast a console password may be guessed, and by whom.

One counter for everybody was a lever: five wrong passwords from any machine on
the network, and the owner was refused with the right one — again and again, for
as long as somebody cared to keep typing. So failures are counted **where they
come from**:

* **An address pays for its own failures.** The first few cost nothing (people
  mistype); after that the address waits, and twice as long each time.
* **Everybody's failures together make strangers' first tries dearer, never
  impossible.** Guessing from many addresses at once lowers what one address may
  get wrong before it waits. An address that has not failed is always answered,
  whatever the others did — that is the owner.
* **The work is bounded apart from the guessing.** One check is a scrypt: 16 MiB
  and a slice of CPU by design. A few run at once, an address holds at most two
  of those places, and one that has just failed cannot take the last. Being out
  of room is :class:`Busy`, not a lockout, and says so.

An address is a key, not an identity: behind a proxy that hides its clients they
all share one. An IPv6 client owns its whole /64 and is counted as that.
"""
from __future__ import annotations

import ipaddress
import threading
import time
from collections import OrderedDict

FREE_FAILURES = 5          # wrong passwords before an address starts to wait
BRAKED_FAILURES = 1        # …while the brake below is on
FIRST_DELAY = 15.0         # the first wait; each failure after it doubles it
MAX_DELAY = 900.0
FORGET_AFTER = 3600.0      # without a failure for this long: forgotten
MAX_SOURCES = 1024
BRAKE_WINDOW = 600.0
BRAKE_FAILURES = 50        # failures from everywhere, inside one window
MAX_INFLIGHT = 4           # checks at once, for everybody
MAX_PER_SOURCE = 2         # …of which one address may hold this many
MAX_WAIT = 2.0             # how long an attempt waits for a place


class Refused(Exception):
    """Not now. ``error`` is the word that reaches the page."""

    error = "locked"

    def __init__(self, retry_after: float) -> None:
        super().__init__(self.error)
        self.retry_after = max(1, int(-(-retry_after // 1)))


class Busy(Refused):
    """No place to run a check in. Nobody did anything wrong."""

    error = "busy"


class _Source:
    __slots__ = ("failures", "last", "until", "inflight")

    def __init__(self) -> None:
        self.failures = 0
        self.last = 0.0
        self.until = 0.0
        self.inflight = 0


def source_of(address, *, replayed: bool = False) -> str:
    """What an address is counted as.

    ``replayed`` keeps a peer driving this console through the fleet relay out
    of the loopback's count: its calls arrive from 127.0.0.1, which is also
    where somebody sitting at the machine is."""
    text = str(address or "").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        key = text[:64]
    else:
        if ip.version == 6:
            ip = ip.ipv4_mapped or ip
        key = (str(ip) if ip.version == 4 else
               str(ipaddress.ip_network((int(ip), 64), strict=False)))
    return key + ("/replayed" if replayed else "")


class LoginThrottle:
    """Claim an attempt with :meth:`begin`, say how it went with :meth:`end`."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._room = threading.Condition()
        self._sources: "OrderedDict[str, _Source]" = OrderedDict()
        self._inflight = 0
        self._window_from = clock()
        self._window_failures = 0

    def begin(self, source: str, wait: float = MAX_WAIT) -> None:
        """Deciding and counting happen under one lock, so parallel attempts
        cannot all slip through the gap between them."""
        deadline = time.monotonic() + wait
        with self._room:
            while True:
                now = self._clock()
                held = self._sources.get(source)
                if held is not None and now - held.last >= FORGET_AFTER:
                    held.failures = 0
                if held is not None and now < held.until:
                    raise Refused(held.until - now)
                if self._has_room(held, now):
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Busy(1)
                self._room.wait(left)
            if held is None:
                held = self._admit(source, now)
            held.inflight += 1
            self._inflight += 1

    def end(self, source: str, ok: bool) -> None:
        with self._room:
            now = self._clock()
            self._inflight -= 1
            held = self._sources[source]     # never evicted while in flight
            held.inflight -= 1
            if ok:
                held.failures, held.until = 0, 0.0
            else:
                held.failures += 1
                held.last = now
                if now - self._window_from >= BRAKE_WINDOW:
                    self._window_from, self._window_failures = now, 0
                self._window_failures += 1
                over = held.failures - self._allowance(now)
                if over >= 0:
                    held.until = now + min(MAX_DELAY, FIRST_DELAY * 2 ** min(over, 16))
            self._room.notify_all()

    def _allowance(self, now: float) -> int:
        braked = (self._window_failures >= BRAKE_FAILURES
                  and now - self._window_from < BRAKE_WINDOW)
        return BRAKED_FAILURES if braked else FREE_FAILURES

    def _has_room(self, held, now: float) -> bool:
        if self._inflight >= MAX_INFLIGHT:
            return False
        if held is None:
            return True
        if held.failures and self._inflight >= MAX_INFLIGHT - 1:
            return False
        # One failure from waiting, and the attempts already running may be it.
        near = held.failures + 1 >= self._allowance(now)
        return held.inflight < (1 if near else MAX_PER_SOURCE)

    def _admit(self, source: str, now: float) -> _Source:
        idle = [name for name, held in self._sources.items()
                if not held.inflight and now >= held.until
                and (not held.failures or now - held.last >= FORGET_AFTER)]
        for name in idle:
            del self._sources[name]
        while len(self._sources) >= MAX_SOURCES:
            # Whoever failed longest ago. Coming back as a stranger buys little:
            # a table this full has the brake on. Nothing in flight goes.
            oldest = min((name for name, held in self._sources.items()
                          if not held.inflight),
                         key=lambda name: self._sources[name].last)
            del self._sources[oldest]
        held = self._sources[source] = _Source()
        return held

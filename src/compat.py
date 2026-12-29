"""
What Python 3.11 has and 3.10 lacks, for a node installed before 3.11 was asked
for. New installs need 3.11 (``start.sh``); a node already running on 3.10 — the
Python of Ubuntu 22.04 — must keep working until its virtualenv is rebuilt.

Every link bounds its waits with ``asyncio.timeout``. Its hard part is not the
timer: it is telling *our* cancellation from somebody else's when both arrive,
because swallowing the second one is a task that never stops. 3.11 does it by
counting cancellations on the task, so that is what is carried here — a task
that counts, and the stdlib's own algorithm over it.

3.11 also made ``asyncio.TimeoutError`` and ``concurrent.futures.TimeoutError``
the builtin one, and this code base catches the builtin.

Installed by ``src/__init__.py`` before any other import; on 3.11 and later
:func:`install` changes nothing. Standard library only.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import sys

NEEDED = sys.version_info < (3, 11)


class CountingTask(asyncio.Task):
    """A task that knows how many cancellations it has been asked for."""

    _cancel_requests = 0

    def cancel(self, msg=None) -> bool:
        if self.done():
            return False
        self._cancel_requests += 1
        return super().cancel(msg)

    def cancelling(self) -> int:
        return self._cancel_requests

    def uncancel(self) -> int:
        if self._cancel_requests > 0:
            self._cancel_requests -= 1
        return self._cancel_requests


class Timeout:
    """``asyncio.Timeout``, as 3.11 has it."""

    def __init__(self, when: float | None) -> None:
        self._state = "created"
        self._handler = None
        self._task = None
        self._cancelling = 0
        self._when = when

    def when(self) -> float | None:
        return self._when

    def reschedule(self, when: float | None) -> None:
        if self._state != "active":
            raise RuntimeError(f"Cannot change state of {self._state} Timeout")
        self._when = when
        if self._handler is not None:
            self._handler.cancel()
        if when is None:
            self._handler = None
            return
        loop = asyncio.get_running_loop()
        if when <= loop.time():
            self._handler = loop.call_soon(self._on_timeout)
        else:
            self._handler = loop.call_at(when, self._on_timeout)

    def expired(self) -> bool:
        return self._state in ("expiring", "expired")

    async def __aenter__(self) -> "Timeout":
        if self._state != "created":
            raise RuntimeError("Timeout has already been entered")
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("Timeout should be used inside a task")
        self._task = task
        # A task made before `install` ran does not count; nothing better is
        # known about it than "no cancellation so far".
        self._cancelling = task.cancelling() if hasattr(task, "cancelling") else 0
        self._state = "active"
        self.reschedule(self._when)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._handler is not None:
            self._handler.cancel()
            self._handler = None
        if self._state == "expiring":
            self._state = "expired"
            left = self._task.uncancel() if hasattr(self._task, "uncancel") \
                else self._cancelling
            if left <= self._cancelling and exc_type is asyncio.CancelledError:
                # The cancellation was ours and nobody else asked for one.
                raise TimeoutError from exc_val
        elif self._state == "active":
            self._state = "exited"
        return None

    def _on_timeout(self) -> None:
        self._task.cancel()
        self._state = "expiring"
        self._handler = None


def timeout(delay: float | None) -> Timeout:
    return Timeout(None if delay is None
                   else asyncio.get_running_loop().time() + delay)


def timeout_at(when: float | None) -> Timeout:
    return Timeout(when)


def install() -> bool:
    """Give a 3.10 ``asyncio`` what this code base takes from 3.11."""
    if not NEEDED or hasattr(asyncio, "timeout"):
        return False
    # `loop.create_task` looks the class up here each time, so every task made
    # from now on counts, whoever makes it.
    # It goes by the name it replaces: reprs, and tools that look it up by name.
    CountingTask.__name__ = CountingTask.__qualname__ = "Task"
    asyncio.tasks.Task = asyncio.Task = CountingTask
    asyncio.Timeout = Timeout
    asyncio.timeout = timeout
    asyncio.timeout_at = timeout_at
    # Raised by name out of these modules (`wait_for`, `Future.result`).
    asyncio.exceptions.TimeoutError = asyncio.TimeoutError = TimeoutError
    concurrent.futures._base.TimeoutError = TimeoutError
    concurrent.futures.TimeoutError = TimeoutError
    return True


install()

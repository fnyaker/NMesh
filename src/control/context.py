"""
What a control module is given, and deliberately nothing else.

A module needs the node, a way to run something on the node's event loop from
whatever thread it is on, the configuration file this node was started from (if
any), the book of what has moved, and — for the module that speaks for the apps
— the app surface and the host that starts and stops them. It is handed exactly
those, each as a **callable** where the thing can come and go: an app enabled a
second ago has to appear, and one stopped a second ago has to stop appearing,
so a module that held a reference would be answering about a world that no
longer exists.

What it is **not** handed is the console, and that is the whole design. An
operation that could see which channel carried its request would sooner or
later behave differently depending on who asked — a session it could read, a
socket it could write to, a status code it could choose — and the plane's one
promise is that a request means the same thing however it arrived. Whoever owns
the node builds one context and hands it over; the channels stay on their side
of it.
"""
from __future__ import annotations

import asyncio
import concurrent.futures

from .causes import refusal, verdict
from .errors import ControlError
from .in_force import InForce


class NotRunning(RuntimeError):
    """There is no node loop to run this on — it is stopping, or never started.

    Its own type because it is the one failure of the bridge that is a *state*
    of the node rather than a mistake by the caller, and the two must not reach
    an operator as the same sentence."""


class Context:
    """The node, as a control module is allowed to see it.

    ``call`` is the thread bridge: the console's HTTP server answers on its own
    threads and node state is only ever touched on the loop, so a module that
    needs the node runs a coroutine through here and waits with a ceiling. The
    ceiling is the operation's own declared one — the same constant appears in
    its declaration, so the two cannot drift.
    """

    def __init__(self, *, node, loop=None, config_path=None, apps=None,
                 changes=None, api=None, host=None, restart=None,
                 in_force=None) -> None:
        self.node = node
        self._loop = loop
        self.config_path = config_path or ""
        # What this process runs with, beside what the file says.
        self.in_force = in_force or InForce(self.config_path)
        self._apps = apps
        self.changes = changes
        self._api = api
        self._host = host
        self._restart = restart
        # Things built after the context, handed to it once they exist: the
        # permission book, the data connector, the console's own web surface.
        # Named, so a module asks for one of these and nothing else.
        self._provided: dict = {}

    PROVIDED = ("plane", "perms", "connector", "web", "updates")

    def provide(self, **things) -> None:
        for name, value in things.items():
            if name not in self.PROVIDED:
                raise ValueError(f"nothing called {name!r} is provided")
            self._provided[name] = value

    def provided(self, name: str):
        """One of :data:`PROVIDED`, or ``None`` when this node has none."""
        return self._provided.get(name)

    def bind_loop(self, loop) -> None:
        """Point the bridge at the loop the node is actually running on.

        Separate from construction because the console is built before it is
        started, and a context that captured ``None`` would be a plane that
        answers nothing for the lifetime of the process."""
        self._loop = loop

    def call(self, coro, timeout: float):
        """Run a coroutine on the node's loop and wait up to ``timeout``.

        Raises ``RuntimeError`` when there is no loop to run it on, and
        whatever the coroutine raised otherwise — a module translates that into
        the plane's vocabulary, because only the module knows whether a refusal
        was the caller's fault."""
        loop = self._loop
        if loop is None or loop.is_closed():
            self._drop(coro)
            raise NotRunning("the node is not running")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            # Called *from* the loop it would wait on. `future.result()` blocks
            # the thread, so the coroutine it is waiting for can never run and
            # the node freezes until the ceiling expires — a hang that reads as
            # "the console is slow" and says nothing about where it is. Refused
            # immediately instead, naming the fix (`Docs/Architecture/gotchas.md`).
            self._drop(coro)
            raise RuntimeError("the control plane is called from a thread, "
                               "never from the node's own loop")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=timeout)

    def ask(self, coro, timeout: float):
        """:meth:`call`, in the plane's vocabulary.

        A node that is not there, or a call that outlived its ceiling, is
        ``unavailable`` — the honest answer, and the one a page can act on by
        keeping what it has on screen rather than painting an error over it.
        Anything the coroutine itself raised travels on: only the module that
        called knows whether that was the caller's fault.

        Every module goes through here, so "the node is stopping" reads the
        same whichever operation the operator happened to press."""
        try:
            return self.call(coro, timeout)
        except NotRunning:
            raise ControlError("unavailable", "the node did not answer: it is "
                               "starting or stopping") from None
        except (concurrent.futures.TimeoutError, asyncio.TimeoutError):
            raise ControlError("unavailable", "the node did not answer in time "
                               "— it may still be going on: look at the result "
                               "before trying again",
                               {"cause": "too_slow"}) from None

    def run(self, coro, timeout: float, what: str, *, mistakes=(),
            elsewhere=()):
        """:meth:`ask`, with every failure phrased for whoever asked.

        ``mistakes`` are the exceptions of the layer below that are verdicts on
        what was sent, beside ``ValueError``: their text is the node's own
        sentence and the thing to read. ``elsewhere`` are a far side's failures
        with a sentence of their own: ``unavailable``. The rest — a port taken,
        a disk full, a bug — is translated and written down once
        (:mod:`.causes`), under ``what``."""
        try:
            return self.ask(coro, timeout)
        except ControlError:
            raise
        except mistakes as exc:
            raise ControlError("bad_request", str(exc)) from None
        except elsewhere as exc:
            raise ControlError("unavailable", str(exc)) from None
        except ValueError as exc:
            raise ControlError("bad_request", verdict(exc)) from None
        except Exception as exc:
            raise refusal(exc, what) from None

    def api(self):
        """The app API surface as it is *right now*, or ``None``."""
        if self._api is None:
            return None
        try:
            return self._api()
        except Exception:
            return None

    def host(self):
        """Whatever starts and stops the built-in apps, or ``None``."""
        if self._host is None:
            return None
        try:
            return self._host()
        except Exception:
            return None

    def restart(self) -> bool:
        """Stop this node properly and come back. ``False`` if nothing can.

        A callable rather than the console itself, for the same reason as the
        rest: restarting is a thing this node does, and *how* it comes back —
        a service manager, or re-execing itself — is not a control module's
        business (`src/webconsole.py`, `updater.restart_plan`)."""
        if self._restart is None:
            return False
        try:
            return bool(self._restart())
        except Exception:
            return False

    @staticmethod
    def _drop(coro) -> None:
        """Close a coroutine for a call that will not happen.

        Left alone it becomes a "never awaited" warning on somebody else's
        stderr, and a management plane must not be a source of noise."""
        close = getattr(coro, "close", None)
        if callable(close):
            close()

    def apps(self) -> list:
        """The built-in apps and their state, or an empty list.

        A callable rather than a value: an app enabled a second ago has to
        appear, and an app stopped a second ago has to stop appearing."""
        if self._apps is None:
            return []
        try:
            return self._apps()
        except Exception:
            return []


async def on_loop(function, *args, **kwargs):
    """A plain function, awaited — so ``Context.call`` is the only bridge.

    Reading node state is synchronous but must still happen *on the loop*: a
    snapshot taken from a server thread can read a dict another coroutine is
    halfway through writing. Used as
    ``context.call(on_loop(node.something, arg), timeout)``, and imported by
    the console for its own routes, so there is one of these rather than two
    spellings of the same adapter."""
    return function(*args, **kwargs)

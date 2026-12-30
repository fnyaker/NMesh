"""
The ``trace`` module: the protocol trace, started and read.

The trace itself is bounded in memory *and* in time and stops on its own
(:mod:`src.trace`); what this adds is the same bound on the way **in**. An
operator asking for a week-long trace of a million packets gets the largest one
the node is willing to hold, not the one they typed — and the numbers are
clamped by the trace, not here, so there is one opinion about what "too much"
means.

Reachable from a remote console, deliberately: "what is this machine actually
sending?" is the question a distant node is hardest to answer without. It
carries routing metadata only — never a payload — which is what makes that safe
to hand to whoever the ledger already trusts to manage the node.
"""
from __future__ import annotations

from ...node import MESSAGE_NAMES
from ...trace import MAX_EVENTS, MAX_SECONDS
from ... import logbook
from ..frame import MAX_REPLY
from ..params import param
from ..plane import Origin, operation

_READ = 5.0             # the trace is in this process; nothing to wait for
_EVENT_PAGE = 400       # events one status read may carry


class TraceModule:
    """Start it, stop it, read it, export it."""

    NAME = "trace"

    OPERATIONS = (
        operation("status", "The trace's state, totals and recent events",
                  [param("events", "flag", required=False, default=False)],
                  remote=True, timeout=_READ),
        operation("set", "Start, stop or clear the trace",
                  [param("action", "choice", choices=("start", "stop", "clear")),
                   # The trace's own ceilings, not a second opinion about them:
                   # an operator asking for a week-long trace of a million
                   # packets gets the largest one the node is willing to hold.
                   param("seconds", "count", required=False, default=0,
                         limit=int(MAX_SECONDS)),
                   param("events", "count", required=False, default=0,
                         limit=int(MAX_EVENTS))],
                  changes=True, remote=True, timeout=_READ),
        operation("export", "Everything held, as one document",
                  remote=True, timeout=_READ, wants_origin=True),
    )

    def __init__(self, context) -> None:
        self._context = context

    @property
    def _trace(self):
        return self._context.node.trace

    def op_status(self, events: bool) -> dict:
        trace = self._trace
        payload = {"status": trace.status(), "summary": trace.summary()}
        if events:
            payload["events"] = trace.events(limit=_EVENT_PAGE)
        return payload

    def op_set(self, action: str, seconds: int, events: int) -> dict:
        """Start, stop or clear — and the node's log ring with it.

        Two recordings, one switch, because "turn the trace on" is one thing an
        operator does and nobody wants to find out afterwards that half of it
        was off. What crossed the wire and what the node thought while it
        crossed are the two halves of one answer, and neither is much use
        alone: a trace shows a handshake that never completed, a log says which
        gate refused it.

        `logs.set` is still there for the case this cannot express — sizing the
        ring, or keeping lines from a node whose packet headers you have no
        business recording, which is what a fleet subscription needs."""
        trace = self._trace
        book = getattr(self._context.node, "logs", None)
        if book is not None:
            # The trace's own hold. Stopping a trace used to stop the log
            # outright, taking the lines from under an operator who had
            # started it on purpose; and a trace that ran out on its own left
            # the log running for ever. Both ends are the trace's now: this
            # takes the hold, and `Trace.on_stop` lets go of it however the
            # trace ends.
            try:
                if action == "start":
                    book.hold(logbook.TRACE)
                elif action == "stop":
                    book.release(logbook.TRACE)
                elif set(book.status()["held_by"]) <= {logbook.TRACE}:
                    book.clear()        # else somebody else is keeping those
            except Exception:           # noqa: BLE001 — never the reason
                pass                    # a trace must still start without it
        if action == "start":
            # Zero means "whatever the trace's own default is": the caller left
            # the field alone, and this is not the place to invent a number.
            return trace.start(seconds=seconds, events=events,
                               names=MESSAGE_NAMES)
        if action == "stop":
            return trace.stop()
        trace.clear()
        return trace.status()

    def op_export(self, origin: str = Origin.LOCAL) -> dict:
        """Everything, to a page on this machine. To a console driving us from
        elsewhere, the newest events one reply can carry — a reply over that
        channel is capped (`frame.MAX_REPLY`), and an export that did not fit
        would arrive as nothing at all. What was left out is counted."""
        if origin == Origin.LOCAL:
            return self._trace.export()
        return self._trace.export(budget=MAX_REPLY * 7 // 8)

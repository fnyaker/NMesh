"""
The ``join`` module: getting this node into a network.

One text, whatever it is — the short code somebody read out, or the long
invitation inside the e-mail it came in — and the node decides what to do with
it. ``join.read`` says what a text is without acting on it; ``join.start``
starts, and answers before anything has been dialled, because an invitation
names several addresses and walking them outlasts one relayed call;
``join.status`` says how it goes and how it ended.

**A text that cannot be used is an answer, not a refusal**: ``ok`` is false and
``why`` names which mistake it was (:class:`src.proto2.codes.Why`, and the few
``join_network`` adds), so whoever pasted it reads what to do next.

**Joining travels**, because pointing a machine you manage at a network is what
provisioning one *is*. Letting somebody into *this* node's network is the
``invite`` module, and is not the same right.
"""
from __future__ import annotations

from ..context import on_loop
from ..params import MAX_PASTED, param
from ..plane import operation

_READ = 10.0


class JoinModule:
    """Read an invitation, use it, and say what became of it."""

    NAME = "join"

    OPERATIONS = (
        operation("read", "Say what an invitation is, without using it",
                  [param("text", "pasted", limit=MAX_PASTED)],
                  remote=True, timeout=_READ),
        operation("start", "Join a network with an invitation",
                  [param("text", "pasted", limit=MAX_PASTED),
                   param("confirmed", "flag", required=False, default=False)],
                  changes=True, remote=True, timeout=_READ),
        operation("status", "What became of the last join started here",
                  remote=True, timeout=_READ),
    )

    def __init__(self, context) -> None:
        self._context = context

    def _ask(self, function, *args, **kwargs) -> dict:
        return self._context.ask(on_loop(function, *args, **kwargs), _READ)

    def op_read(self, text: str) -> dict:
        return self._ask(self._context.node.read_invitation, text)

    def op_start(self, text: str, confirmed: bool) -> dict:
        return self._ask(self._context.node.join_network, text,
                         confirmed=confirmed)

    def op_status(self) -> dict:
        return self._ask(self._context.node.join_status)

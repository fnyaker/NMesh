"""
The ``join`` module: the ways in, and the ways this node offers one.

The one that matters is the **ticket**: one short string carrying the inviter's
own address *and* a relay to reach it through, with a single-use code. Whichever
way round the two machines are, it is the same artifact and there is no second
exchange — the node decides which route to try, in that order, so a ticket is
handed to it whole rather than taken apart here.

Beside it: a bare code typed from one screen to another, a small invitation
**block** listing every address this node advertises, and the manual exchange
for when neither end can dial the other. The relay and connect blocks are not
here — 32 kB by their own ceiling (`node._RELAY_BLOCK_MAX_LEN`), larger than a
frame carries, and they are pasted into the console you are sitting at anyway.

**Minting is local.** A code this node issues lets somebody into *its* network,
which is a credential rather than a setting — and the fleet already has a
capability for asking a node you manage to mint one (`invite`, and the node
that will honour the code is the node that makes it). Leaving `join.invite`
local means the `manage` right does not quietly include it.

**Joining travels**, because pointing a machine you manage at a network is what
provisioning one *is*, and because the node bounds the wait itself: it answers
when the session is up, not when the socket opens — reporting a socket as
success once told an operator "Joined" for a join that was about to be refused.
"""
from __future__ import annotations

import base64

from ... import join_ticket
from ... import qr
from ..context import on_loop
from ..errors import ControlError
from ..params import param
from ..plane import operation

_READ = 10.0
# Joining waits for the session rather than for the socket. Sized to fit what the
# relay carries, so a node somebody manages can be pointed at a network from the
# console that manages it. A ticket's two routes can take longer than this: the
# node then answers `pending` before the ceiling (`_JOIN_ANSWER_WITHIN`) and
# `join.status` says how it ended.
_JOIN = 15.0
# An invitation block is base64 JSON with a fresh code and the addresses this
# node advertises — small, unlike the relay block, which is why this one is
# here (`node._JOIN_BLOCK_MAX_LEN`).
_BLOCK = 8192
# Minting leaves a rendezvous with a relay before it hands the string over — a
# joiner that scans it the same second has to find it already there — so it is a
# round trip over the mesh rather than a local read.
_TICKET = 12.0


class JoinModule:
    """Codes, tickets and blocks — in, and out."""

    NAME = "join"

    OPERATIONS = (
        operation("network", "Join a network with an address and a code",
                  [param("uri", "line", required=False, default=""),
                   param("code", "text", required=False, default=""),
                   param("ticket", "text", required=False, default="")],
                  changes=True, remote=True, timeout=_JOIN),
        operation("invite", "Mint an invitation code to this node's network",
                  changes=True, govern=True, timeout=_READ),
        operation("ticket", "Mint a compact join ticket, with its QR",
                  # The ticket's own ceiling, not a second opinion about it: a
                  # silly lifetime is clamped to the longest one a ticket may
                  # have, because the ticket format owns that number.
                  [param("ttl", "count", required=False, default=0,
                         limit=int(join_ticket.MAX_TTL))],
                  changes=True, govern=True, timeout=_TICKET),
        operation("block", "A shareable invitation block for one node",
                  changes=True, govern=True, timeout=_READ),
        operation("use_block", "Join from an invitation block",
                  # Not a `text`: a label's 200 characters are fewer than three
                  # addresses and a code take. It is base64, which is a `blob`.
                  [param("block", "blob", limit=_BLOCK)],
                  changes=True, remote=True, timeout=_JOIN),
        operation("status", "What became of the last join started here",
                  remote=True, timeout=_READ),
    )

    def __init__(self, context) -> None:
        self._context = context

    @property
    def _node(self):
        return self._context.node

    def _ask(self, coro, timeout: float):
        try:
            return self._context.ask(coro, timeout)
        except ControlError:
            raise
        except (TypeError, ValueError) as exc:
            raise ControlError("bad_request", str(exc)[:200]) from None
        except Exception as exc:
            raise ControlError("failed", f"{type(exc).__name__}") from None

    # -- getting in --------------------------------------------------------

    def op_network(self, uri: str, code: str, ticket: str) -> dict:
        """A ticket is the same join with the address and the code travelling
        together — and, since it may also name a relay, with a second route to
        try when the first has nowhere to go. The node owns that order, so a
        ticket is handed to it whole rather than taken apart here."""
        if ticket:
            if uri or code:
                raise ControlError("bad_request",
                                   "a ticket carries both; do not send either")
            try:
                join_ticket.decode(ticket)      # refuse a typo before dialling
            except join_ticket.TicketError as exc:
                raise ControlError("bad_request", str(exc)[:200]) from None
            result = self._ask(self._node.console_use_ticket(ticket), _JOIN)
            if result.get("pending"):
                # Neither: reporting a failure here is how a join that worked a
                # second later was announced as refused.
                return {"pending": True, "node": "", "through": ""}
            if not result.get("ok"):
                raise ControlError(
                    "unavailable",
                    str(result.get("reason") or "the join failed")[:200],
                    {"detail": str(result.get("detail") or "")[:200]})
            return result
        if not uri or not code:
            raise ControlError("bad_request", "an address and a code are required")
        result = self._ask(self._node.console_join(uri, code), _JOIN)
        if not result.get("ok"):
            # The node names which of the five ways it failed; the page shows
            # that rather than "join failed", because they are not the same
            # problem and not the same fix.
            raise ControlError("unavailable",
                               str(result.get("reason") or "the join failed")[:200],
                               {"detail": str(result.get("detail") or "")[:200]})
        return result

    def op_use_block(self, block: bytes) -> dict:
        if not block:
            raise ControlError("bad_request", "that is not an invitation block")
        # Started, not joined: the addresses are tried one after another and
        # `status` has the outcome.
        return {"ok": True, "pending": True, **self._ask(
            on_loop(self._node.console_join_block,
                    base64.b64encode(block).decode("ascii")), _JOIN)}

    def op_status(self) -> dict:
        return self._ask(on_loop(self._node.join_status), _READ)

    # -- letting somebody in ----------------------------------------------

    def op_invite(self) -> dict:
        return {"code": self._mint(on_loop(self._node.generate_invite), _READ)}

    def op_block(self) -> dict:
        return {"block": self._mint(on_loop(self._node.console_invite_block),
                                    _READ)}

    def _mint(self, coro, timeout: float):
        """A node that cannot invite is in a *state*, not handed a bad argument:
        no route in, or a membership of its own that ran out. Say which."""
        try:
            return self._ask(coro, timeout)
        except ControlError as exc:
            if exc.code == "bad_request":
                raise ControlError("conflict", exc.message) from None
            raise

    def op_ticket(self, ttl: int) -> dict:
        """A ticket, and the QR beside it.

        The QR is rendered from the string just made — there is no operation
        that turns arbitrary text into a QR code, because nothing would need
        one."""
        ticket = self._mint(
            self._node.issue_join_ticket(join_ticket.clamp_ttl(ttl)), _TICKET)
        # The code travels inside the ticket; repeating it in the answer would
        # only put the same secret in one more place.
        ticket.pop("code", None)
        try:
            ticket["qr_svg"] = qr.svg_for(ticket["ticket"])
        except qr.QRError:
            ticket["qr_svg"] = ""
        return ticket

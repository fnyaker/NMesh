"""
The ``invite`` module: letting machines into this node's network.

The node makes the invitation, leaves it with the nodes that will answer the
newcomer, and only then hands the text over (``mesh/invites.py``). What it could
not do, it says as a ``conflict`` with ``why`` in the detail — a key every
interface has a sentence for — because "nobody can reach us" and "nobody could
check it" are different problems with different fixes.

**None of this comes with ``manage``.** An invitation is a credential for *this*
network rather than a setting, so everything here declares ``govern``; and the
fleet has a capability of its own (``invite``) for asking a node to make one.
"""
from __future__ import annotations

from ... import qr
from ...mesh.constants import V2_INVITE_HOSTS, V2_LONG_SECONDS_MAX
from ...mesh.invites import CannotInvite
from ...proto2.registry import NotAllowed
from ..context import on_loop
from ..errors import ControlError
from ..params import param
from ..plane import operation

_READ = 10.0
# Every address is dialled from elsewhere before it goes into an invitation, and
# every host asked to keep it: seconds each, some one after the other.
_CREATE = 75.0


class InviteModule:
    """Make invitations, list them, take them back."""

    NAME = "invite"

    OPERATIONS = (
        operation("create", "Make an invitation, short to read out or long to send",
                  [param("form", "choice", choices=("short", "long")),
                   param("seconds", "count", required=False, default=0,
                         limit=V2_LONG_SECONDS_MAX),
                   param("lan", "flag", required=False, default=False),
                   param("label", "text", required=False, default="")],
                  changes=True, govern=True, background=True, timeout=_CREATE),
        operation("list", "The invitations this node made", govern=True,
                  timeout=_READ),
        operation("withdraw", "Take back an invitation nobody used",
                  [param("id", "hex", limit=32)],
                  changes=True, govern=True, timeout=_READ),
        operation("hosts", "The members that could answer a newcomer",
                  govern=True, timeout=_READ),
        operation("set_hosts", "Which members long invitations may name",
                  [param("keys", "nodes", limit=V2_INVITE_HOSTS)],
                  changes=True, govern=True, timeout=_READ),
    )

    def __init__(self, context) -> None:
        self._context = context

    def _ask(self, coro, timeout: float = _READ):
        try:
            return self._context.ask(coro, timeout)
        except CannotInvite as exc:
            raise ControlError("conflict", str(exc), {"why": exc.why}) from None
        except NotAllowed as exc:
            raise ControlError("conflict", str(exc)) from None

    def op_create(self, form: str, seconds: int, lan: bool, label: str) -> dict:
        made = self._ask(self._context.node.create_invitation(
            form, label=label, seconds=seconds or None, lan=lan), _CREATE)
        try:
            made["qr_svg"] = qr.svg_for(made["text"])
        except qr.QRError:                  # too long for one: send the text
            made["qr_svg"] = ""
        return made

    def op_list(self) -> dict:
        async def read():
            return {"invitations": self._context.node.invitations(),
                    "may_invite": self._context.node.network_status()["may_invite"]}
        return self._ask(read())

    def op_withdraw(self, id: str) -> dict:
        return {"withdrawn": self._ask(
            on_loop(self._context.node.withdraw_invitation, id))}

    def op_hosts(self) -> dict:
        return {"hosts": self._ask(on_loop(self._context.node.invitation_hosts))}

    def op_set_hosts(self, keys: list) -> dict:
        self._ask(on_loop(self._context.node.set_invitation_hosts, keys))
        return self.op_hosts()

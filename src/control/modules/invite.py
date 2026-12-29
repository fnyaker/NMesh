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

import ipaddress
import re

from ... import qr
from ...ip_utils import split_host_port
from ...mesh.constants import V2_INVITE_HOSTS, V2_LONG_SECONDS_MAX
from ...proto2 import codes
from ...proto2.registry import NotAllowed
from ...proto2.wire import Refused
from ..context import on_loop
from ..errors import ControlError
from ..listing import MAX_LIMIT, machines
from ..params import param
from ..plane import operation

_READ = 10.0
# Every address is dialled from elsewhere before it goes into an invitation, and
# every host asked to keep it: seconds each, some one after the other.
_CREATE = 75.0
_PORT_RE = re.compile(r"[0-9]{1,5}\Z")
# A whole name, as the Internet knows it: a lone word is a slip, and so is an
# address with a number missing.
_HOST_RE = re.compile(r"(?:[A-Za-z0-9-]+\.)+[A-Za-z][A-Za-z0-9-]*\Z")


def _addresses(text: str, spoken) -> tuple[str, ...]:
    """What an operator wrote for where this machine answers: ``HOST``,
    ``HOST:PORT`` or whole addresses, separated by spaces or commas. ``spoken``
    says whether this node has a transport of that scheme: it cannot answer on
    another."""
    found = tuple(dict.fromkeys(map(_address, text.replace(",", " ").split())))
    if len(found) > codes.HOST_ADDRESSES or not all(
            spoken(uri.partition("://")[0]) and _dialable(uri) for uri in found):
        raise ControlError("conflict", "not addresses a machine can dial",
                           {"why": "address"})
    return found


def _address(word: str) -> str:
    if "://" in word:
        return word
    try:
        ip = ipaddress.ip_address(word)
        word = f"[{ip}]" if ip.version == 6 else str(ip)
    except ValueError:
        pass
    port = "" if word.rpartition("]")[2].count(":") else f":{codes.DEFAULT_PORT}"
    return f"tcp://{word}{port}"


def _dialable(uri: str) -> bool:
    try:
        codes.check_uri(uri)
    except Refused:
        return False
    scheme, _, rest = uri.partition("://")
    if scheme not in ("tcp", "udp"):
        return True
    host, port = split_host_port(rest) or ("", "")
    if not _PORT_RE.match(port) or not 0 < int(port) < 65536:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return _HOST_RE.match(host) is not None
    return not (ip.is_unspecified or ip.is_loopback or ip.is_multicast
                or ip.version == 4 and ip.is_reserved)


class InviteModule:
    """Make invitations, list them, take them back."""

    NAME = "invite"

    OPERATIONS = (
        operation("create", "Make an invitation, short to read out or long to send",
                  [param("form", "choice", choices=("short", "long")),
                   param("seconds", "count", required=False, default=0,
                         limit=V2_LONG_SECONDS_MAX),
                   param("lan", "flag", required=False, default=False),
                   param("label", "text", required=False, default=""),
                   param("addresses", "line", required=False, default="",
                         help="where this machine answers, unchecked: it alone "
                              "lets the newcomer in")],
                  changes=True, govern=True, background=True, timeout=_CREATE),
        operation("list", "The invitations this node made", govern=True,
                  timeout=_READ),
        operation("withdraw", "Take back an invitation nobody used",
                  [param("id", "hex", limit=32)],
                  changes=True, govern=True, timeout=_READ),
        operation("hosts", "The members that could answer a newcomer",
                  [param("query", "text", required=False, default="")],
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
        except NotAllowed as exc:
            raise ControlError("conflict", str(exc), {"why": exc.why}) from None

    def _reached_at(self, text: str) -> tuple[str, ...]:
        if not text.strip():
            return ()
        return _addresses(text, self._context.node._transport_manager.is_supported)

    def op_create(self, form: str, seconds: int, lan: bool, label: str,
                  addresses: str) -> dict:
        made = self._ask(self._context.node.create_invitation(
            form, label=label, seconds=seconds or None, lan=lan,
            addresses=self._reached_at(addresses)), _CREATE)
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

    def op_hosts(self, query: str) -> dict:
        """Those that answer already, then the others ``query`` finds: a network
        may count more machines than an answer holds, and ``total`` says so."""
        rows = self._ask(on_loop(self._context.node.invitation_hosts))
        chosen = [row for row in rows if row.get("office") or row.get("ticked")]
        others = machines([row for row in rows if row not in chosen], query)
        return {"hosts": chosen + others[:MAX_LIMIT],
                "total": len(chosen) + len(others)}

    def op_set_hosts(self, keys: list) -> dict:
        self._ask(on_loop(self._context.node.set_invitation_hosts, keys))
        return self.op_hosts("")

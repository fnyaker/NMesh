"""
The ``members`` module: who belongs to this node's network, and who decides.

The node signs and spreads the documents (``mesh/network.py``); this only asks.
What the network's rules forbid — a decision that belongs to the root, a machine
nobody here has heard of — comes back as a ``conflict`` with ``why`` in the
detail, a key every interface has a sentence for.

**No answer holds a whole network.** It may count thousands of machines and an
answer has a ceiling (``frame.MAX_REPLY``), so ``status`` gives the ``counts``, the
first rows of each list and, apart, the few that decide (``officers``) and this
one (``own``); ``list`` walks the rest, page by page or by a search.

**Reading travels, deciding needs ``govern``.** Every change here is signed with
this node's key and binds the whole network, which is a good deal more than
driving a console.
"""
from __future__ import annotations

from ...mesh.constants import V2_MEMBER_DAYS_MAX
from ...proto2.registry import NotAllowed
from ..context import on_loop
from ..errors import ControlError
from ..listing import DEFAULT_LIMIT, MAX_LIMIT, MAX_QUERY, machines
from ..params import MAX_NODES, param
from ..plane import operation

_READ = 10.0
# The lists of machines a network has, each of which can be longer than an answer.
_ROWS = ("members", "bans", "known", "not_ready", "unrecognised")
# What one removal shows, and what one decision takes in `keep`.
MAX_FALLS = MAX_NODES
_LISTS = ("designate", "retire", "remove", "drop", "keep", "given_up")


class MembersModule:
    """The network, its members and its inviters."""

    NAME = "members"

    OPERATIONS = (
        operation("status", "This node's network, its members and their roles",
                  remote=True, timeout=_READ),
        operation("list", "One page of the members, or of another list of machines",
                  [param("of", "choice", choices=_ROWS, required=False,
                         default="members"),
                   param("query", "text", required=False, default=""),
                   param("offset", "count", required=False, default=0),
                   param("limit", "count", required=False, default=DEFAULT_LIMIT,
                         limit=MAX_LIMIT)],
                  remote=True, timeout=_READ),
        operation("create", "Start a network with this node at its root",
                  [param("name", "text"),
                   param("members", "nodes", limit=MAX_NODES, required=False,
                         default=())],
                  changes=True, govern=True, timeout=_READ),
        operation("adopt", "Choose one of the networks this node was offered",
                  [param("net", "hex", limit=64)],
                  changes=True, govern=True, timeout=_READ),
        operation("leave", "Leave the network and forget it",
                  changes=True, govern=True, timeout=_READ),
        operation("ban", "Put a machine out of the network",
                  [param("node", "hex", limit=64),
                   param("reason", "count", required=False, default=0, limit=255)],
                  changes=True, govern=True, timeout=_READ),
        operation("unban", "Lift a ban",
                  [param("node", "hex", limit=64)],
                  changes=True, govern=True, timeout=_READ),
        operation("accept", "Recognise a machine as a member",
                  [param("node", "hex", limit=64)],
                  changes=True, govern=True, timeout=_READ),
        operation("falls_with", "What removing a machine's right would undo",
                  [param("node", "hex", limit=64)],
                  remote=True, timeout=_READ),
        operation("authority", "The root's decisions: who may invite, and for how long",
                  [*(param(name, "nodes", limit=MAX_NODES, required=False,
                           default=()) for name in _LISTS),
                   param("name", "text", required=False, default=""),
                   param("member_days", "count", required=False, default=0,
                         limit=V2_MEMBER_DAYS_MAX),
                   param("legacy_allowed", "flag", required=False, default=None),
                   param("cut_off", "flag", required=False, default=False)],
                  changes=True, govern=True, timeout=_READ),
        operation("commit", "Ask everybody to refuse protocol 1 with this node",
                  [param("on", "flag")],
                  changes=True, govern=True, timeout=_READ),
        operation("forget_commit", "Accept protocol 1 again with a machine",
                  [param("node", "hex", limit=64)],
                  changes=True, govern=True, timeout=_READ),
    )

    def __init__(self, context) -> None:
        self._context = context

    @property
    def _node(self):
        return self._context.node

    def _ask(self, coro) -> dict:
        try:
            answer = self._context.ask(coro, _READ)
        except NotAllowed as exc:
            raise ControlError("conflict", str(exc), {"why": exc.why}) from None
        return answer if isinstance(answer, dict) else {"ok": True}

    def _network(self) -> dict:
        """Everything the node knows, every list in rows. Not an answer yet."""
        whole = self._ask(on_loop(self._node.network_status))
        rows = {row["key"]: row for row in whole.get("members") or ()}
        whole["not_ready"] = [rows.get(key) or {"key": key, "node": key[:40], "name": ""}
                              for key in whole.get("not_ready") or ()]
        whole["unrecognised"] = [{**row, "node": row["key"][:40], "name": ""}
                                 for row in whole.get("unrecognised") or ()]
        return whole

    def op_status(self) -> dict:
        whole = self._network()
        members = whole.get("members") or ()
        whole["counts"] = {of: len(whole.get(of) or ()) for of in _ROWS}
        whole["officers"] = [row for row in members if row["role"] != "member"]
        whole["own"] = next((row for row in members if row["self"]), None)
        for of in _ROWS:
            whole[of] = list(whole.get(of) or ())[:DEFAULT_LIMIT]
        return whole

    def op_list(self, of: str, query: str, offset: int, limit: int) -> dict:
        found = machines(list(self._network().get(of) or ()), query[:MAX_QUERY])
        limit = max(1, limit)
        return {"of": of, "rows": found[offset:offset + limit], "total": len(found),
                "offset": offset, "limit": limit}

    def op_create(self, name: str, members: list) -> dict:
        return self._ask(self._node.create_network(name, members))

    def op_adopt(self, net: str) -> dict:
        return self._ask(on_loop(self._node.adopt_network, net))

    def op_leave(self) -> dict:
        return self._ask(on_loop(self._node.forget_network))

    def op_ban(self, node: str, reason: int) -> dict:
        return self._ask(self._node.ban_member(node, reason))

    def op_unban(self, node: str) -> dict:
        return self._ask(self._node.ban_member(node, lift=True))

    def op_accept(self, node: str) -> dict:
        return self._ask(self._node.accept_member(node))

    def op_falls_with(self, node: str) -> dict:
        """``counts`` says what the rows leave out, past ``MAX_FALLS``."""
        falls = self._ask(on_loop(self._node.network_falls_with, node))
        rows = {of: falls.get(of) or [] for of in ("members", "bans")}
        return {**{of: found[:MAX_FALLS] for of, found in rows.items()},
                "counts": {of: len(found) for of, found in rows.items()}}

    def op_authority(self, **given) -> dict:
        """Only what was given: an empty name is "leave it", not "erase it"."""
        kept = {name: value for name, value in given.items()
                if value or (name == "legacy_allowed" and value is not None)}
        if not kept:
            raise ControlError("bad_request", "nothing to change")
        return self._ask(self._node.change_authority(**kept))

    def op_commit(self, on: bool) -> dict:
        return self._ask(self._node.commit_v2(on))

    def op_forget_commit(self, node: str) -> dict:
        return self._ask(on_loop(self._node.forget_commit, node))

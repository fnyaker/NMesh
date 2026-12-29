"""
The ``node`` module: this machine, as an operator acts on it.

The state snapshot, a ping, forgetting a node, dialling one back. What used to
be six routes in the console with their argument checks written inline, six
times, slightly differently.

Two of them are **not** reachable from a remote console, and the reason is a
ceiling rather than a secret:

* ``node.retry`` walks every address a node is known at, one dial each, and the
  node bounds the walk — not this. On a machine with several dead addresses that
  is a minute, and the relay to a managed node cannot carry a minute. Declaring
  it remote would mean an operator waiting for the pipe to give up and being
  told nothing about why (``Docs/Architecture/gotchas.md``, "a bound at one
  layer is not a bound"); refusing it says what happened.
"""
from __future__ import annotations

import time

from ... import updater
from ...pseudo import PseudoError
from .. import listing
from .. import said as sentences
from ..context import on_loop
from ..errors import ControlError
from ..params import param
from ..plane import operation

_READ = 10.0            # a snapshot, a certificate: state this node holds
_PING_NODE = 15.0       # may have to establish a link first, bounded by the node
_RETRY = 60.0           # one dial per known address, bounded by the node
# A test bounded at ten seconds, plus the room a loaded link needs to drain.
# The node owns the ten (`node._SPEED_MAX_SECONDS`); this only has to outlast it.
_SPEEDTEST = 25.0


def reachable(snapshot: dict) -> dict:
    """Can another node open a connection to this one? ``{"ok", "why"}``.

    ``ok`` is ``None`` where nothing says either way — a listener nobody has
    tried is not a closed door. Read off the snapshot, so the answer and the
    details under it cannot disagree. ``why`` is one of:

    ``internet``        an address of ours answered from outside our networks
    ``local``           somebody reached us, from our own networks at least
    ``listen_failed``   nothing is open: the port or address could not be had
    ``not_listening``   nothing is open, and nothing was asked for
    ``this_machine_only``  only a loopback address is open
    ``no_network``      no network is connected
    ``unproven``        open, linked to others, and nobody has come in yet
    ``untested``        open, and there is nobody yet to try it
    """
    def said(ok, why: str) -> dict:
        return {"ok": ok, "why": why}

    listening = snapshot.get("listening") or []
    if not listening:
        return said(False, "listen_failed" if snapshot.get("listen_failures")
                    else "not_listening")
    if all(_loopback_only(uri) for uri in listening):
        return said(False, "this_machine_only")
    proved = [row for row in snapshot.get("reachability") or []
              if row.get("confirmed")]
    if any(row.get("scope") == "world" for row in proved):
        return said(True, "internet")
    if proved:
        return said(True, "local")
    if (all(uri.startswith(_IP_SCHEMES) for uri in listening)
            and not snapshot.get("local_ips") and not snapshot.get("link_count")):
        return said(False, "no_network")
    return said(None, "unproven" if snapshot.get("node_count") else "untested")


_IP_SCHEMES = ("tcp://", "udp://", "veil://")


def _loopback_only(uri: str) -> bool:
    host = uri.partition("://")[2].rpartition(":")[0].strip("[]")
    return uri.startswith(_IP_SCHEMES) and (
        host.startswith("127.") or host in ("::1", "localhost"))


def _said(snapshot: dict) -> dict:
    """The snapshot's sentences, each beside its identifier: a page says them in
    its reader's language (:mod:`src.control.said`)."""
    def table(name: str, key: str, *fields: str) -> None:
        held = snapshot.get(name)
        if isinstance(held, dict) and isinstance(held.get(key), list):
            snapshot[name] = dict(held, **{key: sentences.rows(held[key], *fields)})

    snapshot["recent"] = sentences.rows(snapshot.get("recent"), "text")
    snapshot["handshake_refusals"] = sentences.rows(
        snapshot.get("handshake_refusals"), "reason")
    table("alerts", "alerts", "summary", "detail")
    table("abuse", "nodes", "reason")
    table("behaviour", "rules", "summary")
    table("behaviour", "notices", "summary")
    return sentences.beside(snapshot, "restart_blocked")


class NodeModule:
    """The core's own management surface."""

    NAME = "node"

    OPERATIONS = (
        operation("state", "Everything the console draws about this node",
                  remote=True, timeout=_READ),
        operation("list", "The nodes this one is linked to, or has heard of",
                  [param("scope", "choice", choices=("active", "known")),
                   param("query", "text", required=False, default=""),
                   param("limit", "count", required=False,
                         default=listing.DEFAULT_LIMIT,
                         limit=listing.MAX_LIMIT),
                   param("offset", "count", required=False, default=0)],
                  remote=True, timeout=_READ),
        operation("ping", "Ping every authenticated peer now",
                  changes=True, remote=True, timeout=_READ),
        operation("ping_node", "Ping one known node and measure the round trip",
                  [param("node", "node")], remote=True, timeout=_PING_NODE),
        operation("forget", "Drop a node's addresses, sessions and live link",
                  [param("node", "node")], changes=True, remote=True,
                  timeout=_READ),
        operation("rootcert", "This node's self-signed root certificate, hex",
                  remote=True, timeout=_READ),
        operation("restart", "Stop this node properly and come back",
                  [param("confirm", "flag")],
                  changes=True, remote=True, timeout=_READ),
        operation("speedtest", "Measure the link to one node by loading it",
                  [param("node", "node"),
                   param("bundle", "flag", required=False, default=False,
                         help="load every direct link of the node's bundle at once"),
                   param("profile", "choice", required=False, default="bulk",
                         choices=("bulk", "default"),
                         help="bulk: the links set up for throughput (the default); "
                              "default: as undeclared traffic finds them")],
                  remote=True, background=True, timeout=_SPEEDTEST),
        operation("retry", "Dial a node's known addresses now",
                  [param("node", "node"),
                   param("uri", "line", required=False, default="")],
                  changes=True, remote=True, background=True,
                  timeout=_RETRY),
    )

    def __init__(self, context) -> None:
        self._context = context

    @property
    def _node(self):
        return self._context.node

    def _ask(self, coro, timeout: float):
        """Run something on the node's loop, and phrase its refusals.

        The node being stopped or slow is already ``unavailable``
        (:meth:`Context.ask`). What is added here is the other half: a value
        the node itself rejected is the *caller's* mistake, and telling an
        operator "the node did not answer" about an id they mistyped sends them
        looking at the wrong thing."""
        return self._context.run(coro, timeout, "the node",
                                 mistakes=(PseudoError,))

    # -- reading ----------------------------------------------------------

    def op_state(self) -> dict:
        snapshot = self._ask(self._node.console_snapshot(), _READ)
        if not isinstance(snapshot, dict):
            raise ControlError("unavailable", "the node did not answer")
        snapshot["server_time"] = time.time()
        snapshot["apps"] = self._context.apps()
        snapshot["version"] = updater.__version__
        # Whether a restart would come back. The page needs it to decide
        # between offering the action and saying why not — so it is that
        # question, asked of `restart_plan`, not the narrower "is a service
        # manager watching?" it once was.
        can, why = updater.restart_possible()
        snapshot["can_restart"] = can
        snapshot["restart_blocked"] = why
        # The settings a restart is still needed for: kept by the node, so a
        # reload of the page does not make them look in force.
        snapshot["restart_needed"] = self._context.in_force.waiting()
        snapshot["reachable"] = reachable(snapshot)
        return _said(snapshot)

    def op_list(self, scope: str, query: str, limit: int, offset: int) -> dict:
        """One page of the table, sorted, filtered and counted here.

        The **active** scope answers one row per *link*, and a node may hold
        several — so it is paged by node. Paging by link would show one node
        twice across a boundary, once with each half, and would count links
        under a heading that says nodes."""
        if len(query or "") > listing.MAX_QUERY:
            # The `text` kind's own ceiling is wider than a search box needs,
            # and `listing.MAX_QUERY` is the figure the HTTP door already
            # enforces — one bound for the question, wherever it is asked.
            raise ControlError("bad_request",
                               f"a query is at most {listing.MAX_QUERY} characters")
        rows = self._ask(on_loop(self._node.console_nodes, scope), _READ)
        if scope == "known":
            rows.sort(key=lambda item: (item["seen_ago"], item["id"]))
        else:
            rows.sort(key=lambda item: (
                item["id"], item.get("transport") or "",
                item.get("is_client_side", False),
                tuple(item.get("addresses", ()))))
        matched = [item for item in rows
                   if listing.matches(item, (query or "").casefold())]
        limit = limit or listing.DEFAULT_LIMIT
        if scope == "active":
            page, total = listing.page_by_node(matched, offset, limit)
        else:
            page, total = matched[offset:offset + limit], len(matched)
        # What each address answered: the only sentences in the table, and only
        # on the page of it that leaves.
        page = [dict(row, address_status=sentences.rows(
                    row["address_status"], "detail"))
                if isinstance(row, dict) and row.get("address_status") else row
                for row in page]
        return {"items": page, "total": total, "limit": limit, "offset": offset}

    def op_rootcert(self) -> dict:
        return {"cert_hex": self._ask(
            on_loop(self._node.console_root_cert_hex), _READ)}

    # -- acting -----------------------------------------------------------

    def op_ping(self) -> dict:
        return {"ok": True, **self._ask(self._node.console_ping_peers(), _READ)}

    def op_speedtest(self, node: str, bundle: bool = False,
                     profile: str = "bulk") -> dict:
        """What this link actually carries, rather than what it is called.

        The charter names a speed principle and a figure to beat, and nothing
        measured either — every other reading here watches a link rather than
        loading one. This is the one that spends it, so it is bounded by the
        node (`node._SPEED_MAX_BYTES`, `_SPEED_MAX_SECONDS`) and refused
        outright without a direct authenticated link."""
        return self._ask(self._node.console_speedtest(node, bool(bundle), profile),
                         _SPEEDTEST)

    def op_ping_node(self, node: str) -> dict:
        return self._ask(self._node.console_ping_node(node), _PING_NODE)

    def op_forget(self, node: str) -> dict:
        forgotten = self._ask(self._node.console_forget_node(node), _READ)
        if not forgotten:
            # Not an error worth a code of its own: the node is not known here,
            # which is the state the caller was asking for.
            raise ControlError("not_found", "this node is not known here")
        return {"ok": True}

    def op_restart(self, confirm: bool) -> dict:
        """Restart this node, if something will bring it back.

        The gate is not the point of interest — the answer is. A console that
        says "restarting" and leaves the operator with a stopped node is worse
        than one that refuses, so the refusal is explicit and names the reason
        it came back with.

        Driven from another console this arrives at the *managed* node, which
        is exactly right: the operator asked to restart that machine, and it is
        that machine's service manager that answers for it."""
        if confirm is not True:
            raise ControlError("bad_request", "confirmation required")
        can, why = updater.restart_possible()
        if not can:
            raise ControlError("conflict",
                               "nothing would start this node again — " + why)
        return {"ok": True, "restarting": self._context.restart()}

    def op_retry(self, node: str, uri: str) -> dict:
        result = self._ask(
            self._node.console_retry_addresses(node, uri or ""), _RETRY)
        if isinstance(result, dict) and not result.get("ok"):
            # The node refuses this for reasons that are all the caller's: an
            # id it does not know, an address that belongs to somebody else,
            # ourselves. So it is `bad_request` and it carries the node's own
            # sentence — the operator needs to read which of the three it was.
            raise ControlError("bad_request", str(result.get("error") or
                                                  "nothing to dial")[:200])
        if not isinstance(result, dict):
            return {"ok": True}
        return dict(result, results=sentences.rows(result.get("results"), "detail"))

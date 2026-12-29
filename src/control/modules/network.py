"""
The ``network`` module: how this node is reachable, and what it does about it.

Everything an operator changes about *addressing* rather than about the mesh:
whether a link may move to a better address of the same node, how priority and
latency share the choice, what a bundle of two links is judged on, whether the
LAN is listened to, which URIs are bound, and "look at the network again".

Two rules run through all of it.

**Applied first, remembered second.** Every setting is applied to the running
node and only then written to the configuration file, so a value the node
refuses never reaches the file — the next start would refuse it too, with
nobody at the keyboard to read why. The file is best effort by design: a node
started without one still applies the change and simply will not remember it,
and the answer says so — every setting here answers ``persisted``, and a
``note`` saying why when that is false.

**Partial, deliberately.** ``network.mlo`` takes seven numbers and applies the
ones it was given. One field typed wrong must not throw away the six typed with
it, which is the same rule the transports' own settings follow.

None of it decides who may talk to this node — that is the trust module and the
handshake. This is where it listens and how it chooses between the ways it is
already reachable.
"""
from __future__ import annotations

from ... import config as node_config
from ..context import on_loop
from ..errors import ControlError
from ..params import param
from ..plane import operation
from .settings import load_merged, write_settings

_SET = 10.0
# A probe to every peer, or opening a listener: real work on the loop, still
# bounded by the node itself.
_PROBE = 12.0
# The four cadence bounds, in the order the node reports them back.
_KEEPALIVE = ("fast_min", "fast_max", "slow_min", "slow_max")


def _optional(name: str, kind: str, **extra):
    """A field that means "leave this alone" when it is absent.

    ``None`` rather than a default value: a partial update has to be able to
    tell "not given" from "given as what it already was", or every call would
    silently rewrite the six fields it did not mention."""
    return param(name, kind, required=False, default=None, **extra)


class NetworkModule:
    """Addressing, reachability and the shape of a bundle."""

    NAME = "network"

    OPERATIONS = (
        operation("probe", "Ask peers whether this node is reachable",
                  changes=True, remote=True, timeout=_PROBE),
        operation("recheck", "Look at the attached networks again",
                  changes=True, remote=True, timeout=_SET),
        operation("dynamic", "Move a link to a better address of the same node",
                  [param("enabled", "flag")],
                  changes=True, remote=True, timeout=_SET),
        operation("balance", "How priority and latency share the choice (0-100)",
                  [param("value", "count")],
                  changes=True, remote=True, timeout=_SET),
        operation("mlo", "Multi-link operation, and the cadence it may use",
                  [_optional("always", "flag"), _optional("skew_ms", "count"),
                   _optional("drop_percent", "count"),
                   _optional("keepalive_fast_min", "count"),
                   _optional("keepalive_fast_max", "count"),
                   _optional("keepalive_slow_min", "count"),
                   _optional("keepalive_slow_max", "count")],
                  changes=True, remote=True, timeout=_SET),
        operation("punch", "Try to open a path through a NAT",
                  [param("enabled", "flag")],
                  changes=True, remote=True, timeout=_SET),
        operation("punch_keepalive", "Keep an opened path from closing again",
                  [param("enabled", "flag")],
                  changes=True, remote=True, timeout=_SET),
        operation("punch_open", "Open one path to an address, by hand",
                  [param("host", "line"), param("port", "count")],
                  changes=True, remote=True, timeout=_PROBE),
        operation("discovery", "Listen for nodes on the local network",
                  [param("enabled", "flag")],
                  changes=True, remote=True, timeout=_SET),
        operation("udp", "Start or stop the UDP listener",
                  [param("action", "choice", choices=("start", "stop")),
                   _optional("port", "count")],
                  changes=True, remote=True, timeout=_SET),
        operation("listen", "Bind another URI",
                  [param("uri", "line")],
                  changes=True, remote=True, timeout=_SET),
        operation("unlisten", "Stop listening on a URI",
                  [param("uri", "line")],
                  changes=True, remote=True, timeout=_SET),
    )

    def __init__(self, context) -> None:
        self._context = context

    @property
    def _node(self):
        return self._context.node

    def _remember(self, **updates) -> dict:
        """Write what was just applied. Best effort, and never the reason a
        change fails — but the answer carries what came of it."""
        saved, note = write_settings(self._context.config_path, updates)
        return {"persisted": saved, "note": note}

    def _apply(self, call, *args, timeout: float = _SET):
        try:
            return self._context.ask(on_loop(call, *args), timeout)
        except ControlError:
            raise
        except (TypeError, ValueError) as exc:
            # The node's own sentence about the value it was given. It is the
            # caller's mistake, and it is the one thing they need to read.
            raise ControlError("bad_request", str(exc)[:200]) from None
        except Exception as exc:
            raise ControlError("failed", f"{type(exc).__name__}") from None

    # -- reachability ------------------------------------------------------

    def op_probe(self) -> dict:
        sent = self._context.ask(self._node.probe_reachability(), _PROBE)
        return {"ok": True, "sent": sent}

    def op_recheck(self) -> dict:
        return {"ok": bool(self._apply(self._node.console_recheck_net))}

    # -- how a link is chosen ---------------------------------------------

    def op_dynamic(self, enabled: bool) -> dict:
        self._apply(self._node.set_dynamic_address, enabled)
        return {"ok": True, "enabled": enabled,
                **self._remember(dynamic_address=enabled)}

    def op_balance(self, value: int) -> dict:
        applied = self._apply(self._node.set_transport_balance, value)
        kept = self._remember(transport_balance=applied)
        # Read back on the loop like everything else: the order this produced
        # is the answer, and reading it from this thread would be reading a
        # list another coroutine may be halfway through rebuilding.
        return {"ok": True, "value": applied,
                "preference": self._apply(self._node.transport_preference),
                **kept}

    def op_mlo(self, always, skew_ms, drop_percent, keepalive_fast_min,
               keepalive_fast_max, keepalive_slow_min, keepalive_slow_max) -> dict:
        taken: dict = {}
        if always is not None:
            self._apply(self._node.set_mlo_always, always)
            taken["mlo_always"] = always
        judged = {name: value for name, value in
                  (("skew_ms", skew_ms), ("drop_percent", drop_percent))
                  if value is not None}
        if judged:
            applied = self._apply(
                lambda: self._node.set_mlo_settings(**judged))
            taken.update({f"mlo_{name}": value
                          for name, value in applied.items()})
        cadence = {name: value for name, value in
                   zip(_KEEPALIVE, (keepalive_fast_min, keepalive_fast_max,
                                    keepalive_slow_min, keepalive_slow_max))
                   if value is not None}
        if cadence:
            try:
                bounds = self._apply(lambda: self._node.set_keepalive_bounds(
                    **{f"{name}_ms": value for name, value in cadence.items()},
                    strict=True))
            except ControlError:
                # What was taken before this refusal is running, so it is kept.
                if taken:
                    self._remember(**taken)
                raise
            taken.update({f"keepalive_{name}_ms": value for name, value in
                          zip(_KEEPALIVE, bounds.as_tuple())})
        return {"ok": True, "mlo": self._apply(self._node.mlo_status),
                **(self._remember(**taken) if taken else {})}

    # -- holes through a NAT ----------------------------------------------

    def op_punch(self, enabled: bool) -> dict:
        applied = self._apply(self._node.console_set_punch_enabled, enabled)
        return {"ok": True, "enabled": applied,
                **self._remember(no_punch=not applied)}

    def op_punch_keepalive(self, enabled: bool) -> dict:
        applied = self._apply(self._node.console_set_punch_keepalive, enabled)
        return {"ok": True, "keepalive": applied,
                **self._remember(punch_keepalive=applied)}

    def op_punch_open(self, host: str, port: int) -> dict:
        result = self._apply(self._node.console_open_hole, host, int(port),
                             timeout=_PROBE)
        return {"ok": True, **(result if isinstance(result, dict) else {})}

    # -- what is listened to ----------------------------------------------

    def op_discovery(self, enabled: bool) -> dict:
        started = (self._node.start_lan_discovery() if enabled
                   else self._node.stop_lan_discovery())
        try:
            self._context.ask(started, _SET)
        except ControlError:
            raise
        except Exception as exc:
            raise ControlError("failed", str(exc)[:200]) from None
        if enabled and getattr(self._node, "_lan_discovery", self) is None:
            # The node does not raise for a port it could not open.
            raise ControlError("failed", "the discovery port could not be opened")
        return {"ok": True, "enabled": enabled,
                **self._remember(lan_discovery=enabled)}

    def op_udp(self, action: str, port) -> dict:
        if action == "stop":
            self._run(self._node.console_stop_udp())
            return {"ok": True, **self._remember(no_udp=True)}
        # No port is not a default here: the node decides what "the UDP
        # port" is, and inventing one would bind something nobody asked for.
        if port is None:
            raise ControlError("bad_request", "a port is required to start")
        self._run(self._node.console_start_udp(int(port)))
        # A node already listening keeps the port it has, and says nothing.
        bound = self._apply(self._node.udp_port)
        if bound != int(port):
            raise ControlError(
                "conflict", f"this node already listens on UDP port {bound} — "
                "stop it first" if bound else "that UDP port could not be opened")
        return {"ok": True, **self._remember(udp=bound, no_udp=False)}

    def op_listen(self, uri: str) -> dict:
        self._run(self._node.console_add_listen(uri))
        return {"ok": True, **self._remember_listener(uri, True)}

    def op_unlisten(self, uri: str) -> dict:
        if not self._run(self._node.console_remove_listen(uri)):
            raise ControlError("not_found", "this node does not listen on that")
        return {"ok": True, **self._remember_listener(uri, False)}

    def _remember_listener(self, uri: str, wanted: bool) -> dict:
        """One listener, in whichever setting the launcher will read it from.

        The first TCP address, veil and the spool each have a setting of their
        own; everything else is in ``also_listen``."""
        path = self._context.config_path
        if not path:
            return self._remember()
        merged, _problems = load_merged(path)
        own = {f"tcp://{merged['listen']}": ("no_listen", not wanted)}
        for scheme in ("veil", "spool"):
            if merged[scheme]:
                own[f"{scheme}://{merged[scheme]}"] = (
                    scheme, merged[scheme] if wanted else None)
        if uri in own:
            name, value = own[uri]
            return self._remember(**{name: value})
        others = str(merged["also_listen"] or "").split()
        if not wanted and uri not in others:
            # Nothing to take out: whoever asked for it was the command line.
            return {"persisted": False, "note": "not in the configuration file "
                    "— a restart may listen on it again"}
        others = [entry for entry in others if entry != uri]
        try:
            return self._remember(also_listen=node_config.validate(
                "also_listen", " ".join(others + [uri] if wanted else others)))
        except node_config.ConfigError as exc:
            return {"persisted": False, "note": f"not stored — {exc}"}

    def _run(self, coro):
        """A coroutine of the node's, with its refusals phrased for a caller."""
        try:
            return self._context.ask(coro, _SET)
        except ControlError:
            raise
        except (TypeError, ValueError) as exc:
            raise ControlError("bad_request", str(exc)[:200]) from None
        except Exception as exc:
            raise ControlError("failed", f"{type(exc).__name__}") from None

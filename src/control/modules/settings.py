"""
The ``config`` and ``transports`` modules: what this node is set to.

Both write the same file, and until now three different pieces of the console
each loaded it, merged it over the defaults and wrote it back — the settings
form, the pseudo, the transport fields, plus one live toggle at a time. Four
copies of "load, merge, save", which is four chances for one of them to write a
file the node would then refuse to start on. There is one here
(:func:`write_settings`), and the console's remaining routes use it too.

Nothing about the *meaning* of a value is decided in this module.
``config.apply_edits`` validates a setting and ``TransportManager.configure``
validates a transport field; they are the authority, and a plane that
second-guessed them would be a second, quieter set of rules.

**Applied first, stored second** for a transport: a value the transport refuses
must never reach the file, or the next start would refuse it too — with nobody
at the keyboard to read why. And the file is best effort by design: a node
started without one still applies the change to the running process, it simply
will not remember it, and the answer says so rather than letting the page imply
otherwise.
"""
from __future__ import annotations

import inspect
import os
import socket
import threading

from ... import config as node_config
from ... import power
from ... import transport as transport_option
from ... import updater
from ...transports.contract import OptionError
from ...transports.manager import TransportError
from .. import revision as revisions
from .. import said
from ..causes import cause_of, explain, phrase
from ..context import on_loop
from ..errors import ControlError
from ..params import param
from ..plane import app_of, operation, reaches

_FILE = 10.0            # reading or writing the configuration file
_CONFIGURE = 10.0       # applying one transport's settings on the loop
_LIVE = 15.0            # applying a whole form to the running node

# Which right an edit needs, setting by setting. `manage` drives a node; what a
# node *trusts* — whose code it takes, what it signs in its own name, whose word
# it counts, who can reach the door it is managed through — is `govern`'s, and a
# setting that decides one of those would otherwise be that decision under
# another name. The list is of the ones `manage` may write: a setting added
# tomorrow and not named here needs `govern` until somebody decides otherwise.
MANAGED = frozenset({
    "listen", "no_listen", "also_listen", "udp", "no_udp", "stun", "no_punch",
    "punch_keepalive", "lan_discovery", "transport_balance", "dynamic_address",
    "route_hold_minutes", "leaf_size", "finger_links", "link_idle_minutes",
    "mlo_always", "mlo_skew_ms", "mlo_drop_percent",
    "keepalive_fast_min_ms", "keepalive_fast_max_ms",
    "keepalive_slow_min_ms", "keepalive_slow_max_ms",
    "veil", "spool", "pseudo", "language", "no_chat", "fleet",
    "update_check_minutes", "update_when_active", "recommend_version",
})
# The same question asked of an app, whose rights are permissions rather than a
# distance: what decides this machine's program is `control.updates`, and what
# decides whose word counts is `control.trust`, never `control.config`.
_APP_NEEDS = {"updates": "control.updates",
              "release_quorum": "control.updates",
              "release_auto_publish": "control.updates",
              "update_branch": "control.updates",
              "no_abuse_gossip": "control.trust"}

# How the live settings reach the node, in groups. A group is applied in one
# call because its members only make sense together: the four keepalive bounds
# are sorted into shape by `mlo.clamp_bounds`, so moving them one at a time
# would clamp each against the old neighbours and land somewhere neither the
# old nor the new set describes. `tests/test_config_live.py` holds the union of
# these to `config.LIVE` exactly — a setting marked live with nothing applying
# it would be a console promising what the node never does.
_KEEPALIVE = ("keepalive_fast_min_ms", "keepalive_fast_max_ms",
              "keepalive_slow_min_ms", "keepalive_slow_max_ms")
_MLO = ("mlo_skew_ms", "mlo_drop_percent")
_UPDATES = {"update_check_minutes": "check_minutes",
            "update_when_active": "when_active",
            "release_quorum": "quorum",
            "release_auto_publish": "auto_publish",
            "recommend_version": "recommend"}
# Read from the file each time it is needed (`updater.update_branch`), so
# writing the file is the whole of applying it.
_FROM_FILE = ("updates", "update_branch", "language")
LIVE_GROUPS = (_KEEPALIVE, _MLO, tuple(_UPDATES), _FROM_FILE,
               ("no_punch",), ("punch_keepalive",), ("lan_discovery",),
               ("transport_balance",), ("dynamic_address",),
               ("mlo_always",), ("pseudo",), ("no_abuse_gossip",),
               ("route_hold_minutes",), ("leaf_size", "finger_links", "link_idle_minutes"))


async def apply_live(node, values: dict, changed,
                     refused: set | None = None) -> tuple[dict, list]:
    """Put the ``changed`` live settings into force. ``(adjusted, problems)``.

    ``adjusted`` is what the node actually took where that differs from what
    was asked (keepalive bounds sorted into shape), so the file can record what
    is running rather than what was typed. A setting the node refuses is a
    problem named for the form, never an exception: one refusal must not leave
    the rest of a form half applied with nothing said. Its settings are added
    to ``refused``: what is not running must not be remembered as if it were."""
    changed = set(changed) & node_config.LIVE
    adjusted: dict = {}
    problems: list = []

    async def attempt(label, call, *names):
        try:
            result = call()
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as exc:                    # noqa: BLE001 — reported
            problems.append(f"{label}: {phrase(exc, f'applying {label}')}")
            if refused is not None:
                refused.update(changed.intersection(names or (label,)))
            return None

    if changed & set(_KEEPALIVE):
        bounds = await attempt("keepalive", lambda: node.set_keepalive_bounds(
            **{name[len("keepalive_"):]: values[name] for name in _KEEPALIVE}),
            *_KEEPALIVE)
        if bounds is not None:
            adjusted.update(zip(_KEEPALIVE, bounds.as_tuple()))
    if changed & set(_MLO):
        judged = await attempt("mlo", lambda: node.set_mlo_settings(
            skew_ms=values["mlo_skew_ms"],
            drop_percent=values["mlo_drop_percent"]), *_MLO)
        if judged:
            adjusted.update({"mlo_skew_ms": judged["skew_ms"],
                             "mlo_drop_percent": judged["drop_percent"]})
    if changed & set(_UPDATES):
        # Only what changed: the rest of the file may disagree with the running
        # node, and whoever moved the cadence did not ask for that to be settled.
        await attempt("updates", lambda: node.set_update_policy(
            **{_UPDATES[name]: values[name] for name in _UPDATES
               if name in changed}), *_UPDATES)
    if "mlo_always" in changed:
        await attempt("mlo_always", lambda: node.set_mlo_always(values["mlo_always"]))
    if "route_hold_minutes" in changed:
        await attempt("route_hold_minutes",
                      lambda: node.set_route_hold(values["route_hold_minutes"] * 60))
    if changed & {"leaf_size", "finger_links", "link_idle_minutes"}:
        await attempt("link budget", lambda: node.set_link_budget(
            leaf_size=values["leaf_size"], finger_links=values["finger_links"],
            idle_minutes=values["link_idle_minutes"]),
            "leaf_size", "finger_links", "link_idle_minutes")
    if "dynamic_address" in changed:
        await attempt("dynamic_address",
                      lambda: node.set_dynamic_address(values["dynamic_address"]))
    if "transport_balance" in changed:
        await attempt("transport_balance",
                      lambda: node.set_transport_balance(values["transport_balance"]))
    if "no_punch" in changed:
        await attempt("no_punch",
                      lambda: node.console_set_punch_enabled(not values["no_punch"]))
    if "punch_keepalive" in changed:
        await attempt("punch_keepalive",
                      lambda: node.console_set_punch_keepalive(values["punch_keepalive"]))
    if "lan_discovery" in changed:
        await attempt("lan_discovery", lambda: (
            node.start_lan_discovery() if values["lan_discovery"]
            else node.stop_lan_discovery()))
    if "no_abuse_gossip" in changed:
        await attempt("no_abuse_gossip",
                      lambda: node.set_abuse_gossip(not values["no_abuse_gossip"]))
    if "pseudo" in changed:
        adopted = await attempt("pseudo", lambda: node.set_pseudo(values["pseudo"]))
        if adopted is not None:
            adjusted["pseudo"] = adopted
    return adjusted, problems


def load_merged(path: str):
    """``(values over the defaults, problems)`` — read on every call.

    Never cached: the file can be edited by hand, and a page showing what the
    node was started with rather than what the file now says would be actively
    misleading."""
    values, problems = node_config.load(path)
    merged = node_config.defaults()
    merged.update(values)
    return merged, problems


def write_settings(path: str, updates: dict):
    """Merge ``updates`` into the file. ``(saved, problem)``, never raises.

    The single "remember this" for the whole product. Best effort: the change
    has already been applied to the running node by whoever called, and losing
    it on the next start is worth *saying*, never worth refusing the change
    over."""
    if not path:
        return False, "not stored — this node has no configuration file"
    try:
        # Only these, under the file's lock: what another tab or a hand has
        # changed since is not this caller's to put back.
        node_config.update(path, updates)
    except Exception as exc:
        return False, _not_written(exc)
    return True, ""


def _not_written(exc: BaseException) -> str:
    return ("could not write the configuration: "
            + phrase(exc, "writing the configuration"))[:200]


FIXED = "fixed at launch: the command line that starts this node sets it"


def remember(context, updates: dict) -> tuple[bool, str]:
    """Keep what the running node has just taken. ``(kept, why not)``.

    A setting the command line gives is not written: the next start would not
    read it, so the file would claim something that is never true."""
    fixed = sorted(name for name in updates if name in context.in_force.fixed)
    context.in_force.took({name: updates[name] for name in fixed})
    kept = {name: value for name, value in updates.items() if name not in fixed}
    if kept or not fixed:
        saved, note = write_settings(context.config_path, kept)
        if not saved:
            return False, note
        context.in_force.took(kept)
    if fixed:
        return False, (f"in force until the next start — {', '.join(fixed)}: "
                       f"{FIXED}")[:200]
    return True, ""


_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_ANYWHERE = ("0.0.0.0", "::")


def _refuses_to_open(kind, host: str, port: int) -> OSError | ValueError | None:
    """Why a socket could not be opened there, tried and closed at once."""
    host = host.strip("[]")
    try:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET,
                           kind) as probe:
            if kind == socket.SOCK_STREAM and os.name == "posix":
                # As the console's own server does: a port a closed connection
                # still lingers on is free to it. (Elsewhere it means "steal".)
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((host, port))
    except (OSError, ValueError) as exc:        # ValueError: no such host name
        return exc
    return None


def _endpoint(address: str) -> tuple[str, int]:
    host, _, port = address.rpartition(":")
    return host.strip("[]"), int(port)


def _tcp_entries(value) -> list:
    """The TCP listeners of ``also_listen``, as ``host:port``."""
    return [uri[len("tcp://"):] for uri in str(value or "").split()
            if uri.startswith("tcp://")]


def _listened_ports(node) -> set:
    """The TCP ports this node holds itself, and would let go of."""
    ports = set()
    for uri in getattr(node, "listening_uris", list)():
        if uri.startswith("tcp://"):
            try:
                ports.add(_endpoint(uri[len("tcp://"):])[1])
            except ValueError:
                pass
    return ports


def address_problems(node, held, before: dict, merged: dict) -> list:
    """The changed addresses this machine cannot open, phrased for the form.

    ``held`` is where the console answers now. A port this very node holds is
    no obstacle — it lets go of it on the way to the new setting — so only the
    address is tried then. Blocking (a name may have to be resolved): called
    from a server thread, like every operation."""
    def moved(*names) -> bool:
        return any(merged.get(name) != before.get(name) for name in names)

    problems: list = []
    console_held = {held[1]} if held else set()
    listened = _listened_ports(node)

    def try_tcp(name: str, host: str, port: int, port_name: str,
                ours: set) -> None:
        # The address alone first, so that the one of the two that is wrong is
        # the one that is named.
        exc = _refuses_to_open(socket.SOCK_STREAM, host, 0)
        if exc is not None:
            problems.append(f"{name}: {host} cannot be opened on this machine "
                            f"({explain(exc) if isinstance(exc, OSError) else 'not a usable address'})")
        elif port not in ours:
            exc = _refuses_to_open(socket.SOCK_STREAM, host, port)
            if exc is not None:
                problems.append(f"{port_name}: {port} cannot be opened "
                                f"({explain(exc)})")

    host, port = merged["console_host"], merged["console_port"]
    listen_host, listen_port = _endpoint(merged["listen"])
    listens = not merged["no_listen"]
    if moved("console_host", "console_port", "listen", "no_listen") \
            and listens and port == listen_port \
            and (host == listen_host or host in _ANYWHERE
                 or listen_host in _ANYWHERE):
        problems.append(f"console_port: {port} is the port the node listens on")
    else:
        others = _tcp_entries(merged.get("also_listen"))
        if moved("console_host", "console_port"):
            staying = {_endpoint(entry)[1] for entry in others}
            if listens:
                staying.add(listen_port)
            try_tcp("console_host", host, port, "console_port",
                    console_held | (listened - staying))
        ours = listened | (console_held if moved("console_port") else set())
        if listens and moved("listen", "no_listen"):
            try_tcp("listen", listen_host, listen_port, "listen", ours)
        known = set(_tcp_entries(before.get("also_listen")))
        for entry in others:
            if entry not in known:
                try_tcp("also_listen", *_endpoint(entry), "also_listen", ours)
    if (moved("no_tls", "console_host") and merged["no_tls"]
            and host not in _LOOPBACK):
        problems.append("no_tls: without TLS the console password would cross "
                        "the network in the clear — keep TLS, or set "
                        "console_host to 127.0.0.1")
    udp = merged["udp"]
    if (moved("udp", "no_udp") and not merged["no_udp"]
            and udp != node.udp_port()):
        exc = _refuses_to_open(socket.SOCK_DGRAM, "0.0.0.0", udp)
        if exc is not None:
            problems.append(f"udp: {udp} cannot be opened ({explain(exc)})")
    return problems


class ConfigModule:
    """The node's configuration file, as the settings page edits it."""

    NAME = "config"

    OPERATIONS = (
        operation("get", "The configuration file, its values and its problems",
                  remote=True, timeout=_FILE, wants_origin=True),
        operation("save", "Apply what a running node can take, write the file",
                  [param("settings", "document"),
                   param("revision", "line", required=False, default="",
                         help="what config.get answered the page that asks")],
                  changes=True, remote=True, timeout=_LIVE, wants_origin=True),
        operation("profile", "Move to one of the ten consumption/performance steps",
                  [param("step", "count")],
                  changes=True, remote=True, timeout=_LIVE),
    )

    def __init__(self, context) -> None:
        self._context = context
        self._saving = threading.Lock()
        self._replaced = revisions.Replaced()

    def _may_write(self, origin: str, name: str) -> bool:
        """May ``origin`` change this setting? :data:`MANAGED` says why some
        need more than the operation itself does."""
        if name in MANAGED:
            return True
        app_hex = app_of(origin)
        if app_hex:
            need = _APP_NEEDS.get(name)
            perms = self._context.provided("perms")
            return need is None or (perms is not None
                                    and perms.allows(app_hex, need))
        return reaches(origin, {"reach": "govern"})

    def op_get(self, origin: str) -> dict:
        path = self._context.config_path
        force = self._context.in_force
        if not path:
            return {"available": False,
                    "reason": "this node was not started from a configuration file",
                    "profiles": power.describe()}
        merged, problems = load_merged(path)
        self._replaced.see(merged)
        # A setting the command line gives is shown as it is, not as the file
        # would have it.
        in_force = {**merged, **{name: force.value(name) for name in force.fixed}}
        shown = node_config.public(in_force)
        for row in shown:
            # What this console may not write is shown and not offered.
            row["fixed_by_launch"] = row["name"] in force.fixed
            row["editable"] = (row["editable"] and not row["fixed_by_launch"]
                               and self._may_write(origin, row["name"]))
        waiting = force.waiting()
        return said.lists({
                "available": True,
                "path": path,
                "settings": shown,
                "revision": revisions.of(merged),
                "fixed_by_launch": sorted(force.fixed),
                "problems": problems[:16],
                "profile": power.match(in_force),
                "profiles": power.describe(),
                "restart_needed": waiting,
                "restart_required": bool(waiting),
                "can_restart": updater.restart_possible()[0]})

    def op_save(self, settings: dict, origin: str, revision: str = "") -> dict:
        """Every field validated before anything is applied or written.

        A rejected value leaves the stored one alone, so one bad entry in a
        form can never produce a file the node would refuse to start on. What
        a running node can take (`config.LIVE`) is applied to it first; the
        rest waits for a restart, and the answer names those so the page can
        say so beside each one rather than once for the whole form.

        ``revision`` is what `config.get` answered the page that asks: a
        setting changed since is refused rather than put back
        (`src/control/revision.py`)."""
        path = self._context.config_path
        if not path:
            raise ControlError(
                "conflict", "this node was not started from a configuration file")
        # One save at a time, from the look to the write: of two crossing, both
        # would find their revision current.
        if not self._saving.acquire(timeout=_LIVE):
            raise ControlError("unavailable", "another change to the settings "
                               "is still being applied — try again")
        try:
            return self._save(path, settings, revision, origin)
        finally:
            self._saving.release()

    def _save(self, path: str, settings: dict, revision: str,
              origin: str) -> dict:
        before, _problems = load_merged(path)
        self._replaced.see(before)
        merged, rejected = node_config.apply_edits(before, settings)
        self._keep_fixed(before, merged)
        self._keep_changed(revision, settings, before, merged)
        web = self._context.provided("web")
        rejected += address_problems(self._context.node, web and web.bound(),
                                     before, merged)
        if rejected:
            # The sentence *and* the list: a form has to mark the two fields
            # that were wrong and leave the rest of what was typed alone.
            raise ControlError("bad_request", "some settings were refused",
                               {"rejected": rejected[:16]})
        # What *changes*, not what was sent: a form sends back every field it
        # was shown, and leaving a value alone takes no right at all.
        beyond = sorted(name for name in node_config.SETTINGS
                        if merged.get(name) != before.get(name)
                        and not self._may_write(origin, name))
        if beyond:
            need = "this app's permissions do not cover it" if app_of(origin) \
                else "needs the govern capability"
            raise ControlError("refused", "some settings were refused",
                               {"rejected": [f"{name}: {need}"
                                             for name in beyond[:16]]})
        return self._commit(path, before, merged)

    def _keep_fixed(self, before: dict, merged: dict) -> None:
        """Refuse a setting the command line gives: saved, it would change
        nothing now and nothing at the next start. Sent back as it is shown,
        it is not a change."""
        force = self._context.in_force
        asked = []
        for name in sorted(force.fixed):
            if merged.get(name) == before.get(name):
                continue
            if merged[name] != force.value(name):
                asked.append(name)
            merged[name] = before[name]
        if asked:
            raise ControlError(
                "conflict", "some settings are fixed by the command line that "
                "starts this node, and can only be changed there",
                {"rejected": [f"{name}: {FIXED}" for name in asked[:16]],
                 "fixed_by_launch": asked})

    def _keep_changed(self, revision: str, sent, before: dict,
                      merged: dict) -> None:
        """Refuse what would undo a change the page has not seen."""
        asked = [name for name in node_config.SETTINGS
                 if merged.get(name) != before.get(name)]
        if revision:
            try:
                moved = revisions.moved_since(revision, before, asked)
            except ValueError as exc:
                raise ControlError("bad_request", str(exc)) from None
        else:
            moved = self._replaced.put_back(sent, before, merged)
        if moved:
            raise ControlError(
                "conflict", "some settings were changed since this page read "
                "them — reload it to see them, then make the change again",
                {"conflicts": [{"name": name, "value": before[name]}
                               for name in moved],
                 "rejected": [f"{name}: changed since this page read it"
                              for name in moved[:16]],
                 "revision": revisions.of(before)})

    def op_profile(self, step: int) -> dict:
        """One step of the consumption/performance bar: a set of live settings
        chosen together, applied and remembered like any other edit."""
        path = self._context.config_path
        try:
            values = power.values_for(step)
        except ValueError as exc:
            raise ControlError("bad_request", str(exc)) from None
        if not path:
            # Still applied: a node with no file can be told how to behave, it
            # simply will not remember it — and the answer says so.
            merged = node_config.defaults()
            merged.update(values)
            _adjusted, problems, _refused = self._apply(merged, values)
            return said.lists(said.beside({
                "saved": False, "profile": int(step), "applied": sorted(values),
                "problems": problems,
                "note": "not stored — this node has no configuration file"}, "note"))
        with self._saving:
            before, _problems = load_merged(path)
            self._replaced.see(before)
            force = self._context.in_force
            held = sorted(name for name in values if name in force.fixed
                          and values[name] != force.value(name))
            merged = {**before, **{name: value for name, value in values.items()
                                   if name not in force.fixed}}
            answer = self._commit(path, before, merged)
        answer["problems"] += [f"{name}: {FIXED}" for name in held]
        answer["profile"] = power.match(
            {**merged, **{name: force.value(name) for name in force.fixed}})
        return said.lists(answer)

    def _tell_apps(self, code: str) -> None:
        """Hand the apps the language just chosen; they hear it as the file now
        says it. An app that cannot take it must not fail the save."""
        host = self._context.host()
        if host is not None:
            try:
                host.set_language(code)
            except Exception:
                pass

    def _apply(self, merged: dict, changed):
        refused: set = set()
        adjusted, problems = self._context.ask(
            apply_live(self._context.node, merged, changed, refused), _LIVE)
        return adjusted, problems, refused

    def _commit(self, path: str, before: dict, merged: dict) -> dict:
        """Applied first, stored second — the rule every other setting here
        follows — and only what actually changed is listed, or written: the
        file may have moved on while the node was applying."""
        changed = {name for name in node_config.SETTINGS
                   if merged.get(name) != before.get(name)}
        live = sorted(changed & node_config.LIVE)
        remember = {name: merged[name] for name in changed}
        problems: list = []
        if live:
            adjusted, problems, refused = self._apply(merged, live)
            merged.update(adjusted)
            remember.update(adjusted)
            # Written, it would be in force at the next start and not before:
            # the node has just said it cannot take it.
            for name in refused:
                merged[name] = before[name]
                remember.pop(name, None)
            live = [name for name in live if name not in refused]
            if "language" in live:
                self._tell_apps(merged.get("language", ""))
        try:
            node_config.update(path, remember)
        except node_config.ConfigError as exc:
            raise ControlError("failed", str(exc)) from None
        except OSError as exc:
            raise ControlError("failed", _not_written(exc),
                               {"cause": cause_of(exc)}) from None
        force = self._context.in_force
        force.took({name: remember[name] for name in live if name in remember})
        self._replaced.see(load_merged(path)[0])
        waiting = force.waiting()
        updates = self._context.provided("updates")
        if updates is not None and changed & {"updates", "update_check_minutes"}:
            self._context.ask(on_loop(updates.poke), _FILE)   # it reads the file
        return said.lists({
                "saved": True, "path": path,
                "applied": live,
                "pending": [name for name in waiting if name in changed],
                "problems": problems[:16],
                "restart_needed": waiting,
                "restart_required": bool(waiting),
                "can_restart": updater.restart_possible()[0]})


class TransportsModule:
    """What every registered transport takes, and what it is set to.

    The console renders this without knowing a single transport: a medium added
    tomorrow gets a form for free, and one that declares nothing simply does not
    appear. That is the flexibility principle showing up in the management
    plane — the plane knows about *schemes*, never about TCP."""

    NAME = "transports"

    OPERATIONS = (
        operation("options", "What each registered transport declares",
                  remote=True, timeout=_FILE),
        operation("save", "Apply one transport's settings, then store them",
                  [param("scheme", "text"), param("values", "document")],
                  changes=True, remote=True, timeout=_CONFIGURE),
    )

    def __init__(self, context) -> None:
        self._context = context

    @property
    def _manager(self):
        return self._context.node._transport_manager

    def _declaration(self, scheme: str, name: str) -> dict:
        """One field's declaration, for writing its value back as text."""
        for entry in self._manager.options().get(scheme, []):
            if entry["name"] == name:
                return entry
        return {"kind": "text"}

    def op_options(self) -> dict:
        try:
            declared = self._manager.options()
        except Exception:
            declared = {}
        return {"transports": [{"scheme": scheme, "options": fields}
                               for scheme, fields in declared.items()],
                "persisted": bool(self._context.config_path)}

    def op_save(self, scheme: str, values: dict) -> dict:
        result = self._context.run(
            on_loop(self._manager.configure, scheme[:32], values), _CONFIGURE,
            "transport settings", mistakes=(TransportError, OptionError))
        saved, note = self._store()
        return said.lists(said.beside(
            {"ok": not result["rejected"],
             "applied": dict(result["applied"]),
             "rejected": result["rejected"],
             "persisted": saved, "note": note}, "note"))

    def _store(self):
        """Write what is not at its default into the configuration file."""
        path = self._context.config_path
        if not path:
            return False, "not stored — this node has no configuration file"
        try:
            with node_config.locked(path):
                return self._store_locked(path)
        except OSError as exc:
            return False, _not_written(exc)

    def _store_locked(self, path: str):
        """Read the live settings and write them as one step: of two saves
        crossing, the last to write must not be the first to have looked."""
        try:
            manager = self._manager
            rendered = {
                scheme: {name: transport_option.as_text(
                    self._declaration(scheme, name), value)
                    for name, value in fields.items()}
                for scheme, fields in manager.settings().items()}
        except Exception as exc:
            return False, ("could not read the settings back: "
                           + phrase(exc, "reading transport settings"))[:200]
        # What this build has no transport or no field for is not ours to drop.
        declared = manager.options()
        for scheme, fields in (load_merged(path)[0].get("transports") or {}).items():
            known = {entry["name"] for entry in declared.get(scheme, [])}
            for name, raw in fields.items():
                if name not in known:
                    rendered.setdefault(scheme, {}).setdefault(name, raw)
        return write_settings(path, {"transports": rendered})

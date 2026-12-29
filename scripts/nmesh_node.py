"""
Run a MeshNode with the web console attached.

    python scripts/nmesh_node.py [--listen 0.0.0.0:9000] [--console-host 127.0.0.1]
                                   [--console-port 8787] [--no-tls] [--data DIR]

On first run the console password is generated and printed once — save it.
The TLS certificate is self-signed; its SHA-256 fingerprint is printed so you
can verify it in your browser. The console binds to loopback by default; pass
--console-host 0.0.0.0 to reach it from another machine (do this knowingly).
"""
import argparse
import asyncio
import json
import os
import shlex
import signal
import sys
import threading
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

_BOOT_GUARD = None


def _boot_guard():
    """`src/boot_guard.py`, loaded by path and on its own.

    It has to work exactly when the rest of `src` cannot be trusted to import,
    and importing it through the package would import the whole node first."""
    global _BOOT_GUARD
    if _BOOT_GUARD is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "nmesh_boot_guard", os.path.join(ROOT, "src", "boot_guard.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BOOT_GUARD = module
    return _BOOT_GUARD


def _count_this_start() -> None:
    """Count this start against a tree on trial, before anything of it loads.

    `start.sh` counts the starts it makes and says so in the environment; the
    variable is taken out here, so a re-exec after an update — which runs this
    script again without `start.sh` — is counted like any other start. When the
    tree has had its chances and the previous one is back, this process
    replaces itself with that tree's launcher rather than go on with this one."""
    if os.environ.pop("NMESH_BOOT_COUNTED", None) == "1":
        return
    if os.path.basename(os.path.dirname(os.path.realpath(ROOT))) == "versions":
        return          # `boot.py` counted it (Docs/Architecture/updates.md)
    try:
        guard = _boot_guard()
        outcome = guard.begin(ROOT)
    except Exception:
        return          # a guard that cannot run must never be why a node did not
    if outcome == guard.ROLLED_BACK:
        print("  Boot guard    : the new version did not stay up — back on the "
              "previous one", flush=True)
        os.execv(sys.executable, [sys.executable] + sys.argv)


if __name__ == "__main__":
    _count_this_start()

from src import MeshNode
from src.crypto import CryptoError
from src.transports.manager import TransportManager
from src.transports.registry import register_all
from src.reputation import DEFAULT_HALFLIFE, DEFAULT_HOSTILE, DEFAULT_SUSPECT
from src.webconsole import WebConsole
from src.data_connector import DataConnector, ConnectorClient
from src.process_launcher import ProcessLauncher
from src.app_channel import CHAT_APP_ID
from src.app_registry import (BUILTIN_APPS, CONTACTS_APP_ID, FLEET_APP_ID,
                              MCP_APP_ID, AppHost,
                              AppRegistry)
from src.apps import fleet_console
from src.apps.chat import ChatApp
from src.apps.chat_state import ChatState, DrawerStore
from src.apps.chat_web import ChatBridge
from src.apps.contacts import ContactsApp
from src.apps.contacts_link import ContactsLink
from src.apps.contacts_state import ContactsState
from src.apps.contacts_web import ContactsBridge
from src.apps.fleet import FleetApp
from src.apps.fleet_state import FleetState
from src.apps.fleet_web import FleetBridge
from src.apps.mcp import McpApp, McpBridge
from src.apps import fleet_provision
from src import alerts, boot, config, fd_limit, safe_file, updater
from src.update_service import GitHubSource, UpdateService


def _chat_factory(node, connector, host=None, perms=None):
    """Build the chat app on demand (the app host calls this when enabling it).

    State and message history live in the node's encrypted per-app drawer
    (``CHAT_APP_ID``) — contacts and pseudos never sit in the clear, and the feed
    survives restarts. With no ``--data`` the drawer is RAM-only."""
    async def build():
        # `attended=False`: this client is the node wiring chat to the mesh
        # because chat is enabled, not somebody sitting in front of it. What
        # says a person is there is the chat page, and the console sees that.
        # Counted as a person, an app enabled by default would mean no node
        # ever sleeps (`DataConnector.attended_clients`).
        client = ConnectorClient(connector.host, connector.port,
                                 connector.token_for(CHAT_APP_ID), CHAT_APP_ID,
                                 attended=False)
        await client.connect()
        store = DrawerStore(node.app_storage, CHAT_APP_ID)
        state = ChatState(store=store)
        app = ChatApp(client, node_id=node.id, state=state)
        # The address books are the contacts app's. Chat reaches them through
        # the operations that app declares, as far as it was given the
        # `contacts` permission — not by being the same program.
        link = ContactsLink(host, perms, CHAT_APP_ID.hex())
        return app, ChatBridge(app, store=store, contacts=link)
    return build


def _contacts_factory(node, connector):
    """Build the contacts app on demand: books in its own encrypted drawer,
    synced with the nodes they are shared with."""
    async def build():
        client = ConnectorClient(connector.host, connector.port,
                                 connector.token_for(CONTACTS_APP_ID),
                                 CONTACTS_APP_ID, attended=False)   # see `_chat_factory`
        await client.connect()
        store = DrawerStore(node.app_storage, CONTACTS_APP_ID)
        state = ContactsState(store=store, me=node.id.raw.hex())
        app = ContactsApp(client, node_id=node.id, state=state)
        return app, ContactsBridge(app)
    return build


def _fleet_factory(node, connector, data_dir, local_console=None):
    """Build the fleet app on demand.

    The trust ledger lives in the fleet drawer, encrypted at rest like every
    other app's state. ``repo_root`` is the tree this node would push when
    provisioning; without one the provision capability reports itself
    unavailable instead of half working."""
    async def build():
        # Its own token, not the shared one: what fleet was granted (its log,
        # its links) is held by its app id, and only a client that proved it
        # is fleet is answered with it (`src/app_perms.py`).
        client = ConnectorClient(connector.host, connector.port,
                                 connector.token_for(FLEET_APP_ID), FLEET_APP_ID,
                                 attended=False)      # see `_chat_factory`
        await client.connect()
        store = DrawerStore(node.app_storage, FLEET_APP_ID)
        app = FleetApp(client, node.app_auth(FLEET_APP_ID),
                       state=FleetState(store=store), repo_root=ROOT,
                       state_dir=data_dir,
                       mesh_invite=lambda ttl=None, ticket=False:
                           _mesh_invitation(node, ttl, ticket),   # a coroutine
                       release_publishers=lambda: _release_publishers(node),
                       local_console=local_console)
        return app, FleetBridge(app)
    return build


def _mcp_factory(node, connector):
    """Build the MCP server on demand.

    It is an app like any other as far as the node is concerned: it connects
    with its own token and reaches the node through the internal API, so what
    an AI client can do through it is what was granted to *it* on the Apps page.
    Its port and bearer token live in its drawer, encrypted at rest."""
    async def build():
        client = ConnectorClient(connector.host, connector.port,
                                 connector.token_for(MCP_APP_ID), MCP_APP_ID,
                                 attended=False)
        store = DrawerStore(node.app_storage, MCP_APP_ID)
        app = McpApp(client, store=(store.get, store.put),
                     log=lambda line: node.log(line, source="app:mcp"))
        return app, McpBridge(app)
    return build


def _connector_secret(data_dir) -> bytes | None:
    """The key per-app connector tokens are derived from, kept with the node.

    Kept so an app outside this process — a container given its token once —
    still authenticates after a restart. 0600 from creation, like the identity
    key, and never anything but random bytes: a file that is not 32 of them is
    replaced rather than trusted."""
    if not data_dir:
        return None
    path = os.path.join(data_dir, "connector.secret")
    try:
        with open(path, "rb") as handle:
            secret = handle.read(64)
        if len(secret) == 32:
            return secret
    except OSError:
        pass
    secret = os.urandom(32)
    try:
        safe_file.write_atomic(path, secret)
    except OSError as exc:
        print(f"  NOTE          : app tokens will change on restart ({exc.strerror})")
    return secret


def _connector_token_note(connector, data_dir, *, terminal: bool) -> str:
    """How the operator gets the connector's shared token.

    A file only this user reads, never this banner: off a terminal the banner
    is a service log, kept for as long as the log is and read by whoever may
    read it."""
    path = connector.write_token(data_dir)
    if path:
        return f"shared token in {path}"
    if terminal:
        return f"token={connector.token}"
    return "shared token not shown: start the node with --data to read it from a file"


def _release_publishers(node) -> list:
    """Whose signed releases this node accepts, plus this node itself.

    Provisioning offers to hand this to the machines it installs. Our own key is
    in it because "my fleet runs the code I publish" is the point of publishing
    from a node at all, and because the alternative on a headless box is a
    machine that accepts nothing from the mesh and has nobody to tell it
    otherwise. Nothing here is applied by this call — it is a list an operator
    chooses to send."""
    overview = node.release_overview()
    mine = {"key": overview["publisher_key"],
            "name": (node.pseudo or "the node that installed me")[:64],
            "auto": True}
    return [mine] + [{"key": entry["key"], "name": entry["name"],
                      "auto": entry["auto"]}
                     for entry in overview["publishers"]]


# A provisioned machine redeems its invitation only after installing its
# dependencies, which on a small box can take far longer than the 5 minutes a
# hand-typed code lives. This one is single-use, delivered over an authenticated
# SSH channel to one machine, and deleted once used or expired — so a longer
# window is the right trade, and it is bounded by `_INVITE_MAX_TTL`. It never
# leaves with a relay, which would hold it for an hour at most.
PROVISION_INVITE_TTL = 3 * 3600


async def _mesh_invitation(node, ttl=None, ticket=False) -> dict:
    """A fresh single-use invitation to this node's mesh, plus where to reach it.

    Redeeming it runs the ordinary invite → handshake path, so the newcomer's
    certificate is **issued and signed by this node** — the one that scanned and
    installed it — and chains from there to the network's root.

    ``ticket`` asks for the same invitation in the compact scannable form. That
    one carries both routes in — an address of this node's own, and a relay to
    reach it through — and a node with neither still returns the invitation,
    with no ticket in it rather than nothing at all."""
    window = PROVISION_INVITE_TTL if ttl is None else float(ttl)
    if ticket:
        try:
            issued = await node.issue_join_ticket(window)
            return {"uris": node.advertised_uris()[:8], "code": issued["code"],
                    "ticket": issued["ticket"],
                    "expires_at": issued["expires_at"], "ttl": issued["ttl"]}
        except Exception:
            pass          # no route in at all — fall through to the plain code
    return {"uris": node.advertised_uris()[:8],
            "code": node.generate_invite(window),
            "ticket": "", "expires_at": time.time() + window, "ttl": window}


# The first attempts come quickly — a cable, a router still starting — and then
# one every quarter of an hour until the invitation runs out.
ADOPT_RETRY_FIRST = 15.0
ADOPT_RETRY_MAX = 900.0


async def _join_mesh(node, preauth) -> bool:
    """Redeem the invitation left by the provisioner, and wait for the session.

    Opening the link is not proof of anything: the handshake that issues our
    certificate completes afterwards, and `console_join` answers once it has. We
    try each advertised address in turn — the provisioner may advertise several
    and only the LAN one is reachable from here.

    A machine that is already a member got its certificate on an earlier try, so
    what it needs is a link and not the code, which that try used up."""
    if node.trust_status()["standing"] == "member":
        try:
            await node.wait_for_session(timeout=30.0)
            return True
        except Exception:
            pass              # nobody it knows answers: try the invitation
    for uri in preauth.get("join_uris") or []:
        try:
            outcome = await node.console_join(uri, preauth.get("join_code") or "",
                                              timeout=30.0)
            if outcome.get("ok"):
                return True
        except Exception:
            continue          # an address this build cannot even dial
    return False


def _pin_publishers(node, preauth) -> int:
    """Pin the release publishers the pre-authorisation carries.

    Done before anything else, and whatever the mesh does next: whose code this
    machine accepts has nothing to do with whether it managed to join, and this
    is the only moment a box with no screen will ever be told. The keys arrived
    over the same authenticated SSH channel as the operator's own, which is this
    side's root of trust; a key that does not parse is dropped, not guessed at."""
    pinned = 0
    for entry in preauth.get("publishers") or []:
        try:
            node.trust_publisher(entry["key"], entry.get("name", ""),
                                 entry.get("auto") is True)
            pinned += 1
        except Exception:                     # noqa: BLE001 — one bad key is not fatal
            continue
    return pinned


def _preauth_expired(preauth, path, started: float) -> bool:
    """Has the invitation in this file run out?

    Two clocks, because a small box may have none that is right: how long this
    process has been trying, and how old the file says it is."""
    if time.monotonic() - started > PROVISION_INVITE_TTL:
        return True
    issued = preauth.get("issued_at") or 0
    if not issued:
        try:
            issued = os.path.getmtime(path)
        except OSError:
            return True       # no file left to keep
    return time.time() - issued > PROVISION_INVITE_TTL


def _delete_preauth(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


async def _adopt_operator(node, host, preauth, path,
                          console_password: str | None = None) -> bool:
    """One attempt at the first start after provisioning: join the mesh the
    operator named, adopt them, and prove which provisioning run we came from —
    handing them the console password generated on this start, if there is one.

    Returns whether it is over. The pre-authorisation is deleted then and not
    before: it holds the only invitation this machine will ever be given, and a
    first attempt fails for reasons as small as a cable."""
    try:
        if not await _join_mesh(node, preauth):
            # Claiming would go nowhere with no route to anyone.
            print("  Fleet         : could not join the mesh yet — not adopted")
            return False
        app = host.app("fleet")
        if app is None:
            print("  Fleet         : joined the mesh, but the fleet app is not "
                  "running — not adopted yet")
            return False
        adopted = await app.claim_preauth(preauth, console_password)
    except Exception as exc:
        print(f"  Fleet         : pre-authorisation failed ({type(exc).__name__})")
        return False
    _delete_preauth(path)
    print(f"  Fleet         : joined the mesh and adopted operator "
          f"{preauth['operator_id'].hex()[:16]}…" if adopted else
          "  Fleet         : joined the mesh, but the pre-authorisation grants "
          "nothing — not adopted")
    return True


async def _keep_adopting(node, host, preauth, path,
                         console_password: str | None, started: float) -> None:
    """Try again, less and less often, until it works or the invitation is dead.

    At least one attempt has been made by the time this runs, so a clock that is
    wrong costs the retries and never the first try."""
    wait = ADOPT_RETRY_FIRST
    while not _preauth_expired(preauth, path, started):
        await asyncio.sleep(wait)
        wait = min(wait * 2, ADOPT_RETRY_MAX)
        if await _adopt_operator(node, host, preauth, path, console_password):
            return
    _delete_preauth(path)
    print("  Fleet         : the invitation expired before this machine could "
          "join — install it again, or invite it by hand", flush=True)


def _apply_transport_settings(manager, values: dict) -> list:
    """Hand each transport its own section of the file, before anything runs.

    The file carries these as text and never validates them: the medium is the
    only thing that knows what it takes. A value it refuses is reported and
    dropped — a node that will not start because one timeout was mistyped is a
    worse outcome than one running that setting at its default."""
    problems = []
    for scheme, fields in (values or {}).items():
        if not manager.is_supported(scheme):
            problems.append(f"config: no transport named '{scheme}' — ignored")
            continue
        try:
            result = manager.configure(scheme, fields)
        except Exception as exc:
            problems.append(f"config: {scheme} — {type(exc).__name__}")
            continue
        for name, reason in result["rejected"].items():
            problems.append(f"config: {scheme}.{name} — {reason}")
    return problems


def _settle(args) -> tuple:
    """Fill in everything the command line did not say, from the config file.

    Every option below defaults to ``None`` in the parser precisely so "absent"
    can be told from "set to the value that happens to be the default". Order is
    command line > file > built-in default, so a unit or a script that passes
    flags keeps behaving exactly as it did before the file existed.

    Returns ``(path, problems, overridden)`` for the banner: a configuration
    that is silently ignored is how a node ends up running settings nobody
    chose, so both the problems and the flags that won are said out loud."""
    path = config.path_for(ROOT, args.config)
    values, problems = config.load(path)
    settled = config.defaults()
    settled.update(values)
    overridden = []
    args.fixed_by_launch = []       # what the file cannot change at a restart
    for name in config.SETTINGS:
        given = getattr(args, name, None)
        if given is not None and given != []:
            args.fixed_by_launch.append(name)
            # `data` comes from start.sh on every launch; saying it is overriding
            # the file every time would be noise, not information.
            if name in values and name != "data":
                overridden.append(name)
            settled[name] = given
    for name, value in settled.items():
        if name != "transports":
            setattr(args, name, value)
    return path, problems, overridden, values.get("transports") or {}


# The installation this process is a version of, or None: a checkout, a
# container, or the layout before, which still has the guard above.
_VERSIONS = None


def _find_versions(data_dir) -> None:
    global _VERSIONS
    if data_dir:
        try:
            _VERSIONS = boot.Versions.here(data_dir)
        except Exception as exc:
            print(f"  NOTE          : no updates here ({_why(exc)})", flush=True)


def _update_service(node, args, config_path, restart) -> UpdateService:
    def settings() -> dict:
        return {**config.defaults(), **config.load(config_path)[0]}

    def tell(level: str, summary: str, detail: str) -> None:
        print(f"  Updates       : {summary}" + (f" — {detail}" if detail else ""),
              flush=True)
        node.log(f"{summary}: {detail}" if detail else summary, source="updates",
                 level=level)
        if level == "error":
            node.alerts.raise_alert("updates", summary, level=alerts.ERROR,
                                    source="updates", detail=detail)

    return UpdateService(
        _VERSIONS, data=args.data, linked=node.linked, restart=restart,
        sources=[GitHubSource(lambda: updater.update_branch(config_path))],
        settings=settings, awake=node.awake, tell=tell)


def _settle_the_trial(node) -> None:
    """Say what the boot guard did, and end a trial this start has passed.

    A rollback happened before this process had a node to tell, so it left a
    note; the node reads it once and puts it where an operator looks. A tree
    that has been up for `HEALTHY_AFTER` is the tree this machine runs."""
    try:
        guard = _boot_guard()
        note = guard.take_note(ROOT)
    except Exception:
        return
    if note is not None:
        node.note_rollback(note)

    loop = asyncio.get_running_loop()
    waited_since = loop.time()

    def healthy() -> None:
        try:
            current = guard.trial(ROOT)
            if current is None:
                return
            if current["needs_link"] and not node.linked():
                # Up, and alone: a version that cannot talk to the others would
                # pass for a good one, on every machine that takes it.
                if loop.time() - waited_since < guard.LINK_WITHIN:
                    loop.call_later(guard.LINK_AGAIN, healthy)
                    return
                if guard.give_up(ROOT, "it never got back on the mesh"):
                    node.leave_for_the_previous_version()
                return
            if guard.confirm(ROOT):
                node.note_trial_passed()
        except Exception:
            pass

    loop.call_later(guard.HEALTHY_AFTER, healthy)


# ---------------------------------------------------------------------------
# One identity, one node
# ---------------------------------------------------------------------------

# Its own exit code (`EX_TEMPFAIL`): a script can tell "already running" from
# "failed to start" (1) and "bad command line" (2).
EXIT_ALREADY_RUNNING = 75


def _claim_identity(data_dir):
    """Hold the state directory for as long as this process lives.

    Taken before the identity is read: two nodes on one identity overwrite each
    other's state and answer for each other on the mesh. A node with no state
    directory has an identity of its own every time, and nothing to hold."""
    if not data_dir:
        return None
    try:
        lock = safe_file.lock_instance(data_dir)
        safe_file.clear_unfinished(data_dir)
        return lock
    except safe_file.AlreadyLocked:
        _clean_stop()       # says nothing about the tree on trial
        print(f"NMesh is already running on {os.path.abspath(data_dir)} — one "
              f"identity runs once. Stop that node, or give this one another "
              f"--data directory.", file=sys.stderr, flush=True)
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    except OSError as exc:
        print(f"  NOTE          : no instance lock on {data_dir} "
              f"({exc.strerror or 'error'})", flush=True)
        return None


def _clean_stop() -> None:
    """Say that this start ended on purpose, if there is anyone to tell."""
    try:
        if _VERSIONS is not None:
            _VERSIONS.note_stopped()
            return
        told = getattr(_boot_guard(), "clean_stop", None)
        if told is not None:
            told(ROOT)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# What the launcher remembers between starts
# ---------------------------------------------------------------------------

class LaunchMemory:
    """The console address that last held, and the app switches last applied.

    Convenience, never authority: a file that cannot be read is an empty one,
    and every value is checked where it is used."""

    FILENAME = "launch.state"
    MAX_BYTES = 16 * 1024

    def __init__(self, data_dir) -> None:
        self._path = os.path.join(data_dir, self.FILENAME) if data_dir else None
        self._doc = {}
        if self._path:
            try:
                doc = json.loads(safe_file.read(self._path, self.MAX_BYTES) or b"{}")
                self._doc = doc if isinstance(doc, dict) else {}
            except (OSError, ValueError, RecursionError):
                pass

    def get(self, name: str) -> dict:
        value = self._doc.get(name)
        return value if isinstance(value, dict) else {}

    def put(self, name: str, value: dict) -> None:
        if self._doc.get(name) == value:
            return
        self._doc[name] = value
        if self._path:
            try:
                safe_file.write_atomic(self._path, json.dumps(self._doc))
            except OSError:
                pass        # remembered for this run only


def _apply_app_switches(registry, args, memory) -> None:
    """Apply `fleet` and `no_chat` when the *setting* moved since last start.

    Applied at every start they overrode what somebody chose on the Apps page,
    and applied only when true they could never switch anything back. A node
    that has nothing remembered applies what is switched on, and nothing else:
    "fleet = false" is also what a file says that never mentioned it."""
    before = memory.get("switches")
    now = {"fleet": bool(args.fleet), "no_chat": bool(args.no_chat)}
    for setting, app, enabled in (("fleet", "fleet", now["fleet"]),
                                  ("no_chat", "chat", not now["no_chat"])):
        last = before.get(setting)
        moved = last != now[setting] if isinstance(last, bool) else now[setting]
        if not moved:
            continue
        if app == "fleet" and enabled:
            registry.set_installed(app, True)
        registry.set_enabled(app, enabled)
    memory.put("switches", now)


def _forbid_stun(node) -> None:
    """`stun = false`: no packet to a STUN server, whoever asks — the network
    monitor's probe and the keepalive of a punched mapping alike."""
    async def nothing(*_args, **_kwargs):
        return None
    node.discover_public_udp_addr = nothing
    node._send_nat_keepalive = nothing


# ---------------------------------------------------------------------------
# Stopping
# ---------------------------------------------------------------------------

async def _off_loop(call, timeout: float):
    """A blocking call, awaited for a bounded time.

    In a daemon thread nobody joins: asyncio joins its default executor on the
    way out, and a name lookup that hangs would wedge the exit."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def settle(result, error) -> None:
        if done.done():
            return
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(result)

    def work() -> None:
        result = error = None
        try:
            result = call()
        except Exception as exc:                # noqa: BLE001 — handed back
            error = exc
        try:
            loop.call_soon_threadsafe(settle, result, error)
        except RuntimeError:
            pass                                # the loop has gone
    threading.Thread(target=work, name="nmesh-launch", daemon=True).start()
    return await asyncio.wait_for(done, timeout)


class Shutdown:
    """The one way this node stops: a signal, a restart, a failed start.

    In order, each step bounded and the whole bounded too: a service manager
    kills what takes too long, and killed is what loses the last writes. What
    has been started is put on this object as it starts, so a stop half way
    through a start stops exactly that half."""

    TOTAL = 8.0             # under docker's 10 s, with room for the exit itself
    WATCHDOG = TOTAL + 1.0  # for a loop that no longer turns, or an exit that hangs
    CONSOLE, APPS, PROGRAMS, CONNECTOR, FLUSH = 1.5, 1.5, 1.5, 0.5, 0.5
    PROGRAM_GRACE = 1.0     # before a launched program that ignores us is killed

    def __init__(self, launch_password=None) -> None:
        self.console = self.host = self.launcher = None
        self.connector = self.node = None
        self.background: set = set()        # tasks still trying to open something
        self.requested = asyncio.Event()
        self.started = False
        self.signal = None
        self.asked = False      # by somebody, rather than by a failure
        self._launch_password = launch_password
        self._loop = asyncio.get_running_loop()
        self._main = asyncio.current_task()
        self._work = None
        self._finished = False
        self._watchdog = None

    # -- being asked ------------------------------------------------------

    def watch_signals(self) -> None:
        """`signal.signal` rather than the loop's own handlers: it exists on
        every platform, and a second signal is heard when the loop is stuck."""
        for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is None:
                continue
            if name == "SIGINT" and signal.getsignal(number) == signal.SIG_IGN:
                continue    # started in the background: Ctrl-C is not for us
            try:
                signal.signal(number, self._on_signal)
            except (ValueError, OSError):
                pass        # not the main thread, or not here

    def _on_signal(self, number, _frame) -> None:
        if self.signal is not None:
            self.abandon()
            os._exit(128 + number)
        self.signal, self.asked = number, True
        self.arm()
        try:
            self._loop.call_soon_threadsafe(self._begin)
        except RuntimeError:
            os._exit(0)     # the loop is closed: everything has stopped already

    def _begin(self) -> None:
        self.requested.set()
        if not self.started:
            self._main.cancel()

    def arm(self) -> None:
        """From now on this process ends, whatever hangs."""
        if self._watchdog is None:
            self._watchdog = threading.Timer(self.WATCHDOG, self._give_up)
            self._watchdog.daemon = True
            self._watchdog.start()

    def _give_up(self) -> None:
        self.abandon()
        os._exit(0 if self._finished else 1)

    def abandon(self) -> None:
        """Last resort, callable from anywhere: no launched program is left
        behind to be started a second time beside itself."""
        try:
            if self.launcher is not None:
                self.launcher.kill_now()
        except Exception:
            pass

    # -- doing it ---------------------------------------------------------

    async def run(self) -> None:
        """Stop everything, once: whoever comes second waits for the first."""
        if self._work is None:
            self._work = asyncio.ensure_future(self._stop_in_order())
        await asyncio.shield(self._work)

    async def for_restart(self) -> bool:
        """The same stop, then: may this process come back? Not when somebody
        asked it to end in the meantime."""
        self.asked = True
        await self.run()
        if self.signal is not None:
            return False
        if self._launch_password:
            # Taken out of the environment on the way up; the next image of
            # this process reads it from there, and nothing else is running.
            os.environ["NMESH_CONSOLE_PASSWORD"] = self._launch_password
        return True

    async def _stop_in_order(self) -> None:
        deadline = self._loop.time() + self.TOTAL
        for task in list(self.background):
            task.cancel()
        if self.console is not None:
            await self._step("console", self.CONSOLE,
                             _off_loop(self.console.stop, self.CONSOLE))
        if self.host is not None:
            await self._step("apps", self.APPS, self.host.stop_all())
        if self.launcher is not None:
            await self._step("launched programs", self.PROGRAMS,
                             self.launcher.stop_all(grace=self.PROGRAM_GRACE))
            self.abandon()
        if self.connector is not None:
            await self._step("data connector", self.CONNECTOR,
                             self.connector.stop())
        if self.node is not None:
            left = deadline - self._loop.time() - self.FLUSH
            if not await self._step("node", left, self.node.stop()):
                # Links may be left half closed; what the node knows may not.
                await self._step("state", self.FLUSH,
                                 self.node._stop_state_writer())
        if self.asked:          # a start that failed counts against a trial
            _clean_stop()
        self._finished = True

    async def _step(self, name: str, budget: float, work) -> bool:
        """One step, never more than its budget — not even for a coroutine that
        swallows its cancellation, which `wait_for` would wait on for ever."""
        task = asyncio.ensure_future(work)
        done, _ = await asyncio.wait({task}, timeout=max(0.05, budget))
        if not done:
            task.cancel()
            print(f"  Stopping      : {name} did not stop in time", flush=True)
            return False
        if task.cancelled() or task.exception() is not None:
            why = "cancelled" if task.cancelled() else type(task.exception()).__name__
            print(f"  Stopping      : {name} — {why}", flush=True)
            return False
        return True


# ---------------------------------------------------------------------------
# Opening what may not open
# ---------------------------------------------------------------------------

RETRY_FIRST = 5.0           # then twice as long each time…
RETRY_MAX = 300.0           # …up to this, for as long as the node runs
OPEN_TIMEOUT = 10.0         # a console host whose name takes for ever to resolve


def _why(exc: BaseException) -> str:
    return (getattr(exc, "strerror", None) or str(exc) or type(exc).__name__)[:200]


def _warn_operator(node, key: str, summary: str, detail: str = "") -> None:
    """The banner's stream, the log, and the notice board an operator reads."""
    print(f"  WARNING       : {summary}" + (f" — {detail}" if detail else ""),
          flush=True)
    node.log(f"{summary}: {detail}" if detail else summary, source="launcher",
             level="error")
    node.alerts.raise_alert(key, summary, level=alerts.ERROR, source="launcher",
                            detail=detail)


async def _keep_trying(attempt) -> None:
    """Call ``attempt`` until it answers true, further and further apart."""
    delay = RETRY_FIRST
    while True:
        await asyncio.sleep(delay)
        try:
            if await attempt():
                return
        except Exception:
            pass
        delay = min(delay * 2, RETRY_MAX)


async def _open_or_retry(node, shutdown, key, what, opened) -> bool:
    """Open one of the node's own listeners now, or keep trying behind it."""
    try:
        await opened()
        return True
    except Exception as exc:
        _warn_operator(node, key, f"{what} could not be opened",
                       f"{_why(exc)}; the node runs without it and keeps trying")

    async def again() -> bool:
        await opened()
        node.alerts.drop(key)
        print(f"  Opened        : {what}", flush=True)
        return True

    shutdown.background.add(asyncio.ensure_future(_keep_trying(again)))
    return False


_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_ANYWHERE = ("", "0.0.0.0", "::")


def _reach(host: str) -> int:
    """How much of the world an address answers: this machine, one address of
    it, all of them."""
    return 0 if host in _LOOPBACK else 2 if host in _ANYWHERE else 1


class ConsoleKeeper:
    """Gets the console up and keeps trying, without the node ever waiting.

    The console is a window onto the node, not a part of it: a port somebody
    else holds, an address this machine does not have (yet), a damaged file —
    each costs the window, never the mesh."""

    def __init__(self, node, build, wanted, memory) -> None:
        self.node = node
        self.console = None
        self.wanted = wanted
        self._build = build
        self._memory = memory
        self._said = None

    def fallbacks(self) -> list:
        """Where to answer instead, best first: the address that last held, the
        same port on loopback, any port on loopback. Never an address that
        reaches further than the one configured — a console narrowed to this
        machine must not reopen to the network because its port was busy."""
        host, port = self.wanted
        found = []
        held = self._memory.get("console")
        old_host, old_port = held.get("host"), held.get("port")
        if (isinstance(old_host, str) and type(old_port) is int
                and 0 < old_port < 65536):
            narrow = _reach(old_host) <= _reach(host)
            found.append((old_host if narrow else "127.0.0.1", old_port))
        found += [("127.0.0.1", port), ("127.0.0.1", 0)]
        return [address for address in dict.fromkeys(found)
                if address != self.wanted]

    async def open(self) -> bool:
        """Whether the console answers where it was told to."""
        if self.console is None:
            try:
                self.console = self._build()
            except Exception as exc:
                self._say("The web console could not start",
                          f"{_why(exc)}; the node runs without it and keeps trying")
                return False
        console = self.console
        if console.bound != self.wanted:
            try:
                await _off_loop(lambda: console.bind(*self.wanted), OPEN_TIMEOUT)
            except Exception as exc:
                await self._fall_back(exc)
                return False
        if self.wanted[1]:
            self._memory.put("console", {"host": self.wanted[0],
                                         "port": self.wanted[1]})
        if self._said is not None:
            self.node.alerts.drop("launcher.console")
            print(f"  Web console   : {console.url}", flush=True)
        return True

    async def _fall_back(self, reason) -> None:
        console = self.console
        for address in ([] if console.bound else self.fallbacks()):
            try:
                await _off_loop(lambda: console.bind(*address), OPEN_TIMEOUT)
                break
            except Exception:
                continue
        host, port = self.wanted
        self._say(f"The web console cannot open {host}:{port}",
                  f"{_why(reason)}; "
                  + (f"it answers at {console.url} meanwhile" if console.bound
                     else "it is closed") + ", and keeps trying")

    def _say(self, summary: str, detail: str) -> None:
        if self._said != (summary, detail):     # once per state, not per attempt
            self._said = (summary, detail)
            _warn_operator(self.node, "launcher.console", summary, detail)


def _listener_lines(node) -> list:
    """What the node listens on, as it answers itself — never what it was asked
    to. A port that was taken left this banner saying "listening" over a machine
    nobody could reach."""
    lines = [f"  Listening     : {uri}" for uri in node.listening_uris()]
    if not lines:
        lines.append("  Listening     : nothing — this node can call others, "
                     "nobody can call it")
    for row in node.listen_failures():
        again = "will try again" if row["retrying"] else "will not try again"
        lines.append(f"  NOT LISTENING : {row['uri']} — {row['reason']} ({again})")
    return lines


async def _start_udp(node, port: int) -> None:
    """A UDP port somebody else holds is a missing listener, not a node that
    does not start. The node keeps the reason and goes on trying."""
    try:
        await node.start_udp(port, keep_trying=True)
    except Exception:           # noqa: BLE001 — recorded by the node, see above
        pass


async def main() -> None:
    fd_limit.raise_soft_limit()
    ap = argparse.ArgumentParser()
    # Defaults live in src/config.py, not here: the parser must be able to say
    # "this flag was not given" so the file can speak. See _settle().
    ap.add_argument("--config", default=None,
                    help=f"configuration file (default: {config.FILENAME} next "
                         "to the install, or $NMESH_CONFIG)")
    ap.add_argument("--listen", default=None, help="node TCP listen addr")
    ap.add_argument("--public-address", default=None, metavar="HOST[:PORT]",
                    help="address other nodes reach this one at, when it cannot "
                         "see it itself (Docker, port forwarding); several "
                         "separated by commas")
    ap.add_argument("--udp", default=None, type=int,
                    help="UDP listen port for hole punching (default 9001)")
    ap.add_argument("--no-udp", action="store_true", default=None,
                    help="disable the UDP listener (punching stays controllable from the console)")
    ap.add_argument("--no-listen", action="store_true", default=None,
                    help="do not open the TCP address --listen names")
    ap.add_argument("--also-listen", default=None, metavar="URIS",
                    help="more addresses to listen on, separated by spaces")
    ap.add_argument("--no-punch", action="store_true", default=None,
                    help="never open a path through a NAT by hole punching")
    ap.add_argument("--stun", action="store_true", default=None,
                    help="use STUN to discover public UDP address (fallback)")
    ap.add_argument("--punch-keepalive", action="store_true", default=None,
                    help="keep the UDP NAT mapping open continuously (stay "
                         "reachable / relay behind NAT)")
    ap.add_argument("--transport-balance", type=int, default=None,
                    help="how addresses are chosen: 0 weighs measured latency "
                         "alone, 100 the transport priority alone (default 50)")
    ap.add_argument("--dynamic-address", action="store_true", default=None,
                    help="move a live link onto a lower-latency address of the "
                         "same node when one measures better")
    ap.add_argument("--mlo-always", action="store_true", default=None,
                    help="keep multi-link operation running even when nothing "
                         "is using this node (it otherwise wakes with the "
                         "console or an app and sleeps again afterwards)")
    ap.add_argument("--mlo-skew-ms", type=int, default=None,
                    help="how far apart two links may measure and still carry "
                         "one node's traffic together (default 30 ms)")
    ap.add_argument("--mlo-drop-percent", type=int, default=None,
                    help="share of probes a bundled link may lose before it is "
                         "benched (default 10%%; it rejoins at half that)")
    ap.add_argument("--route-hold-minutes", type=int, default=None,
                    help="minutes a node reached through a relay keeps that "
                         "relay before moving to another healthy one (default "
                         "10; 0 spreads its traffic over every relay)")
    ap.add_argument("--keepalive-fast-min-ms", type=int, default=None,
                    help="fastest this node will ever be probed, striping or not")
    ap.add_argument("--keepalive-fast-max-ms", type=int, default=None,
                    help="slowest cadence this node still calls fast; a peer "
                         "whose fast range does not reach it gets no bundling")
    ap.add_argument("--keepalive-slow-min-ms", type=int, default=None,
                    help="fastest this node wants to be probed when idle")
    ap.add_argument("--keepalive-slow-max-ms", type=int, default=None,
                    help="slowest this node can be probed before it stops "
                         "believing the link")
    ap.add_argument("--lan-discovery", action="store_true", default=None,
                    help="answer LAN relay-discovery beacons (be findable as a "
                         "relay by joiners on the same network)")
    ap.add_argument("--spool", default=None, help="also listen on a spool:// directory (store-and-forward)")
    ap.add_argument("--veil", default=None, metavar="HOST:PORT",
                    help="also listen as veil:// — TCP with nothing recognisable "
                         "on the wire; set the shared key as veil.key in the config file")
    ap.add_argument("--console-host", default=None)
    ap.add_argument("--console-port", type=int, default=None)
    ap.add_argument("--connector-port", type=int, default=None,
                    help="expose a data connector on this loopback port for apps")
    ap.add_argument("--launch", action="append", default=[], metavar="CMD",
                    help="launch an app wired to the mesh (repeatable); needs --connector-port")
    ap.add_argument("--pseudo", default=None,
                    help="display name for this node, shown beside its id "
                         "(at most 50 characters; the id stays the identity)")
    ap.add_argument("--no-chat", action="store_true", default=None,
                    help="disable the built-in chat app (served at /chat on the console)")
    ap.add_argument("--fleet", action="store_true", default=None,
                    help="enable the built-in fleet app (remote management + "
                         "deployment, served at /fleet). Off by default: it can "
                         "open a shell, so it is enabled deliberately. The "
                         "console's Apps page toggles it too.")
    ap.add_argument("--no-tls", action="store_true", default=None)
    ap.add_argument("--data", default=None, help="state dir (persists identity + console creds)")
    # Read from the environment so a password never lands in the process args
    # (visible in `ps`); a CLI flag still overrides it when given explicitly.
    # Taken *out* of it: everything this node starts inherits what is left.
    ap.add_argument("--console-password",
                    default=os.environ.pop("NMESH_CONSOLE_PASSWORD", None) or None,
                    help="console password for the first start (default: "
                         "$NMESH_CONSOLE_PASSWORD, else a strong one is "
                         "generated); once one is stored, only the console or "
                         "scripts/nmesh_password.py changes it")
    args = ap.parse_args()
    settled = _settle(args)

    if args.data:
        os.makedirs(args.data, exist_ok=True)
    _find_versions(args.data)
    lock = _claim_identity(args.data)
    shutdown = Shutdown(args.console_password)
    shutdown.watch_signals()
    try:
        await _run(args, settled, shutdown)
        shutdown.started = True
        await shutdown.requested.wait()
    except CryptoError as exc:
        # The identity is there and cannot be used. Never replaced on its own: a
        # new one is a stranger to every node that knew this one.
        print(f"NMesh cannot use its identity: {exc}\nNothing was changed. "
              f"Put back a copy of node.key, or move it away to start as a new "
              f"node.", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    except asyncio.CancelledError:
        if shutdown.signal is None:
            raise
    finally:
        shutdown.arm()
        await shutdown.run()
        if lock is not None:
            lock.release()


async def _run(args, settled, shutdown) -> None:
    """Start everything ``args`` asks for, leaving each piece on ``shutdown``."""
    config_path, config_problems, config_overridden, transport_values = settled
    memory = LaunchMemory(args.data)

    # Which transports exist is declared in one place (`transports/registry.py`),
    # not here: the node's own answer to "what can I speak?" should not depend on
    # a launcher script remembering to import each medium.
    mgr = register_all(TransportManager())
    transport_problems = _apply_transport_settings(mgr, transport_values)
    node = MeshNode(
        mgr,
        identity_path=os.path.join(args.data, "node.key") if args.data else None,
        cert_store_path=os.path.join(args.data, "node.certs") if args.data else None,
        session_store_path=os.path.join(args.data, "node.sessions") if args.data else None,
        # The names this node has learned, so a restart does not blank every
        # label on every screen while gossip fills in again.
        pseudo_store_path=os.path.join(args.data, "node.names") if args.data else None,
        app_storage_path=os.path.join(args.data, "app_store") if args.data else None,
        app_store_dir=os.path.join(args.data, "appstore") if args.data else None,
        # Pinned release publishers live with the node's state: what may
        # replace this node's code is not something to forget on restart.
        release_dir=args.data if args.data else None,
        pseudo=getattr(args, "pseudo", "") or None,
        dht_max_bytes=getattr(args, "dht_max_mb", 0) * 1024 * 1024 or None,
        # How quick this node is to stop serving a peer that misbehaves. The
        # apps decide what misbehaving means and report it; these say what the
        # reports add up to (see Docs/Architecture/security.md).
        abuse_suspect=getattr(args, "abuse_suspect", None) or DEFAULT_SUSPECT,
        abuse_hostile=getattr(args, "abuse_hostile", None) or DEFAULT_HOSTILE,
        abuse_halflife=getattr(args, "abuse_halflife", None) or DEFAULT_HALFLIFE,
        gossip_abuse=not getattr(args, "no_abuse_gossip", False),
        release_quorum=getattr(args, "release_quorum", 0) or 0,
        release_auto_publish=bool(getattr(args, "release_auto_publish", False)),
        # When this node goes looking for an update, and whether it bothers
        # while nobody is using it.
        update_check_minutes=getattr(args, "update_check_minutes", 5),
        update_when_active=bool(getattr(args, "update_when_active", False)),
        recommend_version=bool(getattr(args, "recommend_version", True)),
    )
    # `--listen` takes host:port, but "tcp://host:port" is the spelling every
    # other address in this project uses, so it gets typed here too. Accept it
    # rather than building "tcp://tcp://…", which binds but prints an address
    # nobody can connect to.
    if args.public_address:
        # A flag has not been through the file's parser.
        try:
            node.set_public_addresses(
                config.validate("public_address", args.public_address))
        except config.ConfigError as exc:
            config_problems.append(f"public_address — {exc} — ignored")
    listen_addr = args.listen.removeprefix("tcp://")
    listen_uris = [] if args.no_listen else [f"tcp://{listen_addr}"]
    if args.spool:
        listen_uris.append(f"spool://{args.spool}")
    if args.veil:
        if len(str(mgr.setting("veil", "key") or "")) >= 12:
            listen_uris.append(f"veil://{args.veil.removeprefix('veil://')}")
        else:
            print("  Veil          : not listening — set veil.key (12 characters or more) in the config file")
    listen_uris += [uri for uri in str(args.also_listen or "").split()
                    if uri not in listen_uris]
    shutdown.node = node
    if not args.stun:
        _forbid_stun(node)
    if args.no_punch:
        node.console_set_punch_enabled(False)
    await node.start(listen_uris)
    # What it could not listen on, it keeps the reason of and tries again.
    # Discover public IP before printing so advertised URIs include it
    pub_ip = await node.discover_public_ip()
    if args.udp is not None and not args.no_udp:
        await _start_udp(node, args.udp)
    # Outside the test above: with UDP off it is kept, and holds from the moment
    # somebody starts the listener.
    if args.punch_keepalive:
        node.console_set_punch_keepalive(True)
    if args.transport_balance is not None:
        try:
            node.set_transport_balance(args.transport_balance)
        except ValueError as exc:
            print(f"  transport-balance: {exc} — keeping the default")
    if args.dynamic_address:
        node.set_dynamic_address(True)
    if args.mlo_always:
        node.set_mlo_always(True)
    if args.mlo_skew_ms is not None or args.mlo_drop_percent is not None:
        node.set_mlo_settings(skew_ms=args.mlo_skew_ms,
                              drop_percent=args.mlo_drop_percent)
    if args.route_hold_minutes is not None:
        try:
            node.set_route_hold(args.route_hold_minutes * 60)
        except ValueError as exc:
            print(f"  route-hold-minutes: {exc} — keeping the default")
    node.set_keepalive_bounds(fast_min_ms=args.keepalive_fast_min_ms,
                              fast_max_ms=args.keepalive_fast_max_ms,
                              slow_min_ms=args.keepalive_slow_min_ms,
                              slow_max_ms=args.keepalive_slow_max_ms)
    if args.lan_discovery:
        await _open_or_retry(node, shutdown, "launcher.lan", "LAN discovery",
                             node.start_lan_discovery)

    # A data connector backs every built-in app and any --launch'd apps. When
    # only the built-ins need it, bind an ephemeral loopback port;
    # --connector-port exposes a fixed one for external apps.
    registry = AppRegistry(args.data)
    _apply_app_switches(registry, args, memory)

    # A machine provisioned by an operator carries a pre-authorisation: it names
    # who to trust and proves which provisioning run this node came from. Its
    # presence is also what turns the fleet app on for a headless box nobody can
    # click "enable" on.
    preauth = None
    if args.data:
        preauth_path = os.path.join(args.data, fleet_provision.PREAUTH_FILENAME)
        preauth = fleet_provision.read_preauth(preauth_path)
        if preauth is not None:
            registry.set_installed("fleet", True)
            registry.set_enabled("fleet", True)

    connector = None
    launcher = None
    host = None
    wants_apps = any(registry.is_enabled(app["name"]) for app in BUILTIN_APPS)
    if wants_apps or args.connector_port is not None:
        # What an app may do is the permission book's answer, asked per frame
        # rather than captured once: an operator who takes a permission back
        # has taken it back now, not at the next restart.
        connector = DataConnector(
            node, host="127.0.0.1", port=args.connector_port or 0,
            perms=registry.perms, app_secret=_connector_secret(args.data),
            reserved_names=tuple(app["name"] for app in BUILTIN_APPS))
        try:
            await connector.start()
        except OSError as exc:
            if not args.connector_port:
                raise
            # The built-in apps are told the port they get; only an app outside
            # this process needs the fixed one.
            _warn_operator(node, "launcher.connector",
                           f"The data connector cannot open port {args.connector_port}",
                           f"{_why(exc)}; it uses another port until the next start")
            connector.port = 0
            await connector.start()
        shutdown.connector = connector
        launcher = shutdown.launcher = ProcessLauncher(connector, node_id=node.id)
        for cmd in args.launch:
            try:
                await launcher.launch(shlex.split(cmd))
            except Exception as exc:
                _warn_operator(node, f"launcher.launch:{cmd}",
                               f"Could not launch {cmd[:80]}", _why(exc))
    elif args.launch:
        print("  NOTE          : --launch ignored (requires --connector-port or an app)")

    # The fleet app can drive this node's own console for an operator holding
    # `manage`. It is built before the console exists, so it gets the client
    # empty and the console binds itself into it below.
    local_console = fleet_console.LocalConsole()

    if connector is not None:
        host = shutdown.host = AppHost(
            registry, app_storage=node.app_storage,
            language=lambda: config.language(config_path))
        host.register("contacts", _contacts_factory(node, connector))
        host.register("chat", _chat_factory(node, connector, host=host,
                                            perms=registry.perms))
        host.register("fleet", _fleet_factory(node, connector, args.data,
                                              local_console))
        host.register("mcp", _mcp_factory(node, connector))
        await host.apply()

    # What installs versions, and proves or gives up on this one.
    updates = _update_service(node, args, config_path, lambda: (
        shutdown.console is not None and shutdown.console.restart()))

    def build_console():
        console = WebConsole(node, host=args.console_host, port=args.console_port,
                             state_dir=args.data, use_tls=not args.no_tls,
                             password=args.console_password, app_host=host,
                             config_path=config_path,
                             started_with={name: getattr(args, name)
                                           for name in config.SETTINGS},
                             fixed_by_launch=args.fixed_by_launch)
        for problem in console.problems:
            _warn_operator(node, *problem)
        console.attach(asyncio.get_running_loop())
        # Everything that stops this node stops it the same way.
        console.set_shutdown(shutdown.for_restart, shutdown.abandon)
        console.bind_updates(updates)
        shutdown.console = console
        local_console.bind(console)
        if connector is not None:
            # Apps reach the node's own operations through the connector — the
            # internal API — as far as each one was granted.
            console.bind_connector(connector, registry.perms)
        # An automatic install writes a new tree; only a restart runs it. The
        # console owns that route (stop the node properly, exit, let the service
        # manager bring it back), so the node borrows it rather than growing a
        # second way to end the process.
        node.set_restart_hook(console.restart)
        return console

    keeper = ConsoleKeeper(node, build_console,
                           (args.console_host, args.console_port), memory)
    if not await keeper.open():
        shutdown.background.add(asyncio.ensure_future(_keep_trying(keeper.open)))
    console = keeper.console
    if _VERSIONS is None:
        _settle_the_trial(node)
    shutdown.background.add(asyncio.ensure_future(updates.run()))

    if preauth is not None and host is not None:
        started = time.monotonic()
        password = console.generated_password if console else None
        # The publishers first, and once, whatever the mesh does next.
        pinned = _pin_publishers(node, preauth)
        if pinned:
            print(f"  Updates       : accepting releases from {pinned} "
                  f"publisher(s) named by the operator")
        if not await _adopt_operator(node, host, preauth, preauth_path,
                                     password):
            shutdown.background.add(asyncio.ensure_future(_keep_adopting(
                node, host, preauth, preauth_path, password, started)))

    print("=" * 60)
    print(f"  NMesh node    : {node.id.raw.hex()[:16]}…")
    for line in _listener_lines(node):
        print(line)
    print(f"  Config        : {config_path}")
    # An ignored configuration file is how a node ends up running settings
    # nobody chose. Say it here, where the operator is already looking, not in a
    # line scrolled past twenty seconds earlier.
    for problem in config_problems + transport_problems:
        print(f"  Config warn   : {problem}")
    if config_overridden:
        print(f"  Config warn   : overridden on the command line: "
              f"{', '.join(config_overridden)}")
    if pub_ip:
        print(f"  Public IP     : {pub_ip}   (self-discovered)")
    for uri in node.advertised_uris():
        print(f"  Advertised    : {uri}")
    if console is not None:
        _print_console(args, console, host)
    if connector is not None:
        print(f"  Data connector: 127.0.0.1:{connector.port}   "
              f"{_connector_token_note(connector, args.data, terminal=sys.stdout.isatty())}")
    if launcher is not None and launcher.processes:
        print(f"  Launched apps : {', '.join(p.name for p in launcher.processes)}")
    if console is not None and console.bound and _reach(console.host):
        print("  WARNING       : console is reachable off-host — protect the network path.")
    print("=" * 60, flush=True)


def _print_console(args, console, host) -> None:
    """The banner's lines about the console: where, which apps, which password."""
    print(f"  Web console   : {console.url if console.bound else 'closed for now'}")
    for app in (host.overview() if host is not None else []):
        if app["running"]:
            print(f"  App           : {app['name']:<6} {console.url.rstrip('/')}"
                  f"{app['path']}")
    waiting = console.first_password_path
    if console.locked:
        print("  Password      : (none — the console is locked, see above)")
    elif console.generated_password and (sys.stdout.isatty() or not waiting):
        print(f"  Password      : {console.generated_password}   (shown once — save it)")
    elif waiting:
        # Not on a terminal, so this line ends in a log that outlives it.
        print(f"  Password      : generated — read it from {waiting}; the file "
              f"is deleted at the first login")
    elif console.launch_password_ignored:
        print("  Password      : (existing — the one given at launch is a "
              "different one and only serves a first start)")
    elif args.console_password:
        print("  Password      : (the one you set via NMESH_CONSOLE_PASSWORD)")
    else:
        print("  Password      : (existing — from console.cred)")
    if not args.no_tls:
        print(f"  TLS SHA-256   : {console.cert_fingerprint}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

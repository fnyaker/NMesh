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
import os
import shlex
import sys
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
from src import config, fd_limit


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
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(descriptor, secret)
        finally:
            os.close(descriptor)
    except OSError as exc:
        print(f"  NOTE          : app tokens will change on restart ({exc.strerror})")
    return secret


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
    for name in config.SETTINGS:
        given = getattr(args, name, None)
        if given is not None and given != []:
            # `data` comes from start.sh on every launch; saying it is overriding
            # the file every time would be noise, not information.
            if name in values and name != "data":
                overridden.append(name)
            settled[name] = given
    for name, value in settled.items():
        if name != "transports":
            setattr(args, name, value)
    return path, problems, overridden, values.get("transports") or {}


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

    def healthy() -> None:
        try:
            if guard.confirm(ROOT):
                node.note_trial_passed()
        except Exception:
            pass

    asyncio.get_running_loop().call_later(guard.HEALTHY_AFTER, healthy)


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
    ap.add_argument("--console-password",
                    default=os.environ.get("NMESH_CONSOLE_PASSWORD") or None,
                    help="console password (default: $NMESH_CONSOLE_PASSWORD, "
                         "else a strong one is generated and printed once)")
    args = ap.parse_args()
    config_path, config_problems, config_overridden, transport_values = _settle(args)

    if args.data:
        os.makedirs(args.data, exist_ok=True)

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
    listen_uris = [f"tcp://{listen_addr}"]
    if args.spool:
        listen_uris.append(f"spool://{args.spool}")
    if args.veil:
        if len(str(mgr.setting("veil", "key") or "")) >= 12:
            listen_uris.append(f"veil://{args.veil.removeprefix('veil://')}")
        else:
            print("  Veil          : not listening — set veil.key (12 characters or more) in the config file")
    await node.start(listen_uris)
    # Discover public IP before printing so advertised URIs include it
    pub_ip = await node.discover_public_ip()
    if args.udp is not None and not args.no_udp:
        await _start_udp(node, args.udp)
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
        try:
            await node.start_lan_discovery()
        except OSError as exc:
            print(f"  LAN discovery : not answering, its port would not open ({exc})")
        if args.stun:
            pub = await node.discover_public_udp_addr()
            if pub:
                print(f"  STUN          : public UDP addr {pub[0]}:{pub[1]}")

    # A data connector backs every built-in app and any --launch'd apps. When
    # only the built-ins need it, bind an ephemeral loopback port;
    # --connector-port exposes a fixed one for external apps.
    registry = AppRegistry(args.data)
    if args.no_chat:
        registry.set_enabled("chat", False)
    if args.fleet:
        registry.set_installed("fleet", True)
        registry.set_enabled("fleet", True)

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
        await connector.start()
        launcher = ProcessLauncher(connector, node_id=node.id)
        for cmd in args.launch:
            await launcher.launch(shlex.split(cmd))
    elif args.launch:
        print("  NOTE          : --launch ignored (requires --connector-port or an app)")

    # The fleet app can drive this node's own console for an operator holding
    # `manage`. It is built before the console exists, so it gets the client
    # empty and the console binds itself into it below.
    local_console = fleet_console.LocalConsole()

    if connector is not None:
        host = AppHost(registry, app_storage=node.app_storage,
                       language=lambda: config.language(config_path))
        host.register("contacts", _contacts_factory(node, connector))
        host.register("chat", _chat_factory(node, connector, host=host,
                                            perms=registry.perms))
        host.register("fleet", _fleet_factory(node, connector, args.data,
                                              local_console))
        host.register("mcp", _mcp_factory(node, connector))
        await host.apply()

    console = WebConsole(node, host=args.console_host, port=args.console_port,
                         state_dir=args.data, use_tls=not args.no_tls,
                         password=args.console_password, app_host=host,
                         config_path=config_path)
    console.start(loop=asyncio.get_running_loop())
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
    _settle_the_trial(node)

    adopting = None
    if preauth is not None and host is not None:
        started = time.monotonic()
        # The publishers first, and once, whatever the mesh does next.
        pinned = _pin_publishers(node, preauth)
        if pinned:
            print(f"  Updates       : accepting releases from {pinned} "
                  f"publisher(s) named by the operator")
        if not await _adopt_operator(node, host, preauth, preauth_path,
                                     console.generated_password):
            adopting = asyncio.create_task(_keep_adopting(
                node, host, preauth, preauth_path, console.generated_password,
                started))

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
    print(f"  Web console   : {console.url}")
    for app in (host.overview() if host is not None else []):
        if app["running"]:
            print(f"  App           : {app['name']:<6} {console.url.rstrip('/')}"
                  f"{app['path']}")
    waiting = console.first_password_path
    if console.generated_password and (sys.stdout.isatty() or not waiting):
        print(f"  Password      : {console.generated_password}   (shown once — save it)")
    elif waiting:
        # Not on a terminal, so this line ends in a log that outlives it.
        print(f"  Password      : generated — read it from {waiting}; the file "
              f"is deleted at the first login")
    elif args.console_password:
        print("  Password      : (the one you set via NMESH_CONSOLE_PASSWORD)")
    else:
        print("  Password      : (existing — from console.cred)")
    if not args.no_tls:
        print(f"  TLS SHA-256   : {console.cert_fingerprint}")
    if connector is not None:
        print(f"  Data connector: 127.0.0.1:{connector.port}   token={connector.token}")
    if launcher is not None and launcher.processes:
        print(f"  Launched apps : {', '.join(p.name for p in launcher.processes)}")
    if args.console_host not in ("127.0.0.1", "localhost", "::1"):
        print("  WARNING       : console is reachable off-host — protect the network path.")
    print("=" * 60, flush=True)

    try:
        while True:
            await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        if adopting is not None:
            adopting.cancel()
        console.stop()
        if host is not None:
            await host.stop_all()   # stops each app + its console bridge
        if launcher is not None:
            await launcher.stop_all()
        if connector is not None:
            await connector.stop()
        await node.stop()  # also stops UDP listener + cleans up punch state


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

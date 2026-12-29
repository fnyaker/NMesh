"""
Data connector — plug local applications into the mesh's DATA flow.

An external program (on the same host, or a Docker container sharing the socket)
connects, authenticates with a token, declares the **app id** of the section it
speaks on, and then exchanges end-to-end mesh messages:

    → AUTH   <app_id:APP_ID_LEN><token>
    ← AUTH_OK
    → SEND   <target_id:20><payload>      (node.send_data, framed with app_id)
    → WHOAMI
    ← WHOAMI <our_node_id:20>
    ← RECV   <src_id:20><payload>          (only for this client's app section)
    → MANIFEST <json>                      (what this app asks to be allowed)
    ← PERMS    <json>                      (what it holds)
    → CONTROL  <control frame>             (the internal API: the console's own
    ← CONTROL_REPLY <reply frame>           operations, as far as it was granted)

This is the *data* plane (distinct from the web console, which is the management
plane). It is fully asyncio and lives on the node's event loop, so it talks to
the node directly — no threads.

Application multiplexing (see :mod:`src.app_channel`): a client's app id names a
section of the E2E DATA plane. Outgoing payloads are framed ``app_id ‖ payload``
before ``node.send_data``; inbound DATA is demultiplexed by that prefix so a
client only ever sees its own section's traffic. Management traffic never rides
the DATA plane, so it is structurally outside every app section.

Security (see AGENTS.md): a token (constant-time compare) gates every action;
nothing is accepted before AUTH. The shared token opens only sections that are
nobody's in particular; an app's own section takes that app's own token
(`DataConnector._needs_own_token`). Frames are size-capped and the client count is
bounded. A message whose section header is missing/short is dropped, never
delivered. Bind to loopback by default, or to a Unix socket (chmod 0600) for
container IPC; an ``ssl_context`` may be supplied to wrap the TCP listener.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import hmac
import json
import re
import os
import secrets
import struct
import threading
import time

from . import alerts
from . import app_api
from . import app_perms
from . import faults
from . import logbook
from . import safe_file
from .app_auth import CTX_LEN, MAX_PURPOSE_LEN
from .app_storage import MAX_KEY_LEN, MAX_VALUE
from .app_channel import (APP_ID_LEN, GENERIC_APP_ID, builtin_id,
                          frame as _frame, unframe as _unframe)
from .ip_utils import wait_closed_bounded
from .node_id import NodeID

_LEN = struct.Struct("!I")
_MAX_FRAME = 70_000        # 1 type byte + 20-byte id + up to ~60 KiB payload
# The one frame that is larger: a value for the app's drawer, up to what the
# drawer takes (`app_storage.MAX_VALUE`), its key and their lengths. The limit
# of the other frames cut the connection on it, and with it the app.
_MAX_STORE_FRAME = MAX_VALUE + 4 * MAX_KEY_LEN + 8
_MAX_CLIENTS = 64
# Connections accepted but not yet authenticated. `_clients` only counts a
# client *after* AUTH, so counting that alone meant a process that never sent
# its first frame was never counted at all — and there is no deadline on a read
# that has not arrived. The socket is loopback or a Unix socket, but a container
# sharing it is an explicitly supported deployment.
_MAX_PENDING_CLIENTS = 16
_AUTH_DEADLINE = 10.0      # seconds a connection has to send its AUTH frame
# How long a client waits for the node to answer one question. One question is
# in flight at a time (replies carry no id, so they are matched by order), which
# is why this exists at all: without a bound, one slow answer holds every other
# question the app will ever ask.
_ASK_TIMEOUT = 15.0
# …except the one that deliberately asks the network. The node bounds that
# round itself; this outlasts it rather than racing it.
_LOOKUP_TIMEOUT = 30.0
# Frames queued for one client. A client that stops reading must not be able to
# hold the pump — and with it every other app's inbound delivery.
_MAX_CLIENT_QUEUE = 64

_KLEN = struct.Struct("!H")   # key-length prefix for STORE_PUT
_MAX_LIST = 60_000            # cap on a serialised key list reply
# Pushed log lines a client holds before the oldest are dropped. A subscriber
# that stops reading is a subscriber with a gap, never a growing process.
_CLIENT_LOG_INBOX = 1024
_ASSERT_HEAD = struct.Struct("!20s32sI")     # audience, ctx, ttl
_VERIFY_HEAD = struct.Struct("!B32sH")       # flags, ctx, purpose length

# client → server
_AUTH = 0x01
_SEND = 0x02
_WHOAMI = 0x03
_STORE_GET = 0x04     # body = key(utf-8)
_STORE_PUT = 0x05     # body = keylen(2) ‖ key(utf-8) ‖ value
_STORE_DEL = 0x06     # body = key(utf-8)
_STORE_LIST = 0x07    # body = empty
_APP_DHT_PUT = 0x08   # body = flag(1) ‖ keylen(2) ‖ enc_key ‖ content
_APP_DHT_GET = 0x09   # body = keylen(2) ‖ dec_key ‖ content_key(20)
_PSEUDO_MINE = 0x0A   # body = empty            — what is this node called?
_PSEUDO_LOOKUP = 0x0B # body = flags(1) ‖ query(utf-8) — find nodes by pseudo
_PSEUDO_OF = 0x0E     # body = node_id(20)*n     — what are these nodes called?
_ID_LEN = 20
_MAX_NAME_IDS = 512   # ids one resolve call may ask about (bounded, like everything)
_AUTH_ASSERT = 0x0C   # body = audience(20) ‖ ctx(32) ‖ ttl(4) ‖ purpose(utf-8)
_AUTH_VERIFY = 0x0D   # body = flags(1) ‖ ctx(32) ‖ plen(2) ‖ purpose ‖ assertion
_ABUSE = 0x0F         # body = node_id(20) ‖ weight(B) ‖ kind(B) ‖ reason(utf-8)
_ABUSE_REASON_MAX = 64   # characters of explanation kept, for an operator to read
_ATTENDED = 0x10      # body = flag(1) — is a person at this app, or is it ours?
# Logs. Writing is open to every app, reading is not — see `_may_read_logs`.
_LOG_WRITE = 0x11     # body = level(1) ‖ topiclen(1) ‖ topic ‖ message(utf-8)
_LOG_QUERY = 0x12     # body = JSON filter  — the ring, newest first
_LOG_SINCE = 0x13     # body = JSON {seq, …} — everything after a sequence
_LOG_WATCH = 0x14     # body = flag(1) ‖ level(1) — push new lines, or stop
_LOG_TOPIC_MAX = 48
# One byte per level on the wire; anything else reads as `info`, which is what
# `logbook.clean_level` does with a name it does not know and for the same
# reason — a diagnostic lost to a typo is the wrong trade.
_LEVEL_BY_CODE = {b"d": logbook.DEBUG, b"i": logbook.INFO,
                  b"w": logbook.WARN, b"e": logbook.ERROR}
_CODE_BY_LEVEL = {level: code for code, level in _LEVEL_BY_CODE.items()}
# server → client
_AUTH_OK = 0x81
_AUTH_FAIL = 0x82
_RECV = 0x83
_WHOAMI_RESP = 0x84
_STORE_VALUE = 0x85   # body = present(1) ‖ value   (GET reply)
_STORE_OK = 0x86      # body = ok(1)                (PUT / DEL reply)
_STORE_KEYS = 0x87    # body = JSON array of keys   (LIST reply)
_APP_DHT_KEY = 0x88   # body = content_key(20) or empty on error  (PUT reply)
_APP_DHT_VALUE = 0x89 # body = present(1) ‖ content                (GET reply)
_PSEUDO_MINE_RESP = 0x8A  # body = pseudo(utf-8), empty when unnamed  (MINE reply)
_PSEUDO_RESULTS = 0x8B # body = JSON [{id, pseudo, ts, match}]     (LOOKUP reply)
_PSEUDO_NAMES = 0x8E  # body = JSON {id_hex: pseudo}              (OF reply)
_AUTH_ASSERTION = 0x8C # body = the signed assertion, or empty on refusal
_AUTH_PRINCIPAL = 0x8D # body = JSON principal, or JSON null when it fails
# A problem worth a person's attention. Open to every app, like a log line and
# for the same reason: the node attributes it, bounds it, and decides what the
# board looks like — an app that could post as the core would be an app that
# could make an operator act on something the node never said.
_NOTIFY = 0x15        # body = level(1) ‖ keylen(1) ‖ key ‖ JSON {summary, detail}
_NOTIFY_KEY_MAX = 64
# Who this node is connected to. Read-only, and behind a grant of its own: a
# link list is who this machine keeps company with, which is the same kind of
# thing as its log and not the kind of thing an app is owed for existing.
_LINKS = 0x16         # body = empty
# Permissions and the internal API (`src/app_perms.py`, `src/control/`).
_MANIFEST = 0x17      # body = JSON manifest — what this app asks to be allowed
_PERMS_QUERY = 0x18   # body = empty — what does this app hold right now?
_CONTROL = 0x19       # body = one control-plane request frame (JSON)
_MOD_HOOK = 0x1A      # body = JSON {op, mode} or {op, remove: true}
_RETURN = 0x1B        # body = JSON {call, ok, result | params | error}
# What this app's traffic to one node needs, for a while (`src/mesh/traffic.py`).
_PROFILE = 0x1C       # body = target(20) ‖ profile(1) ‖ ttl_s(2)
_PROFILE_OK = 0x97    # body = ok(1)
_PROFILE_NAMES = {0: None, 1: "realtime", 2: "bulk"}
_PROFILE_CODES = {None: 0, "realtime": 1, "bulk": 2}
_LOG_LINES = 0x8F     # body = JSON {lines, matched, returned, seq, lost?}
_LOG_LINE = 0x90      # body = JSON one line, pushed to a watching client
_LINKS_VIEW = 0x92    # body = JSON {links: [...]}, or {refused: true}
_PERMS = 0x93         # body = JSON {app_id, identified, granted, requested, error?}
_CONTROL_REPLY = 0x94 # body = the plane's reply frame, carrying the request's id
_MOD_ACK = 0x95       # body = JSON {ok, error?, hooks}
_CALL = 0x96          # body = JSON {call, kind, op, mode?, params, result?}

# Control calls one client may have in flight at once. Each one is a thread
# while it runs, and a client is one app: more than this is an app flooding the
# plane, and the answer is a refusal it can read rather than a queue it cannot.
_MAX_CONTROL_INFLIGHT = 4
# Questions the node is waiting for clients to answer (a mod's, an app API
# call), all clients together, and how long each may take. A client that does
# not answer in time is answered *for*: a mod falls back to the node's own
# operation, an app call is refused.
_MAX_CALLS = 64
# Launched programs holding a token at once (the launcher's own ceiling).
_MAX_LAUNCH_TOKENS = 64
# What an `AUTH_FAIL` says to a client whose token is good and whose claim is
# not. Older clients ignore the body.
_NEEDS_OWN_TOKEN = b"this app id is opened by the app's own token only"
_MOD_TIMEOUT = 5.0
_API_TIMEOUT = 10.0
# What a client reads in one frame. Larger than what it may send: a control
# reply is up to `frame.MAX_REPLY` (512 kB), and a reply cut short would be a
# client hung on an answer it already received.
_MAX_REPLY_FRAME = 600_000
_ID_PEEK = re.compile(rb'"id"\s*:\s*"([^"\\]{0,64})"')

# What each frame needs, beyond having authenticated. The ordinary ones are
# what every client always had, and an app with no manifest keeps them all;
# an app with one gets what it asked for. Reading the node's own data needs a
# grant whatever the manifest says.
_FRAME_PERMISSION = {
    _SEND: "network", _PROFILE: "network",
    _STORE_GET: "storage", _STORE_PUT: "storage", _STORE_DEL: "storage",
    _STORE_LIST: "storage",
    _APP_DHT_PUT: "dht", _APP_DHT_GET: "dht",
    _PSEUDO_MINE: "names", _PSEUDO_LOOKUP: "names", _PSEUDO_OF: "names",
    _AUTH_ASSERT: "identity", _AUTH_VERIFY: "identity",
    _ABUSE: "report", _LOG_WRITE: "log", _NOTIFY: "notify",
}
# A refused question is still answered — with the empty answer — so an app
# that is not permitted never looks like a node that has wedged.
_REFUSED_ANSWER = {
    _STORE_GET: (_STORE_VALUE, b"\x00"), _STORE_PUT: (_STORE_OK, b"\x00"),
    _STORE_DEL: (_STORE_OK, b"\x00"), _STORE_LIST: (_STORE_KEYS, b"[]"),
    _APP_DHT_PUT: (_APP_DHT_KEY, b""), _APP_DHT_GET: (_APP_DHT_VALUE, b"\x00"),
    _PSEUDO_MINE: (_PSEUDO_MINE_RESP, b""), _PSEUDO_LOOKUP: (_PSEUDO_RESULTS, b"[]"),
    _PSEUDO_OF: (_PSEUDO_NAMES, b"{}"),
    _PROFILE: (_PROFILE_OK, b"\x00"),
    _AUTH_ASSERT: (_AUTH_ASSERTION, b""), _AUTH_VERIFY: (_AUTH_PRINCIPAL, b"null"),
}
# The two grants that came before permissions, for a connector built with the
# older `grants=` callable and no permission book.
_LEGACY_GRANT = {"readstate.logs": "logs", "readstate.links": "links"}


def _number(raw) -> float:
    """A number, or zero. Never a refusal and never an exception: a filter
    field that is not a number is a caller mistake, and the answer to it is an
    unfiltered axis rather than a reply that never comes."""
    try:
        value = float(raw or 0)
    except (TypeError, ValueError):
        return 0.0
    return value if value == value and value > 0 else 0.0


# Lines of a link list one answer may carry. A node with more links than this
# has a map problem, not a listing problem.
_MAX_LINKS = 256


def _grant_check(log_access, grants):
    """One callable answering ``(app_id, capability) -> bool``.

    ``grants`` is what a node is built with now. ``log_access`` is the older
    spelling — a callable that answered the *log* question alone — and it is
    still honoured, because a runner written against it is not wrong, it is
    early. Neither present means nothing is granted, which is the only safe
    default for a question about somebody else's data."""
    if callable(grants):
        return grants
    if callable(log_access):
        return lambda app_id, capability: (capability == "logs"
                                           and log_access(app_id))
    return None


def _fit(answer: dict) -> bytes:
    """One answer, serialised so that it fits a frame **and stays JSON**.

    Truncating the serialised text would be shorter and would hand the client
    half an object. So the lines are halved until what is left fits, exactly as
    a long key list is, and the counts beside them still say how much matched."""
    blob = json.dumps(answer).encode("utf-8")
    while len(blob) > _MAX_LIST and answer.get("lines"):
        answer = dict(answer, lines=answer["lines"][:len(answer["lines"]) // 2])
        answer["returned"] = len(answer["lines"])
        blob = json.dumps(answer).encode("utf-8")
    return blob


async def _read_frame(reader: asyncio.StreamReader, limit: int = _MAX_FRAME,
                      larger: dict | None = None) -> tuple[int, bytes]:
    """``larger``: the frame types with a limit of their own."""
    larger = larger or {}
    (length,) = _LEN.unpack(await reader.readexactly(_LEN.size))
    if length < 1 or length > max([limit, *larger.values()]):
        raise ValueError("frame length out of bounds")
    ftype = (await reader.readexactly(1))[0]
    if length > larger.get(ftype, limit):
        raise ValueError("frame length out of bounds")
    return ftype, await reader.readexactly(length - 1)


async def _write_frame(writer: asyncio.StreamWriter, ftype: int, body: bytes) -> None:
    payload = bytes([ftype]) + body
    writer.write(_LEN.pack(len(payload)) + payload)
    await writer.drain()


class DataConnector:
    def __init__(self, node, *, host: str = "127.0.0.1", port: int = 0,
                 unix_path: str | None = None, token: str | None = None,
                 ssl_context=None, log_access=None, grants=None,
                 perms=None, app_secret: bytes | None = None,
                 reserved_names=()) -> None:
        self._node = node
        # What each app asked for and was granted (`src/app_perms.py`). With
        # one, every frame is checked against it; without one — a connector
        # built the older way — every client keeps what it always had.
        self._perms = perms
        # The key per-app tokens are derived from. Never sent anywhere, and
        # distinct from the shared token on purpose: a process holding the
        # shared token must not be able to work out what any app's is.
        self._app_secret = app_secret or secrets.token_bytes(32)
        # Clients that authenticated *as* their app — with that app's own
        # token. Only these are ever answered anything above `normal`.
        self._identified: set = set()
        # Names an attached app may not take for its API: the built-ins'.
        self._reserved = frozenset(reserved_names)
        self._reserved_ids = frozenset(builtin_id(name) for name in self._reserved)
        # Tokens given to launched programs -> the section each one opened,
        # ``None`` until it has connected once.
        self._launch_tokens: dict[str, bytes | None] = {}
        self._token_file: str | None = None
        # The control plane apps drive the node through (`bind_plane`).
        self._plane = None
        self._control_inflight: dict = {}
        # What attached apps expose: writer -> (name, operations).
        self._apis: dict = {}
        # Questions put to clients and not yet answered: call id -> future.
        self._calls: dict = {}
        # Control calls running: held so a task is never collected mid-call.
        self._control_tasks: set = set()
        self.hooks = ModHooks(self)
        # What an app may *read* of the node's own data — its log, its links.
        # Writing is open to every app, because what an app writes is stamped
        # with its own id here and can only ever be attributed to it; reading
        # is somebody else's data (the core's lines, every other app's, this
        # machine's neighbours), which is a different question with a different
        # answer. Closed unless somebody opens it: the callable is supplied by
        # whoever builds the node — the registry's per-app grants — and no
        # callable means nothing is granted.
        self._grants = _grant_check(log_access, grants)
        # Clients that asked to be pushed new lines, and the floor each wants.
        self._log_watchers: dict = {}
        self._host = host
        self.port = port
        self._unix_path = unix_path
        self._ssl = ssl_context
        self.token = token or secrets.token_urlsafe(24)
        self._token_bytes = self.token.encode("utf-8")
        # writer -> app_id: each client is bound to one app section.
        self._clients: dict[asyncio.StreamWriter, bytes] = {}
        # Of those, the ones that are nobody's window (`_ATTENDED`). Held as
        # the exception rather than as a flag per client because a client that
        # says nothing is a program somebody started, which is the only thing
        # every client written before the frame existed can be.
        self._unattended: set[asyncio.StreamWriter] = set()
        # app_id -> AppAuth. One per section, kept so its replay cache persists
        # across frames and across a client reconnecting.
        self._auths: dict[bytes, object] = {}
        self._server: asyncio.AbstractServer | None = None
        self._pump_task: asyncio.Task | None = None
        # writer -> outbound queue + its pump task. One slow app must not stall
        # the others, so each client drains at its own pace and is dropped if it
        # falls too far behind.
        self._outbox: dict[asyncio.StreamWriter, asyncio.Queue] = {}
        self._writers: dict[asyncio.StreamWriter, asyncio.Task] = {}
        self._pending: int = 0
        # The loop this connector runs on, and the thread it runs on. A log
        # line is recorded from wherever the code that wrote it happens to
        # live — a receive loop, a console thread — and an `asyncio.Queue` is
        # not thread-safe, so a line from off the loop is handed across.
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int = 0

    @property
    def host(self) -> str:
        return self._host

    def token_for(self, app_id: bytes) -> str:
        """The token one app authenticates *as itself* with.

        Derived, so nothing has to be stored per app, and stable for as long as
        the secret is — which the node keeps in its state, so an app in a
        container keeps working across a restart. Holding it is what makes a
        client that app: grants are held by an app id, and the shared token
        only ever says "a local process"."""
        digest = hmac.new(self._app_secret, b"nmesh-app-token\x00" + bytes(app_id),
                          hashlib.sha256).digest()
        return "app-" + base64.urlsafe_b64encode(digest[:24]).decode("ascii")

    def launch_token(self) -> str:
        """A token for one launched program, instead of the shared one.

        It opens the first section the program declares and no other: a launched
        program may name its own id, so what it will be is not known here. It
        proves no more than the shared token does — nobody said which app this
        is — and it goes with the program (`revoke_launch_token`)."""
        if len(self._launch_tokens) >= _MAX_LAUNCH_TOKENS:
            raise RuntimeError("too many launched programs")
        token = "run-" + secrets.token_urlsafe(24)
        self._launch_tokens[token] = None
        return token

    def revoke_launch_token(self, token: str) -> None:
        self._launch_tokens.pop(token, None)

    def _launched_as(self, offered: bytes, app_id: bytes) -> str | None:
        """The launch token offered, if it is one and may open this section."""
        found = None
        for token in self._launch_tokens:           # every one, in constant time
            if hmac.compare_digest(offered, token.encode("ascii")):
                found = token
        if found is None or self._launch_tokens[found] not in (None, app_id):
            return None
        return found

    def _needs_own_token(self, app_id: bytes, *, connecting: bool = False) -> bool:
        """Is this section somebody's, so that only that app's token opens it?

        Yes for a built-in, for an app that ever proved itself or that a person
        granted something, for one attached with its own token now, and for an
        installed package. No for the generic section, which is by definition
        nobody's, and for any id nobody has claimed: that is every app written
        against the shared token. The packages are looked at on connecting only;
        the rest is cheap enough to be asked at every frame."""
        if app_id == GENERIC_APP_ID:
            return False
        if app_id in self._reserved_ids or any(
                self._clients.get(writer) == app_id for writer in self._identified):
            return True
        app_hex = app_id.hex()
        owned = getattr(self._perms, "owned", None)
        if owned is not None and owned(app_hex):
            return True
        listing = getattr(self._node, "installed_list", None)
        if not connecting or listing is None:
            return False
        try:
            return any(row.get("app_id") == app_hex for row in listing())
        except Exception as exc:        # noqa: BLE001 — unknown is not nobody's
            faults.note("connector installed apps", exc)
            return True

    def _lapsed(self, writer) -> bool:
        """A client let in without its app's own token, whose section has
        become somebody's since."""
        app_id = self._clients.get(writer)
        return (app_id is not None and writer not in self._identified
                and self._needs_own_token(app_id))

    def _refused_claim(self, app_id: bytes) -> None:
        """Tell the operator: this is what an app that stopped working after an
        update looks like. One line however many try, naming the last."""
        book = getattr(self._node, "alerts", None)
        if book is not None:
            book.raise_alert(
                "connector:own-token",
                "an app was refused: its id needs its own connector token",
                source="connector",
                detail=f"app {app_id.hex()} used the shared token; its own is on "
                       f"the Apps page, or from: nmeshctl call apps.token")

    def _app_arrived(self, app_id: bytes) -> None:
        """An app proved itself: from now on the section is its own, and
        whoever sat on it without its token goes."""
        if app_id == GENERIC_APP_ID:
            return
        prove = getattr(self._perms, "prove", None)
        if prove is not None:
            prove(app_id.hex())
        for writer in [w for w, held in self._clients.items()
                       if held == app_id and w not in self._identified]:
            writer.close()          # its handler reads the end and unwinds

    def write_token(self, state_dir: str | None) -> str | None:
        """Put the shared token where the operator can read it: a 0600 file in
        the state directory, for as long as this connector runs. Its path, or
        ``None`` when there is nowhere to write it."""
        if not state_dir:
            return None
        path = os.path.join(state_dir, "connector.token")
        tmp = f"{path}.tmp.{os.getpid()}"       # as versions to 0.4.124 named it
        try:
            if os.path.lexists(tmp):
                os.unlink(tmp)
            if os.path.lexists(path):
                os.unlink(path)     # a link there is not followed
            safe_file.write_atomic(path, self._token_bytes + b"\n")
        except OSError as exc:
            faults.note("connector token file", exc)
            return None
        self._token_file = path
        return path

    def bind_plane(self, plane) -> None:
        """Let identified clients drive the node through ``plane``."""
        self._plane = plane

    async def start(self) -> None:
        if self._unix_path:
            # 0600 from the moment it exists, not by a chmod afterwards: the
            # same window AGENTS.md rejects for the identity file. A umask
            # around the bind is the only way to get it — a socket's mode is set
            # when it is created.
            previous = os.umask(0o177)
            try:
                self._server = await asyncio.start_unix_server(
                    self._handle_client, path=self._unix_path)
            finally:
                os.umask(previous)
            try:
                os.chmod(self._unix_path, 0o600)   # belt and braces
            except OSError:
                pass
        else:
            self._server = await asyncio.start_server(
                self._handle_client, self._host, self.port, ssl=self._ssl)
            self.port = self._server.sockets[0].getsockname()[1]
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._pump_task = asyncio.create_task(self._pump())
        # An app somebody is *at* is what "this node is being used" means from
        # here, and it is a *state* rather than an event: a chat window open
        # with nobody typing is still a window open. So the node is handed
        # something it can ask, instead of being told once and left to time it
        # out. See `MeshNode.hold_awake` and `attended_clients`.
        hold = getattr(self._node, "hold_awake", None)
        if hold is not None:
            hold("app", lambda: self.attended_clients() > 0)
        # Lines reach a subscriber as they are recorded rather than by being
        # asked for. Registered here rather than by the node because this is
        # the thing that has subscribers, and it costs nothing while there are
        # none: with no watcher `push_log` returns on its first test.
        book = self._book()
        if book is not None:
            book.sink = self.push_log

    async def stop(self) -> None:
        if self._pump_task is not None:
            self._pump_task.cancel()
            try:
                await self._pump_task
            except (asyncio.CancelledError, Exception):
                pass
            self._pump_task = None
        # The clients go first, and that order is the whole point. Since Python
        # 3.12 ``Server.wait_closed()`` waits for every accepted connection to
        # finish as well as for the listening socket, so awaiting it while a
        # client is still parked in its handler is a deadlock: the wait needs
        # the handlers to end, and the only thing that ends them is the close
        # below. On 3.11 it returned immediately and the ordering never showed.
        # Closing the writer shuts the transport both ways, so the handler's
        # read returns EOF and it unwinds on its own.
        for task in list(self._writers.values()):
            task.cancel()
        self._writers.clear()
        self._outbox.clear()
        for w in list(self._clients):
            try:
                w.close()
            except Exception:
                pass
        self._clients.clear()
        self._identified.clear()
        self._apis.clear()
        self.hooks.clear()
        for future in list(self._calls.values()):
            if not future.done():
                future.cancel()
        self._calls.clear()
        self._unattended.clear()
        self._log_watchers.clear()
        self._watching_changed()
        book = self._book()
        if book is not None and getattr(book, "sink", None) == self.push_log:
            book.sink = None
        if self._server is not None:
            self._server.close()
            await wait_closed_bounded(self._server)
            self._server = None
        if self._unix_path and os.path.exists(self._unix_path):
            try:
                os.unlink(self._unix_path)
            except OSError:
                pass
        if self._token_file is not None:
            try:
                os.unlink(self._token_file)     # it opens nothing any more
            except OSError:
                pass
            self._token_file = None
        drop = getattr(self._node, "drop_awake", None)
        if drop is not None:
            drop("app")     # a connector that has stopped holds nothing awake

    async def _pump(self) -> None:
        """Demultiplex inbound mesh messages by app section to matching clients.

        Never writes to a socket itself. Writing here meant one client that had
        stopped reading blocked `drain()` and with it **every** app's inbound
        delivery, while `_data_queue` kept filling behind it. Each client has its
        own bounded queue and its own writer; a client that falls behind loses
        frames, alone.

        Never raises out, either: this task dying stopped inbound app data for
        good, with nothing to restart it."""
        while True:
            try:
                src, framed = await self._node.receive_data()
                parsed = _unframe(framed)
                if parsed is None:
                    continue  # no section header — drop (reject by default)
                app_id, payload = parsed
                body = src.raw + payload
                for w, w_app in list(self._clients.items()):
                    if w_app != app_id:
                        continue  # not this client's section
                    if not self._permitted(w, "network"):
                        continue  # an app that may not exchange messages
                    self._offer(w, _RECV, body)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue

    def _offer(self, writer: asyncio.StreamWriter, ftype: int,
               body: bytes) -> None:
        """Queue one frame for a client, or drop it if that client is behind.

        Never writes to the socket and never awaits: every caller here is on a
        path — the inbound pump, a log line being recorded — where one client
        that has stopped reading must cost that client and nobody else."""
        queue = self._outbox.get(writer)
        if queue is None:
            return
        try:
            queue.put_nowait((ftype, body))
        except asyncio.QueueFull:
            pass          # this client is behind; the others are not

    async def _drain_client(self, writer: asyncio.StreamWriter,
                            queue: asyncio.Queue) -> None:
        """Write one client's frames, at that client's own pace."""
        try:
            while True:
                ftype, body = await queue.get()
                await _write_frame(writer, ftype, body)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._clients.pop(writer, None)
            self._drop_log_watcher(writer)

    async def _handle_client(self, reader: asyncio.StreamReader,
                             writer: asyncio.StreamWriter) -> None:
        # Counted from accept, not from AUTH: a connection that never sends its
        # first frame is still a connection, and nothing else was counting it.
        if (len(self._clients) >= _MAX_CLIENTS
                or self._pending >= _MAX_PENDING_CLIENTS):
            writer.close()
            return
        self._pending += 1
        try:
            # …and it has a deadline to use it. There is no timeout on a read
            # that never arrives.
            async with asyncio.timeout(_AUTH_DEADLINE):
                ftype, body = await _read_frame(reader)
            # AUTH body = app_id(APP_ID_LEN) ‖ token. The token is compared in
            # constant time; the app id names this client's section. Either
            # token opens the connector: the shared one says "a local process",
            # the app's own says "this app" — and only that one is answered
            # anything a human granted to the app (`_permitted`). A section that
            # is somebody's is opened by that app's own token alone.
            if ftype != _AUTH or len(body) < APP_ID_LEN:
                await _write_frame(writer, _AUTH_FAIL, b"")
                writer.close()
                return
            app_id = body[:APP_ID_LEN]
            offered = body[APP_ID_LEN:]
            shared = hmac.compare_digest(offered, self._token_bytes)
            own = hmac.compare_digest(offered,
                                      self.token_for(app_id).encode("ascii"))
            launched = self._launched_as(offered, app_id)
            if not (shared or own or launched is not None):
                await _write_frame(writer, _AUTH_FAIL, b"")
                writer.close()
                return
            if not own and self._needs_own_token(app_id, connecting=True):
                self._refused_claim(app_id)
                await _write_frame(writer, _AUTH_FAIL, _NEEDS_OWN_TOKEN)
                writer.close()
                return
            if launched is not None:
                self._launch_tokens[launched] = app_id
            # Before the answer: what is judged here must still hold when the
            # client is counted, and writing gives the loop away.
            self._clients[writer] = app_id
            if own:
                self._identified.add(writer)
                self._app_arrived(app_id)
            # …and the largest drawer value it takes, which a node that says
            # nothing here cuts the connection on (0.4.124 and before).
            await _write_frame(writer, _AUTH_OK, _LEN.pack(MAX_VALUE))
            queue: asyncio.Queue = asyncio.Queue(_MAX_CLIENT_QUEUE)
            self._outbox[writer] = queue
            self._writers[writer] = asyncio.create_task(
                self._drain_client(writer, queue))
            self._pending -= 1
            while True:
                ftype, body = await _read_frame(
                    reader, larger={_STORE_PUT: _MAX_STORE_FRAME})
                if self._lapsed(writer):
                    break
                needed = _FRAME_PERMISSION.get(ftype)
                if needed is not None and not self._permitted(writer, needed):
                    refused = _REFUSED_ANSWER.get(ftype)
                    if refused is not None:
                        await _write_frame(writer, *refused)
                    continue
                if ftype == _SEND:
                    if len(body) < 20:
                        continue
                    target = NodeID(body[:20])
                    try:
                        await self._node.send_data(target, _frame(app_id, body[20:]))
                    except Exception:
                        pass  # bad target / self-send — ignore, keep serving
                elif ftype == _PROFILE:
                    await _write_frame(writer, _PROFILE_OK,
                                       b"\x01" if self._declare_profile(app_id, body)
                                       else b"\x00")
                elif ftype == _WHOAMI:
                    await _write_frame(writer, _WHOAMI_RESP, self._node.id.raw)
                elif ftype in (_STORE_GET, _STORE_PUT, _STORE_DEL, _STORE_LIST):
                    # Local secure store. The drawer is this client's app section
                    # (app_id bound at AUTH): an app can never touch another's.
                    await self._handle_store(writer, app_id, ftype, body)
                elif ftype in (_APP_DHT_PUT, _APP_DHT_GET):
                    # Per-app DHT: same session-bound app_id names the namespace.
                    await self._handle_app_dht(writer, app_id, ftype, body)
                elif ftype in (_PSEUDO_MINE, _PSEUDO_LOOKUP, _PSEUDO_OF):
                    # Pseudos are the node's, not the app's — read-only here.
                    await self._handle_pseudo(writer, ftype, body)
                elif ftype in (_AUTH_ASSERT, _AUTH_VERIFY):
                    # App-level identity. Same rule as the drawer and the app
                    # DHT: the app id comes from the AUTH session, never the
                    # frame, so an app can only ever speak for its own section.
                    await self._handle_app_auth(writer, app_id, ftype, body)
                elif ftype == _ABUSE:
                    self._handle_abuse(app_id, body)
                elif ftype == _ATTENDED:
                    self._note_attended(writer, body)
                elif ftype == _LOG_WRITE:
                    self._handle_log_write(app_id, body)
                elif ftype in (_LOG_QUERY, _LOG_SINCE, _LOG_WATCH):
                    await self._handle_log_read(writer, app_id, ftype, body)
                elif ftype == _NOTIFY:
                    self._handle_notify(app_id, body)
                elif ftype == _LINKS:
                    await self._handle_links(writer, app_id)
                elif ftype in (_MANIFEST, _PERMS_QUERY):
                    await self._handle_manifest(writer, app_id, ftype, body)
                elif ftype == _CONTROL:
                    await self._start_control(writer, app_id, body)
                elif ftype == _MOD_HOOK:
                    await self._handle_mod_hook(writer, app_id, body)
                elif ftype == _RETURN:
                    self._handle_return(writer, body)
                # unknown types are ignored
        except (asyncio.IncompleteReadError, ConnectionError, ValueError,
                OSError, asyncio.TimeoutError):
            pass
        except asyncio.CancelledError:
            raise
        finally:
            if writer not in self._outbox:
                self._pending = max(0, self._pending - 1)
            gone = self._clients.pop(writer, None)
            if gone is not None and gone not in self._clients.values():
                self._forget_profiles(gone)
            self._identified.discard(writer)
            self._apis.pop(writer, None)
            self._control_inflight.pop(writer, None)
            self.hooks.drop(writer)
            self._fail_calls(writer)
            self._unattended.discard(writer)
            self._drop_log_watcher(writer)
            self._outbox.pop(writer, None)
            task = self._writers.pop(writer, None)
            if task is not None:
                task.cancel()
            try:
                writer.close()
            except Exception:
                pass

    def attended_clients(self) -> int:
        """Attached apps that are somebody's window, not sockets attached.

        The difference is the whole of why this counts rather than testing
        `self._clients`: the node attaches its **own** built-in apps at boot —
        chat is enabled by default — so the number of sockets on this connector
        is never zero, on the busiest node and on one nobody has touched in a
        week alike. Read as "somebody is using this node" it kept MLO bundling
        for ever on a machine with no page open and nobody typing, which is
        exactly the state it exists to stay out of. An app the node started for
        itself says so (`_ATTENDED`); what says a person is there is its page,
        and the console is what sees that."""
        return sum(1 for writer in self._clients
                   if writer not in self._unattended)

    def _note_attended(self, writer: asyncio.StreamWriter, body: bytes) -> None:
        """Record whether a person is at this app.

        A client that never sends the frame is attended, which is what every
        client written before it existed is. The declaration can therefore only
        ever claim *less* — there is nothing here a local process can say to be
        counted as somebody who is not there. An empty body is malformed and
        changes nothing (reject by default)."""
        if not body:
            return
        if body[0]:
            self._unattended.discard(writer)
        else:
            self._unattended.add(writer)

    def _declare_profile(self, app_id: bytes, body: bytes) -> bool:
        """``PROFILE``: what this app's traffic to one node needs. Malformed,
        unknown or refused all answer no; nothing else happens."""
        if len(body) != 23 or body[20] not in _PROFILE_NAMES:
            return False
        declare = getattr(self._node, "set_traffic_profile", None)
        if declare is None:
            return False
        try:
            return bool(declare(app_id, NodeID(body[:20]), _PROFILE_NAMES[body[20]],
                                float(int.from_bytes(body[21:23], "big"))))
        except Exception:
            return False

    def _forget_profiles(self, app_id: bytes) -> None:
        """The last client of an app went: so does what it declared."""
        forget = getattr(self._node, "forget_traffic_profiles", None)
        if forget is not None:
            try:
                forget(app_id)
            except Exception:
                pass

    async def _handle_store(self, writer: asyncio.StreamWriter, app_id: bytes,
                            ftype: int, body: bytes) -> None:
        """Serve one local-store request against this client's drawer. Every
        malformed frame is dropped silently (reject by default); the node's
        AppStorage enforces all bounds and returns False on any breach.

        Off the loop thread: a drawer write serialises up to `MAX_DRAWER_BYTES`,
        base64s it, encrypts it and `fsync`s — so an app writing at any rate
        stalled the whole node once per write. `AppStorage` holds its own lock,
        so it is safe to call from a worker."""
        if ftype == _STORE_GET:
            try:
                key = body.decode("utf-8")
            except UnicodeDecodeError:
                return
            value = await asyncio.to_thread(
                self._node.app_store_get, app_id, key)
            present = b"\x01" if value is not None else b"\x00"
            await _write_frame(writer, _STORE_VALUE, present + (value or b""))
        elif ftype == _STORE_PUT:
            if len(body) < _KLEN.size:
                return
            (klen,) = _KLEN.unpack(body[:_KLEN.size])
            off = _KLEN.size
            if len(body) < off + klen:
                return
            try:
                key = body[off:off + klen].decode("utf-8")
            except UnicodeDecodeError:
                return
            ok = await asyncio.to_thread(
                self._node.app_store_put, app_id, key, body[off + klen:])
            await _write_frame(writer, _STORE_OK, b"\x01" if ok else b"\x00")
        elif ftype == _STORE_DEL:
            try:
                key = body.decode("utf-8")
            except UnicodeDecodeError:
                return
            ok = await asyncio.to_thread(
                self._node.app_store_delete, app_id, key)
            await _write_frame(writer, _STORE_OK, b"\x01" if ok else b"\x00")
        elif ftype == _STORE_LIST:
            keys = await asyncio.to_thread(self._node.app_store_list, app_id)
            blob = json.dumps(keys).encode("utf-8")
            # The reply must fit one frame; hand back as many keys as fit. Apps
            # with huge key spaces should keep their own index in a value.
            while len(blob) > _MAX_LIST and keys:
                keys = keys[:len(keys) // 2]
                blob = json.dumps(keys).encode("utf-8")
            await _write_frame(writer, _STORE_KEYS, blob)

    async def _handle_app_dht(self, writer: asyncio.StreamWriter, app_id: bytes,
                              ftype: int, body: bytes) -> None:
        """Serve one per-app DHT request in this client's namespace. The app id
        comes from the session, never the frame. Any malformed frame or DHT
        error yields an empty/absent reply (reject by default), never a crash."""
        if ftype == _APP_DHT_PUT:
            if len(body) < 1 + _KLEN.size:
                return
            flag = body[0]
            (klen,) = _KLEN.unpack(body[1:1 + _KLEN.size])
            off = 1 + _KLEN.size
            if len(body) < off + klen:
                return
            enc_key = body[off:off + klen] if flag else None
            content = body[off + klen:]
            try:
                key = await self._node.app_dht_put(app_id, content, enc_key)
            except Exception:
                key = b""   # oversized / bad key — signal failure with empty key
            await _write_frame(writer, _APP_DHT_KEY, key)
        elif ftype == _APP_DHT_GET:
            if len(body) < _KLEN.size:
                return
            (klen,) = _KLEN.unpack(body[:_KLEN.size])
            off = _KLEN.size
            if len(body) < off + klen + 20:
                return
            dec_key = body[off:off + klen] if klen else None
            content_key = body[off + klen:off + klen + 20]
            try:
                content = await self._node.app_dht_get(app_id, content_key, dec_key)
            except Exception:
                content = None
            present = b"\x01" if content is not None else b"\x00"
            await _write_frame(writer, _APP_DHT_VALUE, present + (content or b""))

    def _handle_abuse(self, app_id: bytes, body: bytes) -> None:
        """An app says a node is abusing it.

        The app owns the *threshold* — only chat knows what too many messages
        is, only fleet knows what too many commands is — and the node owns what
        the reports add up to, because weighing one app's complaint against
        another's is not something one app can do.

        Nothing is answered. A reply would tell the app whether its report moved
        the needle, and an app is not always the honest party here: a compromised
        one that could read the standing back would have a probe for finding out
        exactly how much it can get away with. The report is also bounded on the
        way in, so a buggy app cannot bring a peer down in one call — the weight
        is clamped, and `MeshNode.report_abuse` refuses our own id outright."""
        if len(body) < 22:
            return
        try:
            target = NodeID(body[:20])
        except ValueError:
            return
        weight, kind = body[20], body[21]
        reason = body[22:_ABUSE_REASON_MAX + 22].decode("utf-8", "replace")
        try:
            self._node.report_abuse(target, float(weight),
                                    f"{reason} ({app_id.hex()[:8]})".strip(),
                                    kind=kind)
        except Exception:
            pass          # a report must never break the client's connection

    # -- logs --------------------------------------------------------------
    #
    # An app says things about itself, and may be allowed to read what the node
    # said. The two halves are deliberately unequal: a line is cheap, bounded
    # and attributed here rather than by the app, so writing costs nothing to
    # give away; reading is this node's whole diary — every other app's lines
    # and the core's — which is a privilege and is closed until granted.

    def _book(self):
        book = getattr(self._node, "logs", None)
        return book if book is not None and hasattr(book, "record") else None

    def _permitted(self, writer, permission: str) -> bool:
        """May the app this client authenticated as do this? **No** for
        anything not recognised, and never above ``normal`` for a client that
        holds only the shared token."""
        app_id = self._clients.get(writer)
        if app_id is None or self._lapsed(writer):
            return False
        if self._perms is None:
            if app_perms.level(permission) == app_perms.NORMAL:
                return True
            legacy = _LEGACY_GRANT.get(permission)
            return legacy is not None and self._may(app_id, legacy)
        try:
            return bool(self._perms.allows(app_id.hex(), permission,
                                           identified=writer in self._identified))
        except Exception:               # noqa: BLE001 — a refusal, never a crash
            return False

    def _may(self, app_id: bytes, capability: str) -> bool:
        """Does this app hold this grant? **No** unless somebody says yes.

        One question for every grant rather than one callable per grant: the
        answer belongs to whoever built the node (the registry), and a second
        way to ask it would be a second place for the answer to be wrong."""
        if self._grants is None:
            return False
        try:
            return bool(self._grants(app_id, capability))
        except Exception:               # noqa: BLE001 — a refusal, never a crash
            return False

    def _handle_log_write(self, app_id: bytes, body: bytes) -> None:
        """One line from an app. Fire and forget, like a report of abuse.

        **The source is written here, never by the app.** `app:<id>` is what
        every filter in the product groups by, so an app able to set it could
        write lines that read as the core's — and a log an operator cannot
        attribute is worse than no log."""
        book = self._book()
        if book is None or not body:
            return
        try:
            level = _LEVEL_BY_CODE.get(body[:1], "info")
            topic_len = body[1] if len(body) > 1 else 0
            topic = body[2:2 + min(topic_len, _LOG_TOPIC_MAX)].decode(
                "utf-8", "replace")
            message = body[2 + topic_len:].decode("utf-8", "replace")
            book.record(f"app:{app_id.hex()[:16]}", message,
                        level=level, topic=topic)
        except Exception:               # noqa: BLE001
            pass          # a log line must never break a client's connection

    async def _handle_links(self, writer, app_id: bytes) -> None:
        """Who this node is connected to, if this app was granted it.

        Answered either way, like a log read: an app that is simply not
        permitted must not look like a node that has wedged."""
        view = getattr(self._node, "links_view", None)
        if view is None or not self._permitted(writer, "readstate.links"):
            await _write_frame(writer, _LINKS_VIEW,
                               json.dumps({"links": [], "refused": True})
                               .encode("utf-8"))
            return
        try:
            links = view()
        except Exception:               # noqa: BLE001 — a refusal, never a crash
            links = []
        await _write_frame(writer, _LINKS_VIEW,
                           _fit({"links": list(links)[:_MAX_LINKS],
                                 "at": time.time()}))

    def _handle_notify(self, app_id: bytes, body: bytes) -> None:
        """One problem, from an app. Fire and forget, like `_ABUSE`.

        **Not answered**, deliberately: a reply would let an app read the node's
        board back, and what else is wrong with this machine is nobody's
        business but the operator's. The key is namespaced by the app here, so
        one app's notice can never overwrite another's — or the core's."""
        book = getattr(self._node, "alerts", None)
        if book is None or not body:
            return
        try:
            level = (alerts.ERROR if body[:1] == b"e" else alerts.WARN)
            key_len = body[1] if len(body) > 1 else 0
            key = body[2:2 + min(key_len, _NOTIFY_KEY_MAX)].decode(
                "utf-8", "replace")
            document = json.loads(body[2 + key_len:].decode("utf-8")) \
                if len(body) > 2 + key_len else {}
            if not isinstance(document, dict):
                document = {}
            source = f"app:{app_id.hex()[:16]}"
            book.raise_alert(f"{source}:{key}",
                             str(document.get("summary") or key),
                             level=level, source=source,
                             detail=str(document.get("detail") or ""))
        except Exception:               # noqa: BLE001
            pass          # a notice must never break a client's connection

    async def _handle_log_read(self, writer, app_id: bytes, ftype: int,
                               body: bytes) -> None:
        book = self._book()
        if book is None or not self._permitted(writer, "readstate.logs"):
            # Answered, and answered with nothing. A silent drop would leave a
            # client waiting on a reply that is never coming, which is how an
            # app that is simply not permitted looks exactly like a node that
            # has wedged.
            await _write_frame(writer, _LOG_LINES,
                               json.dumps({"lines": [], "matched": 0,
                                           "returned": 0, "seq": 0,
                                           "refused": True}).encode("utf-8"))
            return
        if ftype == _LOG_WATCH:
            on = bool(body[:1] == b"\x01") if body else False
            if on and len(self._log_watchers) < _MAX_CLIENTS:
                self._log_watchers[writer] = _LEVEL_BY_CODE.get(
                    body[1:2], "info")
            else:
                on = False
                self._log_watchers.pop(writer, None)
            self._watching_changed()
            await _write_frame(writer, _LOG_LINES,
                               json.dumps({"watching": bool(on),
                                           "run": getattr(book, "run", "")})
                               .encode("utf-8"))
            return
        try:
            asked = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(asked, dict):
                asked = {}
        except Exception:               # noqa: BLE001
            asked = {}
        # Declared, coerced, bounded — the same three steps the control plane
        # takes with an operation's arguments, because this is the same kind of
        # caller: a local process supplying whatever it likes.
        run = str(asked.get("run") or "")[:32]
        before = int(_number(asked.get("before_seq")))
        asked = {key: str(asked[key])[:_LOG_TOPIC_MAX * 4]
                 for key in ("level", "source", "topic", "contains")
                 if key in asked}
        for key in ("since_time", "until_time"):
            asked[key] = _number(asked.get(key))
        seq = _number(asked.get("seq"))
        asked["limit"] = int(_number(asked.get("limit"))) or logbook.MAX_QUERY
        asked.pop("seq", None)
        answer = (book.since(seq, run=run, **asked) if ftype == _LOG_SINCE
                  else book.query(before_seq=before, **asked))
        await _write_frame(writer, _LOG_LINES, _fit(answer))

    def _drop_log_watcher(self, writer) -> None:
        if self._log_watchers.pop(writer, None) is not None:
            self._watching_changed()

    def _watching_changed(self) -> None:
        """Keep the ring on while anybody is watching it, and let go when the
        last one leaves.

        A follower is somebody looking, which is exactly when the node keeps a
        log — and the ring being off was why a fleet console following a
        machine received nothing: nobody had happened to start it there. The
        hold is the watchers' own, so it neither stops a log an operator
        started nor survives the last watcher's going."""
        book = self._book()
        if book is None:
            return
        try:
            if self._log_watchers:
                book.hold(logbook.WATCH)
            else:
                book.release(logbook.WATCH)
        except Exception:               # noqa: BLE001 — never a client's problem
            pass

    def push_log(self, line: dict) -> None:
        """Hand one new line to every client watching, at or above its floor.

        **Synchronous and non-blocking**, because of who calls it: this is a
        `LogBook` sink, and `LogBook.record` runs inside receive loops and
        handlers. Awaiting a socket there would make writing a log line cost a
        round trip to whichever app was slowest to read.

        Nothing is buffered per subscriber either. A client too slow for its own
        queue loses pushes and catches up with `_LOG_SINCE` from the last
        sequence it saw, which is the whole reason a line carries one."""
        if not self._log_watchers or self._loop is None:
            return
        try:
            severity = logbook.rank(line.get("level"))
            blob = json.dumps(line).encode("utf-8")
            if threading.get_ident() == self._loop_thread:
                self._fan_log(severity, blob)
            else:
                self._loop.call_soon_threadsafe(self._fan_log, severity, blob)
        except Exception:               # noqa: BLE001 — never the reason a
            pass                        # loop that wrote a line dies

    def _fan_log(self, severity: int, blob: bytes) -> None:
        """Queue one serialised line for every watcher that asked for it. On
        the loop's own thread, which is where the queues may be touched."""
        for writer, floor in list(self._log_watchers.items()):
            if severity >= logbook.rank(floor):
                self._offer(writer, _LOG_LINE, blob)

    def _auth_for(self, app_id: bytes):
        """The app-auth service for this section, created once and kept.

        Keeping it matters: the replay cache lives inside it, so a fresh one per
        frame would make every assertion verifiable twice."""
        auth = self._auths.get(app_id)
        if auth is None:
            auth = self._node.app_auth(app_id)
            if len(self._auths) >= _MAX_CLIENTS:
                self._auths.pop(next(iter(self._auths)), None)
            self._auths[app_id] = auth
        return auth

    async def _handle_app_auth(self, writer: asyncio.StreamWriter, app_id: bytes,
                               ftype: int, body: bytes) -> None:
        """Mint or verify an app-auth assertion for this client's section.

        The node signs only a structured statement in the app-auth domain (see
        :mod:`src.app_auth`) — never bytes the app chose — so this is an identity
        service, not a signing oracle. Every malformed frame is answered with an
        empty/negative reply rather than an error (reject by default)."""
        auth = self._auth_for(app_id)
        if ftype == _AUTH_ASSERT:
            if len(body) < _ASSERT_HEAD.size:
                await _write_frame(writer, _AUTH_ASSERTION, b"")
                return
            audience, ctx, ttl = _ASSERT_HEAD.unpack_from(body, 0)
            purpose_raw = body[_ASSERT_HEAD.size:]
            if len(purpose_raw) > MAX_PURPOSE_LEN:
                await _write_frame(writer, _AUTH_ASSERTION, b"")
                return
            try:
                blob = auth.assert_to(audience, purpose_raw.decode("utf-8"),
                                      ctx, ttl)
            except Exception:
                blob = b""      # bad purpose / ttl / audience — refuse, don't raise
            await _write_frame(writer, _AUTH_ASSERTION, blob)
        elif ftype == _AUTH_VERIFY:
            if len(body) < _VERIFY_HEAD.size:
                await _write_frame(writer, _AUTH_PRINCIPAL, b"null")
                return
            flags, ctx, plen = _VERIFY_HEAD.unpack_from(body, 0)
            off = _VERIFY_HEAD.size
            if len(body) < off + plen or plen > MAX_PURPOSE_LEN:
                await _write_frame(writer, _AUTH_PRINCIPAL, b"null")
                return
            try:
                purpose = body[off:off + plen].decode("utf-8") if plen else None
            except UnicodeDecodeError:
                await _write_frame(writer, _AUTH_PRINCIPAL, b"null")
                return
            principal = auth.verify(body[off + plen:], purpose=purpose,
                                    ctx=ctx if flags & 1 else None)
            document = None if principal is None else {
                "id": principal.node_id.raw.hex(),
                "purpose": principal.purpose,
                "ctx": principal.ctx.hex(),
                "issued_at": principal.issued_at,
                "expires_at": principal.expires_at,
            }
            await _write_frame(writer, _AUTH_PRINCIPAL,
                               json.dumps(document).encode("utf-8"))

    async def _handle_pseudo(self, writer: asyncio.StreamWriter,
                             ftype: int, body: bytes) -> None:
        """Read this node's pseudo, or search for other nodes' pseudos.

        Deliberately read-only. The pseudo is the *node's* name, shown in the
        console and used by every app, so choosing it belongs to whoever runs
        the node — not to any app that happens to hold a connector token. There
        is no frame here that renames the node, and that is the point."""
        if ftype == _PSEUDO_MINE:
            await _write_frame(writer, _PSEUDO_MINE_RESP,
                               self._node.pseudo.encode("utf-8"))
            return
        if ftype == _PSEUDO_OF:
            names = {}
            if len(body) % _ID_LEN == 0:
                for off in range(0, min(len(body), _ID_LEN * _MAX_NAME_IDS), _ID_LEN):
                    raw = body[off:off + _ID_LEN]
                    pseudo = self._node.pseudo_of(raw)
                    if pseudo:
                        names[raw.hex()] = pseudo
            await _write_frame(writer, _PSEUDO_NAMES,
                               json.dumps(names).encode("utf-8"))
            return
        # LOOKUP: flags(1) ‖ query. Bit 0 asks the network as well as the book.
        if not body:
            await _write_frame(writer, _PSEUDO_RESULTS, b"[]")
            return
        wide = bool(body[0] & 1)
        try:
            query = body[1:].decode("utf-8")
        except UnicodeDecodeError:
            await _write_frame(writer, _PSEUDO_RESULTS, b"[]")
            return
        try:
            results = (await self._node.search_pseudo(query) if wide
                       else self._node.find_pseudo(query))
        except Exception:
            results = []
        await _write_frame(writer, _PSEUDO_RESULTS,
                           json.dumps(results).encode("utf-8"))

    # -- permissions --------------------------------------------------------
    #
    # An app says what it wants; the node records it and answers with what the
    # app holds. Asking grants nothing above `normal` — a human does that, on
    # the Apps page — and the answer is the app's own standing, which is its
    # business, unlike what a report of abuse added up to.

    def _perm_state(self, writer, app_id: bytes) -> dict:
        identified = writer in self._identified
        if self._perms is None:
            return {"app_id": app_id.hex(), "identified": identified,
                    "granted": [], "requested": []}
        app_hex = app_id.hex()
        return {"app_id": app_hex, "identified": identified,
                "granted": [name for name in app_perms.NAMES
                            if self._permitted(writer, name)],
                "requested": sorted(self._perms.requested(app_hex))}

    async def _handle_manifest(self, writer, app_id: bytes, ftype: int,
                               body: bytes) -> None:
        answer = {}
        if ftype == _MANIFEST:
            if self._perms is None:
                answer["error"] = "this node keeps no app permissions"
            else:
                try:
                    manifest = app_perms.parse_manifest(body)
                    self._perms.declare(app_id.hex(), manifest, source="connector")
                    error = self._register_api(writer, manifest)
                    if error:
                        answer["error"] = error
                except app_perms.ManifestError as exc:
                    answer["error"] = str(exc)[:200]
        answer.update(self._perm_state(writer, app_id))
        await _write_frame(writer, _PERMS, json.dumps(answer).encode("utf-8"))

    def _register_api(self, writer, manifest: dict) -> str:
        """Operations this app answers, from its manifest. ``""`` or why not.

        Only for a client that authenticated as its app: an app's API is
        reached by its *name*, and a name anybody holding the shared token
        could claim is a name anybody could answer for."""
        if not manifest.get("api"):
            self._apis.pop(writer, None)
            return ""
        if writer not in self._identified:
            return "an app's own token is needed to expose operations"
        name = manifest["name"]
        if name in self._reserved:
            return f"{name} is a built-in app's name"
        app_id = self._clients.get(writer)
        for other, (taken, _ops) in self._apis.items():
            if other is not writer and taken == name and self._clients.get(other) != app_id:
                return f"another app already answers as {name}"
        try:
            operations = app_api.declare_all(manifest["api"])
        except app_api.AppAPIError as exc:
            return str(exc)[:200]
        self._apis[writer] = (name, operations)
        return ""

    def attached(self) -> dict:
        """What the Apps page says about the apps attached right now, by id."""
        out = {}
        hooks = self.hooks.listing()
        for writer, app_id in list(self._clients.items()):
            app_hex = app_id.hex()
            entry = out.setdefault(app_hex, {"clients": 0, "identified": False,
                                             "api": [], "hooks": []})
            entry["clients"] += 1
            entry["identified"] = entry["identified"] or writer in self._identified
            if writer in self._apis:
                name, operations = self._apis[writer]
                entry["api"] = [name + "." + row["name"] for row in operations]
        for op, app_hex in hooks.items():
            if app_hex in out:
                out[app_hex]["hooks"].append(op)
        return out

    # -- the internal API: driving the node ---------------------------------
    #
    # The same plane a page reaches, under an origin that names the app
    # (`Origin.app`), so every operation is answered — or refused — by the same
    # code, against the permissions a human granted that app id. Each call
    # runs on a worker thread: a control operation waits on the node's loop,
    # and this handler *is* on it.

    async def _start_control(self, writer, app_id: bytes, body: bytes) -> None:
        from .control import ControlError, Origin, Reply, decode_request, encode
        from .control.errors import FrameError
        try:
            request = decode_request(body)
        except FrameError as exc:
            peek = _ID_PEEK.search(body[:4096])
            ident = peek.group(1).decode("utf-8", "replace") if peek else ""
            await _write_frame(writer, _CONTROL_REPLY,
                               encode(Reply.refusal(exc, ident=ident).document()))
            return
        refusal = None
        if self._plane is None:
            refusal = ControlError("unavailable", "this node offers no control plane")
        elif writer not in self._identified:
            refusal = ControlError(
                "unauthorized", "authenticate with this app's own token to drive the node")
        elif self._control_inflight.get(writer, 0) >= _MAX_CONTROL_INFLIGHT:
            refusal = ControlError("conflict", "too many calls in flight from this app")
        if refusal is not None:
            await _write_frame(writer, _CONTROL_REPLY,
                               encode(Reply.refusal(refusal, ident=request.id).document()))
            return
        self._control_inflight[writer] = self._control_inflight.get(writer, 0) + 1
        origin = Origin.app(app_id.hex())
        plane = self._plane

        async def run() -> None:
            try:
                reply = await asyncio.to_thread(plane.dispatch, request, origin)
                blob = encode(reply.document())
            except Exception as exc:            # noqa: BLE001 — dispatch never raises
                faults.note("connector control", exc)
                blob = encode(Reply.refusal(
                    ControlError("failed", "the call could not be answered"),
                    ident=request.id).document())
            finally:
                if writer in self._control_inflight:
                    self._control_inflight[writer] = max(
                        0, self._control_inflight[writer] - 1)
            self._offer(writer, _CONTROL_REPLY, blob)
        # Not awaited here: a call that waits on a mod's answer would wait on a
        # frame this very loop has to read. Answered through the client's
        # queue, matched by the request's own id.
        task = asyncio.create_task(run())
        self._control_tasks.add(task)
        task.add_done_callback(self._control_tasks.discard)

    # -- modding ------------------------------------------------------------

    async def _handle_mod_hook(self, writer, app_id: bytes, body: bytes) -> None:
        answer = {"ok": False}
        try:
            asked = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, ValueError):
            asked = None
        if not isinstance(asked, dict):
            answer["error"] = "not a hook"
        elif writer not in self._identified or not self._permitted(writer, "modding"):
            answer["error"] = "this app does not hold the modding permission"
        else:
            op = str(asked.get("op") or "")[:64]
            if asked.get("remove") is True:
                self.hooks.remove(writer, op)
                answer["ok"] = True
            else:
                error = self.hooks.add(writer, app_id.hex(), op,
                                       str(asked.get("mode") or ""))
                answer["ok"] = not error
                if error:
                    answer["error"] = error
        answer["hooks"] = sorted(op for op, holder in self.hooks.held().items()
                                 if holder is writer)
        await _write_frame(writer, _MOD_ACK, json.dumps(answer).encode("utf-8"))

    # -- asking a client ----------------------------------------------------

    async def call_client(self, writer, document: dict, timeout: float):
        """Put one question to a client and wait for its ``RETURN``.

        Raises on no answer, a refusal, or a client that is gone — every caller
        has a fallback, and a question nobody answered is not an answer."""
        if writer not in self._clients or len(self._calls) >= _MAX_CALLS:
            raise ConnectionError("that app cannot be asked right now")
        ident = secrets.token_hex(8)
        future = asyncio.get_running_loop().create_future()
        self._calls[ident] = (writer, future)
        try:
            self._offer(writer, _CALL, json.dumps(dict(document, call=ident))
                        .encode("utf-8"))
            answer = await asyncio.wait_for(asyncio.shield(future), timeout)
        finally:
            self._calls.pop(ident, None)
            if not future.done():
                future.cancel()
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            reason = answer.get("error") if isinstance(answer, dict) else None
            raise RuntimeError(str(reason or "the app refused")[:200])
        return answer

    def call_client_sync(self, writer, document: dict, timeout: float):
        """:meth:`call_client` from a thread — the plane's, which is where a
        mod and an app call are asked from."""
        loop = self._loop
        if loop is None or threading.get_ident() == self._loop_thread:
            raise RuntimeError("a client is asked from a worker thread")
        future = asyncio.run_coroutine_threadsafe(
            self.call_client(writer, document, timeout), loop)
        return future.result(timeout + 1.0)

    def _handle_return(self, writer, body: bytes) -> None:
        try:
            answer = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(answer, dict):
            return
        pending = self._calls.get(str(answer.get("call") or ""))
        # Only the client that was asked can answer: another app naming the
        # same call id is dropped, as a peer naming another's shell is.
        if pending is None or pending[0] is not writer or pending[1].done():
            return
        pending[1].set_result(answer)

    def _fail_calls(self, writer) -> None:
        for ident, (asked, future) in list(self._calls.items()):
            if asked is writer and not future.done():
                future.set_exception(ConnectionError("that app went away"))

    # -- what attached apps expose --------------------------------------------

    def api_catalogue(self) -> list:
        """Operations attached apps declared, as the app API lists them."""
        out, seen = [], set()
        for writer, (name, operations) in list(self._apis.items()):
            if name in seen or writer not in self._clients:
                continue
            seen.add(name)
            out.append({"app": name, "operations": [dict(row) for row in operations]})
        return out

    def api_call(self, app: str, op: str, args: dict) -> dict:
        """Ask the attached app called ``app`` to answer ``op``. From a thread.

        The arguments arrive already declared, coerced and bounded by
        :class:`~src.app_api.AppAPI`; what comes back is checked to be an
        answer rather than trusted to be one."""
        for writer, (name, operations) in list(self._apis.items()):
            if name == app and any(row["name"] == op for row in operations):
                answer = self.call_client_sync(
                    writer, {"kind": "api", "op": op, "params": args}, _API_TIMEOUT)
                result = answer.get("result")
                return result if isinstance(result, dict) else {"result": result}
        raise app_api.AppAPIError("no such operation")


class ModHooks:
    """Which app stands in front of which operation (`modding`).

    One hook per operation: two mods racing to rewrite one answer is a node
    whose behaviour depends on who connected first. A hook belongs to the
    client that installed it and goes when it does, and it is asked of the
    permission book *at every call* — taking `modding` back takes every hook
    with it at once, not at the next reconnect."""

    MODES = ("before", "after", "replace")
    MAX = 64

    def __init__(self, connector) -> None:
        self._connector = connector
        self._hooks: dict = {}          # op -> (writer, app_hex, mode)

    def add(self, writer, app_hex: str, op: str, mode: str) -> str:
        if mode not in self.MODES:
            return "mode: before, after or replace"
        if not app_perms.moddable(op):
            return f"{op} cannot be modded"
        plane = self._connector._plane
        if plane is None or plane.find(op) is None:
            return f"no operation called {op}"
        holder = self._hooks.get(op)
        if holder is not None and holder[0] is not writer:
            return f"{op} is already modded by {holder[1]}"
        if holder is None and len(self._hooks) >= self.MAX:
            return "too many hooks"
        self._hooks[op] = (writer, app_hex, mode)
        return ""

    def remove(self, writer, op: str) -> None:
        holder = self._hooks.get(op)
        if holder is not None and holder[0] is writer:
            del self._hooks[op]

    def drop(self, writer) -> None:
        for op, holder in list(self._hooks.items()):
            if holder[0] is writer:
                del self._hooks[op]

    def clear(self) -> None:
        self._hooks.clear()

    def held(self) -> dict:
        return {op: holder[0] for op, holder in self._hooks.items()}

    def listing(self) -> dict:
        """``{op: app id}`` — what the Apps page and the API list show."""
        return {op: holder[1] for op, holder in self._hooks.items()}

    def lookup(self, op: str):
        holder = self._hooks.get(op)
        if holder is None:
            return None
        writer, app_hex, mode = holder
        if not self._connector._permitted(writer, "modding"):
            return None
        return _Hook(self._connector, writer, app_hex, mode)


class _Hook:
    """One installed hook, as the plane asks it (`ControlPlane._modded`)."""

    __slots__ = ("_connector", "_writer", "app_hex", "mode")

    def __init__(self, connector, writer, app_hex: str, mode: str) -> None:
        self._connector = connector
        self._writer = writer
        self.app_hex = app_hex
        self.mode = mode

    def call(self, op: str, payload: dict):
        document = {"kind": "mod", "op": op, "mode": self.mode}
        document.update(payload)
        return self._connector.call_client_sync(self._writer, document, _MOD_TIMEOUT)

# ---------------------------------------------------------------------------
# Client library — what an application uses to talk to the connector.
# ---------------------------------------------------------------------------

# What a node up to 0.4.124 takes, whatever its drawers would: its frame limit
# less the type, the longest key and its length.
_OLD_MAX_VALUE = _MAX_FRAME - 1 - _KLEN.size - 4 * MAX_KEY_LEN


class ConnectorClient:
    """Async client for the data connector. An app connects, authenticates, and
    then sends/receives end-to-end mesh messages.

    Typically constructed with :meth:`from_env` when the node's process launcher
    started the app and injected the connection coordinates.
    """

    def __init__(self, host: str, port: int, token: str,
                 app_id: bytes = GENERIC_APP_ID, *,
                 attended: bool = True) -> None:
        if len(app_id) != APP_ID_LEN:
            raise ValueError("app_id must be APP_ID_LEN bytes")
        self._host = host
        self._port = port
        self._token = token
        self._app_id = app_id
        # Is a person at this app? Default yes, because that is what an app a
        # human started is, and because saying nothing has to keep meaning what
        # it meant before the frame existed. Pass ``attended=False`` for an app
        # that runs whether or not anybody is there — the node's own built-in
        # apps, a daemon, anything the machine wired up for itself: it must not
        # be read as somebody using the node (`DataConnector.attended_clients`).
        self._attended = bool(attended)
        # The largest value the node's drawer takes from here, as it said when
        # we connected.
        self.max_value = _OLD_MAX_VALUE
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._inbox: list[tuple[NodeID, bytes]] = []
        # One task reads the socket; everything else waits to be handed a frame.
        # See :meth:`_pump` for why there is no second reader.
        self._pump_task: asyncio.Task | None = None
        self._waiting: dict[int, list] = {}       # response type -> [futures]
        self._arrived: asyncio.Event | None = None
        self._asking: asyncio.Lock | None = None
        self._dead: Exception | None = None
        # A question was given up on, so its answer may still arrive; and the
        # marker that says every such answer has gone past (`_catch_up`).
        self._behind = False
        self._fence: asyncio.Future | None = None
        self._names: dict[str, str] = {}    # node id (hex) -> pseudo, bounded
        # Log lines pushed to this client because it subscribed. Bounded like
        # every other queue: an app that subscribes and never reads loses the
        # oldest lines and catches up with `logs_since`, rather than growing
        # until the process dies.
        self._log_inbox: collections.deque = collections.deque(
            maxlen=_CLIENT_LOG_INBOX)
        self.log_run = ""
        # Control replies are matched by the request's id, not by order: they
        # may come back in any order, and one waiting on a mod must not hold
        # the rest. Bounded by `_MAX_CONTROL_INFLIGHT` on the node's side.
        self._control_waiting: dict = {}
        self._control_seq = 0
        # What this app answers when the node asks: a mod's hooks by op, and
        # the operations its manifest declared.
        self._handlers: dict = {}
        self._call_tasks: set = set()

    @classmethod
    def from_env(cls, environ=None, app_id: bytes | None = None) -> "ConnectorClient":
        e = environ if environ is not None else os.environ
        # Explicit app_id wins; else NMESH_APP_ID (hex); else the generic section.
        if app_id is None:
            app_hex = e.get("NMESH_APP_ID") if hasattr(e, "get") else None
            app_id = bytes.fromhex(app_hex) if app_hex else GENERIC_APP_ID
        # `NMESH_ATTENDED=0` is how an app launched to run on its own says it
        # is nobody's window. Absent means attended: an app that says nothing
        # is one somebody started.
        raw = e.get("NMESH_ATTENDED") if hasattr(e, "get") else None
        attended = str(raw or "1").strip().lower()
        return cls(e["NMESH_CONNECTOR_HOST"],
                   int(e["NMESH_CONNECTOR_PORT"]),
                   e["NMESH_CONNECTOR_TOKEN"],
                   app_id,
                   attended=attended not in ("0", "false", "no", "off"))

    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(self._host, self._port)
        await _write_frame(self._writer, _AUTH, self._app_id + self._token.encode("utf-8"))
        ftype, reason = await _read_frame(self._reader)
        if ftype != _AUTH_OK:
            why = reason[:200].decode("utf-8", "replace")
            raise ConnectionError("connector authentication failed"
                                  + (f": {why}" if why else ""))
        self.max_value = (_LEN.unpack(reason[:_LEN.size])[0]
                          if len(reason) >= _LEN.size else _OLD_MAX_VALUE)
        if not self._attended:
            # Only when it is *not* the default: a frame nobody sends is a
            # frame an old node never has to understand.
            await _write_frame(self._writer, _ATTENDED, b"\x00")
        self._arrived = asyncio.Event()
        self._asking = asyncio.Lock()
        self._dead = None
        self._behind = False
        self._fence = None
        self._waiting.clear()
        self._pump_task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        """The only reader of the socket.

        Two coroutines reading one stream is a lost frame waiting to happen: an
        app sitting in :meth:`recv` would swallow the reply to a request made
        from somewhere else, and that request would then wait for a frame that
        had already been thrown away — a hang, not an error. So a single task
        reads, and hands each frame to whoever is owed it."""
        try:
            while True:
                ftype, body = await _read_frame(self._reader, _MAX_REPLY_FRAME)
                if ftype == _CONTROL_REPLY:
                    self._control_arrived(body)
                    continue
                if ftype == _CALL:
                    self._called(body)
                    continue
                if ftype == _RECV and len(body) >= 20:
                    self._inbox.append((NodeID(body[:20]), body[20:]))
                    self._arrived.set()
                    continue
                if ftype == _LOG_LINE:
                    # Unsolicited, like an inbound message: nobody is waiting
                    # on a future for it, so matching it by order would hand it
                    # to whoever asked the last question.
                    try:
                        self._log_inbox.append(json.loads(body.decode("utf-8")))
                    except Exception:       # noqa: BLE001 — drop the line only
                        pass
                    self._arrived.set()
                    continue
                waiters = self._waiting.get(ftype)
                if waiters:
                    future = waiters.pop(0)
                    if not future.done():
                        future.set_result(body)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, EOFError) as exc:
            self._fail(exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        """The link is gone: wake everyone waiting rather than leave them there."""
        self._dead = exc if isinstance(exc, Exception) else ConnectionError("connector closed")
        for waiters in self._waiting.values():
            for future in waiters:
                if not future.done():
                    future.set_exception(self._dead)
        self._waiting.clear()
        for future in self._control_waiting.values():
            if not future.done():
                future.set_exception(self._dead)
        self._control_waiting.clear()
        if self._arrived is not None:
            self._arrived.set()

    async def set_attended(self, attended: bool) -> None:
        """Say whether somebody is at this app now.

        An app whose window opens and closes says so as it happens; one that is
        always one or the other declares it once, at construction. Answered by
        nothing, so it is never a way to read the node's state back."""
        self._attended = bool(attended)
        if self._writer is None:
            return
        await _write_frame(self._writer, _ATTENDED,
                           b"\x01" if self._attended else b"\x00")

    # -- logs -------------------------------------------------------------
    #
    # Writing needs no grant: the node stamps the source with this client's own
    # app id, so a line can only ever be attributed to whoever wrote it.
    # Reading is the node's whole diary and needs the `logs` grant — without it
    # every read answers ``{"refused": True}`` rather than nothing, so an app
    # that is not allowed does not look like a node that has wedged.

    async def log(self, message: str, *, level: str = "info",
                  topic: str = "") -> None:
        """Say one line. Fire and forget — nothing answers, and nothing waits."""
        if self._writer is None:
            return
        code = _CODE_BY_LEVEL.get(str(level or "").strip().lower(), b"i")
        name = str(topic or "").encode("utf-8")[:_LOG_TOPIC_MAX]
        await _write_frame(self._writer, _LOG_WRITE,
                           code + bytes([len(name)]) + name
                           + str(message or "").encode("utf-8"))

    async def links(self) -> dict:
        """Who this node is connected to. Needs the `links` grant.

        A *read*, and a small one: an identity, a medium, a latency, an age. An
        app that is not permitted is told so (`refused`) rather than handed an
        empty list it would read as "this node has no links"."""
        resp = await self._roundtrip(_LINKS, b"", _LINKS_VIEW)
        try:
            answer = json.loads(resp.decode("utf-8"))
        except Exception:                   # noqa: BLE001
            return {"links": [], "refused": True}
        return answer if isinstance(answer, dict) else {"links": []}

    async def logs_query(self, **filters) -> dict:
        """The ring, newest first, through filters. Needs the `logs` grant."""
        return await self._logs_read(_LOG_QUERY, filters)

    async def logs_since(self, seq: int = 0, **filters) -> dict:
        """Everything after ``seq``, oldest first — what a subscriber asks for
        after a gap. ``lost`` says how much went past while it was away."""
        return await self._logs_read(_LOG_SINCE, dict(filters, seq=int(seq)))

    async def _logs_read(self, ftype: int, asked: dict) -> dict:
        body = json.dumps(asked).encode("utf-8")
        resp = await self._roundtrip(ftype, body, _LOG_LINES)
        try:
            answer = json.loads(resp.decode("utf-8"))
        except Exception:                   # noqa: BLE001
            return {"lines": [], "matched": 0, "returned": 0, "seq": 0}
        return answer if isinstance(answer, dict) else {}

    async def logs_watch(self, on: bool = True, *, level: str = "info") -> bool:
        """Subscribe to new lines, or stop. Lines arrive through `next_log`.

        The answer says whether this client is watching *now*, which is not the
        same as what was asked: a node with no ring, an app without the grant
        and a node already holding as many watchers as it will hold all answer
        no, and an app that believed its own request would sit waiting for
        lines that are never coming."""
        code = _CODE_BY_LEVEL.get(str(level or "").strip().lower(), b"i")
        resp = await self._roundtrip(
            _LOG_WATCH, (b"\x01" if on else b"\x00") + code, _LOG_LINES)
        try:
            answer = json.loads(resp.decode("utf-8"))
            # Which run of the node the pushed lines are numbered in. Lines do
            # not carry it each, so whoever forwards them says it once.
            self.log_run = str(answer.get("run") or "")[:32]
            return bool(answer.get("watching"))
        except Exception:                   # noqa: BLE001
            return False

    def next_log(self) -> dict | None:
        """One pushed line, or ``None``. Never blocks, never raises."""
        return self._log_inbox.popleft() if self._log_inbox else None

    async def notify(self, key: str, summary: str = "", *,
                     level: str = "warn", detail: str = "") -> None:
        """Put one problem on this node's board, for a person to see.

        Not a log line: a log is off until an operator turns it on, and the
        conditions worth telling somebody about are the ones nobody knew to
        start recording. Bounded, attributed to this app by the node, and — like
        an abuse report — answered by nothing, so it is never a way to read the
        node's state back.

        ``key`` names the *problem*, not the occurrence: the same key twice is
        one entry with a count, which is what an operator can act on."""
        if self._writer is None:
            return
        name = str(key or "").encode("utf-8")[:_NOTIFY_KEY_MAX]
        if not name:
            return
        document = json.dumps({"summary": str(summary or "")[:200],
                               "detail": str(detail or "")[:400]})
        await _write_frame(
            self._writer, _NOTIFY,
            (b"e" if str(level).strip().lower() == "error" else b"w")
            + bytes([len(name)]) + name + document.encode("utf-8"))

    # -- permissions and the internal API -----------------------------------

    async def declare(self, manifest: dict) -> dict:
        """Say what this app asks to be allowed (`src/app_perms.py`).

        Answers what it holds now — ``granted`` may well be less than
        ``requested``: asking is not getting, and a human on that node decides.
        ``error`` names what was refused in the manifest, if anything was."""
        blob = json.dumps(manifest).encode("utf-8")
        return json.loads((await self._roundtrip(_MANIFEST, blob, _PERMS)).decode("utf-8"))

    async def permissions(self) -> dict:
        """What this app holds right now."""
        return json.loads((await self._roundtrip(_PERMS_QUERY, b"", _PERMS)).decode("utf-8"))

    async def control(self, op: str, params: dict | None = None, *,
                      timeout: float = 30.0) -> dict:
        """Call one of the node's own operations — the internal API.

        The answer is the control plane's reply document: ``{"ok": true,
        "result": …}`` or ``{"ok": false, "code": …, "error": …}``. Refusals are
        answers here, not exceptions: an app is told *why* (no permission, no
        such operation, a job to start instead) and decides what to do. Needs
        this app's own token; the shared one is answered ``unauthorized``."""
        if self._dead is not None:
            raise self._dead
        if self._writer is None:
            raise ConnectionError("connector client is not connected")
        self._control_seq += 1
        ident = f"c{self._control_seq}"
        future = asyncio.get_running_loop().create_future()
        self._control_waiting[ident] = future
        try:
            await _write_frame(self._writer, _CONTROL, json.dumps(
                {"v": 1, "id": ident, "op": str(op),
                 "params": params or {}}).encode("utf-8"))
            return await asyncio.wait_for(asyncio.shield(future), timeout)
        finally:
            self._control_waiting.pop(ident, None)
            if not future.done():
                future.cancel()

    def _control_arrived(self, body: bytes) -> None:
        try:
            document = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(document, dict):
            return
        future = self._control_waiting.get(str(document.get("id") or ""))
        if future is not None and not future.done():
            future.set_result(document)

    async def hook(self, op: str, mode: str, handler) -> dict:
        """Stand in front of one of the node's operations (needs ``modding``).

        ``handler(payload)`` — a function or a coroutine — is called with
        ``{"op", "mode", "params"[, "result"]}`` and answers ``{"params": …}``
        (``before``), ``{"result": …}`` (``replace``, ``after``) or ``None`` to
        let the node answer as it would have. Whatever it raises, or a reply
        that takes longer than the node waits, is the same as ``None``."""
        self._handlers[("mod", str(op))] = handler
        blob = json.dumps({"op": op, "mode": mode}).encode("utf-8")
        answer = json.loads((await self._roundtrip(_MOD_HOOK, blob, _MOD_ACK)).decode("utf-8"))
        if not answer.get("ok"):
            self._handlers.pop(("mod", str(op)), None)
        return answer

    async def unhook(self, op: str) -> dict:
        self._handlers.pop(("mod", str(op)), None)
        blob = json.dumps({"op": op, "remove": True}).encode("utf-8")
        return json.loads((await self._roundtrip(_MOD_HOOK, blob, _MOD_ACK)).decode("utf-8"))

    def serve(self, op: str, handler) -> None:
        """Answer one operation this app declared in its manifest's ``api``.
        ``handler(params)`` answers a mapping, sync or async."""
        self._handlers[("api", str(op))] = handler

    def _called(self, body: bytes) -> None:
        try:
            document = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(document, dict):
            return
        task = asyncio.create_task(self._answer(document))
        self._call_tasks.add(task)
        task.add_done_callback(self._call_tasks.discard)

    async def _answer(self, document: dict) -> None:
        ident = str(document.get("call") or "")
        handler = self._handlers.get((str(document.get("kind")), str(document.get("op"))))
        reply = {"call": ident, "ok": False}
        if handler is None:
            reply["error"] = "this app does not answer that"
        else:
            try:
                payload = (document if document.get("kind") == "mod"
                           else document.get("params") or {})
                result = handler(payload)
                if asyncio.iscoroutine(result):
                    result = await result
                if document.get("kind") == "mod":
                    reply = dict(result or {}, call=ident, ok=result is not None)
                else:
                    reply = {"call": ident, "ok": True, "result": result}
            except Exception as exc:            # noqa: BLE001 — the node falls back
                reply["error"] = type(exc).__name__
        try:
            blob = json.dumps(reply).encode("utf-8")
            if len(blob) + 1 > _MAX_FRAME:
                blob = json.dumps({"call": reply.get("call"), "ok": False,
                                   "error": "the answer is too long"}).encode("utf-8")
            await _write_frame(self._writer, _RETURN, blob)
        except Exception:                       # noqa: BLE001 — the link is gone
            pass

    async def whoami(self) -> NodeID:
        return NodeID(await self._roundtrip(_WHOAMI, b"", _WHOAMI_RESP))

    async def send(self, target: NodeID, payload: bytes) -> None:
        self._fits(target.raw + payload)
        await _write_frame(self._writer, _SEND, target.raw + payload)

    # -- local secure store (this app's drawer) ---------------------------
    #
    # The drawer is keyed by the app id this client authenticated with; the node
    # supplies it, so these calls never name another app's section.

    @staticmethod
    def _fits(body: bytes) -> None:
        """The node hangs up on a frame past its limit, and everything the app
        does afterwards fails: refuse it here, to whoever made it."""
        if len(body) + 1 > _MAX_FRAME:
            raise ValueError(f"{len(body)} bytes is more than one message to the "
                             f"node carries ({_MAX_FRAME - 1})")

    async def _roundtrip(self, req_type: int, req_body: bytes,
                         resp_type: int, timeout: float = _ASK_TIMEOUT) -> bytes:
        """Ask the connector one question and wait for its answer.

        Replies carry no request id, so they can only be matched by order: the
        lock keeps one question in flight at a time, and the pump hands the
        answer to the future registered here.

        Bounded, because of what that lock means: one question that never comes
        back holds every other question this app will ever ask. There was no
        timeout at all, and a directory lookup on a mesh with a slow peer is
        exactly the question that takes its time — so an app searching for a
        name could stop being able to send a message.

        Matching by order only holds while nobody gives up. A question
        abandoned — timed out, or cancelled by the app — leaves an answer on
        its way, which the next question of that kind would take for its own,
        and every one after it. So whoever abandons one says so, and the next
        question first waits for that answer to have gone past."""
        if req_type != _STORE_PUT:
            self._fits(req_body)
        if self._dead is not None:
            raise self._dead
        if self._asking is None:
            raise ConnectionError("connector client is not connected")
        async with self._asking:
            if self._dead is not None:
                raise self._dead
            if self._behind:
                await self._catch_up(timeout)
            future = self._expect(resp_type)
            try:
                await _write_frame(self._writer, req_type, req_body)
                return await self._answer_to(future, timeout)
            finally:
                if not future.done():
                    self._behind = True
                    future.cancel()
                    # `WHOAMI` is answered once and always, so its place in the
                    # line is kept: that answer is on its way and must not be
                    # taken for the marker. No other answer is that certain — a
                    # malformed question gets none — and the marker bounds them.
                    if resp_type != _WHOAMI_RESP:
                        self._waiting[resp_type].remove(future)

    def _expect(self, resp_type: int) -> asyncio.Future:
        """A place in line for the next answer of this type."""
        future = asyncio.get_running_loop().create_future()
        # Read, so that a link lost while nobody waits is not reported as an
        # exception nobody retrieved.
        future.add_done_callback(lambda f: f.cancelled() or f.exception())
        self._waiting.setdefault(resp_type, []).append(future)
        return future

    @staticmethod
    async def _answer_to(future: asyncio.Future, timeout: float) -> bytes:
        done, _ = await asyncio.wait({future}, timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
        return future.result()

    async def _catch_up(self, timeout: float) -> None:
        """Wait until every abandoned answer has gone past. Under the lock.

        A node reads one client's frames in turn and answers each before the
        next, so once `WHOAMI` is answered nothing older can follow, and what
        came before it found nobody waiting and was dropped. Every released node
        answers that frame, whatever the app may do, so nothing is negotiated.
        One marker at a time: a node that is stuck is asked nothing more until
        it answers this."""
        if self._fence is None:
            self._fence = self._expect(_WHOAMI_RESP)
            await _write_frame(self._writer, _WHOAMI, b"")
        await self._answer_to(self._fence, timeout)
        self._fence = None
        self._behind = False

    async def set_profile(self, target, profile: str | None,
                          ttl: float = 60.0) -> bool:
        """Say what this app's traffic to ``target`` needs for ``ttl`` seconds
        (at most 600): ``"realtime"``, ``"bulk"``, or ``None`` to take it back.
        Declare it again before it runs out to keep it."""
        raw = getattr(target, "raw", target)
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != 20:
            raise ValueError("target must be a 20-byte node id")
        if profile not in _PROFILE_CODES:
            raise ValueError(f"unknown profile {profile!r}")
        seconds = max(0, min(int(ttl), 0xFFFF))
        resp = await self._roundtrip(
            _PROFILE, bytes(raw) + bytes([_PROFILE_CODES[profile]])
            + seconds.to_bytes(2, "big"), _PROFILE_OK)
        return bool(resp) and resp[0] == 1

    async def store_put(self, key: str, value: bytes) -> bool:
        """Keep ``value`` under ``key``. False when the drawer would not take it
        (full, or the disk); ``ValueError`` when no drawer could — a value is at
        most :attr:`max_value` bytes, a key 256 characters."""
        if not key or len(key) > MAX_KEY_LEN:
            raise ValueError(f"a key is 1 to {MAX_KEY_LEN} characters")
        if len(value) > self.max_value:
            raise ValueError(f"{len(value)} bytes is more than one value may "
                             f"hold ({self.max_value}): split it")
        kb = key.encode("utf-8")
        body = _KLEN.pack(len(kb)) + kb + value
        resp = await self._roundtrip(_STORE_PUT, body, _STORE_OK)
        return bool(resp) and resp[0] == 1

    async def store_get(self, key: str) -> bytes | None:
        resp = await self._roundtrip(_STORE_GET, key.encode("utf-8"), _STORE_VALUE)
        if not resp or resp[0] != 1:
            return None
        return resp[1:]

    async def store_delete(self, key: str) -> bool:
        resp = await self._roundtrip(_STORE_DEL, key.encode("utf-8"), _STORE_OK)
        return bool(resp) and resp[0] == 1

    async def store_list(self) -> list[str]:
        resp = await self._roundtrip(_STORE_LIST, b"", _STORE_KEYS)
        try:
            keys = json.loads(resp.decode("utf-8"))
        except Exception:
            return []
        return [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []

    # -- per-app DHT (this app's shared namespace) ------------------------
    #
    # The app supplies content and, for private entries, the encryption key; the
    # node namespaces by this client's app id and does the DHT-level crypto.

    async def dht_put(self, content: bytes, enc_key: bytes | None = None) -> bytes | None:
        """Publish an entry on the app's DHT. ``enc_key`` present → private.
        Returns the 20-byte content key, or None if the node refused it."""
        flag = 1 if enc_key is not None else 0
        key = enc_key or b""
        body = bytes([flag]) + _KLEN.pack(len(key)) + key + content
        resp = await self._roundtrip(_APP_DHT_PUT, body, _APP_DHT_KEY)
        return resp if len(resp) == 20 else None

    async def dht_get(self, content_key: bytes, dec_key: bytes | None = None) -> bytes | None:
        """Fetch an app DHT entry by its content key. ``dec_key`` is required for
        private entries. Returns the content, or None if absent/undecryptable."""
        key = dec_key or b""
        body = _KLEN.pack(len(key)) + key + content_key
        resp = await self._roundtrip(_APP_DHT_GET, body, _APP_DHT_VALUE)
        if not resp or resp[0] != 1:
            return None
        return resp[1:]

    # -- pseudos (read-only: the node's name is the operator's to choose) --

    async def my_pseudo(self) -> str:
        """What our own node is called, or "" when it has no pseudo."""
        resp = await self._roundtrip(_PSEUDO_MINE, b"", _PSEUDO_MINE_RESP)
        try:
            return resp.decode("utf-8")
        except UnicodeDecodeError:
            return ""

    async def pseudos_of(self, ids) -> dict:
        """The pseudos of a set of node ids (hex strings or bytes), as
        ``{id_hex: pseudo}``. Ids with no known name are simply absent — a
        caller shows the id, which is what it should show anyway."""
        body = bytearray()
        for one in list(ids)[:_MAX_NAME_IDS]:
            raw = bytes.fromhex(one) if isinstance(one, str) else bytes(one)
            if len(raw) == _ID_LEN:
                body += raw
        resp = await self._roundtrip(_PSEUDO_OF, bytes(body), _PSEUDO_NAMES)
        try:
            out = json.loads(resp.decode("utf-8"))
        except Exception:
            return {}
        return {k: v for k, v in out.items()
                if isinstance(k, str) and isinstance(v, str)} if isinstance(out, dict) else {}

    async def report_abuse(self, node, weight: int = 1, *, kind: int = 0,
                           reason: str = "") -> None:
        """Tell the node that a peer is abusing *this* app.

        The threshold is yours: only this app knows what too much of it looks
        like. What the reports add up to is the node's, and it is deliberately
        not readable back — an app that could watch its own reports land would
        be a probe for finding out exactly how much a peer can get away with.

        Fire and forget, and never fatal: a report that cannot be sent must not
        take down the app that noticed."""
        raw = bytes.fromhex(node) if isinstance(node, str) else bytes(node)
        if len(raw) != _ID_LEN:
            return
        body = (raw + bytes([max(0, min(int(weight), 255)),
                             max(0, min(int(kind), 255))])
                + reason.encode("utf-8")[:_ABUSE_REASON_MAX])
        try:
            await _write_frame(self._writer, _ABUSE, body)
        except Exception:
            pass

    def name_of(self, id_hex) -> str:
        """The last name we read for a node id, or "". Synchronous on purpose:
        this is what a UI thread calls while rendering a list, and a round trip
        per row would be absurd."""
        if isinstance(id_hex, (bytes, bytearray)):
            id_hex = bytes(id_hex).hex()
        return self._names.get(id_hex, "")

    async def refresh_names(self, ids) -> dict:
        """Re-read the names of ``ids`` from the node and cache them.

        One cache, filled from one place, shared by every app on this client:
        the alternative is each app keeping its own idea of what a node is
        called, which is the thing pseudos exist to stop."""
        wanted = [i.hex() if isinstance(i, (bytes, bytearray)) else str(i)
                  for i in ids][:_MAX_NAME_IDS]
        if not wanted:
            return {}
        names = await self.pseudos_of(wanted)
        for id_hex in wanted:
            found = names.get(id_hex)
            if found:
                self._names[id_hex] = found
            else:
                self._names.pop(id_hex, None)   # renamed to nothing, or gone
        while len(self._names) > _MAX_NAME_IDS:
            self._names.pop(next(iter(self._names)))
        return names

    async def lookup_pseudo(self, query: str, *, wide: bool = False) -> list[dict]:
        """Find nodes by pseudo, whole or partial, best match first.

        Returns ``[{"id": hex, "pseudo": str, "ts": int, "match": int}, …]`` —
        several, because pseudos are not unique; ``id`` is the real identity.
        ``wide`` also asks the network for an exact match, which costs a round
        of queries: leave it off for search-as-you-type."""
        body = bytes([1 if wide else 0]) + query.encode("utf-8")
        # A wide lookup asks the network and the node bounds that round itself;
        # this only has to outlast it, or the app would give up on an answer
        # that was about to arrive.
        resp = await self._roundtrip(_PSEUDO_LOOKUP, body, _PSEUDO_RESULTS,
                                     _LOOKUP_TIMEOUT if wide else _ASK_TIMEOUT)
        try:
            out = json.loads(resp.decode("utf-8"))
        except Exception:
            return []
        return [x for x in out if isinstance(x, dict)] if isinstance(out, list) else []

    # -- app identity (this app's section) --------------------------------
    #
    # The node signs a structured statement in the app-auth domain, bound to the
    # app id this client authenticated with. An app therefore proves "this node,
    # inside *this* app, to *that* audience, for *this* purpose" — and can never
    # mint a statement for another section, nor get arbitrary bytes signed.
    # See Docs/AppAuth/guide.

    async def assert_to(self, audience: NodeID | bytes, purpose: str,
                        ctx: bytes = b"\x00" * CTX_LEN,
                        ttl: int = 120) -> bytes | None:
        """Mint a signed assertion naming our node. None if the node refused it
        (bad purpose, ttl or audience)."""
        raw = audience.raw if isinstance(audience, NodeID) else bytes(audience)
        body = (_ASSERT_HEAD.pack(raw, bytes(ctx), int(ttl))
                + purpose.encode("utf-8"))
        blob = await self._roundtrip(_AUTH_ASSERT, body, _AUTH_ASSERTION)
        return blob or None

    async def verify_assertion(self, blob: bytes, *, purpose: str | None = None,
                               ctx: bytes | None = None) -> dict | None:
        """Verify a peer's assertion addressed to us. Returns the principal
        (``{id, purpose, ctx, issued_at, expires_at}``) or None on any failure —
        wrong app, wrong audience, wrong purpose, stale, replayed, or forged."""
        encoded = purpose.encode("utf-8") if purpose else b""
        body = (_VERIFY_HEAD.pack(1 if ctx is not None else 0,
                                  bytes(ctx) if ctx is not None else b"\x00" * CTX_LEN,
                                  len(encoded))
                + encoded + blob)
        resp = await self._roundtrip(_AUTH_VERIFY, body, _AUTH_PRINCIPAL)
        try:
            document = json.loads(resp.decode("utf-8"))
        except Exception:
            return None
        return document if isinstance(document, dict) else None

    async def recv(self) -> tuple[NodeID, bytes]:
        while True:
            if self._inbox:
                return self._inbox.pop(0)
            if self._dead is not None:
                raise self._dead
            self._arrived.clear()
            await self._arrived.wait()

    async def close(self) -> None:
        if self._pump_task is not None:
            self._pump_task.cancel()
            try:
                await self._pump_task
            except (asyncio.CancelledError, Exception):
                pass
            self._pump_task = None
        self._fail(ConnectionError("connector client closed"))
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None

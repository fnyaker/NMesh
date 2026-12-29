"""
Local web console — a management plane for a MeshNode.

This is the most security-sensitive surface in the project: it can trust new
certificates and join networks, so a compromise here compromises the node.
It is therefore built defensively and with stdlib only (+ ``cryptography``,
already a dependency, for the TLS cert):

  - HTTPS with a self-signed cert whose fingerprint is printed at startup.
  - Password auth; the password is generated on first run and only ever stored
    as a salted scrypt hash.
  - Session auth by bearer token (Authorization header) *or* a session cookie.
    The cookie is ``HttpOnly`` (unreadable from JS, so XSS can't exfiltrate it),
    ``SameSite=Strict`` and ``Secure`` under TLS. A browser's idea of a site
    ignores the port, so a cookie alone proves a browser and not a page of ours:
    a request that changes something and is authenticated by it must also come
    from this console's own origin. Both auth paths validate the same session
    token; the cookie exists so a page refresh no longer forces a re-login.
  - Password guessing is slowed per address (``console_throttle``).
  - Binds to loopback by default; exposing it on the LAN is an explicit choice.
  - Strict CSP, same-origin assets only, no external resources, request-size cap.

The HTTP server runs in a daemon thread and marshals every node interaction onto
the asyncio event loop, so node state is only ever touched from the loop thread.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import secrets
import ssl
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs

from . import app_api
from . import config as node_config
from . import i18n
from . import app_web
from . import control
from .control import listing
from . import boot, updater
from . import console_auth
from . import console_throttle
from . import console_sessions
from . import safe_file
from .app_package import AppPackageError
from .core_release import ReleaseError
from .version import __version__
from .control import causes
from .control import said
from .control.in_force import InForce
from .webassets import (NODE_HTML, NODE_JS, NODE_CSS,
                        PKG_HTML, PKG_JS, PKG_CSS,
                        INDEX_HTML, APP_JS, STYLE_CSS, CHAT_HTML, CHAT_JS,
                        CHAT_CSS, CONTACTS_HTML, CONTACTS_JS, CONTACTS_CSS, FLEET_HTML, FLEET_JS, FLEET_CSS,
                        TERM_HTML, TERM_JS, TERM_CSS)
from .webassets.ui import FAVICON_SVG, THEME_JS
from .apps.fleet import (console_path_refusal as fleet_console_refusal,
                         FileTransferError as FleetFileError, ShellInputError)
from .apps.fleet_docker import DockerError
from .apps.fleet_provision import ProvisionError
from .apps.fleet_ssh import SshError
from . import console_feed
from . import faults
from .http_server import CONNECTION_TIMEOUT, HardenedServer
from .http_headers import SECURITY_HEADERS, headers_for
from .apps.fleet_console import (APPS_HEADER, FULL_HEADER, GOVERN_HEADER,
                                 REPLAY_HEADER)

# The page names the node it is driving with this header. Absent (or naming us)
# means "this node", which is what a page that has never heard of contexts does.
_REMOTE_HEADER = "X-NMesh-Node"
# The node to reach *through* the one `_REMOTE_HEADER` names — one hop on, and
# only where that node granted `full`.
_THEN_HEADER = "X-NMesh-Then"

# The control channel's one route. Everything the management plane carries goes
# through here as a frame (`src/control/frame.py`), whichever node it is for:
# the header above decides whether this console answers it or relays it, and
# that is the only difference between managing this machine and managing
# another. The routes beside it are what has not moved onto the plane yet —
# `Docs/Architecture/control-plane.md` keeps the ledger.
CONTROL_PATH = "/api/control"

# A refusal's code, in HTTP. The plane speaks codes because it is reached over
# more than one channel (a page here, a peer through the fleet relay), and a
# status number is this channel's word for what happened — so the translation
# lives at this door and nowhere else.
_STATUS_BY_CODE = {
    "bad_request": 400,
    "unauthorized": 401,
    "refused": 403,
    "not_found": 404,
    "conflict": 409,
    "unavailable": 503,
    "failed": 500,
}
# And back, for the one caller that has a status and needs a code: the relay to
# another node, when what came back was not a frame at all (no session there, a
# node that never answered) and has to be phrased as a refusal anyway.
_CODE_BY_STATUS = {status: code for code, status in _STATUS_BY_CODE.items()}
# The relay's own failures, which have no forward mapping because nothing here
# ever *answers* a gateway status — it only ever reads one. A node that never
# answered comes back as 502, and calling that `failed` told a page "something
# went wrong over there" when what happened is that there is no over there:
# a console driving a machine that has gone stayed pointed at it, looking alive
# and showing nothing.
_CODE_BY_STATUS.update({502: "unavailable", 504: "unavailable"})


# What a write raises when the page went away: nothing to report.
_CLIENT_LEFT = (ConnectionError, TimeoutError, ssl.SSLError)


def _is_node_hex(value) -> bool:
    return (isinstance(value, str) and len(value) == 40
            and all(c in "0123456789abcdef" for c in value))


def _size(count: int) -> str:
    """A size for a sentence: whole units, never rounded down to a lie."""
    for unit, name in ((1 << 20, "MB"), (1 << 10, "KB")):
        if count >= unit:
            return f"{-(-count // unit)} {name}"
    return f"{count} bytes"


def _safe_filename(name) -> str:
    """A name fit for a ``Content-Disposition`` header.

    It comes off a machine somebody else runs, so it decides nothing here: a
    quote or a newline in it would end the header and start writing whatever
    followed as another one. Kept to plain characters, and never empty."""
    cleaned = "".join(ch for ch in str(name)[:100]
                      if ch.isalnum() or ch in "._- ()[]").strip()
    return cleaned or "download"

_MAX_BODY = 64 * 1024
_MAX_APP_BODY = 4 * 1024 * 1024   # larger cap for app publish uploads
_MAX_CONTACTS_IMPORT = 2 * 1024 * 1024   # a vCard file pasted into the contacts page
_MAX_CHAT_UPLOAD = 64 * 1024 * 1024   # chat file/avatar uploads (base64)
_MAX_KEY_UPLOAD = 128 * 1024          # one private key, generously bounded
# One file pushed to a managed node. `fleet_files.MAX_TRANSFER` (32 MiB) is what
# actually crosses the mesh; this is that, base64-encoded, plus the JSON around
# it — so an oversized body is refused by the socket rather than after a decode.
_MAX_FILE_UPLOAD = 46 * 1024 * 1024
_APP_CALL_TIMEOUT = 60.0          # DHT publish/fetch can touch several peers
_MAX_FETCHES = 2                  # apps and packages brought in at once…
_MAX_DOWNLOAD = 64 * 1024 * 1024  # …and the most one answer hands to a page
_NOT_FETCHED = object()
_TOKEN_TTL = 3600.0            # session idle lifetime, seconds
_CALL_TIMEOUT = 10.0          # max seconds to wait on a loop-marshalled call
# What a list may be asked for, from the one place that decides it
# (`src/control/listing.py`) — this door parses a query string, it does not get
# to have its own opinion about how long a query may be.
_LIST_DEFAULT_LIMIT = listing.DEFAULT_LIMIT
_LIST_MAX_LIMIT = listing.MAX_LIMIT
_LIST_MAX_QUERY = listing.MAX_QUERY
# serve_forever() only notices a shutdown() between polls; the stdlib default is
# 0.5s, which makes every stop() block that long. Poll tighter so teardown is
# near-instant (idle cost is one cheap select wakeup per interval).
_SHUTDOWN_POLL = 0.02
# The older routes that do outside the plane what an operation needing `govern`
# does on it — letting somebody into this node's network, signing something in
# its name — and so ask for the same grant (`_post`).
_GOVERN_ROUTES = frozenset({
    "/api/relay/invite", "/api/connect/accept",
    "/api/app/publish", "/api/store/publish"})


def _cookie_name(node_id: bytes, secure: bool) -> str:
    """This node's own cookie name. Browsers keep cookies per *host* and ignore
    the port, so two consoles sharing one name on one address signed each other
    out. Hashed, because the cookie is also sent to whatever else answers there.

    ``__Host-`` is a promise the browser enforces: set over TLS, by this host
    and for it alone. It may not be given without TLS — where the name differs,
    so a leftover ``Secure`` cookie cannot stand in the way of the plain one."""
    name = "nmesh_session_" + hashlib.sha256(
        b"nmesh-console-cookie" + node_id).hexdigest()[:16]
    return "__Host-" + name if secure else name


def _set_cookie_header(name: str, token: str, secure: bool) -> tuple[str, str]:
    """A session cookie (no Max-Age → dropped when the browser closes). It
    survives a page refresh, which is the whole point; the server still enforces
    the sliding idle TTL on the token itself. HttpOnly keeps it out of reach of
    page scripts; SameSite=Strict keeps other sites from sending it, and
    `_foreign_page` the other ports of this one."""
    parts = [f"{name}={token}", "Path=/", "HttpOnly", "SameSite=Strict"]
    if secure:
        parts.append("Secure")
    return ("Set-Cookie", "; ".join(parts))


def _clear_cookie_header(name: str, secure: bool) -> tuple[str, str]:
    parts = [f"{name}=", "Path=/", "Max-Age=0", "HttpOnly", "SameSite=Strict"]
    if secure:
        parts.append("Secure")
    return ("Set-Cookie", "; ".join(parts))


def _same_origin(origin: str, host: str, secure: bool) -> bool:
    """Is ``origin`` the address this request was sent to?

    The browser wrote both: the page's origin, and the host it dialled. Compared
    with each other rather than with a list of names this console answers to —
    it is reached by address, by whatever a LAN calls the machine, by a proxy's
    public name, and a list would refuse one of them."""
    scheme, sep, where = origin.strip().lower().partition("://")
    port = {"http": ":80", "https": ":443"}.get(scheme)
    host = host.strip().lower()
    if not sep or not where or not host or port is None:
        return False
    if where == host:
        # With no port in it the pair says nothing about the scheme, and
        # http://here is not https://here.
        has_port = where.rpartition(":")[2].isdigit() and not where.endswith("]")
        return has_port or not secure or scheme == "https"
    return where + port == host or where == host + port


# ---------------------------------------------------------------------------
# Changes, coalesced
# ---------------------------------------------------------------------------

class _Changes:
    """What moved, and a way to wait for the next thing that does.

    The node calls :meth:`note` on its receive loop, the moment a link comes up
    or goes down. So this side has to cost a set and a notify — never a
    snapshot, never a socket: whoever is streaming reads the state afterwards,
    on its own thread.

    A sequence number rather than a queue per listener. A listener remembers
    where it was and asks for what has changed since; a burst of forty link
    events between two reads is one answer naming one topic, which is exactly
    what a page wants — it is going to re-read the same list either way.
    """

    # Topics are a closed set from one file (`MeshNode._note_change`), but the
    # dictionary is bounded anyway: an unbounded map keyed by something another
    # module chooses is the shape of the bug, whoever writes the keys today.
    MAX_TOPICS = 32

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._seq = 0
        self._at: "OrderedDict[str, int]" = OrderedDict()
        self._closed = False

    @property
    def seq(self) -> int:
        with self._cond:
            return self._seq

    def note(self, topic) -> None:
        topic = str(topic)[:32]
        with self._cond:
            if self._closed:
                return
            self._seq += 1
            self._at.pop(topic, None)
            self._at[topic] = self._seq
            while len(self._at) > self.MAX_TOPICS:
                self._at.popitem(last=False)
            self._cond.notify_all()

    def wake(self) -> None:
        """Have every waiting listener look at its own ``given_up``."""
        with self._cond:
            self._cond.notify_all()

    def since(self, seq: int, timeout: float, given_up=lambda: False):
        """``(topics, seq)`` — what changed after ``seq``, waiting up to
        ``timeout`` seconds for the first of it. Empty on timeout, on close,
        and once ``given_up`` says yes, so a caller's loop ends rather than
        spinning."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while self._seq <= seq and not self._closed and not given_up():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], self._seq
                self._cond.wait(remaining)
            if self._closed:
                return [], self._seq
            return (sorted(name for name, at in self._at.items() if at > seq),
                    self._seq)

    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closed

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


# One stream wakes at most this often, however many changes arrive in between:
# ten repaints a second reads as instant, and a hundred is a page that fights
# the pointer while saying nothing new.
_STREAM_FRAME = 0.1
# Nothing happened for this long → a comment down the wire. It keeps a proxy
# from reaping an idle connection, and it is how a stream notices the client
# went away without ever telling us: a page that reloaded is a socket nobody
# closed on this side, and it is the *write* that finds out. Short enough that
# a few reloads in a row do not park several dead streams against the ceiling.
_STREAM_PING = 10.0
# Streams held at once. Each one is a thread of the console's server for as
# long as a page is open, so it is bounded like everything else here — with
# room for the pages of a couple of browsers plus whatever a reload left
# behind for a ping or two.
_MAX_STREAMS = 16
# …and by one browser. It opens six connections to a site at most, all its tabs
# together, and a stream keeps one for as long as its tab is open: six tabs left
# none for anything else, and every page of the console loaded for ever. The
# newest tab is the one somebody is looking at, so past this the oldest stream
# is let go; it asks again `_STREAM_TURN` later, and meanwhile its page reads
# on its timer.
_MAX_STREAMS_PER_SESSION = 2
_STREAM_TURN = 15.0
_STREAM_RETRY = 3.0         # after anything else that cut it: a restart, a network
# A terminal read that is *held* until the pty has something to say. Bounded
# for the same reason a stream is — it parks a server thread — and shorter than
# the ceiling on a proxied console call, so a terminal driven through another
# node's console answers before that call gives up on it.
_SHELL_HOLD = 15.0
_MAX_SHELL_HOLDS = 8
_MAX_SHELL_HOLDS_PER_SESSION = 3    # with the two streams, one connection stays
# What a docker request body may carry through to a managed node. Named rather
# than forwarded whole: a body passed straight through is every field the far
# side does not know about, and there is no list of those to reason about.
_DOCKER_ARGS = ("id", "action", "tail", "image", "spec", "stack", "compose",
                "url", "token", "fingerprint", "clear", "portainer", "rid",
                "replace")


class _Stream:
    """One open change stream: whose it is, and whether it was asked to go."""

    __slots__ = ("session", "given_up")

    def __init__(self, session: str) -> None:
        self.session = session
        self.given_up = False


class _WebSurface:
    """The routes this console's app pages call, and a way to call one as the
    page would (`src/control/modules/web.py`).

    The routes come from the bundles themselves (`src/app_web.py`), for the apps
    running right now: a page that is not served offers nothing."""

    # Which bundles make up each app's page. The terminal is fleet's: its
    # file browser is the `shell` right through another door.
    _BUNDLES = {"/chat": ("CHAT_JS",), "/contacts": ("CONTACTS_JS",), "/fleet": ("FLEET_JS", "TERM_JS")}

    # What a program is not offered although the page does it: giving a right
    # over this machine, and installing on another with a password, are answers
    # a person gives in front of the page.
    PERSON_ONLY = frozenset({"/api/fleet/approve", "/api/fleet/caps-set",
                             "/api/fleet/provision"})

    def __init__(self, console) -> None:
        self._console = console

    def bound(self):
        """Where this console answers now — its own socket is no obstacle to a
        setting that names the same port (`src/control/modules/settings.py`)."""
        return self._console.bound

    def routes(self) -> list:
        from . import webassets
        out = []
        for app in self._console._apps():
            names = self._BUNDLES.get(app.get("path"))
            if not names or not app.get("running", True) or not app.get("installed", True):
                continue
            bundle = "".join(getattr(webassets, name, "") for name in names)
            pairs = app_web.routes_in(bundle, "/api/" + str(app.get("id")) + "/")
            out.append({"app": app.get("id"), "title": app.get("name"),
                        "routes": [{"method": method, "path": path}
                                   for method, path in pairs
                                   if path not in self.PERSON_ONLY]})
        return out

    def call(self, method: str, path: str, body):
        """``(status, content_type, bytes)`` — this console, over the loopback,
        under a session that exists for this one call and is ended after it."""
        from .apps.fleet_console import LocalConsole
        local = LocalConsole()
        local.bind(self._console)
        token = self._console.issue_session_for_grant()
        try:
            return local.call(method, path, body, token)
        finally:
            self._console.revoke_session_for_grant(token)


class WebConsole:
    def __init__(self, node, *, host: str = "127.0.0.1", port: int = 8787,
                 state_dir: str | None = None, use_tls: bool = True,
                 password: str | None = None, chat_bridge=None,
                 app_host=None, config_path: str | None = None,
                 started_with: dict | None = None, fixed_by_launch=()) -> None:
        self._node = node
        self.host = host
        self.port = port
        self._state_dir = state_dir
        self._use_tls = use_tls
        # The node's configuration file, when it was started from one. Without
        # it the settings page reports that there is nothing to edit rather than
        # inventing a path and writing somewhere nobody asked for.
        self._config_path = config_path
        # Built-in apps. With an ``app_host`` the console follows what is
        # actually running (apps can be enabled/disabled live from the Apps
        # page); ``chat_bridge`` remains the direct wiring for a runner that
        # hosts one app itself.
        self._app_host = app_host
        self._chat_bridge = chat_bridge
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: HardenedServer | None = None
        self._thread: threading.Thread | None = None
        # What the node says has moved, and the streams reading it. The console
        # subscribes on start() and unsubscribes on stop(): a listener left
        # hooked to a node whose console is gone is a reference nothing drops.
        self._changes = _Changes()
        self._streams: list[_Stream] = []       # oldest first
        self._streams_lock = threading.Lock()
        self._shell_holds = 0
        self._fetches = threading.BoundedSemaphore(_MAX_FETCHES)
        self._shell_holds_by: dict[str, int] = {}

        # The management plane, and the context the modules on it act through.
        # Built here rather than at the first request: what this node can be
        # asked to do must not depend on whether anybody has asked yet, and a
        # module whose declaration is wrong should fail to *start* the console
        # rather than to answer one call (`src/control/plane.py`).
        self._control_context = control.Context(
            node=node, config_path=config_path, apps=self._apps,
            changes=self._changes, api=lambda: self._api,
            host=lambda: self._app_host, restart=self.restart,
            # What the launcher settled on, and which of it the command line
            # said: the file alone does not know what is running.
            in_force=InForce(config_path, started_with, fixed_by_launch))
        self._plane = control.build(self._control_context)
        self._control_context.provide(web=_WebSurface(self))
        # Apps that reach the plane through the data connector: none until a
        # connector is bound (`bind_connector`), and then only what each one
        # was granted.
        self._connector = None

        # Sessions: token -> expiry monotonic deadline.
        # Live sessions, keyed by a **handle** — the SHA-256 of the token —
        # rather than by the token itself. `AGENTS.md` says secrets are compared
        # in constant time and this was the exception nobody had written down: a
        # dict lookup compares strings, and a session token is a secret. The
        # handle is what the table is indexed on (a digest tells an attacker who
        # could time the lookup nothing they can invert) and the token itself is
        # then compared with `hmac.compare_digest`.
        self._tokens: dict[str, tuple[bytes, float]] = {}
        self._tokens_lock = threading.Lock()

        self._throttle = console_throttle.LoginThrottle()
        self.cookie_name = _cookie_name(node.id.raw, use_tls)

        # What went wrong with a file and did not stop the console, as
        # ``(key, summary, detail)`` for whoever has a notice board to put it on.
        self.problems: list[tuple[str, str, str]] = []
        self._bind_lock = threading.Lock()
        self._attached = self._stopped = False
        # How everything beside the console stops, when somebody owns more than
        # the node (`set_shutdown`); and what to do if that never answers.
        self._stop_everything = None
        self._abandon = None
        self._restarting = False

        self.generated_password: str | None = None
        self.launch_password_ignored = False
        self._salt, self._pw_hash = self._load_or_create_credentials(password)
        self._ssl_ctx = self._build_ssl_context() if use_tls else None
        # The sessions a command line asked to keep across restarts
        # (`nmeshctl login --for`). Beside the in-memory table, not instead of
        # it: a tab's session still slides and still ends with the process.
        self._lasting = console_sessions.LastingSessions(
            console_sessions.path_for(state_dir))

    # -- credentials ------------------------------------------------------

    def _cred_path(self) -> str | None:
        return console_auth.path_for(self._state_dir)

    def _load_or_create_credentials(self, password: str | None):
        """``(salt, hash)`` — ``(b"", None)`` when nobody can sign in.

        ``password`` is a **seed**: it creates the credential of a first start
        and never replaces one. It used to rewrite the file at every start, so
        a password changed in the console — because it had leaked, say — was
        undone by the next restart."""
        path = self._cred_path()
        try:
            stored = console_auth.read(path)
        except console_auth.CredentialError as exc:
            # Locked, not open and not absent: no password matches, and the
            # rest of the console (an operator's fleet session, the apps' own
            # calls) goes on.
            self.problems.append((
                "console.password", "Nobody can sign in to the web console",
                f"{exc} Reset it: ./install.sh --reset-password, or python "
                f"scripts/nmesh_password.py {self._state_dir}, then restart"))
            return b"", None
        if stored is not None:
            self.launch_password_ignored = (
                password is not None and not console_auth.check(password, *stored))
            return stored
        if password is None:
            password = console_auth.generate()
            self.generated_password = password
        if path:
            stored = console_auth.write(path, password)
            if self.generated_password is not None:
                first = console_auth.first_path_for(self._state_dir)
                try:
                    console_auth.write_first(first, password)
                except OSError:
                    pass          # the banner prints it instead
            return stored
        # No state directory: the credential lives for this process only.
        salt = secrets.token_bytes(16)
        return salt, console_auth.hash_password(password, salt)

    @property
    def locked(self) -> bool:
        """The stored credential cannot be read, so no password is right."""
        return self._pw_hash is None

    @property
    def first_password_path(self) -> str | None:
        """Where a generated password still waits to be read, or ``None``."""
        path = console_auth.first_path_for(self._state_dir)
        return path if path and os.path.exists(path) else None

    def _check_password(self, password: str) -> bool:
        if self.locked:
            return False
        ok = console_auth.check(password, self._salt, self._pw_hash)
        if ok:
            # Somebody has it: the copy on disk has done its job.
            console_auth.forget_first(console_auth.first_path_for(self._state_dir))
        return ok

    def set_password(self, new_password: str) -> None:
        """Replace the console password. Raises ``CredentialError`` on a bad one.

        The stored hash is swapped only after the new file is written, so a
        failed write leaves the old password working rather than a node nobody
        can log into."""
        console_auth.validate(new_password)
        path = self._cred_path()
        if path:
            self._salt, self._pw_hash = console_auth.write(path, new_password)
            console_auth.forget_first(console_auth.first_path_for(self._state_dir))
        else:
            salt = secrets.token_bytes(16)
            self._salt = salt
            self._pw_hash = console_auth.hash_password(new_password, salt)

    def _revoke_all_tokens_except(self, keep: str | None) -> int:
        """Every other session dies with the old password.

        The caller's own session is kept: someone changing their password
        because they think a session was stolen must not be logged out by the
        very act of fixing it, and the stolen one is gone either way."""
        spared = self._handle(keep) if keep else ""
        with self._tokens_lock:
            doomed = [handle for handle in self._tokens if handle != spared]
            for handle in doomed:
                self._tokens.pop(handle, None)
        return len(doomed) + self._lasting.revoke_all_except(keep)

    # -- TLS --------------------------------------------------------------

    def _build_ssl_context(self) -> ssl.SSLContext:
        cert_pem, key_pem, loaded = self._load_or_create_cert()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        # TLS 1.2 only with forward secrecy and an AEAD: the CBC suites a default
        # context still offers add nothing a browser needs. TLS 1.3 is unaffected.
        ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
        # load_cert_chain needs files; use a temp dir only if we have no state dir.
        import tempfile
        temporary = None if self._state_dir else tempfile.TemporaryDirectory(
            prefix="nmesh-console-")
        d = self._state_dir or temporary.name
        cert_path = os.path.join(d, "console_cert.pem")
        key_path = os.path.join(d, "console_key.pem")
        if not loaded:
            # Both, or neither. Writing each only "if it does not exist" meant a
            # state directory with the certificate but no key kept the stale
            # certificate and wrote a fresh key beside it — a mismatched pair,
            # and a console that fails to start with an opaque TLS error.
            self._write_private(cert_path, cert_pem)
            self._write_private(key_path, key_pem)
        try:
            ctx.load_cert_chain(cert_path, key_path)
        except ssl.SSLError:
            if not loaded:
                raise
            # A pair that is damaged is no pair: nothing can be served with it.
            # Kept aside, replaced, and said — the fingerprint changes.
            kept = safe_file.set_aside(cert_path)
            if safe_file.set_aside(key_path) is None or kept is None:
                raise
            self.problems.append((
                "console.certificate", "The web console has a new certificate",
                "the stored one was damaged; browsers will ask to accept the "
                "new one, whose fingerprint the node prints at start"))
            return self._build_ssl_context()
        finally:
            if temporary is not None:
                temporary.cleanup()     # a private key is not left lying about
        self.cert_fingerprint = hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(cert_pem.decode())
        ).hexdigest()
        return ctx

    @staticmethod
    def _write_private(path: str, data: bytes) -> None:
        """0600 from the start, and whole or not at all: a full disk must not
        leave half a key beside a certificate."""
        safe_file.write_atomic(path, data)

    def _load_or_create_cert(self) -> tuple[bytes, bytes, bool]:
        """``(cert, key, loaded_from_disk)``."""
        if self._state_dir:
            cp = os.path.join(self._state_dir, "console_cert.pem")
            kp = os.path.join(self._state_dir, "console_key.pem")
            if os.path.exists(cp) and os.path.exists(kp):
                with open(cp, "rb") as f:
                    cert_pem = f.read()
                with open(kp, "rb") as f:
                    key_pem = f.read()
                return cert_pem, key_pem, True
        cert_pem, key_pem = _generate_self_signed(self.host)
        return cert_pem, key_pem, False

    # -- token sessions ---------------------------------------------------

    @staticmethod
    def _handle(token: str) -> str:
        """What the session table is indexed on. Never the token."""
        return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()

    def _issue_token(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._tokens_lock:
            self._tokens[self._handle(token)] = (
                token.encode("utf-8"), time.monotonic() + _TOKEN_TTL)
            self._gc_tokens()
        return token

    def issue_session_for_grant(self) -> str:
        """Mint a session for an operator the *fleet ledger* already authorised.

        The only place a console session is created without a password, and it
        exists because of a machine nobody can type one on: a node this operator
        provisioned generated its password on first start and printed it to a
        log the operator never read. The password is not the authority here —
        the grant is, and it was given by a human on this machine (capability
        ``passwordless``, see :mod:`src.apps.fleet_state`).

        This is deliberately **not** reachable over HTTP: the caller is the
        fleet app running in this process, which has already verified the mesh
        session, the ledger entry and a fresh signature over the request. A
        route would turn all three into one bearer token on a socket."""
        return self._issue_token()

    def revoke_session_for_grant(self, token: str) -> None:
        """End a session issued above, when the grant behind it is taken back."""
        if isinstance(token, str) and token:
            self._revoke_token(token)

    def _valid_token(self, token: str | None) -> bool:
        if not token:
            return False
        now = time.monotonic()
        handle = self._handle(token)
        with self._tokens_lock:
            held = self._tokens.get(handle)
            if held is None:
                return self._lasting.valid(token)
            stored, deadline = held
            # The digest found a candidate; this is what accepts it. Constant
            # time, because the thing being compared is the secret itself.
            if not hmac.compare_digest(stored, token.encode("utf-8", "replace")):
                return False
            if deadline < now:
                self._tokens.pop(handle, None)
                return False
            self._tokens[handle] = (stored, now + _TOKEN_TTL)  # sliding expiry
            return True

    def _revoke_token(self, token: str) -> None:
        with self._tokens_lock:
            self._tokens.pop(self._handle(token), None)
        self._lasting.revoke(token)

    def _gc_tokens(self) -> None:
        now = time.monotonic()
        for handle in [h for h, (_, deadline) in self._tokens.items()
                       if deadline < now]:
            self._tokens.pop(handle, None)

    # -- loop marshalling -------------------------------------------------

    def _call(self, coro, timeout: float = _CALL_TIMEOUT, *,
              reading: bool = False):
        """Run a coroutine on the node's event loop from the server thread.

        ``reading``: nobody wants it once this has given up, so it is stopped
        rather than left running. A change is not: half of one is worse than
        one that ends late."""
        if self._loop is None:
            raise RuntimeError("console not started")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            if reading:
                fut.cancel()
            raise

    def _note_awake(self, source: str) -> None:
        """Tell the node somebody is here, from the server thread.

        Handed over rather than written here: the awake book is the node's and
        is only ever touched on its loop. Fire-and-forget and never raises — a
        page must not fail because the node is on its way down."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._node.note_awake, source)
        except RuntimeError:
            pass

    @property
    def open_streams(self) -> int:
        """Change streams held open right now — one per page listening.

        A page with its interval turned off asks for nothing until something
        moves, so the requests alone would have it stop counting as somebody
        after `_MLO_AWAKE_TTL`. The connection it is holding is the state that
        says otherwise."""
        with self._streams_lock:
            return len(self._streams)

    def _open_stream(self, token: str | None) -> "_Stream | None":
        """A place for one more change stream, or ``None`` when there is none.
        One browser too many of them gives up its oldest."""
        stream = _Stream(self._handle(token or ""))
        with self._streams_lock:
            held = [other for other in self._streams if not other.given_up]
            mine = [other for other in held if other.session == stream.session]
            leaving = mine[:max(0, len(mine) - _MAX_STREAMS_PER_SESSION + 1)]
            if len(held) - len(leaving) >= _MAX_STREAMS:
                return None
            for other in leaving:
                other.given_up = True
            self._streams.append(stream)
        if leaving:
            self._changes.wake()
        return stream

    def _close_stream(self, stream: "_Stream") -> None:
        with self._streams_lock:
            self._streams.remove(stream)

    def _hold_shell(self, token: str | None) -> bool:
        """May this terminal read wait for its answer? Asked with
        :meth:`_release_shell` behind it."""
        session = self._handle(token or "")
        with self._streams_lock:
            mine = self._shell_holds_by.get(session, 0)
            if (self._shell_holds >= _MAX_SHELL_HOLDS
                    or mine >= _MAX_SHELL_HOLDS_PER_SESSION):
                return False
            self._shell_holds += 1
            self._shell_holds_by[session] = mine + 1
            return True

    def _release_shell(self, token: str | None) -> None:
        session = self._handle(token or "")
        with self._streams_lock:
            self._shell_holds -= 1
            left = self._shell_holds_by.get(session, 0) - 1
            if left > 0:
                self._shell_holds_by[session] = left
            else:
                self._shell_holds_by.pop(session, None)

    # -- lifecycle --------------------------------------------------------

    @property
    def _chat(self):
        """The live chat bridge, or None when the app is disabled/absent."""
        if self._app_host is not None:
            return self._app_host.bridge("chat")
        return self._chat_bridge

    @property
    def _contacts(self):
        """The live contacts bridge, or None when the app is disabled/absent."""
        return self._app_host.bridge("contacts") if self._app_host else None

    @property
    def _fleet(self):
        """The live fleet bridge, or None when the app is disabled/absent."""
        return self._app_host.bridge("fleet") if self._app_host else None

    def _apps(self) -> list:
        """Built-in apps and their state (for the Apps page).

        With an app host this is the registry's view — installed, enabled,
        running — so the page can toggle them. Without one, it degrades to
        naming whatever bridge was wired directly."""
        if self._app_host is not None:
            return self._app_host.overview()
        apps = []
        if self._chat_bridge is not None:
            apps.append({"id": "chat", "name": "Chat", "path": "/chat",
                         "installed": True, "enabled": True, "running": True,
                         "description": ""})
        return apps

    def _i18n_script(self, accept_language: str | None) -> str:
        """The strings a page speaks with, as the one script every page loads.

        The language is the operator's saved choice, else the browser's, else
        English — read from the file on every request, so a change is in force
        on the next page load. Strings are laid over English so a gap in a
        translation shows a sentence rather than a key."""
        language = i18n.effective(node_config.language(self._config_path),
                                  accept_language)
        return ("window.NMESH_LANG=%s;window.NMESH_I18N=%s;" % (
            json.dumps(language), json.dumps(i18n.bundle(language),
                                             ensure_ascii=False)))

    @property
    def _api(self) -> "app_api.AppAPI":
        """The app API surface, over whatever is running right now.

        Built per access rather than held: an app stopped a second ago must not
        still be reachable through a reference this object kept. Apps attached
        to the data connector that declared operations are on it too."""
        return app_api.AppAPI(self._app_host, extra=self._connector)

    @property
    def plane(self):
        """The management plane this console answers with — one per node."""
        return self._plane

    def bind_connector(self, connector, perms) -> None:
        """Let apps attached to ``connector`` drive this node, as far as
        ``perms`` (the permission book) says each one may.

        The gate is the plane's, the connector only carries frames to it: an app
        reaches the same operations a page does, through the same validation,
        and is refused by the same code a remote console is."""
        from . import app_perms
        self._connector = connector
        gate = app_perms.ControlGate(perms, self._plane,
                                     lambda app, op: self._api.find(app, op))
        self._plane.set_app_gate(gate)
        self._plane.set_hooks(getattr(connector, "hooks", None))
        self._control_context.provide(perms=perms, connector=connector)
        bind = getattr(connector, "bind_plane", None)
        if bind is not None:
            bind(self._plane)

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.attach(loop)
        self.bind(self.host, self.port)

    def attach(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Wire the console to the running node — everything but the socket.

        Apart from :meth:`bind` because the control plane, the restart and the
        apps' own calls do not go through the port a browser uses, and must not
        be lost with it."""
        if self._attached:
            return
        self._attached, self._stopped = True, False
        self._loop = loop or asyncio.get_event_loop()
        self._control_context.bind_loop(self._loop)
        # A page holding the change stream open is somebody here for as long as
        # it holds it — the *state* half of what the node's awake book takes,
        # the requests below being the moments. See `MeshNode.hold_awake`.
        hold = getattr(self._node, "hold_awake", None)
        if hold is not None:
            hold("console stream", lambda: self.open_streams > 0)
        if self._app_host is not None:
            self._app_host.bind_console(self._loop)
        elif self._chat_bridge is not None:
            self._chat_bridge.start(self._loop)
        self._node.set_change_listener(self._changes.note)

    @property
    def bound(self) -> tuple[str, int] | None:
        """The address a browser reaches right now, or ``None``."""
        return (self.host, self.port) if self._server is not None else None

    def bind(self, host: str, port: int) -> None:
        """Serve at this address, and stop serving at the previous one.

        Raises ``OSError`` when it cannot, and then nothing has moved. Sessions
        belong to the console, not to its socket: they survive the move."""
        if not self._bind_lock.acquire(blocking=False):
            raise OSError("the console is already opening an address")
        try:
            if self._stopped:
                raise OSError("the console has stopped")
            server = HardenedServer((host, port), _make_handler(self))
            try:
                if self._ssl_ctx is not None:
                    server.wrap_tls(self._ssl_ctx)
            except BaseException:
                server.server_close()
                raise
            previous = self._server, self._thread
            self._server = server
            # If port was 0, capture the OS-assigned one.
            self.host, self.port = host, server.server_address[1]
            self._thread = threading.Thread(
                target=lambda: server.serve_forever(poll_interval=_SHUTDOWN_POLL),
                name="nmesh-console", daemon=True)
            self._thread.start()
        finally:
            self._bind_lock.release()
        self._retire(*previous)

    @staticmethod
    def _retire(server, thread) -> None:
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5.0)

    # -- the control channel ----------------------------------------------
    #
    # Two channels, one plane, and the choice between them is the whole of what
    # "managing another node" means here. Nothing above this decides anything:
    # a page asks for `node.state`, and which machine answers is which channel
    # carried the frame (`Docs/Architecture/control-plane.md`).

    def local_channel(self, origin: str = control.Origin.LOCAL):
        """This node's plane. ``origin`` is never the caller's to choose — the
        request handler knows where the frame came from and says so."""
        return control.LocalChannel(self._plane, origin)

    def remote_channel(self, session: str, node_hex: str,
                       then: str | None = None):
        """The same channel, pointed at a node this operator manages — or, with
        ``then``, at a node *that one* manages, reached through it."""
        return control.RemoteChannel(node_hex, self._control_relay(session, then))

    def _control_relay(self, session: str, then: str | None = None):
        """How a frame reaches another node: the fleet's ``manage`` capability,
        replaying it against that node's console exactly as a browser there
        would (:mod:`src.apps.fleet_console`).

        The relay is a pipe and translates only failures *of the pipe*: an
        answer that came back is the far node's plane speaking for itself, and
        is handed on untouched."""
        def relay(node_hex: str, frame: bytes) -> bytes:
            fleet = self._fleet
            if fleet is None:
                raise control.ControlError("conflict",
                                           "the fleet app is not running")
            if then and "full" not in fleet.granted(node_hex):
                raise control.ControlError(
                    "refused", "reaching on through that node needs the full "
                    "capability")
            status, _ctype, payload = fleet.remote_call(
                session, node_hex, "POST", CONTROL_PATH, frame, then=then)
            if 200 <= int(status) < 300:
                return payload
            # Not a frame: the relay itself refused (no session on that node,
            # a node that never answered). Phrased as one, with the code the
            # status meant, so a page reads one shape of answer whatever went
            # wrong. `unauthorized` here is *that* node's session, never ours —
            # which is why this never travels as an HTTP 401 to the page.
            note = _parse_json(payload)
            note = note if isinstance(note, dict) else {}
            if (note.get("v") == control.frame.VERSION and note.get("ok") is False
                    and isinstance(note.get("code"), str)):
                return payload           # the far plane's own refusal: its
                #                          `detail` and `id` are for the page
            message = note.get("error") if isinstance(note.get("error"), str) else ""
            return control.encode({
                "v": 1, "id": "", "ok": False,
                "code": _CODE_BY_STATUS.get(int(status), "failed"),
                "error": message or "that node could not be reached"})
        return relay

    # -- restarting --------------------------------------------------------
    #
    # Two callers, one mechanism: an update, which only takes effect when the
    # node starts again on the tree that was just written, and an operator who
    # asked for a restart outright.
    #
    # Three ways back, and `updater.restart_plan` picks between them. Under a
    # `start.sh` that watches a version on trial, exiting with its status. With a
    # supervisor (`NMESH_SERVICE_MANAGED`) the node exits and is started again —
    # the whole process image goes, which is the cleanest thing an update can
    # ask for. Without one it **re-execs itself**: `os.execv` is not an exit, it
    # replaces this process with the installation's `start.sh` (or, where there is
    # none, a fresh interpreter on the same command line),
    # keeping the pid and the terminal. That is what a phone needs — Android has
    # no init a package can reach, so a node under Termux with no
    # `termux-services` used to install an update and then sit on it until
    # somebody reopened the app and typed the command again.

    _RESTART_DELAY = 1.0        # let the operator's response reach them first

    def set_shutdown(self, stop, abandon=None) -> None:
        """Whoever started more than this node says how all of it stops.

        ``stop()`` is awaited on the node's loop before the process comes back,
        and answers ``False`` when it should not: somebody asked it to end.
        ``abandon()`` is called when ``stop`` failed or never answered.
        Stopping the node alone left the programs launched beside it running,
        and the next image started them a second time."""
        self._stop_everything, self._abandon = stop, abandon

    def _restart_worker(self, mode: str) -> None:
        """Stop the node properly, then come back. Never returns on success."""
        try:
            self._restart_now(mode)
        finally:
            self._restarting = False

    def _restart_now(self, mode: str) -> None:
        time.sleep(self._RESTART_DELAY)
        try:
            if self._loop is not None and not self._loop.is_closed():
                # Bounded: a peer refusing to close must not keep the old code
                # running for ever, which is the thing we are here to end.
                stop = self._stop_everything or self._node.stop
                if asyncio.run_coroutine_threadsafe(
                        stop(), self._loop).result(timeout=20.0) is False:
                    return
            elif self._stop_everything is not None:
                return          # the process is already on its way out
        except Exception:
            # Going down regardless; state writes are bounded.
            if self._abandon is not None:
                self._abandon()
        if mode == updater.RESTART_WATCHED:
            os._exit(boot.RESTART_STATUS)
        if mode == updater.RESTART_REEXEC:
            try:
                updater.reexec()
            except Exception:
                # The exec failed and this image is still here — with a node
                # that has been stopped. Leaving is then the honest outcome:
                # staying up would serve a console attached to nothing.
                pass
        os._exit(0)

    def bind_updates(self, service) -> None:
        """Hand the control plane what installs versions (`src/update_service.py`)."""
        self._control_context.provide(updates=service)

    def restart(self) -> bool:
        """Come back running the code that is on disk now.

        Returns whether a restart was scheduled. When neither route is
        available — no supervisor, and nothing this process can re-exec — the
        node stays up and the console says so, rather than leaving an operator
        with a node that never came back."""
        mode, _launch, _reason = updater.restart_plan()
        if not mode:
            return False
        with self._streams_lock:
            if self._restarting:
                return True         # a second click is the same restart
            self._restarting = True
        threading.Thread(target=self._restart_worker, args=(mode,), daemon=True,
                         name="nmesh-restart").start()
        return True

    def stop(self) -> None:
        # Before the socket: a stream waiting on the condition would otherwise
        # sit there until its next ping, holding a thread against a console that
        # has already gone.
        try:
            self._node.set_change_listener(None)
        except Exception:
            pass
        self._changes.close()
        drop = getattr(self._node, "drop_awake", None)
        if drop is not None:
            drop("console stream")   # a console that has stopped holds nothing
        self._stopped, self._attached = True, False
        with self._bind_lock:       # one opening right now is closed, not missed
            server, self._server = self._server, None
            thread, self._thread = self._thread, None
        self._retire(server, thread)
        if self._app_host is None and self._chat_bridge is not None:
            self._chat_bridge.stop()

    @property
    def url(self) -> str:
        scheme = "https" if self._use_tls else "http"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{scheme}://{host}:{self.port}/"


# ---------------------------------------------------------------------------
# Self-signed cert (ECDSA P-256)
# ---------------------------------------------------------------------------

def _generate_self_signed(host: str) -> tuple[bytes, bytes]:
    from datetime import datetime, timedelta, timezone
    import ipaddress
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "nmesh-console")])
    alt_names: list[x509.GeneralName] = [x509.DNSName("localhost")]
    for candidate in {host, "127.0.0.1"}:
        try:
            alt_names.append(x509.IPAddress(ipaddress.ip_address(candidate)))
        except ValueError:
            if candidate != "localhost":
                alt_names.append(x509.DNSName(candidate))
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return cert_pem, key_pem


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------



_STATIC = {
    "/": ("text/html; charset=utf-8", INDEX_HTML),
    # One node, described. The same view chat and fleet mount in place; this
    # page is what they open when the operator asked for a window or a tab.
    "/node": ("text/html; charset=utf-8", NODE_HTML),
    "/node.js": ("application/javascript; charset=utf-8", NODE_JS),
    "/node.css": ("text/css; charset=utf-8", NODE_CSS),
    # One package, described — the same rule: a view before it is a page.
    "/package": ("text/html; charset=utf-8", PKG_HTML),
    "/package.js": ("application/javascript; charset=utf-8", PKG_JS),
    "/package.css": ("text/css; charset=utf-8", PKG_CSS),
    "/app.js": ("application/javascript; charset=utf-8", APP_JS),
    "/style.css": ("text/css; charset=utf-8", STYLE_CSS),
    # Loaded blocking in <head> on every page: a stored theme choice has to be
    # on the element before the first paint, and the CSP forbids inline script.
    "/theme.js": ("application/javascript; charset=utf-8", THEME_JS),
    "/favicon.svg": ("image/svg+xml", FAVICON_SVG),
}

# Chat sub-page assets, served only when a chat bridge is attached. Like the
# console shell, the page HTML/JS/CSS are public; the /api/chat/* endpoints
# below require the same bearer token as the rest of the console.
_CHAT_STATIC = {
    "/chat": ("text/html; charset=utf-8", CHAT_HTML),
    "/chat.js": ("application/javascript; charset=utf-8", CHAT_JS),
    "/chat.css": ("text/css; charset=utf-8", CHAT_CSS),
}

# Contacts sub-page assets, served only when the contacts app is running. Same
# rule as chat: the page is public, every /api/contacts/* call needs the session.
_CONTACTS_STATIC = {
    "/contacts": ("text/html; charset=utf-8", CONTACTS_HTML),
    "/contacts.js": ("application/javascript; charset=utf-8", CONTACTS_JS),
    "/contacts.css": ("text/css; charset=utf-8", CONTACTS_CSS),
}

# Fleet sub-page assets, served only when the fleet app is running. Same rule as
# chat: the page itself is public, every /api/fleet/* call needs the session.
_FLEET_STATIC = {
    "/fleet": ("text/html; charset=utf-8", FLEET_HTML),
    "/fleet.js": ("application/javascript; charset=utf-8", FLEET_JS),
    "/fleet.css": ("text/css; charset=utf-8", FLEET_CSS),
    # The terminal with the whole screen. Same session, same right, opened in a
    # tab of its own because that is what a terminal on a phone needs.
    "/term": ("text/html; charset=utf-8", TERM_HTML),
    "/term.js": ("application/javascript; charset=utf-8", TERM_JS),
    "/term.css": ("text/css; charset=utf-8", TERM_CSS),
}


def _parse_list_query(path: str, *, nodes: bool = False) -> tuple[str | None, str, int, int]:
    raw_query = path.partition("?")[2]
    for index, char in enumerate(raw_query):
        if (char == "%" and (index + 2 >= len(raw_query)
                             or any(c not in "0123456789abcdefABCDEF"
                                    for c in raw_query[index + 1:index + 3]))):
            raise ValueError("invalid query")
    try:
        params = parse_qs(raw_query, keep_blank_values=True, strict_parsing=True,
                          max_num_fields=4, encoding="utf-8", errors="strict")
    except (UnicodeError, ValueError) as exc:
        raise ValueError("invalid query") from exc
    allowed = {"q", "limit", "offset"} | ({"scope"} if nodes else set())
    if set(params) - allowed or any(len(values) != 1 for values in params.values()):
        raise ValueError("invalid query")

    scope = params.get("scope", [None])[0]
    if nodes and scope not in ("active", "known"):
        raise ValueError("invalid scope")
    query = params.get("q", [""])[0]
    if len(query) > _LIST_MAX_QUERY:
        raise ValueError("query too long")

    def pagination_value(name: str, default: int) -> int:
        value = params.get(name, [str(default)])[0]
        if not value or not value.isascii() or not value.isdigit():
            raise ValueError(f"invalid {name}")
        try:
            return int(value)
        except ValueError as exc:
            raise ValueError(f"invalid {name}") from exc

    limit = pagination_value("limit", _LIST_DEFAULT_LIMIT)
    offset = pagination_value("offset", 0)
    if limit < 1 or limit > _LIST_MAX_LIMIT:
        raise ValueError("invalid limit")
    return scope, query.casefold(), limit, offset


def _number(raw, default: int = 0) -> int:
    """A JSON scalar as an int, without trusting it to be one."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _make_handler(console: WebConsole):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = CONNECTION_TIMEOUT
        server_version = "nmesh-console"
        sys_version = ""      # the interpreter's exact version is nobody's business

        def log_message(self, *args) -> None:
            pass  # stay quiet; the node has its own logging

        # -- helpers --

        def _send(self, code: int, ctype: str, body: bytes,
                  extra_headers: list | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in headers_for(self.path).items():
                self.send_header(k, v)
            for k, v in (extra_headers or []):
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _query(self, name: str):
            """One query-string value, or None when it was not given."""
            if "?" not in self.path:
                return None
            values = parse_qs(self.path.split("?", 1)[1]).get(name)
            return values[0] if values else None

        def _json(self, code: int, obj, extra_headers: list | None = None) -> None:
            if code >= 400 and isinstance(obj, dict) and obj.get("error") == "":
                # An empty sentence is a page showing that nothing went wrong.
                obj = dict(obj, error=control.ControlError(
                    _CODE_BY_STATUS.get(code, "failed")).message)
            if code >= 400 and isinstance(obj, dict):
                # A sentence of ours leaves with its identifier, whichever door
                # it takes: the page says it in its reader's language.
                known = said.of(obj.get("error"))
                if known is not None:
                    obj = dict(obj, **{**known, **(
                        {"cause": obj["cause"]} if obj.get("cause")
                        and known["cause"].startswith("code_") else {})})
            self._send(code, "application/json; charset=utf-8",
                       json.dumps(obj).encode("utf-8"), extra_headers)

        def _send_file(self, data: bytes, name: str) -> None:
            """Bytes to save, under a name, and never to render."""
            self._send(200, "application/octet-stream", data, [
                ("Content-Disposition",
                 "attachment; filename=\"%s\"" % _safe_filename(name))])

        def _send_binary(self, data: bytes, name: str) -> None:
            # Images are served with their type so the UI can render them inline;
            # everything else is an opaque download. nosniff (in SECURITY_HEADERS)
            # stops the browser from reinterpreting the bytes.
            ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
            ctype = {
                "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp",
            }.get(ext, "application/octet-stream")
            self._send(200, ctype, data)

        def _body_length(self) -> int | None:
            """What the request says it carries, or ``None`` when it does not
            say it in a way this server reads."""
            if self.headers.get("Transfer-Encoding"):
                return None         # its end is in the bytes, which we do not read
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            return length if length >= 0 else None

        def _refuse(self, code: int, obj: dict) -> None:
            """An answer to a request whose body was not read. What is still
            coming is thrown away for a moment: a connection closed on somebody
            still sending tells them "connection reset", never this answer."""
            self.close_connection = True
            self._json(code, obj)
            self.wfile.flush()
            self.discard_body()

        def _read_body(self, max_len: int = _MAX_BODY) -> bytes | None:
            """The body, or ``None`` once this has answered why not."""
            length = self._body_length()
            if length is None:
                self._refuse(400, {"error": "this request does not say how long "
                                            "it is"})
                return None
            if length > max_len:
                self._refuse(413, {
                    "error": f"that is too big: {_size(length)}, where at most "
                             f"{_size(max_len)} are taken",
                    "cause": "too_big", "limit": max_len})
                return None
            try:
                body = self.rfile.read(length) if length else b""
            except TimeoutError:
                body = None
            if body is None or len(body) < length:
                self.close_connection = True
                self._json(408, {"error": "the rest of that request never "
                                          "arrived — try again"})
                return None
            return body

        def _cookie_token(self) -> str | None:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            # Read by hand: the header also carries whatever else this host
            # set on any port, and one cookie `SimpleCookie` cannot parse hides
            # every cookie after it.
            for part in raw.split(";"):
                name, _, value = part.strip().partition("=")
                if name == console.cookie_name:
                    return value
            return None

        def _session_token(self) -> str | None:
            # A bearer header wins (programmatic clients set it explicitly);
            # otherwise fall back to the session cookie the browser sends itself.
            if self._bearer():
                return self.headers["Authorization"][7:]
            return self._cookie_token()

        def _bearer(self) -> bool:
            return self.headers.get("Authorization", "").startswith("Bearer ")

        def _foreign_page(self) -> bool:
            """Was this sent by a page that is not ours?

            Asked of what a browser authenticates by itself: the cookie, and the
            login form. A bearer token is put there by whoever holds it, and no
            page elsewhere can (nmeshctl, the fleet relay and our own pages).

            ``Sec-Fetch-Site`` is the browser's own answer and no script can
            write it, so where it is present it decides — a proxy that rewrote
            `Host` does not matter to it. Browsers send it over TLS and to the
            loopback only; elsewhere the origin is compared with the host.

            What this does not stop is DNS rebinding: a name re-pointed at this
            console is same-origin with itself. It arrives with no cookie — that
            belongs to the real name — and so with nothing but a login form."""
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None:
                return site.strip().lower() != "same-origin"
            origin = self.headers.get("Origin")
            if origin is None:
                # Every browser says where a POST comes from. Whatever does not
                # may still log in (a script, with the password) but not lean
                # on a cookie.
                return self.path.split("?", 1)[0] != "/api/login"
            return not any(
                _same_origin(origin, host, console._use_tls)
                for host in (self.headers.get("Host"),
                             # A proxy's word for the host it was asked for. A
                             # page elsewhere cannot add a header of its own.
                             self.headers.get("X-Forwarded-Host")) if host)

        def _throttled(self, refusal) -> None:
            """Too many wrong passwords from there (429), or no room to check
            one just now (503) — two different things to be told."""
            locked = refusal.error == "locked"
            self._json(429 if locked else 503,
                       {"ok": False, "error": refusal.error,
                        "retry_after": refusal.retry_after},
                       [("Retry-After", str(refusal.retry_after))])

        def _source(self) -> str:
            return console_throttle.source_of(
                self.client_address[0],
                replayed=bool(self.headers.get(REPLAY_HEADER)))

        def _authed(self) -> bool:
            if not console._valid_token(self._session_token()):
                return False
            # A request carrying this console's session is a page open, and
            # that — not `/api/state` alone — is what "somebody is using this
            # node" means: the chat and fleet pages never ask for the node's
            # state, so waking on that one route left a console open on chat
            # looking like an empty room.
            #
            # Except a call a peer is replaying through the fleet's `manage`
            # right: that is a page on *their* machine, and waking this node
            # must not be something the network can do to it. The marker can
            # only ever ask for less, so nothing that can set it gains
            # anything by lying (`fleet_console.REPLAY_HEADER`).
            if not self.headers.get(REPLAY_HEADER):
                console._note_awake("console")
            return True

        # -- remote context ----------------------------------------------
        # The page sends `X-NMesh-Node: <id>` when the operator has switched
        # context. Everything else about the request is unchanged, so the whole
        # console works against another node without a second front-end — and a
        # page that forgets the header simply drives the local node, which is
        # the safe way round.

        def _remote_node(self) -> str | None:
            raw = (self.headers.get(_REMOTE_HEADER) or "").strip().lower()
            if not raw or raw == console._node.id.raw.hex():
                return None
            # A call replayed through the relay names a further node only when
            # the relay wrote the header itself, which it does under `full`
            # alone. Anything else carrying one is refused rather than obeyed
            # or ignored: obeyed, this node would be a jump host for a grant
            # that never said so; ignored, the call would run *here*.
            if self.headers.get(REPLAY_HEADER) and not self.headers.get(FULL_HEADER):
                return ""
            return raw if _is_node_hex(raw) else ""

        def _next_hop(self) -> str | None:
            """The node to reach *through* the one being driven, or ``None``.

            Asked of the operator's own console only — the far end reads the
            hop from what its relay wrote, never from this header."""
            raw = (self.headers.get(_THEN_HEADER) or "").strip().lower()
            if not raw or self.headers.get(REPLAY_HEADER):
                return None
            return raw if _is_node_hex(raw) else ""

        def _proxy_remote(self, node_hex: str, path: str,
                          body: bytes | None) -> None:
            """Relay this request to ``node_hex`` and answer with what it said."""
            fleet = console._fleet
            if fleet is None:
                self._json(409, {"error": "the fleet app is not running"})
                return
            then = self._next_hop()
            if then == "":
                self._json(400, {"error": "bad node id"})
                return
            # The same rule the far node applies, asked here of what *it*
            # granted us, so a page is told at once rather than after a mesh
            # round trip. The far node checks its own ledger whatever this says.
            granted = fleet.granted(node_hex)
            refusal = fleet_console_refusal(path, apps="apps" in granted,
                                            full="full" in granted)
            if not refusal and then and "full" not in granted:
                refusal = "reaching on through that node needs the full capability"
            if refusal:
                self._json(403, {"error": refusal})
                return
            status, ctype, payload = fleet.remote_call(
                self._session_token() or "", node_hex, self.command, path, body,
                then=then)
            self._send(status, str(ctype)[:128], payload)

        # -- the control channel -------------------------------------------
        #
        # One route for the whole management plane, and one decision in it:
        # which channel the frame goes down. Everything else — what the
        # operation is, what it may be given, whether a remote console may ask
        # for it at all — belongs to the plane, declared next to the module
        # that answers it (`Docs/Architecture/control-plane.md`).

        def _control_channel(self):
            """The channel this request is for, and the origin it speaks as."""
            remote = self._remote_node()
            if remote:
                then = self._next_hop()
                if then == "":
                    return control.RefusedChannel("bad_request", "bad node id")
                return console.remote_channel(self._session_token() or "",
                                              remote, then)
            if remote == "":
                # The header was there and was not a node id. Answering it here
                # as "this node" would run the frame on the **wrong machine** —
                # a restart, a configuration, an app removed — which is the one
                # mistake this whole channel exists to make impossible. The
                # older routes refuse it too (`_get`, `_post`); a frame gets the
                # refusal as a frame.
                return control.RefusedChannel("bad_request", "bad node id")
            # A call a peer is replaying through the fleet's `manage` right is a
            # page on *their* machine, so it reaches the plane as a remote
            # origin — which is what turns "what may the network ask of this
            # node?" into one declared reach per operation, in a list this node
            # keeps about itself (`fleet_console.REPLAY_HEADER`).
            #
            # `govern` is that same peer's second grant, and it is only ever
            # read *beside* the replay marker: alone it would be a header
            # anybody holding a console session could set, and this way both
            # markers can only ever ask for less than a page here already has.
            # Which is why nothing that can set either gains anything by lying.
            return console.local_channel(self._origin())

        def _origin(self) -> str:
            if not self.headers.get(REPLAY_HEADER):
                return control.Origin.LOCAL
            if self.headers.get(FULL_HEADER):
                return control.Origin.FULL
            govern = bool(self.headers.get(GOVERN_HEADER))
            if self.headers.get(APPS_HEADER):
                return (control.Origin.GOVERN_APPS if govern
                        else control.Origin.REMOTE_APPS)
            return control.Origin.GOVERN if govern else control.Origin.REMOTE

        def _handle_control(self, body) -> None:
            """One frame in, one frame out.

            **The status describes the console you asked; the frame describes
            the node you asked about.** So a refusal from a *managed* node comes
            back as a 200 carrying a refusal: that node's session expiring must
            not read to this page as its own session expiring, which is what an
            HTTP 401 means to every client we have — and what used to sign an
            operator out of their own console when a remote one dropped them."""
            channel = self._control_channel()
            answer = channel.send(body or b"")
            if channel.target:
                self._send(200, "application/json; charset=utf-8", answer)
                return
            reply = control.decode_reply(answer)
            self._send(200 if reply.ok
                       else _STATUS_BY_CODE.get(reply.code, 500),
                       "application/json; charset=utf-8", answer)

        def _from_plane(self, op: str, params=None) -> None:
            """Answer one of the older routes from the plane.

            The route stays because things call it — a page nobody has
            rewritten, a script, a `curl` in a runbook — but it is not a second
            implementation: it asks the plane exactly what a frame would and
            unwraps the answer into the shape that route always had."""
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            reply = self._control_channel().call(op, params or {})
            if reply.ok:
                self._json(200, reply.result)
                return
            # A refusal's structured half travels under the keys the module
            # chose, beside the sentence — which is the shape these routes
            # always had (`{"error": …, "rejected": […]}`).
            self._json(_STATUS_BY_CODE.get(reply.code, 500),
                       {"error": reply.error, **reply.detail})

        # -- routing --

        def do_GET(self) -> None:
            self._answering(self._get)

        def do_POST(self) -> None:
            self._answering(self._post)

        def _answering(self, handler) -> None:
            """Run a request handler, and **always answer**.

            An unhandled exception here does not become a 500 on its own: it
            unwinds through `handle_one_request`, which sends nothing and closes
            the socket. A page that asked sees a connection drop, not an error —
            so a skeleton stays on screen for ever and the bug reads as "it
            loads infinitely", which says nothing about where it is.

            That is exactly what happened: a value that was not JSON-serialisable
            reached `_json`, `json.dumps` raised, and the package page spun. The
            answer is a floor under every route rather than a `try` around the
            one that failed."""
            self._answered = False
            try:
                handler()
            except Exception as exc:                # noqa: BLE001 — answered
                if self._answered:
                    # Half an answer cannot be taken back; the end of the
                    # connection is what says that it is not whole.
                    self.close_connection = True
                    if not isinstance(exc, _CLIENT_LEFT):
                        faults.note(self._place(), exc)
                    return
                # Nothing of the exception's own text travels — it is our
                # internals, and this is answered before anybody has proved
                # anything on some routes. What it means does, and the rest is
                # in the log: an answer that says neither is a dead end.
                refusal = causes.refusal(exc, self._place())
                try:
                    self._json(_STATUS_BY_CODE.get(refusal.code, 500),
                               {"error": refusal.message, **refusal.detail})
                except Exception:                   # noqa: BLE001
                    self.close_connection = True

        def _failed(self, exc: BaseException) -> None:
            """A route that could not do what it was asked: 400 when it was the
            value, else what the failure means, with the status it deserves."""
            cause = causes.cause_of(exc)
            mistake = isinstance(exc, (ValueError, AppPackageError, ReleaseError))
            status = (400 if mistake else
                      503 if cause == "too_slow" else 500)
            if not mistake and isinstance(exc, control.ControlError):
                status = _STATUS_BY_CODE.get(exc.code, 500)
            told = {"ok": False, "error": causes.phrase(exc, self._place())}
            if cause != causes.UNEXPECTED or told["error"] == causes.explain(exc):
                told["cause"] = cause       # else the sentence says more than it
            self._json(status, told)

        def _place(self) -> str:
            """This route, for the log. Two steps of it: the rest is what the
            caller typed, and a place must not be a name of theirs."""
            steps = self.path.split("?", 1)[0].split("/")[1:4]
            return "console " + "/".join(
                step[:24] if step.isascii() and step.isprintable() else "?"
                for step in steps)

        def send_response(self, code, message=None) -> None:
            self._answered = True
            super().send_response(code, message)

        def _get(self) -> None:
            path = self.path.split("?", 1)[0]
            remote = self._remote_node()
            if remote is not None:
                if not self._authed():
                    self._json(401, {"error": "unauthorized"})
                    return
                if not remote:
                    self._json(400, {"error": "bad node id"})
                    return
                if path == "/api/events":
                    # A connection held open is not a thing the relay carries:
                    # it moves one bounded request and its answer. Saying so is
                    # what lets a page fall back to its cadence rather than
                    # waiting on a stream that will never speak.
                    self._json(409, {"error": "a change stream is local to the "
                                              "console serving it"})
                    return
                self._proxy_remote(remote, self.path, None)
                return
            if path == "/api/remote/targets":
                self._handle_remote_targets()
                return
            if path == "/api/invite/issuers":
                self._handle_invite_issuers()
                return
            if path == "/api/session":
                # The caller's own session: whether it outlives a restart and
                # until when, and the lasting ones this console holds. Labels
                # and dates only — never a token, never a hash.
                if not self._authed():
                    self._json(401, {"error": "unauthorized"})
                    return
                until = console._lasting.deadline(self._session_token())
                self._json(200, {"lasting": until is not None,
                                 "expires_at": int(until) if until else None,
                                 "sessions": console._lasting.overview(),
                                 "node": console._node.id.raw.hex()})
                return
            if path == "/api/events":
                self._stream_changes()
                return
            if path == "/i18n.js":
                self._send(200, "application/javascript; charset=utf-8",
                           console._i18n_script(
                               self.headers.get("Accept-Language")).encode("utf-8"),
                           [("Cache-Control", "no-store")])
                return
            if path in _STATIC:
                ctype, text = _STATIC[path]
                self._send(200, ctype, text.encode("utf-8"))
                return
            if console._chat is not None and path in _CHAT_STATIC:
                ctype, text = _CHAT_STATIC[path]
                self._send(200, ctype, text.encode("utf-8"))
                return
            if console._contacts is not None and path in _CONTACTS_STATIC:
                ctype, text = _CONTACTS_STATIC[path]
                self._send(200, ctype, text.encode("utf-8"))
                return
            if console._fleet is not None and path in _FLEET_STATIC:
                ctype, text = _FLEET_STATIC[path]
                self._send(200, ctype, text.encode("utf-8"))
                return
            if path.startswith("/api/contacts/"):
                self._handle_contacts_get(path)
                return
            if path.startswith("/api/fleet/"):
                self._handle_fleet_get(path)
                return
            if path in ("/api/nodes", "/api/store/catalog",
                        "/api/store/installed"):
                self._handle_list_get(path)
                return
            if path == "/api/state":
                self._from_plane("node.state")
                return
            if path == "/api/app-api":
                # What a page may offer. Authenticated like everything else:
                # the list of what an operator could do is itself worth
                # knowing, and this console does not answer strangers.
                self._from_plane("apps.catalogue")
                return
            if path == "/api/chat/messages":
                if console._chat is None:
                    self._json(404, {"error": "not found"})
                    return
                if not self._authed():
                    self._json(401, {"error": "unauthorized"})
                    return
                query = parse_qs(self.path.partition("?")[2])
                self._json(200, console._chat.snapshot(
                    _int_param(query, "since", 0),
                    have=(query.get("have") or [""])[0],
                    proto=console_feed.clean_proto((query.get("proto") or [0])[0])))
                return
            if path == "/api/chat/file":
                if console._chat is None or not self._authed():
                    self._json(404 if console._chat is None else 401, {"error": "no"})
                    return
                mid = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").get("mid", [""])[0]
                got = console._chat.get_file(mid)
                if got is None:
                    self._json(404, {"error": "not found"})
                    return
                name, data = got
                self._send_binary(data, name)
                return
            if path == "/api/chat/avatar":
                if console._chat is None or not self._authed():
                    self._json(404 if console._chat is None else 401, {"error": "no"})
                    return
                aid = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").get("id", ["self"])[0]
                data = console._chat.get_avatar(aid)
                if not data:
                    self._json(404, {"error": "not found"})
                    return
                self._send_binary(data, "avatar")
                return
            if path == "/api/update/check":
                self._from_plane("releases.check")
                return
            if path == "/api/releases":
                self._from_plane("releases.overview")
                return
            if path == "/api/pseudo":
                # `q` searches; without it, this is "what am I called?". And
                # `wide` is a different question rather than a louder one — it
                # asks the directory, which costs a Kademlia round, so it is a
                # named operation with its own ceiling (`pseudo.lookup`).
                query = self._query("q")
                if query is None:
                    self._from_plane("pseudo.get")
                elif self._query("wide") == "1":
                    self._from_plane("pseudo.lookup", {"query": query})
                else:
                    self._from_plane("pseudo.search", {"query": query})
                return
            if path == "/api/config":
                self._from_plane("config.get")
                return
            if path == "/api/transports":
                self._from_plane("transports.options")
                return
            if path == "/api/trace":
                self._from_plane("trace.status",
                                 {"events": self._query("events") == "1"})
                return
            if path == "/api/trace/export":
                self._handle_trace_export()
                return
            if path == "/api/rootcert":
                self._from_plane("node.rootcert")
                return
            if path == "/api/store":
                self._from_plane("store.overview")
                return
            if path == "/api/keys":
                self._from_plane("keys.overview")
                return
            if path == "/api/packages":
                self._handle_packages_get()
                return
            if path.startswith("/api/packages/"):
                self._handle_package_get(path[len("/api/packages/"):])
                return
            self._json(404, {"error": "not found"})

        # -- the package directory ----------------------------------------
        #
        # There is no catalogue to list, which is the point: an unlisted
        # directory is one nobody can flood with entries nobody asked for. You
        # ask it a question — this name, or this node — and it answers.

        def _handle_packages_get(self) -> None:
            """Ask the directory: by name, or about one node.

            `wide` is a different question rather than a louder one — it costs a
            Kademlia round plus a query to every target — so it is its own
            operation with its own ceiling, and a keystroke never triggers it.
            """
            node = self._query("node")
            query = self._query("q")
            if self._query("wide") == "1":
                self._from_plane("packages.lookup",
                                 {"query": query or "", "node": node or ""})
            elif node is not None:
                self._from_plane("packages.held", {"node": node})
            elif query:
                self._from_plane("packages.search", {"query": query})
            else:
                self._json(400, {"error": "q or node required"})

        def _fetch(self, coro):
            """An app or a package, whole, from the mesh. ``_NOT_FETCHED`` once
            the reason has been answered.

            Each one is held in memory until it is sent, so there are few at a
            time; one nobody waits for any more is stopped."""
            if not console._fetches.acquire(blocking=False):
                coro.close()
                self._json(503, {"error": "other downloads are under way — "
                                          "try again when they are done"})
                return _NOT_FETCHED
            try:
                return console._call(coro, timeout=_APP_CALL_TIMEOUT,
                                     reading=True)
            except Exception as exc:                # noqa: BLE001 — answered
                self._failed(exc)
                return _NOT_FETCHED
            finally:
                console._fetches.release()

        def _handle_package_get(self, rest: str) -> None:
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            record_id, _, action = rest.partition("/")
            if action not in ("", "download"):
                self._json(404, {"error": "not found"})
                return
            if action == "download":
                # The bytes an operator wants to open by hand before trusting
                # anything: every one of them checked against a hash the author
                # signed, and served as an opaque download (nosniff) rather than
                # anything a browser might decide to render.
                fetched = self._fetch(console._node.fetch_package(record_id))
                if fetched is _NOT_FETCHED:
                    return
                if fetched is None:
                    self._json(404, {"error": "not found"})
                    return
                _entry, blob, name = fetched
                self._send_file(blob, name)
                return
            self._from_plane(
                "packages.describe" if self._query("fetch") == "1"
                else "packages.entry", {"record": record_id})

        def _handle_list_get(self, path: str) -> None:
            """The older paged lists, in their query-string spelling.

            The parsing is this door's — a query string is HTTP's idea, not the
            plane's — and everything after it belongs to the operation that
            answers: the sort, the filter, the page and the bounds
            (`src/control/listing.py`)."""
            try:
                scope, query, limit, offset = _parse_list_query(
                    self.path, nodes=path == "/api/nodes")
            except ValueError:
                self._json(400, {"error": "invalid query"})
                return
            params = {"query": query, "limit": limit, "offset": offset}
            if path == "/api/nodes":
                self._from_plane("node.list", {"scope": scope, **params})
            else:
                self._from_plane("store.list", {
                    "scope": "catalog" if path.endswith("/catalog")
                    else "installed", **params})

        def do_HEAD(self) -> None:
            self.do_GET()

        def _post(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/api/app/publish", "/api/store/publish"):
                cap = _MAX_APP_BODY
            elif path in ("/api/chat/file", "/api/chat/profile"):
                cap = _MAX_CHAT_UPLOAD
            elif path == "/api/contacts/import":
                cap = _MAX_CONTACTS_IMPORT
            elif path == "/api/fleet/upload":
                cap = _MAX_FILE_UPLOAD
            elif path == "/api/fleet/keys":
                cap = _MAX_KEY_UPLOAD
            else:
                cap = _MAX_BODY
            remote = self._remote_node()
            if (not self._bearer() and self._foreign_page()
                    and (path == "/api/login" or self._cookie_token())):
                self._refuse(403, {"error": "this request did not come from "
                                            "this console's own page"})
                return
            # The session is checked before a large body is read into memory.
            # The upload caps are generous — 64 MiB for a chat file — and the
            # server is threaded with no ceiling on connections, so reading
            # first meant any stranger who could reach the port could hold that
            # much per request. /api/login is the one route that must read its
            # (small) body before it can possibly be authorised.
            if path != "/api/login" or remote is not None:
                if not self._authed():
                    self._refuse(401, {"error": "unauthorized"})
                    return
            elif cap > _MAX_BODY:
                cap = _MAX_BODY
            body = self._read_body(cap)
            if body is None:
                return
            if path == "/api/login" and remote is None:
                self._handle_login(body)
                return
            if path == CONTROL_PATH:
                # Before the relay below, deliberately: a control frame is not
                # proxied *by path* like the older routes — the channel itself
                # decides whether it answers here or travels, which is what
                # makes remote management one decision instead of a denylist of
                # prefixes.
                self._handle_control(body)
                return
            if remote is not None:
                if not remote:
                    self._json(400, {"error": "bad node id"})
                    return
                self._proxy_remote(remote, self.path, body)
                return
            if path in _GOVERN_ROUTES and not control.reaches(
                    self._origin(), {"reach": "govern"}):
                self._json(403, {"error": "this needs the govern capability "
                                          "on that node"})
                return
            if path.startswith("/api/remote/"):
                self._handle_remote_post(path, _parse_json(body))
                return
            if path == "/api/logout":
                tok = self._session_token()
                if tok:
                    console._revoke_token(tok)
                    # A local session ending takes every remote console it held
                    # with it: nothing survives the sign-out that opened it.
                    if console._fleet is not None:
                        console._fleet.remote_drop_session(tok)
                self._json(200, {"ok": True},
                           extra_headers=[_clear_cookie_header(
                               console.cookie_name, console._use_tls)])
                return
            if path == "/api/invite":
                self._from_plane("join.invite")
                return
            if path == "/api/trust":
                data = _parse_json(body) or {}
                self._from_plane("trust.add", {"cert": data.get("cert_hex", "")})
                return
            if path.startswith("/api/trust/"):
                data = _parse_json(body) or {}
                # One name per route, and the plane spells the middle one with
                # an underscore like every other operation.
                action = path.rsplit("/", 1)[1].replace("-", "_")
                params = {"node": data.get("node", "")}
                if action == "revoke":
                    params["reason"] = _number(data.get("reason"))
                if action == "witness":
                    params["remove"] = bool(data.get("remove"))
                self._from_plane("trust." + action, params)
                return
            if path == "/api/ticket":
                data = _parse_json(body) or {}
                self._from_plane("join.ticket", {"ttl": _number(data.get("ttl"))})
                return
            if path == "/api/join":
                data = _parse_json(body) or {}
                # A ticket is the same join, with the address and the code
                # travelling together; the operation decodes it.
                self._from_plane("join.network", {
                    "uri": data.get("uri") or "",
                    "code": data.get("code") or "",
                    "ticket": data.get("ticket") or ""})
                return
            if path == "/api/reachability/probe":
                self._from_plane("network.probe")
                return
            if path == "/api/ping":
                self._from_plane("node.ping")
                return
            if path == "/api/ping/node":
                # These routes name the node `id`; the plane calls it what it
                # is everywhere else. One translation, at the door.
                self._from_plane("node.ping_node",
                                 {"node": (_parse_json(body) or {}).get("id", "")})
                return
            if path == "/api/nodes/forget":
                self._from_plane("node.forget",
                                 {"node": (_parse_json(body) or {}).get("id", "")})
                return
            if path == "/api/peers/retry":
                data = _parse_json(body) or {}
                self._from_plane("node.retry", {"node": data.get("id", ""),
                                                "uri": data.get("uri", "")})
                return
            if path == "/api/addressing/balance":
                data = _parse_json(body) or {}
                self._from_plane("network.balance",
                                 {"value": data.get("value")})
                return
            if path == "/api/addressing/dynamic":
                data = _parse_json(body) or {}
                self._from_plane("network.dynamic",
                                 {"enabled": data.get("enabled")})
                return
            if path == "/api/mlo":
                # Two settings and two shapes on purpose: "always on" is a
                # yes/no an operator flips, the other two are numbers a bundle
                # is judged on. Which *media* may be bundled is not here at all
                # — that is the transport's own `mlo` option, because only the
                # medium knows what a probe ten times a second costs on it.
                data = _parse_json(body)
                if not isinstance(data, dict):
                    self._json(400, {"error": "object required"})
                    return
                self._from_plane("network.mlo", {
                    name: data[name] for name in
                    ("always", "skew_ms", "drop_percent", "keepalive_fast_min",
                     "keepalive_fast_max", "keepalive_slow_min",
                     "keepalive_slow_max") if name in data})
                return
            if path == "/api/lan/discovery":
                data = _parse_json(body) or {}
                self._from_plane("network.discovery",
                                 {"enabled": data.get("enabled")})
                return
            if path == "/api/relay/invite":
                try:
                    block = console._call(_wrap(console._node.console_relay_invite))
                    self._json(200, {"block": block})
                except Exception as exc:            # noqa: BLE001 — answered
                    self._failed(exc)
                return
            if path == "/api/relay/join":
                data = _parse_json(body)
                block = (data or {}).get("block", "")
                try:
                    result = console._call(
                        _wrap(console._node.console_relay_join, block))
                    self._json(200, {"ok": True, **result})
                except Exception as exc:            # noqa: BLE001 — answered
                    self._failed(exc)
                return
            if path == "/api/connect/request":
                try:
                    block = console._call(_wrap(console._node.console_connect_request))
                    self._json(200, {"block": block})
                except Exception as exc:            # noqa: BLE001 — answered
                    self._failed(exc)
                return
            if path == "/api/connect/accept":
                data = _parse_json(body)
                block = (data or {}).get("block", "")
                try:
                    reply = console._call(
                        _wrap(console._node.console_connect_accept, block))
                    self._json(200, {"ok": True, "block": reply})
                except Exception as exc:            # noqa: BLE001 — answered
                    self._failed(exc)
                return
            if path == "/api/connect/complete":
                data = _parse_json(body)
                block = (data or {}).get("block", "")
                try:
                    result = console._call(
                        _wrap(console._node.console_connect_complete, block))
                    self._json(200, {"ok": True, **result})
                except Exception as exc:            # noqa: BLE001 — answered
                    self._failed(exc)
                return
            if path == "/api/invite/block":
                self._from_plane("join.block")
                return
            if path == "/api/join/block":
                data = _parse_json(body) or {}
                self._from_plane("join.use_block",
                                 # A block is long enough to come wrapped.
                                 {"block": "".join(
                                     str(data.get("block") or "").split())})
                return
            if path == "/api/punch":
                data = _parse_json(body) or {}
                self._from_plane("network.punch",
                                 {"enabled": data.get("enabled")})
                return
            if path == "/api/punch/keepalive":
                data = _parse_json(body) or {}
                self._from_plane("network.punch_keepalive",
                                 {"enabled": data.get("enabled")})
                return
            if path == "/api/punch/open":
                data = _parse_json(body) or {}
                host, port = data.get("host"), data.get("port")
                # "ip:port" in a single field is accepted here, where the form
                # that offers it lives — the operation takes the two it needs.
                if port is None and isinstance(data.get("endpoint"), str):
                    from .ip_utils import split_host_port
                    pair = split_host_port(data["endpoint"].strip())
                    if pair is not None:
                        host, port = pair[0], _number(pair[1])
                self._from_plane("network.punch_open",
                                 {"host": host if host is not None else "",
                                  "port": port if port is not None else 0})
                return
            if path == "/api/udp":
                data = _parse_json(body) or {}
                params = {"action": data.get("action") or ""}
                if data.get("port") is not None:
                    params["port"] = data["port"]
                self._from_plane("network.udp", params)
                return
            if path == "/api/listen":
                data = _parse_json(body) or {}
                self._from_plane("network.listen", {"uri": data.get("uri", "")})
                return
            if path == "/api/unlisten":
                data = _parse_json(body) or {}
                self._from_plane("network.unlisten", {"uri": data.get("uri", "")})
                return
            if path == "/api/net/recheck":
                self._from_plane("network.recheck")
                return
            if path == "/api/app-call":
                data = _parse_json(body) or {}
                self._from_plane("apps.call", {"app": data.get("app") or "",
                                               "op": data.get("op") or "",
                                               "args": data.get("args") or {}})
                return
            if path.startswith("/api/chat/"):
                if console._chat is None:
                    self._json(404, {"error": "not found"})
                    return
                self._handle_chat_post(path, _parse_json(body))
                return
            if path.startswith("/api/contacts/"):
                if console._contacts is None:
                    self._json(404, {"error": "not found"})
                    return
                status, doc = console._contacts.handle(
                    path[len("/api/contacts/"):], _parse_json(body) or {})
                self._json(status, doc)
                return
            if path.startswith("/api/fleet/"):
                if console._fleet is None:
                    self._fleet_json(404, {"error": "the fleet app is not running"})
                    return
                self._handle_fleet_post(path, _parse_json(body))
                return
            if path.startswith("/api/apps/"):
                data = _parse_json(body) or {}
                # ``id`` is the registry key; ``name`` is accepted as the older
                # spelling so a caller written against either keeps working.
                app = data.get("id") or data.get("name") or ""
                action = path.rsplit("/", 1)[1]
                if action == "grant":
                    self._from_plane("apps.grant",
                                     {"app": app,
                                      "capability": data.get("capability") or "",
                                      "granted": data.get("granted") is True})
                    return
                self._from_plane("apps.set", {"app": app, "action": action})
                return
            if path == "/api/update/apply":
                data = _parse_json(body) or {}
                self._from_plane("releases.apply",
                                 {"version": data.get("version") or "",
                                  "confirm": data.get("confirm") is True})
                return
            if path == "/api/restart":
                data = _parse_json(body) or {}
                self._from_plane("node.restart",
                                 {"confirm": data.get("confirm") is True})
                return
            if path.startswith("/api/releases/"):
                self._handle_release_post(path, _parse_json(body))
                return

            if path.startswith("/api/packages/"):
                self._handle_package_post(path, _parse_json(body))
                return
            if path.startswith("/api/keys/"):
                self._handle_key_post(path, _parse_json(body))
                return
            if path == "/api/pseudo":
                data = _parse_json(body) or {}
                self._from_plane("pseudo.save", {"pseudo": data.get("pseudo", "")})
                return
            if path == "/api/config":
                data = _parse_json(body) or {}
                self._from_plane("config.save",
                                 {"settings": data.get("settings") or {},
                                  "revision": data.get("revision") or ""})
                return
            if path == "/api/transports":
                data = _parse_json(body) or {}
                self._from_plane("transports.save",
                                 {"scheme": data.get("scheme") or "",
                                  "values": data.get("values") or {}})
                return
            if path == "/api/trace":
                data = _parse_json(body) or {}
                self._from_plane("trace.set", {
                    "action": data.get("action") or "",
                    "seconds": _number(data.get("seconds")),
                    "events": _number(data.get("events"))})
                return
            if path == "/api/password":
                self._handle_password(_parse_json(body))
                return
            if path == "/api/app/publish":
                self._handle_app_publish(body)
                return
            if path == "/api/app/fetch":
                self._handle_app_fetch(body)
                return
            if path == "/api/store/publish":
                self._handle_store_publish(body)
                return
            if path in ("/api/store/install", "/api/store/uninstall",
                        "/api/store/update"):
                data = _parse_json(body) or {}
                self._from_plane("store." + path.rsplit("/", 1)[1],
                                 {"app": data.get("app_id") or ""})
                return
            self._json(404, {"error": "not found"})

        def _handle_password(self, data) -> None:
            """Change the console password.

            A valid session is not enough: the **current password** must be in
            the request. A stolen session token must not be able to lock the
            owner out of their own node — that turns a session theft into a
            permanent takeover.

            A wrong current password counts like a failed login from the same
            address (`console_throttle`), so this endpoint cannot be used to guess it faster."""
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            data = data or {}
            current = data.get("current")
            new = data.get("new")
            source = self._source()
            try:
                console._throttle.begin(source)
            except console_throttle.Refused as exc:
                self._throttled(exc)
                return
            ok, refused = False, None
            try:
                ok = (isinstance(current, str)
                      and console._check_password(current))
                if ok:
                    console.set_password(new)
                else:
                    refused = 403, "the current password is wrong"
            except console_auth.CredentialError as exc:
                refused = 400, causes.phrase(exc, "the console password")
            except OSError as exc:
                # The old password still works: set_password swaps the stored
                # hash only after the file is written.
                refused = 500, (
                    "could not save the new password, the old one still works: "
                    + causes.phrase(exc, "saving the console password"))
            finally:
                # Held until here because writing the new one is a scrypt too.
                console._throttle.end(source, ok)
            if refused:
                self._json(refused[0], {"error": refused[1]})
                return
            revoked = console._revoke_all_tokens_except(self._session_token())
            self._json(200, {"changed": True, "sessions_revoked": revoked})

        def _handle_trace_export(self) -> None:
            """The trace as a file.

            The one migrated route that is not a plain unwrap: the *answer* is
            the same document the plane returns, but it is served as an opaque
            download rather than as JSON a page reads — a trace is routing
            metadata and has no business being rendered inline by the browser."""
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            reply = self._control_channel().call("trace.export")
            if not reply.ok:
                self._json(_STATUS_BY_CODE.get(reply.code, 500),
                           {"error": reply.error})
                return
            self._send_file(
                json.dumps(reply.result, indent=1).encode("utf-8"),
                "nmesh-trace.json")

        def _handle_key_post(self, path: str, data) -> None:
            """Making, offering, accepting and forgetting a publisher key.

            One translation per route. The rule the operations carry is the one
            these had to repeat: a passphrase is typed at the machine that will
            hold the key, so none of this is reachable from a console managing
            this node — only the overview is
            (`src/control/modules/keys.py`)."""
            data = data if isinstance(data, dict) else {}
            action = path.rsplit("/", 1)[1]
            label = data.get("label")
            label = label if isinstance(label, str) else ""

            def secret(name):
                """A passphrase passed through exactly as typed, or not at all:
                the field is never trimmed, and a `null` is not an empty one."""
                value = data.get(name)
                return {name: value} if isinstance(value, str) else {}

            if action == "create":
                self._from_plane("keys.create",
                                 {"label": label, **secret("passphrase")})
            elif action == "import":
                self._from_plane("keys.adopt",
                                 {"path": data.get("path") or "",
                                  "label": label, **secret("passphrase")})
            elif action == "offer":
                self._from_plane("keys.offer", {
                    "node": data.get("node") or "",
                    "key": data.get("key_id") or "",
                    "confirm": data.get("confirm") is True,
                    "label": label, **secret("passphrase")})
            elif action == "accept":
                self._from_plane("keys.accept", {
                    "offer": data.get("offer_id") or "",
                    "confirm": data.get("confirm") is True,
                    **secret("passphrase")})
            elif action == "refuse":
                self._from_plane("keys.refuse",
                                 {"offer": data.get("offer_id") or ""})
            elif action == "forget":
                self._from_plane("keys.forget",
                                 {"key": data.get("key_id") or "",
                                  "confirm": data.get("confirm") is True})
            else:
                self._json(404, {"error": "not found"})

        def _handle_package_post(self, path: str, data) -> None:
            """Installing, pinning and subscribing from a package record.

            One translation per route. What the operations own — and what this
            used to spell out three times — is that the publisher key comes from
            *inside the record*, checked against the signature it made, so
            pinning is a confirmation of a record rather than a hex string
            copied from a channel nobody could vouch for."""
            data = data if isinstance(data, dict) else {}
            record = data.get("id")
            record = record if isinstance(record, str) else ""
            action = path.rsplit("/", 1)[1]
            if action == "install":
                self._from_plane("packages.install",
                                 {"record": record,
                                  "confirm": data.get("confirm") is True})
            elif action == "trust":
                self._from_plane("packages.trust", {
                    "record": record, "confirm": data.get("confirm") is True,
                    "auto": data.get("auto") is True,
                    "endorsed": data.get("endorsed") is True})
            elif action == "subscribe":
                quorum = data.get("quorum")
                self._from_plane("packages.subscribe", {
                    "record": record,
                    "on": data.get("on") is not False,
                    "auto": data.get("auto") is True,
                    "quorum": quorum if isinstance(quorum, int)
                    and not isinstance(quorum, bool) else 1})
            else:
                self._json(404, {"error": "not found"})

        def _handle_release_post(self, path: str, data) -> None:
            """Publishing, pinning and installing mesh-native releases.

            One translation per route and nothing else: these carried their own
            validation, their own error mapping and their own idea of what a
            publisher id is. The operations own all three now
            (`src/control/modules/releases.py`); what is left here is the older
            spelling of each argument."""
            data = data if isinstance(data, dict) else {}
            action = path.rsplit("/", 1)[1]
            if action == "publish":
                params = {"notes": data.get("notes") or "",
                          "key_id": data.get("key_id") or ""}
                # Absent rather than null: naming a field is saying you meant
                # to set it, so `{"passphrase": null}` is a value the field
                # cannot take — while *not* sending one is "there is no
                # passphrase", which is what an unlocked key means.
                if data.get("passphrase") is not None:
                    params["passphrase"] = data["passphrase"]
                self._from_plane("releases.publish", params)
            elif action == "install":
                self._from_plane("releases.install", {
                    "release": data.get("release") or "",
                    "confirm": data.get("confirm") is True})
            elif action == "trust":
                self._from_plane("releases.trust", {
                    "key": str(data.get("key") or "").strip(),
                    "name": data.get("name") or "",
                    "auto": data.get("auto") is True,
                    "endorsed": data.get("endorsed") is True})
            elif action == "untrust":
                self._from_plane("releases.untrust",
                                 {"publisher": data.get("publisher_id") or ""})
            elif action == "auto":
                self._from_plane("releases.auto", {
                    "publisher": data.get("publisher_id") or "",
                    "auto": data.get("auto") is True})
            elif action == "endorse":
                self._from_plane("releases.endorse", {
                    "publisher": data.get("publisher_id") or "",
                    "endorsed": data.get("endorsed") is True})
            else:
                self._json(404, {"error": "not found"})

        # -- fleet (remote management) ------------------------------------
        #
        # Every route below is behind the same session as the rest of the
        # console. The node-side capability checks still apply on the far end:
        # this console can only ask, never grant itself anything.

        def _handle_fleet_get(self, path: str) -> None:
            if console._fleet is None:
                self._json(404, {"error": "not found"})
                return
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            query = parse_qs(self.path.partition("?")[2])
            if path == "/api/fleet/state":
                # `proto` and `have` are the page saying which shape it speaks
                # and what it already holds. A page that says neither gets the
                # flat snapshot it has always got — see `src/console_feed.py`.
                self._json(200, console._fleet.snapshot(
                    _int_param(query, "since", 0),
                    have=(query.get("have") or [""])[0],
                    proto=console_feed.clean_proto((query.get("proto") or [0])[0])))
                return
            if path == "/api/fleet/shell":
                self._handle_shell_read(query)
                return
            if path in ("/api/fleet/files", "/api/fleet/file"):
                self._handle_files_get(path, query)
                return
            if path == "/api/fleet/keys":
                # Paths and comments of local SSH keys — never key material.
                self._json(200, {"keys": console._fleet.local_keys()})
                return
            if path == "/api/fleet/logs":
                # What this console has collected from the machines it manages.
                # A read of our own rings: it never asks the network, so a page
                # scrolling a log cannot become traffic towards forty nodes.
                node = (query.get("node") or [""])[0]
                if node:
                    # Reading a node's log *is* what "somebody is looking at
                    # it" means, and the `active` policy is what reads it.
                    console._fleet.logs_watching(node)
                self._json(200, console._fleet.logs(
                    node,
                    level=(query.get("level") or [""])[0],
                    source=(query.get("source") or [""])[0],
                    topic=(query.get("topic") or [""])[0],
                    contains=(query.get("contains") or [""])[0],
                    since_time=_int_param(query, "since_time", 0),
                    until_time=_int_param(query, "until_time", 0),
                    limit=_int_param(query, "limit", 0)))
                return
            self._json(404, {"error": "not found"})

        def _handle_shell_read(self, query: dict) -> None:
            """Terminal bytes, optionally *held* until there are some.

            `wait=1` parks the request instead of answering "nothing yet", so a
            keystroke costs one round trip rather than one round trip plus half
            a polling interval. The hold is bounded twice: in time, and in how
            many can be parked at once — each one is a thread of this server."""
            sid = (query.get("sid") or [""])[0]
            node = (query.get("node") or [""])[0]
            rid = (query.get("rid") or [""])[0][:64]
            offset = _int_param(query, "offset", 0)
            wanted = (query.get("wait") or [""])[0] in ("1", "true", "yes")
            token = self._session_token()
            parked = wanted and console._hold_shell(token)
            hold = parked
            try:
                # A page that has just asked for a shell knows the node, not the
                # session: the open answers asynchronously. Naming the node is
                # how a terminal draws itself without reading the whole ledger.
                if not sid and rid:
                    # The shell *this* request opened, or the reason it will
                    # not open — a refusal is an answer, not a wait.
                    sid, failure = console._fleet.wait_shell_rid(
                        rid, _SHELL_HOLD if hold else 0.0)
                    if failure:
                        self._json(409, {"error": failure[:200], "failed": True})
                        return
                    if not sid:
                        self._json(404, {"error": "no session"})
                        return
                    hold = False
                elif not sid and node:
                    sid = (console._fleet.wait_shell_open(node, _SHELL_HOLD) if hold
                           else console._fleet.newest_shell(node))
                    if not sid:
                        self._json(404, {"error": "no session"})
                        return
                    # One hold per request. Waiting for the session *and* then
                    # for its first byte would be twice the ceiling, and a
                    # terminal driven through another node's console answers
                    # under one that is shorter than that.
                    hold = False
                data = (console._fleet.wait_shell(sid, offset, _SHELL_HOLD) if hold
                        else console._fleet.shell_data(sid, offset))
            finally:
                if parked:
                    console._release_shell(token)
            self._json(200 if data else 404, data or {"error": "no session"})

        def _handle_files_get(self, path: str, query: dict) -> None:
            """Browsing and downloading, under the ``shell`` right.

            Two routes and one reason for the split: a listing is JSON a page
            redraws, a file is bytes a browser saves. Serving both from one
            route would mean guessing which one the caller wanted."""
            node = (query.get("node") or [""])[0]
            if not _is_node_hex(node):
                self._json(400, {"error": "bad node id"})
                return
            target = (query.get("path") or [""])[0]
            try:
                if path == "/api/fleet/files":
                    self._json(200, console._fleet.files_list(node, target))
                    return
                name, data = console._fleet.files_download(node, target)
            except FleetFileError as exc:
                self._json(502, {"error": causes.phrase(exc, self._place())})
                return
            except TimeoutError:
                self._json(504, {"error": "that node did not answer in time"})
                return
            # Named on the way out, and only ever as an attachment: a file from
            # somebody else's machine is not something this page should render.
            self._send_file(data, name)

        # -- remote consoles ---------------------------------------------

        # -- the change stream ---------------------------------------------
        #
        # The console used to ask "has anything changed?" on a timer. At two
        # seconds a link that came up was invisible for two seconds; at a tenth
        # of a second it was two hundred questions a minute answered "no". This
        # inverts it: the node says when something moved and the page reads only
        # then, so a link appears the moment it does.
        #
        # Only *that* something moved is sent — never what it is. The page reads
        # the state it already knows how to read; a second description of a node
        # travelling down a second channel is two things to keep in step.
        #
        # This one is local by construction. It is a connection held open, and
        # the fleet console relay is a bounded request and its answer, not a
        # stream; a page driving another node keeps its cadence instead, and
        # says so.

        def _stream_changes(self) -> None:
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            stream = console._open_stream(self._session_token())
            if stream is None:
                self._json(503, {"error": "too many open streams"})
                return
            try:
                self._run_stream(stream)
            finally:
                console._close_stream(stream)

        def _run_stream(self, stream: _Stream) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            # No length, so the body ends when the connection does. Announcing
            # that here is what makes it legal under HTTP/1.1 — and it is what
            # tells this handler not to try to read a second request off a
            # socket that is going to stay busy for hours.
            self.send_header("Connection", "close")
            for key, value in SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            # Where the page was when it lost the connection. The browser
            # reconnects on its own and sends back the last id it saw; without
            # honouring it, everything that moved in between is simply missed —
            # and a page that missed a change is a page showing yesterday.
            seq = self._resume_from(console._changes.seq)
            try:
                # Says the stream is live before anything has moved, so a page
                # can stop its timer on evidence rather than on hope. It also
                # names the build answering, so a page whose assets were
                # replaced under it can reload instead of asking questions this
                # node no longer recognises.
                self._ask_again_in(_STREAM_RETRY)
                self._emit("ready", {"at": time.time(), "seq": seq,
                                     "build": __version__,
                                     "proto": console_feed.PROTO})
                while console._server is not None:
                    topics, seq = console._changes.since(
                        seq, _STREAM_PING, lambda: stream.given_up)
                    if stream.given_up:
                        self._ask_again_in(_STREAM_TURN)
                        return
                    if not topics:
                        if console._changes.closed:
                            return
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    self._emit("change", {"topics": topics, "at": time.time()},
                               event_id=seq)
                    # Hold the frame open rather than answering each event: the
                    # next pass picks up everything that piled up meanwhile, in
                    # one message. Ten a second, whatever the mesh is doing.
                    time.sleep(_STREAM_FRAME)
            except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
                return          # the page went away; nothing to report

        def _ask_again_in(self, seconds: float) -> None:
            """How long the browser waits before it opens this stream again."""
            self.wfile.write(b"retry: %d\n\n" % int(seconds * 1000))
            self.wfile.flush()

        def _emit(self, name: str, document: dict, event_id=None) -> None:
            head = "" if event_id is None else f"id: {int(event_id)}\n"
            self.wfile.write(
                f"{head}event: {name}\ndata: {json.dumps(document)}\n\n"
                .encode("utf-8"))
            self.wfile.flush()

        def _resume_from(self, now: int) -> int:
            """Where a reconnecting page left off, from `Last-Event-ID`.

            An id we are past is fine, and is the point — the next pass answers
            with everything that moved since. An id *ahead* of us comes from
            another run of this console: the node restarted (an update ends in
            exactly that), so everything this run has noted is news to that
            page, and it is answered from the start. Clamping it to `now`
            instead answered "nothing moved" about a node that had just rebuilt
            every link it has."""
            raw = self.headers.get("Last-Event-ID")
            if not raw:
                return now
            try:
                asked = int(str(raw)[:20])
            except ValueError:
                return now
            return 0 if asked > now else max(0, asked)

        def _handle_remote_targets(self) -> None:
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            fleet = console._fleet
            self._json(200, {
                "me": console._node.id.raw.hex(),
                "available": fleet is not None,
                # A session over there belongs to the sign-in that opened it.
                "targets": fleet.remote_targets(self._session_token() or "")
                if fleet is not None else [],
            })

        def _handle_invite_issuers(self) -> None:
            """Who, besides this node, can let somebody into a mesh.

            The `invite` capability exists because the node that will *honour* a
            code is the node that mints it. Offering the choice here is what
            makes the capability usable from the page where somebody is actually
            inviting a machine, rather than only from the fleet page."""
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            fleet = console._fleet
            self._json(200, {
                "available": fleet is not None,
                "issuers": fleet.invite_issuers() if fleet is not None else [],
            })

        def _handle_remote_post(self, path: str, data) -> None:
            fleet = console._fleet
            if fleet is None:
                self._json(409, {"error": "the fleet app is not running"})
                return
            data = data or {}
            node = str(data.get("node") or "")
            session = self._session_token() or ""
            action = path.rsplit("/", 1)[1]
            if not _is_node_hex(node):
                self._json(400, {"error": "bad node id"})
                return
            if action == "connect":
                password = data.get("password")
                if password is not None and not isinstance(password, str):
                    self._json(400, {"error": "the password must be text"})
                    return
                # No password is a request, not an omission: the bridge checks
                # that the node actually granted `passwordless` and refuses
                # otherwise, so an empty field cannot become a way in.
                ok, detail = fleet.remote_connect(session, node, password or None)
                self._json(200 if ok else 403, {"ok": ok, "error": detail})
                return
            if action == "disconnect":
                self._json(200, {"ok": fleet.remote_disconnect(session, node)})
                return
            self._json(404, {"error": "not found"})

        def _fleet_json(self, status: int, doc: dict, refused: str = "") -> None:
            """Answer one fleet action, always saying whether it happened.

            One shape for every route: ``ok``, and beside a false one a sentence
            in ``error``. A page that had to know which routes answer with a
            status, which with a flag and which with neither announced success
            on the ones it had wrong."""
            error = doc.get("error")
            ok = status < 400 and not error and doc.get("ok") is not False
            answer = dict(doc, ok=ok)
            if not ok:
                answer["error"] = (str(error) if error else refused
                                   or "that request was refused")[:200]
            self._json(status, answer)

        def _fleet_refused(self, status: int, exc) -> None:
            """What a refusal says to a person, and its ``code`` to the page."""
            answer = {"error": causes.phrase(exc, self._place())}
            if exc.code:
                answer["code"] = exc.code
            self._fleet_json(status, answer)

        def _handle_fleet_post(self, path: str, data) -> None:
            fleet = console._fleet
            data = data or {}
            node = data.get("node") or data.get("id") or ""
            action = path.rsplit("/", 1)[1]
            if not isinstance(node, str):
                self._fleet_json(400, {"error": "bad node id"})
                return
            try:
                if action == "enrol":
                    ok = fleet.enrol(node, data.get("caps"), data.get("label", ""))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "nothing was asked: choose at least "
                                     "one right, and give a whole node id")
                elif action == "approve":
                    ok = fleet.approve(node, data.get("caps"))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "nothing was granted: choose at least "
                                     "one right among those that were asked "
                                     "for")
                elif action == "deny":
                    ok = fleet.deny(node, data.get("reason", ""))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "no request from that node is waiting")
                elif action == "revoke":
                    ok = fleet.revoke(node)
                    self._fleet_json(200 if ok else 404, {"ok": bool(ok)},
                                     "there is nothing to revoke with that "
                                     "node")
                elif action == "caps-request":
                    # Asking a node we manage for more: it parks the request
                    # for a human over there, exactly like a first enrolment.
                    ok = fleet.request_caps(node, data.get("caps"))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "nothing was asked: that node is not "
                                     "managed here, or already granted "
                                     "those rights")
                elif action == "caps-drop":
                    ok = fleet.drop_caps(node, data.get("caps"))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "nothing was given up: those rights "
                                     "are not held on that node")
                elif action == "caps-set":
                    # What an operator may do to *this* node, decided here.
                    ok = fleet.set_operator_caps(node, data.get("caps"))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "those rights were not applied: that "
                                     "node does not control this one, or a "
                                     "right in the list is not known here")
                elif action == "status":
                    self._fleet_json(200, {"rid": fleet.status(node)})
                elif action == "update":
                    self._fleet_json(200, {"rid": fleet.update(node)})
                elif action == "password":
                    # Readable for ten minutes from the first time, then gone.
                    entry = fleet.take_password(str(node))
                    if entry is None:
                        self._fleet_json(404, {"error": "no password waiting for that node"})
                    else:
                        self._fleet_json(200, entry)
                elif action == "invite":
                    # The answer *is* the invitation, so this one waits for it
                    # rather than handing back a request id and leaving the
                    # page to poll for a secret it must show once.
                    result = fleet.api_invite(node, data.get("ttl") or 0,
                                              data.get("ticket") is True)
                    self._fleet_json(200 if not result.get("error") else 502, result)
                elif action == "scan":
                    # ``targets`` mixes subnets and precise machines; ``subnets``
                    # is accepted as the older spelling of the same field.
                    targets = data.get("targets") or data.get("subnets")
                    if node and node != fleet.me:
                        self._fleet_json(200, {"rid": fleet.scan(node, targets)})
                    else:
                        self._fleet_json(200, fleet.scan_local(targets))
                elif action == "mkdir":
                    self._fleet_json(200, fleet.files_mkdir(
                        node, str(data.get("path") or "")[:4096],
                        str(data.get("name") or "")[:255]))
                elif action == "upload":
                    self._handle_file_upload(fleet, node, data)
                elif action == "shell":
                    self._fleet_json(200, {"rid": fleet.open_shell(
                        node, _dim_param(data.get("cols"), 80),
                        _dim_param(data.get("rows"), 24))})
                elif action == "input":
                    raw = _b64_field(data.get("data"))
                    ok = raw is not None and fleet.shell_input(
                        node, data.get("sid", ""), raw)
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "that terminal did not take the input")
                elif action == "resize":
                    ok = fleet.shell_resize(node, data.get("sid", ""),
                                            _dim_param(data.get("cols"), 80),
                                            _dim_param(data.get("rows"), 24))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "that terminal is not open")
                elif action == "close":
                    ok = fleet.close_shell(node, data.get("sid", ""))
                    self._fleet_json(200 if ok else 400, {"ok": bool(ok)},
                                     "that terminal is not open")
                elif action == "keys":
                    # Uploading a private key: it goes straight into the node's
                    # encrypted drawer and is never echoed back.
                    material = data.get("data")
                    if isinstance(material, str) and material.startswith("b64:"):
                        decoded = _b64_field(material[4:])
                        material = decoded.decode("utf-8", "replace") if decoded else None
                    entry = fleet.add_key(data.get("name", ""), material) \
                        if isinstance(material, str) else None
                    self._fleet_json(200 if entry else 400,
                                     {"ok": bool(entry), "key": entry,
                                      "keys": fleet.local_keys()},
                                     "that is not a private key this node can keep")
                elif action == "keys-remove":
                    ok = fleet.remove_key(data.get("id", ""))
                    self._fleet_json(200 if ok else 404,
                                     {"ok": bool(ok),
                                      "keys": fleet.local_keys()},
                                     "there is no such key here")
                elif action == "provision":
                    self._handle_provision(fleet, node, data)
                elif action == "docker":
                    self._handle_docker(fleet, node, data)
                elif action == "logs-fetch":
                    # The `never` policy's escape hatch: ask that node now.
                    self._fleet_json(200, {"rid": fleet.logs_fetch(node)})
                elif action == "logs-policy":
                    answer = (fleet.set_log_defaults(data.get("policy"),
                                                     data.get("megabytes"))
                              if not node else
                              fleet.set_log_policy(node, data.get("policy"),
                                                   data.get("megabytes"),
                                                   data.get("inherit") is True))
                    self._fleet_json(200 if answer is not None else 404,
                               answer or {"error": "not managed"})
                elif action == "logs-forget":
                    self._fleet_json(200, fleet.forget_logs(node))
                elif action == "links-forget":
                    # The machines say it again a moment later if it is still
                    # true, which is what makes dropping it safe to offer.
                    self._fleet_json(200, fleet.forget_links(node))
                elif action == "stacks":
                    # Which of a node's stacks *Update* should also bring up.
                    # Ours to remember, so it is written here and nowhere else.
                    self._fleet_json(200, {"stacks": fleet.set_update_stacks(
                        node, data.get("stacks"))})
                elif action == "groups":
                    self._handle_groups(fleet, data)
                elif action == "update-group":
                    self._fleet_json(200, fleet.update_group(
                        str(data.get("group") or "")[:48]))
                else:
                    self._fleet_json(404, {"error": "not found"})
            except DockerError as exc:
                # The far node refused, or has no docker. Not this console
                # failing, and an operator has to be able to tell them apart.
                self._fleet_refused(502, exc)
            except FleetFileError as exc:
                # The far node refused, or never answered. Not this console
                # failing, and an operator has to be able to tell them apart.
                self._fleet_refused(502, exc)
            except (ProvisionError, SshError) as exc:
                # Refused before anything was sent: no right chosen, no way to
                # root, nothing to push, a login that cannot be used.
                self._fleet_refused(400, exc)
            except ShellInputError as exc:
                self._fleet_json(413, {"error": causes.phrase(exc, self._place()),
                                       "code": "input_too_long"})
            except ValueError:
                self._fleet_json(400, {"error": "bad request"})
            except Exception as exc:            # noqa: BLE001 — answered
                # A value of the wrong shape that got further than it should, a
                # node that did not answer: said as what it means, with the
                # interpreter's own words kept for the log.
                self._fleet_json(503, {
                    "error": causes.phrase(exc, self._place()),
                    "cause": causes.cause_of(exc)})

        def _handle_docker(self, fleet, node: str, data) -> None:
            """One docker operation on a managed node.

            Everything in the body is passed on as *named arguments* the far
            side validates; nothing is interpreted here. The one thing this
            console does decide is which keys may travel at all — a body
            forwarded whole would be every field the far side does not know
            about, and there is no list of those to reason about."""
            op = str(data.get("op") or "")[:32]
            if not op:
                self._fleet_json(400, {"error": "an operation is required"})
                return
            arguments = {key: data[key] for key in _DOCKER_ARGS if key in data}
            self._fleet_json(200, fleet.docker(node, op, **arguments))

        def _handle_groups(self, fleet, data) -> None:
            """Groups: an operator's own names for sets of machines.

            Local by construction. A group says nothing to any node in it — it
            is a way of pointing at several of them at once from here."""
            operation = str(data.get("op") or "")[:16]
            if operation == "set":
                entry = fleet.set_group(data.get("group"), data.get("nodes"),
                                        create=data.get("create") is True)
                self._fleet_json(200 if entry else 400,
                                 entry or {"error": fleet.refusal()})
            elif operation == "rename":
                entry = fleet.rename_group(data.get("group"), data.get("to"))
                self._fleet_json(200 if entry else 400,
                                 entry or {"error": fleet.refusal()})
            elif operation == "remove":
                ok = fleet.remove_group(data.get("group"))
                self._fleet_json(200 if ok else 404, {"ok": bool(ok)},
                                 "there is no such group")
            elif operation == "node":
                self._fleet_json(200, {"groups": fleet.set_node_groups(
                    data.get("node") or "", data.get("groups"))})
            else:
                self._fleet_json(404, {"error": "not found"})

        def _handle_file_upload(self, fleet, node: str, data) -> None:
            """Push one file onto a node that granted ``shell``.

            The bytes arrive base64-encoded in the request body, like a chat
            attachment: one request, one file, and a cap on it, because the
            console holds the whole thing while it slices it onto the mesh."""
            raw = _b64_field(data.get("data"), _MAX_FILE_UPLOAD)
            if raw is None:
                self._fleet_json(400, {"error": "no file in that request"})
                return
            name = str(data.get("name") or "")[:255]
            if not name:
                self._fleet_json(400, {"error": "a name is required"})
                return
            self._fleet_json(200, fleet.files_upload(
                node, str(data.get("path") or "")[:4096], name, raw,
                overwrite=data.get("overwrite") is True))

        def _handle_provision(self, fleet, node: str, data) -> None:
            """Start a provisioning run.

            The credential arrives in this request body and is passed straight
            through to the app. It is never written to the console's state, its
            log, or its session — and the response never echoes it back."""
            targets = data.get("targets")
            if not isinstance(targets, list) or not targets:
                self._fleet_json(400, {"error": "targets required"})
                return
            username = data.get("username")
            if not isinstance(username, str) or not username:
                self._fleet_json(400, {"error": "username required"})
                return
            kwargs = dict(
                username=username,
                password=data.get("password") or None,
                key_path=data.get("key_path") or None,
                key_id=data.get("key_id") or None,
                key_passphrase=data.get("key_passphrase") or None,
                # Escalation is stated, never guessed: probing for sudo means
                # failed attempts in the target's auth log.
                can_sudo=bool(data.get("can_sudo", True)),
                sudo_user=data.get("sudo_user") or None,
                sudo_password=data.get("sudo_password") or None,
                mode="user" if data.get("mode") == "user" else "system",
                caps=data.get("caps"),
                # On unless the operator turned it off: a machine nobody will
                # log into again is a machine that has to be able to update
                # itself, and it can only be told whose code to take now.
                auto_update=data.get("auto_update", True) is not False,
                # What the install itself should be: docker access, the update
                # grant, where it lands, which apps come up. Cleaned by the app
                # — this console decides nothing about another machine.
                options=data.get("options"),
                join_uris=data.get("join_uris"),
                join_code=data.get("join_code"),
            )
            if node and node != fleet.me:
                self._fleet_json(200, {"rid": fleet.provision(node, targets, **kwargs)})
            else:
                self._fleet_json(200, {"results": fleet.provision_local(targets, **kwargs)})

        # -- built-in apps (install / enable) -----------------------------

        def _handle_contacts_get(self, path: str) -> None:
            bridge = console._contacts
            if bridge is None:
                self._json(404, {"error": "not found"})
                return
            if not self._authed():
                self._json(401, {"error": "unauthorized"})
                return
            query = parse_qs(self.path.partition("?")[2])
            if path == "/api/contacts/state":
                self._json(200, bridge.snapshot(
                    (query.get("book") or [""])[0],
                    have=(query.get("have") or [""])[0],
                    proto=console_feed.clean_proto((query.get("proto") or [0])[0])))
            elif path == "/api/contacts/people":
                self._json(200, bridge.people(
                    (query.get("q") or [""])[0], wide=(query.get("wide") or ["1"])[0] != "0"))
            elif path == "/api/contacts/export":
                got = bridge.export((query.get("book") or [""])[0])
                if got is None:
                    self._json(404, {"error": "not found"})
                    return
                name, text = got
                self._send(200, "text/vcard; charset=utf-8", text.encode("utf-8"),
                           [("Content-Disposition", f'attachment; filename="{name}"')])
            else:
                self._json(404, {"error": "not found"})

        def _handle_chat_post(self, path: str, data) -> None:
            chat = console._chat
            data = data or {}
            try:
                if path == "/api/chat/send":
                    text = data.get("text", "")
                    conv = _chat_conv(data)
                    if not isinstance(text, str) or not text:
                        self._json(400, {"error": "text required"})
                        return
                    reply = data.get("reply") if isinstance(data.get("reply"), str) else None
                    chat.send_text(conv, text, reply)
                    self._json(200, {"ok": True})
                elif path == "/api/chat/file":
                    conv = _chat_conv(data)
                    name = data.get("name", "")
                    b64 = data.get("data", "")
                    if not isinstance(name, str) or not name or not isinstance(b64, str):
                        self._json(400, {"error": "name and data required"})
                        return
                    raw = base64.b64decode(b64, validate=True)
                    reply = data.get("reply") if isinstance(data.get("reply"), str) else None
                    chat.send_file(conv, name, raw, reply)
                    self._json(200, {"ok": True})
                elif path == "/api/chat/edit":
                    ok = chat.edit_message(data.get("conv", ""), data.get("mid", ""),
                                           data.get("text", ""))
                    self._json(200 if ok else 400, {"ok": bool(ok)})
                elif path == "/api/chat/delete":
                    ok = chat.delete_message(data.get("conv", ""), data.get("mid", ""))
                    self._json(200 if ok else 400, {"ok": bool(ok)})
                elif path == "/api/chat/react":
                    ok = chat.react(data.get("conv", ""), data.get("mid", ""),
                                    str(data.get("emoji", "")))
                    self._json(200 if ok else 400, {"ok": bool(ok)})
                elif path == "/api/chat/read":
                    chat.mark_read(data.get("conv", ""))
                    self._json(200, {"ok": True})
                elif path == "/api/chat/typing":
                    chat.set_typing(data.get("conv", ""), bool(data.get("active")))
                    self._json(200, {"ok": True})
                elif path == "/api/chat/profile":
                    bio = data["bio"] if isinstance(data.get("bio"), str) else None
                    avatar = None
                    if isinstance(data.get("avatar"), str):
                        avatar = base64.b64decode(data["avatar"], validate=True)
                    chat.set_profile(bio=bio, avatar=avatar)
                    self._json(200, {"ok": True})
                elif path == "/api/chat/contact":
                    op = data.get("op", "add")
                    if op == "remove":
                        ok = chat.remove_contact(data.get("id", ""))
                    else:
                        ok = chat.add_contact(data.get("id", ""))
                    self._json(200 if ok else 400, {"ok": bool(ok)})
                elif path == "/api/chat/group":
                    op = data.get("op", "create")
                    if op == "remove":
                        ok = chat.remove_group(data.get("id", ""))
                        self._json(200 if ok else 400, {"ok": bool(ok)})
                    else:
                        members = data.get("members", [])
                        if not isinstance(members, list):
                            self._json(400, {"error": "members must be a list"})
                            return
                        gid = chat.create_group(str(data.get("name", "")), members)
                        self._json(200, {"ok": True, "id": gid})
                elif path == "/api/chat/search":
                    pseudo = data.get("pseudo", "")
                    if not isinstance(pseudo, str) or not pseudo:
                        self._json(400, {"error": "pseudo required"})
                        return
                    self._json(200, {"results": chat.search_pseudo(pseudo)})
                else:
                    self._json(404, {"error": "not found"})
            except PermissionError as exc:
                self._json(403, {"ok": False, "error": "permission",
                                 "permission": str(exc)[:64]})
            except Exception as exc:
                self._failed(exc)

        def _handle_app_publish(self, body: bytes) -> None:
            data = _parse_json(body)
            if (not data or not isinstance(data.get("name"), str)
                    or not isinstance(data.get("version"), str)
                    or not isinstance(data.get("files"), dict)):
                self._json(400, {"error": "name, version, files required"})
                return
            try:
                files: dict[str, bytes] = {}
                total = 0
                for p, b64 in data["files"].items():
                    if not isinstance(p, str) or not isinstance(b64, str):
                        raise ValueError("bad file entry")
                    raw = base64.b64decode(b64, validate=True)
                    total += len(raw)
                    if total > _MAX_APP_BODY:
                        raise ValueError("app too large")
                    files[p] = raw
                app_id = console._call(
                    console._node.publish_app(data["name"], data["version"], files),
                    timeout=_APP_CALL_TIMEOUT)
                self._json(200, {"app_id": app_id.hex()})
            except Exception as exc:
                self._failed(exc)

        def _handle_app_fetch(self, body: bytes) -> None:
            data = _parse_json(body)
            try:
                app_id = bytes.fromhex((data or {}).get("app_id", ""))
            except (ValueError, TypeError):
                app_id = b""
            if len(app_id) != 20:
                self._json(400, {"error": "bad app_id"})
                return
            result = self._fetch(console._node.fetch_app(app_id))
            if result is _NOT_FETCHED:
                return
            if result is None:
                self._json(404, {"found": False})
                return
            manifest, files = result
            if sum(map(len, files.values())) > _MAX_DOWNLOAD:
                self._json(413, {"error": "that app is too big for a page: "
                                 f"at most {_size(_MAX_DOWNLOAD)}",
                                 "cause": "too_big", "limit": _MAX_DOWNLOAD})
                return
            self._json(200, {
                "found": True,
                "name": manifest.get("name"),
                "version": manifest.get("version"),
                "files": {p: base64.b64encode(d).decode("ascii")
                          for p, d in files.items()},
            })

        def _handle_store_publish(self, body: bytes) -> None:
            data = _parse_json(body)
            if (not data or not isinstance(data.get("name"), str)
                    or not isinstance(data.get("version"), str)
                    or not isinstance(data.get("files"), dict)):
                self._json(400, {"error": "name, version, files required"})
                return
            try:
                files: dict[str, bytes] = {}
                total = 0
                for p, b64 in data["files"].items():
                    if not isinstance(p, str) or not isinstance(b64, str):
                        raise ValueError("bad file entry")
                    raw = base64.b64decode(b64, validate=True)
                    total += len(raw)
                    if total > _MAX_APP_BODY:
                        raise ValueError("app too large")
                    files[p] = raw
                notes = data.get("notes")
                info = console._call(
                    console._node.publish_store_app(
                        data["name"], data["version"], files,
                        notes=notes if isinstance(notes, str) else ""),
                    timeout=_APP_CALL_TIMEOUT)
                self._json(200, {"ok": True, **info})
            except Exception as exc:
                self._failed(exc)

        def _handle_login(self, body: bytes) -> None:
            source = self._source()
            try:
                console._throttle.begin(source)
            except console_throttle.Refused as exc:
                self._throttled(exc)
                return
            ok = False
            data = _parse_json(body)
            try:
                password = (data or {}).get("password")
                ok = bool(password) and console._check_password(password)
            finally:
                console._throttle.end(source, ok)
            if not ok:
                self._json(401, {"error": "invalid password"})
                return
            # `for`: a command line asking to stay signed in across restarts,
            # for a lifetime it names (capped). No cookie for it — a browser
            # never asks this, and a cookie would hand a tab a session that
            # outlives the tab.
            lasting = (data or {}).get("for")
            if lasting is not None:
                token, until = console._lasting.issue(
                    lasting, (data or {}).get("label") or "")
                self._json(200, {"token": token, "expires_at": int(until)})
                return
            token = console._issue_token()
            self._json(200, {"token": token},
                       extra_headers=[_set_cookie_header(
                           console.cookie_name, token, console._use_tls)])

    return Handler


def _int_param(query: dict, name: str, default: int) -> int:
    try:
        return max(0, int((query.get(name) or [str(default)])[0]))
    except (ValueError, TypeError):
        return default


def _dim_param(value, default: int) -> int:
    """Clamp a terminal dimension coming from the browser."""
    try:
        return max(1, min(int(value), 1000))
    except (TypeError, ValueError):
        return default


def _b64_field(value, limit: int = _MAX_BODY) -> bytes | None:
    """Decode a base64 field from a request body. Terminal input is bytes, not
    text, so it travels base64-encoded; anything undecodable is refused.

    ``limit`` is the encoded length this field may have. It defaults to the
    ordinary body cap — a field that may be a whole file passes its own, and
    passing it here rather than after the decode is what keeps a hostile field
    from being expanded before it is refused."""
    if not isinstance(value, str) or len(value) > limit:
        return None
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None


def _chat_conv(data) -> str | None:
    """Resolve a conversation key from a chat request: an explicit ``conv``, a
    ``group`` id (prefixed ``g:``), or a direct ``peer`` id."""
    d = data or {}
    if isinstance(d.get("conv"), str) and d["conv"]:
        return d["conv"]
    if isinstance(d.get("group"), str) and d["group"]:
        return "g:" + d["group"]
    return d.get("peer")


def _parse_json(body: bytes):
    try:
        obj = json.loads(body.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


# Adapting a sync node method into an awaitable run on the loop thread. The
# plane's modules need exactly this and defined it first, so this is that one
# rather than a second spelling of it (`src/control/context.py`).
_wrap = control.on_loop

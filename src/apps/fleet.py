"""
Fleet — remote management and automated deployment over the mesh.

Every node runs the same app and can play either role:

  - the **agent** role obeys: it answers status requests, runs its own package
    manager, opens a shell, sweeps its LAN, provisions machines it can reach,
    hands its own console over — but only for an operator it has explicitly
    enrolled, and only for the capabilities that enrolment granted;
  - the **operator** role drives: it asks nodes to enrol it, keeps the list of
    nodes that accepted, and sends them commands.

Authorisation — three independent gates
---------------------------------------
A command runs only if all three hold. They are independent on purpose: any one
of them failing alone is enough to stop it.

1. **The mesh authenticated the sender.** A DATA payload reaching this app
   carries a ``src_id`` proven by the E2E session (ML-DSA + certificate chain).
2. **The sender is enrolled here, with this capability.** The ledger
   (:mod:`src.apps.fleet_state`) is local, persistent, and only ever grows by an
   explicit local decision.
3. **The command carries a fresh signature over its own bytes.** Each request
   embeds an app-auth assertion (:mod:`src.app_auth`) whose audience is *this*
   node, whose purpose names the capability, and whose context is the hash of
   the request body. A replayed, redirected, or edited command fails to verify.

Gate 3 is defence in depth over gate 1, and it buys something gate 1 cannot: the
proof is *portable*. "This node authorised this exact command at this time" stays
verifiable after the session is gone, which is what makes a remote-execution
feature auditable instead of merely functional.

The shell is the exception worth naming: signing every keystroke would cost a
post-quantum signature per character. Opening a shell is signed; the keystrokes
that follow are bound to the resulting session id and ride the same
end-to-end-encrypted channel from the same authenticated peer. The signed act is
"open a shell as me", which is the act that matters.

Wire format inside the fleet section of the E2E DATA plane::

    signed request : type(1) ‖ alen(2) ‖ assertion ‖ json_body
    reply          : type(1) ‖ json_body
    shell stream   : type(1) ‖ sid(16) ‖ raw bytes

Every inbound frame is bounded and validated before use; a malformed one is
dropped without a side effect, never fatal (the charter applies at the app layer
too).
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import secrets
import shutil
import signal
import struct
import time
from dataclasses import dataclass, field

from .. import console_auth, logbook
from ..accusation import KIND_FLOOD as ABUSE_FLOOD
from ..app_auth import ctx_hash
from ..app_guard import AppGuard, Limit
from ..app_channel import builtin_id
from ..node_id import NodeID
from . import (fleet_console, fleet_docker, fleet_files, fleet_host,
               fleet_outbox, fleet_portainer, fleet_provision,
               fleet_requests, fleet_ssh, fleet_stacks)
from .fleet_report import (clean_code, clean_docker, clean_networks,
                           clean_results, clean_scan_hosts as _clean_scan_hosts, clean_status,
                           clean_texts, count,
                           is_literal_address as _is_literal_address)
from .fleet_state import (CAPABILITIES, FleetState, _is_node_hex, clean_caps,
                          clean_label, clean_stack_names, effective_caps,
                          exact_caps)

FLEET_APP_ID = builtin_id("fleet")

# What a machine installed by provisioning grants whoever asked for it, unless
# they asked for less. They already had root on it through SSH, and nobody sits
# at it to grant more later: anything narrower is a door its owner can only
# reopen by installing again.
PROVISION_CAPS = ("full",)

# -- message types ----------------------------------------------------------
ENROL_REQUEST = 0x01
ENROL_GRANT = 0x02
ENROL_DENY = 0x03
ENROL_REVOKE = 0x04
PREAUTH_CLAIM = 0x05
ENROL_NARROW = 0x06               # an operator giving a right up, unilaterally

STATUS_REQUEST = 0x10
STATUS_REPORT = 0x11
ERROR = 0x12

UPDATE_REQUEST = 0x20
UPDATE_OUTPUT = 0x21
UPDATE_RESULT = 0x22

SHELL_OPEN = 0x30
SHELL_OPENED = 0x31
SHELL_INPUT = 0x32
SHELL_OUTPUT = 0x33
SHELL_RESIZE = 0x34
SHELL_CLOSE = 0x35

CONSOLE_REQUEST = 0x50
CONSOLE_REPLY = 0x51
CONSOLE_SESSION = 0x52            # "let me in without your password"
CONSOLE_SESSION_ISSUED = 0x53

INVITE_REQUEST = 0x60
INVITE_ISSUED = 0x61

# Files, under the same right as the shell: one signed request per operation,
# one reply, and slices of their own for the bytes.
FILE_REQUEST = 0x70
FILE_REPLY = 0x71
FILE_DATA = 0x72

# Docker: one request type carrying a named operation, one reply. A message
# type per container verb would be twenty entries in the dispatch table for one
# capability — and the capability is the gate, not the verb.
DOCKER_REQUEST = 0x80
DOCKER_REPLY = 0x81

# Logs: one request type carrying a named operation (like docker), one reply,
# and the same reply type for the lines pushed while somebody is following —
# a follow is a subscription, not a second protocol.
LOGS_REQUEST = 0x90
LOGS_REPLY = 0x91

# Links: the same two shapes as the log — a question, and a standing answer —
# because it is the same kind of thing. What a machine is connected to changes
# on its own, so the standing answer is the one that matters here.
LINKS_REQUEST = 0xA0
LINKS_REPLY = 0xA1

SCAN_REQUEST = 0x40
SCAN_RESULT = 0x41
PROVISION_REQUEST = 0x42
PROVISION_PROGRESS = 0x43
PROVISION_RESULT = 0x44

# Answers that go on by themselves, and the right each is given under: read
# again as every one of them leaves, so none is sent after the right has gone.
_CAP_OF_STANDING_ANSWER = {LOGS_REPLY: "logs", LINKS_REPLY: "links"}

# Purposes an assertion may carry. One per capability, plus enrolment, so a
# signature obtained for one action is useless for another.
PURPOSE_ENROL = "fleet.enrol"
PURPOSE_GRANT = "fleet.grant"
PURPOSE_PREAUTH = "fleet.preauth"
PURPOSE_NARROW = "fleet.narrow"
PURPOSE_BY_CAP = {cap: f"fleet.{cap}" for cap in CAPABILITIES}

# -- bounds -----------------------------------------------------------------
MAX_BODY = 56_000                 # json body per frame (under the DATA ceiling)
MAX_ASSERTION = 32 * 1024
SID_LEN = 16
RID_LEN = fleet_requests.RID_LEN
MAX_SHELLS = 4                    # concurrent shells this node will host
# Signed requests one sender may make us verify per window. Every frame in
# `_SIGNED_INBOUND` costs an ML-DSA verification before a handler sees it, and a
# node id is free to mint. Far above any real operator (a status refresh, an
# update, a shell, a scan) and far below a flood.
MAX_REQUESTS = 64
REQUEST_WINDOW = 10.0
MAX_REQUEST_SENDERS = 256         # senders tracked at once (bounded, pruned)
# The same ceiling for a node a human here granted a capability to. It cannot be
# the stranger's: a console driving this node asks a frame per read, and a file
# goes over in 24 kB slices, so an operator doing nothing but their job crossed
# 64 in a few seconds — and every spent window was reported, so the node they
# were managing ended up holding them *suspect* and cutting their links. Still a
# ceiling, still reported; sized for a transfer at full speed, and the CPU it
# lets one operator spend is a decision the person who granted them made.
MAX_OPERATOR_REQUESTS = 1024
MAX_OPERATORS_TRACKED = 64
# A shell is *attended* while its operator says something: a key, a new size, or
# the empty input their console sends while a page is reading it. What the
# program prints says nothing about anybody watching — a forgotten `top` prints
# for ever.
SHELL_IDLE_TIMEOUT = 900.0        # unattended and silent: reaped
SHELL_UNATTENDED = 4 * 3600.0     # unattended, however much it prints: reaped
SHELL_YIELD = 300.0               # unattended this long, it gives way to a new one
# Bytes of terminal output per frame. A full-screen redraw is tens of kilobytes
# and used to arrive as eight frames; the packet payload holds 60 kB, so this is
# one or two. Fewer frames is fewer wake-ups on both sides for one picture.
SHELL_CHUNK = 32768
SHELL_INPUT_MAX = 8192            # typed bytes per frame
SHELL_PASTE_MAX = 256 * 1024      # typed bytes in one go; past it, refused
# Typed and not yet read by the program: a busy one reads nothing, and a pty
# takes a few kilobytes before it says so.
SHELL_IN_MAX = 512 * 1024
SHELL_LAST_WORDS = 30.0           # to send what a shell printed as it ended
# What a pty may have produced and not yet been sent. A full-screen program
# redraws faster than a slow path drains, so this is the one buffer on the
# terminal path that can grow — and therefore the one that needs a ceiling.
SHELL_OUT_MAX = 512 * 1024
MAX_INFLIGHT = 64                 # calls waited on, and follows held, at once
MAX_JOBS = 64                     # pieces of work this app runs at once
# Of which one peer may hold. The last places are for whoever holds hardly any:
# otherwise whoever asks most is the only one served.
MAX_PEER_JOBS = 24
SPARE_JOBS = 16
FEW_JOBS = 4
# How often the questions waiting on an answer, and the endings no machine has
# confirmed hearing, are gone over.
WATCH_EVERY = 5.0
# An ending is said again to a machine that may have been off: soon, then ever
# less often, until it answers something or `fleet_state.NOTICE_TTL` runs out.
NOTICE_FIRST = 20.0
NOTICE_MAX = 3600.0
NOTICE_AT_LEAST = 30.0            # never sooner than this after the last time
UPDATE_TIMEOUT = 1800.0
UPDATE_CHUNK = 4096
SCAN_TIMEOUT = 300.0
# An invitation minted for somebody else. The operator asks for a window; the
# node that will honour it decides, because it is the one carrying the risk of
# a code that stays live. `src.invite` caps it again at `_INVITE_MAX_TTL`.
INVITE_TTL_DEFAULT = 300.0
INVITE_TTL_MAX = 3600.0           # what a relay will hold an invitation for
MAX_KEY_DATA = 64 * 1024          # an uploaded private key, bounded
# Docker. The reads are one round trip; an update pulls images for minutes and
# holds a slot for all of them, so the two are counted apart — a page must still
# be able to read while a stack it started is being brought up to date.
MAX_DOCKER_CALLS = 4              # docker operations we host at once, per peer
MAX_DOCKER_SLOW = 2               # of which pulls, updates and deploys
_DOCKER_SLOW_OPS = ("pull", "deploy", "deploy_stack", "check", "recreate")
# Lines of a stack's own output forwarded while an update runs. A `compose pull`
# is a wall of progress bars; what an operator needs is that it is moving.
_STACK_OUTPUT_LINES = 200
_PORTAINER_KEY = "portainer"      # drawer key holding this node's Portainer
KEYSCAN_TIMEOUT = 60.0            # whole fingerprint pass, not per host
FILE_TIMEOUT = 30.0               # one file operation, mesh round trip included
MAX_FILE_CALLS = 8                # file operations we host at once, per peer
# Logs. Followers we push lines to at once, and how long a follow lasts without
# being asked for again: a follower that stopped listening — a page closed, a
# console that went away — costs us nothing for longer than this.
MAX_LOG_FOLLOWERS = 16
LOG_FOLLOW_TTL = 300.0
# Links. A follower is pushed the list when it *changes* and at least this
# often anyway, so a map is never drawing something a machine stopped saying —
# and a follow lasts only a little longer than that, so a console that went
# away stops costing anything almost at once.
MAX_LINK_FOLLOWERS = 16
# How often the pump *looks* at this node's links, and how often it sends them
# whether or not they moved. Looking is a local call and costs nothing; sending
# is a frame per follower, so the two numbers are an order apart.
LINKS_TICK = 1.0
LINKS_EVERY = 10.0
LINK_FOLLOW_TTL = 40.0
LOG_LINES_PER_PUSH = 64           # lines carried in one pushed frame
MAX_LOG_LINES = 500               # lines one answer may carry, whoever asks
MAX_LINK_LINES = 256              # links one answer may carry, whoever asks
# Remote console. A request must fit one frame; an answer is chunked, because a
# node with a hundred peers has a snapshot that does not.
CONSOLE_REQ_MAX = 24 * 1024       # proxied request body, one frame
CONSOLE_CHUNK = 32 * 1024         # raw bytes per reply frame (base64 fits MAX_BODY)
CONSOLE_RESP_MAX = 512 * 1024     # reassembled answer, both sides
CONSOLE_TIMEOUT = 25.0            # a whole call, mesh round trip included
CONSOLE_PATH_MAX = 512
MAX_CONSOLE_CALLS = 8             # concurrent proxied calls we host, per node
MAX_GRANT_SESSIONS = 4            # passwordless console sessions one operator holds
_ASSERTION_TTL = 300              # a command signature is good for five minutes
_NAMES_REFRESH = 30.0             # seconds between re-reading names from the node

_LEN = struct.Struct("!H")
_WINSIZE = struct.Struct("!HH")


# ---------------------------------------------------------------------------
# Events surfaced to listeners (the web bridge turns these into UI records)
# ---------------------------------------------------------------------------

@dataclass
class EnrolRequested:
    """An operator asks to manage us — this is the notification a human answers."""
    src: NodeID
    caps: list
    label: str


@dataclass
class EnrolAnswered:
    src: NodeID
    granted: bool
    caps: list = field(default_factory=list)
    reason: str = ""


@dataclass
class NodeAdopted:
    """A machine we provisioned came up and claimed its pre-authorisation.

    ``password`` is the console password it generated, when it did: the one
    secret here, so it is kept out of ``repr`` and of the activity log."""
    src: NodeID
    host: str
    label: str
    password: str = field(default="", repr=False)


@dataclass
class Revoked:
    """The other side ended a relationship.

    ``direction`` says which half, with :class:`CapsChanged`'s words:
    ``"operator"`` — it may no longer act on us, ``"managed"`` — we may no
    longer act on it. Empty when it ended both."""
    src: NodeID
    direction: str = ""


@dataclass
class CapsChanged:
    """The capability set on an existing relationship moved.

    ``direction`` says whose rights: ``"operator"`` is what that node may do to
    us, ``"managed"`` is what we may do to it."""
    src: NodeID
    caps: list
    direction: str


@dataclass
class StatusReceived:
    src: NodeID
    status: dict
    rid: str = ""


@dataclass
class CommandOutput:
    src: NodeID
    rid: str
    kind: str            # "update" | "provision"
    text: str
    # Set when this frame marks a step rather than carrying output:
    # {"index", "total", "name", "elapsed"}. An update is minutes long, and
    # a wall of package-manager output is not progress.
    step: dict | None = None


@dataclass
class CommandResult:
    src: NodeID
    rid: str
    kind: str
    ok: bool
    detail: dict = field(default_factory=dict)


@dataclass
class InviteIssued:
    """A node we manage minted an invitation to its mesh, for us to hand on.

    ``code`` is single use and short-lived, and it is the whole secret: it is
    kept out of the activity log on purpose and shown once, where it was asked
    for. ``ticket`` is the same invitation in the compact scannable form, empty
    when that node has no confirmed public address to put in one."""
    src: NodeID
    rid: str
    uris: list
    code: str
    ticket: str = ""
    expires_at: float = 0.0
    ttl: float = 0.0


@dataclass
class DockerReport:
    """An answer to one docker operation, for the console that asked."""
    src: NodeID
    rid: str
    op: str
    data: dict


@dataclass
class LinksReceived:
    """What a machine we manage says it is connected to, as of now."""
    src: NodeID
    rid: str
    links: list
    pushed: bool = False
    following: bool | None = None


@dataclass
class LogsReceived:
    """Lines from a machine we manage — answered, or pushed while following."""
    src: NodeID
    rid: str
    lines: list
    lost: int = 0
    pushed: bool = False
    following: bool | None = None       # set only by the answer to a follow
    # Which run of that machine's log the line numbers belong to. They start
    # again from one when it restarts, so a number alone cannot say whether a
    # line is old news or the first thing a restarted machine said.
    run: str = ""


@dataclass
class ScanReceived:
    src: NodeID
    rid: str
    hosts: list
    networks: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    truncated: int = 0


@dataclass
class ShellOpened:
    src: NodeID
    rid: str
    sid: bytes


@dataclass
class ShellOutput:
    src: NodeID
    sid: bytes
    data: bytes


@dataclass
class ShellClosed:
    src: NodeID
    sid: bytes
    status: int


@dataclass
class Failure:
    """A request we sent was refused or failed on the far side."""
    src: NodeID
    rid: str
    error: str
    # A word for a page to act on. "no_answer" is ours, when nobody refused
    # anything: the machine said nothing. Every other is that machine's, cleaned
    # (`fleet_report.clean_code`), and empty from one too old to give any.
    code: str = ""


# ---------------------------------------------------------------------------
# Local shell sessions (agent side)
# ---------------------------------------------------------------------------

def _make_controlling_tty(slave_fd: int):
    """Make the pty the new session's **controlling terminal**.

    A pty on the shell's file descriptors is not enough. Without this ioctl the
    session has no controlling terminal at all: `/dev/tty` cannot be opened, so
    `sudo` refuses to ask for a password ("a terminal is required"), job control
    is off, and every program that wants to talk to the user directly fails. One
    ioctl is the difference between a pipe with a prompt in it and a terminal.

    ``start_new_session=True`` has already called ``setsid()`` by the time this
    runs, so calling it again here would fail — the session exists, it just owns
    no terminal yet. Runs in the forked child, before exec: keep it tiny."""
    def _setup() -> None:
        try:
            import fcntl
            import termios
            fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
        except Exception:
            pass          # a platform without it still gets a usable pipe
    return _setup


class _Shell:
    """One interactive shell bound to one operator, on a pty."""

    __slots__ = ("sid", "owner", "proc", "master_fd", "stop_reader",
                 "last_active", "attended", "typed", "writing", "ending",
                 "out", "sender")

    def __init__(self, sid: bytes, owner: NodeID, proc, master_fd: int) -> None:
        self.sid = sid
        self.owner = owner
        self.proc = proc
        self.master_fd = master_fd
        self.stop_reader = None
        self.last_active = time.monotonic()     # either way
        self.attended = self.last_active        # its operator's side only
        self.typed = bytearray()                # not yet taken by the pty
        self.writing = None                     # the loop watching for room
        self.ending = None                      # the task sending its last words
        # What the pty has produced and one task is draining, in order. A task
        # per chunk would be two sends racing each other over the mesh, and a
        # terminal stream delivered out of order is not slow output, it is
        # garbage on the screen.
        self.out = bytearray()
        self.sender = None

    def feed(self, chunk: bytes) -> None:
        """Hold what the pty produced until the sender gets to it.

        Bounded: a program that outruns the link would otherwise grow this
        without end. The tail is what survives — a screen repaints, and the
        oldest bytes are the ones already superseded on it."""
        self.out += chunk
        if len(self.out) > SHELL_OUT_MAX:
            del self.out[:len(self.out) - SHELL_OUT_MAX]

    def attend(self) -> None:
        self.last_active = self.attended = time.monotonic()

    def write(self, data: bytes) -> bool:
        """Type ``data``. ``False`` when none of it was taken.

        The pty is non-blocking and takes a few kilobytes while the program is
        not reading. "Full" used to be read as "gone", and pasting into a busy
        terminal closed it; what does not fit waits for the program instead, in
        order. Raises ``OSError`` when the terminal really is gone."""
        if len(self.typed) + len(data) > SHELL_IN_MAX:
            return False
        self.typed += data
        if self.writing is None:
            self._flush()
        return True

    def _flush(self) -> None:
        while self.typed:
            try:
                taken = os.write(self.master_fd, bytes(self.typed[:SHELL_INPUT_MAX]))
            except BlockingIOError:
                if self.writing is None:
                    self.writing = asyncio.get_running_loop()
                    self.writing.add_writer(self.master_fd, self._room)
                return
            del self.typed[:taken]
        self._stop_writing()

    def _room(self) -> None:
        try:
            self._flush()
        except OSError:
            self.typed.clear()        # gone: the reader sees it end, and says so
            self._stop_writing()

    def _stop_writing(self) -> None:
        loop, self.writing = self.writing, None
        if loop is not None:
            try:
                loop.remove_writer(self.master_fd)
            except (OSError, ValueError, RuntimeError):
                pass

    def close(self) -> None:
        for task in (self.sender, self.ending):
            if task is not None:
                task.cancel()
        self.sender = self.ending = None
        self.typed.clear()
        self._stop_writing()
        self.out.clear()
        if self.stop_reader is not None:
            try:
                self.stop_reader()
            except Exception:
                pass
            self.stop_reader = None
        # SIGHUP first (a shell's own way of being told the terminal is gone),
        # then kill: a child that ignores the hangup still goes away.
        try:
            self.proc.send_signal(signal.SIGHUP)
        except Exception:
            pass
        try:
            self.proc.kill()
        except Exception:
            pass
        try:
            os.close(self.master_fd)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------

class FleetApp:
    """Fleet management over a :class:`~src.data_connector.ConnectorClient`.

    ``auth`` is the app-scoped authentication service the node hands out
    (``node.app_auth(FLEET_APP_ID)``): the app signs and verifies through it and
    never sees the node's signing key. ``repo_root`` is the NMesh tree this node
    would push when provisioning; with none, the provision capability reports
    itself unavailable rather than half working.

    ``release_publishers()`` returns this node's pinned release publishers as
    ``[{"key", "name", "auto"}]`` — whose signed code it accepts. Provisioning
    offers to hand that list to the machines it installs, because a headless box
    has nobody to paste a publisher key into a console and would otherwise
    accept nothing from the mesh for ever. Same shape and same reason as
    ``mesh_invite``: a callable, so the app stays ignorant of the node.

    ``mesh_invite(ttl=None, ticket=False)`` returns
    ``{"uris": [...], "code": "...", "ticket": "...", "expires_at": …}`` — a
    fresh single-use invitation to *this* node's mesh. Provisioning calls it
    once per machine so the new node joins through the node that installed it
    and has its certificate signed by it (see ``Docs/Apps/fleet``); the
    ``invite`` capability calls it on an operator's behalf. Keeping it a
    callable rather than a node reference is what lets the app stay ignorant of
    the node, exactly like every other connector app."""

    def __init__(self, client, auth, *, state: FleetState | None = None,
                 repo_root: str | None = None, mesh_invite=None,
                 release_publishers=None, state_dir: str | None = None,
                 auto_status: bool = True, local_console=None) -> None:
        self._client = client
        self._auth = auth              # src.app_auth.AppAuth, scoped to our app id
        self.node_id = auth.node_id
        self.state = state or FleetState()
        self._repo_root = repo_root
        # Where a compose file this node deploys is written. The node's own data
        # directory when it has one: a file that decides what runs on this
        # machine belongs with its identity and its session store, backed up and
        # wiped with them.
        self._state_dir = state_dir or ""
        self._mesh_invite = mesh_invite
        self._release_publishers = release_publishers
        self._auto_status = auto_status
        self._facts: fleet_host.HostFacts | None = None
        self._events: asyncio.Queue = asyncio.Queue()
        self._listeners: list = []
        self._task: asyncio.Task | None = None
        self._names_task: asyncio.Task | None = None
        self._reaper: asyncio.Task | None = None
        self._watcher: asyncio.Task | None = None
        self._shells: dict[bytes, _Shell] = {}          # agent side
        self._open_shells: dict[bytes, NodeID] = {}     # operator side
        # agent side, per peer: (operations held, of which slow)
        self._docker_calls: dict[bytes, tuple[int, int]] = {}
        self._stacks_busy: set[str] = set()             # stacks being changed
        self._typing = asyncio.Lock()       # one paste at a time, whole
        self._inflight = fleet_requests.RequestBook(self._gave_way)
        self._jobs: set[asyncio.Task] = set()
        self._peer_jobs: dict[bytes, int] = {}          # agent side, per peer
        # Endings being said again (`FleetState.notices`): node hex ->
        # [times said, when next, when last].
        self._telling: dict[str, list] = {}
        self._neighbours: set[str] = set()              # linked to us directly
        # What we have to say, one ordered queue per peer. Apart from the jobs:
        # an answer is owed whatever else is running.
        self._outbox = fleet_outbox.Outboxes(self._send, self.state.allows)
        # rid -> pieces of a command's output that gave way on a slow link.
        self._skipped: dict[str, int] = {}
        # Remote console. Agent side: the loopback client that replays a call
        # against our own console. Operator side: the answers being reassembled.
        self._local_console = local_console
        self._console_calls: dict[str, dict] = {}       # operator side, by rid
        self._session_calls: dict[str, asyncio.Future] = {}   # operator side
        self._console_hosted: dict[str, int] = {}       # agent side, per peer
        self._granted_sessions: dict[str, list[str]] = {}     # agent side, per peer
        # Files. Operator side: the operations waiting for an answer. Agent
        # side: how many we are running for each peer, and the uploads being
        # assembled — (peer, transfer id) -> Upload.
        self._file_calls: dict[str, asyncio.Future] = {}
        self._file_hosted: dict[str, int] = {}
        self._uploads: dict[tuple, "fleet_files.Upload"] = {}
        # Logs. Agent side: who is following ours, until when, and the pump that
        # feeds them — started when the first follower arrives and stopped when
        # the last goes, so a node nobody is watching runs nothing. Operator
        # side: the follow we opened per node, which is what makes a pushed
        # frame something we asked for rather than something we were sent.
        self._log_followers: dict[str, dict] = {}         # agent side
        self._log_pump: asyncio.Task | None = None        # agent side
        self._log_follows: dict[str, str] = {}            # operator side
        # Links, the same three fields and the same reasons. The pump here
        # compares rather than drains: a link list is a *state*, so what is
        # worth sending is the fact that it changed.
        self._link_followers: dict[str, dict] = {}        # agent side
        self._link_pump: asyncio.Task | None = None       # agent side
        self._link_said: list = []                        # agent side, last sent
        self._link_said_at: float = 0.0                   # agent side, when
        self._link_follows: dict[str, str] = {}           # operator side
        # What one sender may ask of us, and the one place a breach is reported.
        # Fleet has a single kind, because every inbound frame here costs the
        # same thing: one ML-DSA verification before any handler sees it.
        self._guard = AppGuard(
            client, {"signed requests": Limit(MAX_REQUESTS, REQUEST_WINDOW,
                                              weight=2,
                                              max_senders=MAX_REQUEST_SENDERS),
                     "operator requests": Limit(
                         MAX_OPERATOR_REQUESTS, REQUEST_WINDOW, weight=1,
                         max_senders=MAX_OPERATORS_TRACKED)},
            kind=ABUSE_FLOOD, spawn=self._spawn)

    # -- lifecycle --------------------------------------------------------

    @property
    def facts(self) -> fleet_host.HostFacts:
        """This machine's self-description, detected once at first use (the
        app's "install" moment) and cached."""
        if self._facts is None:
            self._facts = fleet_host.detect()
        return self._facts

    async def start(self) -> None:
        self.facts                              # detect at install time
        self._task = asyncio.create_task(self._loop())
        self._reaper = asyncio.create_task(self._reap_loop())
        self._names_task = asyncio.create_task(self._names_loop())
        self._watcher = asyncio.create_task(self._watch_loop())
        if fleet_docker.available():
            self._spawn(self._recover_containers())

    async def _recover_containers(self) -> None:
        """Finish what a recreate left half-done when this node went away."""
        try:
            await fleet_stacks.recover()
        except fleet_docker.DockerError:
            pass

    async def stop(self) -> None:
        own = (self._task, self._reaper, self._names_task, self._watcher)
        for task in own:
            if task is not None:
                task.cancel()
        for task in own:
            if task is not None:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._task = self._reaper = self._names_task = self._watcher = None
        for job in list(self._jobs):
            job.cancel()
        self._jobs.clear()
        self._outbox.stop()
        for shell in list(self._shells.values()):
            shell.close()
        self._shells.clear()
        for upload in list(self._uploads.values()):
            fleet_host.discard(upload.abort)
        self._uploads.clear()
        for pump in ("_log_pump", "_link_pump"):
            task = getattr(self, pump)
            if task is not None:
                task.cancel()
                setattr(self, pump, None)
        self._log_followers.clear()
        self._log_follows.clear()
        self._link_followers.clear()
        self._link_follows.clear()
        await self._client.close()

    async def _names_loop(self) -> None:
        """Keep the connector's name cache warm for the nodes this fleet knows.

        A managed node is a machine somebody has to recognise before acting on
        it, so the name it publishes belongs in the list next to the id. It is
        polled, not pushed: a rename anywhere on the mesh then shows up here
        within a tick, and a node the fleet has never met simply has no name."""
        refresh = getattr(self._client, "refresh_names", None)
        while True:
            try:
                await self._learn_neighbours()
                ids = [entry["id"] for entry in self.state.managed()]
                ids += [entry["id"] for entry in self.state.operators()]
                if ids and refresh is not None:
                    await refresh(ids)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(_NAMES_REFRESH)

    async def _learn_neighbours(self) -> None:
        """Who this node is linked to directly, for :meth:`_on_enrol_request`.
        Without the node's `links` grant there is simply nobody to tell apart."""
        read = getattr(self._client, "links", None)
        if read is None:
            return
        answer = await read()
        links = answer.get("links") if isinstance(answer, dict) else None
        self._neighbours = {
            link.get("id") for link in (links or [])[:MAX_LINK_LINES]
            if isinstance(link, dict) and _is_node_hex(link.get("id"))}

    def add_listener(self, fn) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass

    def _emit(self, event) -> None:
        if self._events.qsize() >= 1000:
            try:
                self._events.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._events.put_nowait(event)
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:
                pass          # a bad listener must not break the app

    async def next_event(self):
        return await self._events.get()

    def _spawn(self, coro, release=None, *, peer: NodeID | None = None) -> bool:
        """Run a long job off the receive loop. Bounded, and every job is
        cancelled at stop() — nothing outlives the app.

        False when there was no room and nothing ran. Work somebody is waiting
        on asks :meth:`_admit` first, so that they are told. ``release`` gives
        back whatever was counted for this job, ``peer`` is whom it is for (its
        share, :meth:`_crowded`); both are settled exactly once
        however it ends — refused, finished, failed, or cancelled before its
        first line ran, which is the case a ``finally`` inside it cannot see."""
        if len(self._jobs) >= MAX_JOBS:
            coro.close()
            if release is not None:
                release()
            return False
        task = asyncio.create_task(coro)
        if peer is not None:
            done = _hold(self._peer_jobs, peer.raw)
            task.add_done_callback(lambda _task: done())
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)
        if release is not None:
            task.add_done_callback(lambda _task: release())
        return True

    def _crowded(self, src: NodeID) -> bool:
        """Is there no room for one more job of ``src``'s?

        Sixty-four places were one common pot, so one operator refreshing a
        busy page refused everybody else's requests."""
        running, mine = len(self._jobs), self._peer_jobs.get(src.raw, 0)
        return (running >= MAX_JOBS or mine >= MAX_PEER_JOBS
                or (running >= MAX_JOBS - SPARE_JOBS and mine >= FEW_JOBS))

    # -- receive loop -----------------------------------------------------

    async def _loop(self) -> None:
        while True:
            try:
                src, payload = await self._client.recv()
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.5)
                continue
            try:
                self._dispatch(src, payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue      # a hostile frame never kills the loop

    async def _reap_loop(self) -> None:
        """Close what nobody is talking to any more.

        Shells hold a pty and a process; an upload holds a file descriptor and a
        partial file on this machine's disk. Both are opened on somebody else's
        say-so, so both are given up when that somebody stops talking."""
        while True:
            await asyncio.sleep(30.0)
            now = time.monotonic()
            for sid, shell in list(self._shells.items()):
                if (now - shell.last_active > SHELL_IDLE_TIMEOUT
                        or now - shell.attended > SHELL_UNATTENDED):
                    self._close_shell(sid, status=-1)
            for key, upload in list(self._uploads.items()):
                if now - upload.last_active > fleet_files.UPLOAD_IDLE:
                    fleet_host.discard(upload.abort)
                    self._uploads.pop(key, None)

    async def _watch_loop(self) -> None:
        """Say which questions were never answered, and say again the endings a
        machine may not have heard."""
        while True:
            await asyncio.sleep(WATCH_EVERY)
            try:
                self._say_overdue()
                await self._tell_notices()
            except asyncio.CancelledError:
                raise
            except Exception:
                continue

    def _say_overdue(self) -> None:
        for rid, request in self._inflight.overdue():
            self._no_answer(rid, request, "that machine did not answer")

    def _gave_way(self, rid: str, request) -> None:
        message = ("too many requests are waiting at once, so this one is no "
                   "longer followed")
        self._fail_console(rid, message)
        self._fail_file(rid, message)
        self._no_answer(rid, request, message)

    def _no_answer(self, rid: str, request, message: str) -> None:
        if not request.quiet:
            self._emit(Failure(request.target, rid, message, "no_answer"))

    def _dispatch(self, src: NodeID, payload: bytes) -> None:
        if not payload:
            return
        kind, body = payload[0], payload[1:]
        # Shell streaming is raw and hot; everything else is JSON.
        if kind in (SHELL_INPUT, SHELL_OUTPUT, SHELL_RESIZE, SHELL_CLOSE):
            self._dispatch_shell_stream(src, kind, body)
            return
        if kind in _SIGNED_INBOUND:
            # Before the signature check, not after: verifying is the cost.
            if not self._request_allowed(src):
                return
            parsed = self._open_signed(src, kind, body)
            if parsed is None:
                return
            principal, document = parsed
            self._heard_from(src)
            _SIGNED_INBOUND[kind](self, src, principal, document)
            return
        handler = _REPLY_INBOUND.get(kind)
        if handler is None:
            return
        document = _load_json(body)
        if document is not None:
            handler(self, src, document)

    # -- framing ----------------------------------------------------------

    def _signed_frame(self, kind: int, target: NodeID, purpose: str,
                      document: dict) -> bytes:
        body = _dump_json(document)
        assertion = self._auth.assert_to(
            target, purpose, ctx_hash(b"fleet", bytes([kind]), body),
            ttl=_ASSERTION_TTL)
        return bytes([kind]) + _LEN.pack(len(assertion)) + assertion + body

    def _open_signed(self, src: NodeID, kind: int, body: bytes):
        """Unwrap a signed request: bounds, signature, context binding.

        Returns ``(principal, document)`` or ``None``. The signature is checked
        against the *exact* body bytes, so an intermediary cannot edit the
        command and keep the proof."""
        if len(body) < _LEN.size:
            return None
        (alen,) = _LEN.unpack_from(body, 0)
        if not 0 < alen <= MAX_ASSERTION or len(body) < _LEN.size + alen:
            return None
        assertion = body[_LEN.size:_LEN.size + alen]
        raw = body[_LEN.size + alen:]
        if len(raw) > MAX_BODY:
            return None
        purpose = _PURPOSE_FOR[kind]
        principal = self._auth.verify(
            assertion, purpose=purpose,
            ctx=ctx_hash(b"fleet", bytes([kind]), raw))
        if principal is None or principal.node_id != src:
            return None      # unsigned, replayed, redirected, or not from src
        document = _load_json(raw)
        if document is None:
            return None
        # Hand the handlers the proof itself, so an enrolment can be stored with
        # the signature that created it. Set *after* parsing, so a peer cannot
        # smuggle its own value in under this key.
        document["_proof"] = assertion
        return principal, document

    async def _send(self, target: NodeID, payload: bytes) -> None:
        try:
            await self._client.send(target, payload)
        except Exception:
            pass          # a dead peer must not break a handler

    def _reply(self, target: NodeID, kind: int, document: dict,
               *trim_keys: str, stream: bool = False, dropped=None) -> None:
        """Queue one frame for ``target``, after everything already said to it.

        ``stream`` marks a piece of something that keeps coming: the only kind
        that gives way on a slow link, calling ``dropped`` when it does."""
        self._outbox.post(
            target, bytes([kind]) + _dump_json(document, *trim_keys),
            kind=fleet_outbox.STREAM if stream else fleet_outbox.KEPT,
            need=_CAP_OF_STANDING_ANSWER.get(kind, ""), dropped=dropped)

    def _fail(self, target: NodeID, rid: str, error: str,
              code: str | None = "") -> None:
        """``code`` names the refusal for a page to act on; the sentence says it
        to a person, and is all an older operator reads."""
        document = {"rid": rid, "error": error[:256]}
        if code:
            document["code"] = code
        self._reply(target, ERROR, document)

    def _refuse(self, target: NodeID, rid: str, error: str) -> None:
        """Say no to something nothing was done for. Apart from :meth:`_fail`
        because anybody may cause one: a stranger's refusals must not pile up
        like the answers this node owes."""
        self._outbox.post(
            target, bytes([ERROR]) + _dump_json({"rid": rid, "error": error[:256]}),
            kind=fleet_outbox.REFUSAL)

    # -- authorisation ----------------------------------------------------

    def _request_allowed(self, src: NodeID) -> bool:
        """Per-sender ceiling on signed requests.

        Every one of these costs an ML-DSA verification in `_open_signed`
        before any handler sees it, and node ids are free to mint — so without a
        ceiling a stranger can spend our CPU without limit and, on the enrolment
        plane, fill the queue a human is supposed to read.

        The ceiling is this app's to set, since only fleet knows what too many
        signed commands is; the loop that enforces it and the report that
        follows are not, and both now live in `AppGuard`. Refusing here protects
        this app and nothing else — the same sender walks straight on to the
        next one — so what makes it cost anything is the node being told.

        Which ceiling applies is read from our own ledger, never from the frame:
        ``src`` is the end-to-end session's identity, so a stranger cannot claim
        an operator's allowance without that operator's key."""
        if self.state.is_operator(src.raw.hex()):
            return self._guard.allow("operator requests", src)
        return self._guard.allow("signed requests", src)

    def _authorised(self, src: NodeID, capability: str, rid: str) -> bool:
        """Gate 2: the ledger. Gate 3 (the signature) already passed by the time
        we get here; gate 1 is the mesh. A refusal is reported, not silent — the
        operator must be able to tell "denied" from "unreachable"."""
        if self.state.allows(src.raw.hex(), capability):
            return True
        self._refuse(src, rid, f"not authorised for {capability}")
        return False

    def _admit(self, src: NodeID, capability: str, rid: str, *,
               job: bool = True) -> bool:
        """The ledger, then whether there is room to do it and to answer.

        Asked before anything is counted or started. Work taken on with no room
        for it used to vanish: the operator waited on an answer nobody was going
        to send, and the slot it had been counted against never came back."""
        if not self._authorised(src, capability, rid):
            return False
        if self._outbox.congested(src) or (job and self._crowded(src)):
            self._refuse(src, rid, "that node is busy — ask again in a moment")
            return False
        return True

    # ======================================================================
    # Enrolment
    # ======================================================================

    async def request_enrolment(self, target: NodeID, *, caps: list[str],
                                label: str = "") -> bool:
        """Operator side: ask ``target`` to let us manage it. The target raises a
        notification; a human there accepts or denies."""
        caps = clean_caps(caps)
        if not caps:
            return False
        self.state.add_pending_out(target.raw.hex(), caps=caps, label=label)
        await self._send(target, self._signed_frame(
            ENROL_REQUEST, target, PURPOSE_ENROL,
            {"caps": caps, "label": clean_label(label)}))
        return True

    def _on_enrol_request(self, src: NodeID, principal, document: dict) -> None:
        """Agent side: park the request for a human. We never auto-accept — an
        enrolment is a standing grant of remote execution."""
        caps = clean_caps(document.get("caps"))
        if not caps:
            return
        node_hex = src.raw.hex()
        # An operator we already trust asking for more is the same decision as a
        # stranger asking for the first time: a human here answers it. There is
        # no path that widens a grant without one, or the whole ladder collapses
        # to whatever the least capability lets an attacker reach.
        held = clean_caps((self.state.operator(node_hex) or {}).get("caps"))
        entry = self.state.add_pending_in(
            node_hex, principal.public_key, caps=caps,
            label=clean_label(document.get("label")),
            proof=document.get("_proof", b""), have=held,
            near=node_hex in self._neighbours)
        if entry is not None:
            self._emit(EnrolRequested(src, caps, entry["label"]))

    async def approve_enrolment(self, node_hex: str,
                                caps: list[str] | None = None) -> bool:
        """Agent side: a human accepted. ``caps`` may narrow — never widen — what
        was asked for, so approving cannot grant more than the request showed.

        Only ``None`` means "as asked". An empty list is somebody who unticked
        everything, and a name nobody knows is a typo: both are refused, and the
        request stays where it was, waiting for an answer that can be read."""
        chosen = None if caps is None else exact_caps(caps)
        if caps is not None and not chosen:
            return False
        waiting = next((entry for entry in self.state.pending_in()
                        if entry["id"] == node_hex), None)
        if waiting is None:
            return False
        asked = clean_caps(waiting.get("caps"))
        granted = asked if chosen is None else [c for c in chosen if c in asked]
        if not granted:
            return False
        pending = self.state.take_pending_in(node_hex)
        if pending is None:
            return False
        try:
            public_key = bytes.fromhex(pending.get("pub", ""))
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        try:
            proof = base64.b64decode(pending.get("proof") or "", validate=True)
        except (ValueError, TypeError):
            proof = b""
        if self.state.add_operator(node_hex, public_key, caps=granted,
                                   label=pending.get("label", ""),
                                   proof=proof) is None:
            return False
        # An operator asking for more may come out of it with less: what they
        # had open under a right this answer left out ends with it.
        self._drop_grants_to(target, granted)
        await self._send(target, self._signed_frame(
            ENROL_GRANT, target, PURPOSE_GRANT,
            {"caps": granted, "label": self.facts.hostname or ""}))
        return True

    async def deny_enrolment(self, node_hex: str, reason: str = "") -> bool:
        if self.state.take_pending_in(node_hex) is None:
            return False
        try:
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        await self._send(target, self._signed_frame(
            ENROL_DENY, target, PURPOSE_GRANT, {"reason": str(reason)[:256]}))
        return True

    def _on_enrol_grant(self, src: NodeID, principal, document: dict) -> None:
        """Operator side: the node accepted. Keep the signed grant — it is the
        proof this node really consented, verifiable long after the fact."""
        caps = clean_caps(document.get("caps"))
        node_hex = src.raw.hex()
        # Only a node we actually asked can grant us anything: an unsolicited
        # grant is either noise or an attempt to plant an entry in our list.
        # A node we already manage may restate its grant, which is how a human
        # over there adding or removing one of our rights reaches us.
        if caps and self.state.withdrawn(node_hex):
            # An answer to a request we took back, from a machine that had not
            # heard — or runs a version that cannot take one back. Left alone it
            # would go on believing we manage it.
            self.state.add_notice(node_hex, "gave-up")
            self._telling.pop(node_hex, None)
            self._spawn(self._tell(node_hex))
            return
        if document.get("caps") == []:
            # The same restatement with nothing left in it. It answers no
            # request of ours, so one still waiting over there keeps waiting.
            if self.state.remove_managed(node_hex):
                self._drop_reach_into(src)
                self._emit(Revoked(src, "managed"))
            return
        asked = self.state.drop_pending_out(node_hex)
        known = self.state.managed_one(node_hex) is not None
        if not caps or not (asked or known):
            return
        self.state.add_managed(node_hex, caps=caps,
                               label=clean_label(document.get("label")),
                               grant=document.get("_proof", b"")
                               or self.state.grant_proof(node_hex))
        if not asked:
            self._emit(CapsChanged(src, caps, "managed"))
            return
        self._emit(EnrolAnswered(src, True, caps))
        if self._auto_status:
            self._spawn(self.request_status(src))

    def _on_enrol_deny(self, src: NodeID, principal, document: dict) -> None:
        self.state.drop_pending_out(src.raw.hex())
        self._emit(EnrolAnswered(src, False,
                                 reason=str(document.get("reason", ""))[:256]))

    async def revoke(self, node_hex: str) -> bool:
        """Drop a relationship in whichever direction it exists, and tell the
        other side so it stops trying.

        Both directions, because that is what a person pressing *Revoke* asked
        for. Rights running out in one direction is :meth:`_end_operator` or
        :meth:`_end_managed`, never this."""
        dropped = (self.state.remove_operator(node_hex)
                   | self.state.remove_managed(node_hex))
        withdrawn = self.state.drop_pending_out(node_hex)
        try:
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return bool(dropped or withdrawn)
        if not dropped:
            # A request nobody answered yet, taken back. Said, or a human over
            # there may still accept it and believe we manage their machine.
            if withdrawn:
                await self._end(target, "withdrawn")
            return withdrawn
        # What the grant had opened goes with it. A revocation that only stops
        # the *next* shell, or leaves a console session live until it idles
        # out, has not revoked anything an operator is currently using.
        self._drop_grants_to(target)
        self._drop_reach_into(target)
        await self._end(target, "revoke")
        return True

    # -- saying that something ended, until it is heard -------------------

    def _ending(self, target: NodeID, kind: str) -> bytes:
        """The frame that says one ending, in words every version reads.

        ``ENROL_REVOKE`` ends both halves. ``ENROL_GRANT`` with nothing in it:
        that node may no longer act on us. ``ENROL_NARROW`` with nothing in it:
        we no longer act on it — and ``withdraw`` adds that a request of ours
        still waiting there is taken back, which older versions pass over."""
        if kind == "revoke":
            return self._signed_frame(ENROL_REVOKE, target, PURPOSE_GRANT, {})
        if kind == "ended":
            return self._signed_frame(
                ENROL_GRANT, target, PURPOSE_GRANT,
                {"caps": [], "label": self.facts.hostname or ""})
        document = {"caps": []}
        if kind == "withdrawn":
            document["withdraw"] = True
        return self._signed_frame(ENROL_NARROW, target, PURPOSE_NARROW, document)

    async def _end(self, target: NodeID, kind: str) -> None:
        """Say it now, and keep it to say again: that machine may be off."""
        node_hex = target.raw.hex()
        self.state.add_notice(node_hex, kind)
        self._telling[node_hex] = [0, time.monotonic() + NOTICE_FIRST,
                                   time.monotonic()]
        await self._send(target, self._ending(target, kind))

    async def _tell_notices(self) -> None:
        now, waiting = time.monotonic(), self.state.notices()
        for node_hex in [key for key in self._telling if key not in waiting]:
            del self._telling[node_hex]
        for node_hex in waiting:
            said = self._telling.setdefault(node_hex,
                                            [0, now + NOTICE_FIRST, 0.0])
            if now < said[1]:
                continue
            said[0] += 1
            said[1] = now + min(NOTICE_MAX, NOTICE_FIRST * 3 ** min(said[0], 9))
            said[2] = now
            await self._tell(node_hex)

    async def _tell(self, node_hex: str) -> None:
        """Say an ending again, and ask something behind it.

        Nothing confirms an ending in any version so far, but every one answers
        a question from somebody it does not obey with "not authorised" — and
        that answer comes after the ending was read, on the same path."""
        kind = self.state.notice(node_hex)
        if not kind:
            return
        target = NodeID.from_hex(node_hex)
        await self._send(target, self._ending(target, kind))
        rid = self._new_rid(target, "notice", quiet=True)
        await self._send(target, self._signed_frame(
            STATUS_REQUEST, target, PURPOSE_BY_CAP["status"], {"rid": rid}))

    def _heard_from(self, src: NodeID) -> None:
        """That machine is there: what it still has to be told need not wait."""
        said = self._telling.get(src.raw.hex())
        if said is not None:
            said[1] = min(said[1], max(time.monotonic(),
                                       said[2] + NOTICE_AT_LEAST))

    async def _end_operator(self, node_hex: str) -> bool:
        """The last right that node held here is gone; what we hold there is not.

        ``ENROL_REVOKE`` means both halves to every version that reads it, so it
        is only sent when there is a single half. Otherwise the grant is restated
        empty: a version that does not know that says nothing and keeps showing
        buttons this node refuses, which costs less than a relationship it was
        never asked to end."""
        try:
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if not self.state.remove_operator(node_hex):
            return False
        self._drop_grants_to(target)
        await self._end(target, "revoke" if self.state.managed_one(node_hex) is None
                        else "ended")
        return True

    async def _end_managed(self, node_hex: str) -> bool:
        """We gave up our last right on that node; what it holds here stays.

        An empty ``ENROL_NARROW`` says exactly that, to old versions too: it is
        intersected with what we hold there and can touch nothing else."""
        try:
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if not self.state.remove_managed(node_hex):
            return False
        self._drop_reach_into(target)
        await self._end(target, "gave-up")
        return True

    def _on_revoke(self, src: NodeID, principal, document: dict) -> None:
        node_hex = src.raw.hex()
        ended = (self.state.remove_operator(node_hex)
                 | self.state.remove_managed(node_hex))
        self.state.take_pending_in(node_hex)      # they are not asking any more
        self._drop_grants_to(src)
        self._drop_reach_into(src)
        if ended:                                 # said again, it is not news
            self._emit(Revoked(src))

    def _drop_grants_to(self, src: NodeID, held=()) -> None:
        """End whatever ``src`` opened here under a right it no longer holds.

        ``held`` is what it still holds. A right that has just been taken away
        must not survive in something opened while it still held — otherwise
        revoking it only stops the *next* one."""
        held = effective_caps(list(held))
        if "shell" not in held:
            self._drop_shells_of(src)
            self._drop_uploads_of(src)
        if "passwordless" not in held or "manage" not in held:
            self._drop_granted_sessions_of(src)
        node_hex = src.raw.hex()
        if "logs" not in held:
            self._log_followers.pop(node_hex, None)
        if "links" not in held:
            self._link_followers.pop(node_hex, None)

    def _drop_reach_into(self, src: NodeID) -> None:
        """Forget what *we* had open on a node that is no longer ours to manage.

        The other half of :meth:`_drop_grants_to`, and kept apart from it: what
        a node may do here says nothing about what we may do there."""
        for sid, owner in list(self._open_shells.items()):
            if owner == src:
                self._open_shells.pop(sid, None)
        node_hex = src.raw.hex()
        self._log_follows.pop(node_hex, None)
        self._link_follows.pop(node_hex, None)

    def _drop_shells_of(self, src: NodeID) -> None:
        """Hang up every shell this peer has open on us."""
        for sid, shell in list(self._shells.items()):
            if shell.owner == src:
                self._close_shell(sid, status=-1)

    # -- changing the rights on a standing relationship -------------------

    async def request_capabilities(self, target: NodeID, caps: list[str]) -> bool:
        """Operator side: ask a node we already manage for extra rights.

        It is the ordinary enrolment request carrying the *whole* set we want,
        so the human over there sees one list to accept or narrow — and so this
        cannot become a second, quieter way in."""
        entry = self.state.managed_one(target.raw.hex())
        if entry is None:
            return False
        held = clean_caps(entry.get("caps"))
        want = clean_caps(held + clean_caps(caps))
        if want == held:
            return False
        return await self.request_enrolment(target, caps=want,
                                            label=clean_label(entry.get("label")))

    async def drop_capabilities(self, node_hex: str, caps: list[str]) -> bool:
        """Operator side: give rights up on a node we manage.

        Unilateral by design — nobody needs to approve holding *less* — and it
        takes effect here first, so a node that never hears us still ends up
        with less than we could use."""
        entry = self.state.managed_one(node_hex)
        if entry is None:
            return False
        giving = set(clean_caps(caps))
        keep = [cap for cap in clean_caps(entry.get("caps")) if cap not in giving]
        if len(keep) == len(entry.get("caps") or []):
            return False
        if not keep:
            return await self._end_managed(node_hex)
        try:
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        self.state.add_managed(node_hex, caps=keep,
                               label=clean_label(entry.get("label")),
                               grant=self.state.grant_proof(node_hex))
        self._emit(CapsChanged(target, keep, "managed"))
        await self._send(target, self._signed_frame(
            ENROL_NARROW, target, PURPOSE_NARROW, {"caps": keep}))
        return True

    def _on_cap_narrow(self, src: NodeID, principal, document: dict) -> None:
        """Agent side: an operator handing a right back.

        ``narrow_only`` is what makes this safe to accept without a human: the
        set is intersected with what they already hold, so the worst a forged or
        replayed frame can do is take rights away from its own sender."""
        caps = clean_caps(document.get("caps"))
        node_hex = src.raw.hex()
        if document.get("withdraw") is True:
            self.state.take_pending_in(node_hex)
        result = self.state.set_operator_caps(node_hex, caps, narrow_only=True)
        if result is None:
            return
        self._drop_grants_to(src, result)
        if not result:
            self._emit(Revoked(src, "operator"))
            return
        self._emit(CapsChanged(src, result, "operator"))

    async def set_operator_capabilities(self, node_hex: str,
                                        caps: list[str]) -> bool:
        """Agent side, driven by a human here: set what an operator may do.

        This is the only way a grant grows, and it is deliberately local: the
        person changing it is on the machine that bears the consequence."""
        # An empty list means "cut them off"; anything we did not understand
        # whole — a typo, no list at all — must not be read as one.
        wanted = exact_caps(caps)
        if wanted is None or self.state.operator(node_hex) is None:
            return False
        if not wanted:
            return await self._end_operator(node_hex)
        caps = wanted
        result = self.state.set_operator_caps(node_hex, caps)
        if not result:
            return False
        try:
            target = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        self._drop_grants_to(target, result)
        self._emit(CapsChanged(target, result, "operator"))
        # Tell them, so their own list stops offering buttons that would now be
        # refused — and starts offering one that would not.
        await self._send(target, self._signed_frame(
            ENROL_GRANT, target, PURPOSE_GRANT,
            {"caps": result, "label": self.facts.hostname or ""}))
        return True

    # -- pre-authorisation (a machine we provisioned coming online) --------

    async def claim_preauth(self, document: dict,
                            console_password: str | None = None) -> bool:
        """Agent side, first start after provisioning: adopt the operator whose
        key arrived over the SSH channel, then prove to them that *this* mesh
        identity is the machine they just installed.

        ``console_password`` is the password this console generated, if it
        did. It goes to the operator in the same signed, end-to-end encrypted
        frame: they are the one person who has to be able to log in, and they
        already hold more than it opens."""
        operator_id = document["operator_id"]
        caps = clean_caps(document.get("capabilities"))
        if not caps:
            return False
        node_hex = operator_id.hex()
        if self.state.add_operator(node_hex, document["operator_pub"], caps=caps,
                                   label=clean_label(document.get("label"))) is None:
            return False
        target = NodeID(operator_id)
        claim = {"token": document["token"].hex(), "caps": caps,
                 "host": self.facts.hostname or ""}
        if _clean_console_password(console_password):
            claim["console_password"] = console_password
        await self._send(target, self._signed_frame(
            PREAUTH_CLAIM, target, PURPOSE_PREAUTH, claim))
        return True

    def _on_preauth_claim(self, src: NodeID, principal, document: dict) -> None:
        """Operator side: match the token against a provisioning run we started.
        That binds a brand-new mesh identity to a machine we installed, without
        a human having to confirm anything on a headless box."""
        token_hex = document.get("token")
        if not isinstance(token_hex, str) or len(token_hex) != fleet_provision.TOKEN_LEN * 2:
            return
        try:
            token = bytes.fromhex(token_hex)
        except ValueError:
            return
        record = self.state.take_provisioned(fleet_provision.token_digest(token))
        if record is None:
            return          # unknown or already-claimed token — ignore
        caps = _granted_of(record.get("caps"), document.get("caps"))
        label = clean_label(record.get("label")) or clean_label(document.get("host"))
        self.state.add_managed(src.raw.hex(), caps=caps, label=label)
        self._emit(NodeAdopted(src, str(record.get("host", ""))[:128], label,
                               _clean_console_password(
                                   document.get("console_password"))))
        if self._auto_status:
            self._spawn(self.request_status(src))

    # ======================================================================
    # Remote console (capability "manage")
    # ======================================================================
    # The operator's browser talks to its *own* console, which relays the call
    # here, which replays it against the console of the target node. Two keys
    # are needed and they are held by different people: the mesh grant (given by
    # a human on the target) and the target's console password (typed by the
    # operator). Neither alone opens anything.

    async def console_call(self, target: NodeID, method: str, path: str,
                           body: bytes | None = None,
                           token: str | None = None,
                           then: str | None = None) -> tuple:
        """Operator side: run one console call on ``target``.

        Returns ``(status, content_type, body)``. Raises ``ConsoleProxyError``
        when the call could not be delivered — which is *not* the same as the
        remote console answering 403."""
        if body is not None and len(body) > CONSOLE_REQ_MAX:
            raise ConsoleProxyError(
                "that request is too large to send over the mesh — do it from "
                "the node itself")
        if len(path) > CONSOLE_PATH_MAX:
            raise ConsoleProxyError("path too long")
        rid = self._new_rid(target, "console")
        loop = asyncio.get_running_loop()
        entry = {"future": loop.create_future(), "chunks": [], "size": 0,
                 "status": 0, "ctype": "application/json"}
        while len(self._console_calls) >= MAX_INFLIGHT:
            stale = next(iter(self._console_calls))
            self._fail_console(stale, "dropped: too many calls in flight")
        self._console_calls[rid] = entry
        document = {"rid": rid, "method": method, "path": path}
        if token:
            document["token"] = token
        if then:
            document["node"] = then
        if body:
            document["body"] = base64.b64encode(body).decode("ascii")
        await self._send(target, self._signed_frame(
            CONSOLE_REQUEST, target, PURPOSE_BY_CAP["manage"], document))
        try:
            return await asyncio.wait_for(entry["future"], CONSOLE_TIMEOUT)
        except asyncio.TimeoutError:
            raise ConsoleProxyTimeout("that node did not answer in time") from None
        finally:
            self._console_calls.pop(rid, None)
            self._inflight.forget(rid)

    def _fail_console(self, rid: str, message: str) -> None:
        entry = self._console_calls.pop(rid, None)
        if entry and not entry["future"].done():
            entry["future"].set_exception(ConsoleProxyError(message))
        future = self._session_calls.pop(rid, None)
        if future is not None and not future.done():
            future.set_exception(ConsoleProxyError(message))

    # -- a session with no password (capability "passwordless") -----------
    #
    # A machine an operator provisioned has a console password nobody typed: it
    # was generated on first start and printed to a log on a box with no screen.
    # `manage` alone therefore opens a channel whose second key does not exist.
    # This is that second key, given the same way as every other right — by a
    # human on the target, or by the pre-authorisation that stands in for one on
    # a machine they just installed — and it is *only* a way past the password:
    # the mesh session, the ledger entry and a fresh signature are all still
    # required, and the session that comes back is an ordinary console session,
    # with the same expiry and revoked by the same password change.

    async def console_session(self, target: NodeID) -> str:
        """Operator side: obtain a console session on ``target``, no password.

        Returns the session token. Raises ``ConsoleProxyError`` when the node
        refused or never answered — a refusal here means the grant is not
        there, which is a different fact from "that password was wrong"."""
        rid = self._new_rid(target, "session")
        loop = asyncio.get_running_loop()
        while len(self._session_calls) >= MAX_INFLIGHT:
            self._fail_console(next(iter(self._session_calls)),
                               "dropped: too many calls in flight")
        future: asyncio.Future = loop.create_future()
        self._session_calls[rid] = future
        await self._send(target, self._signed_frame(
            CONSOLE_SESSION, target, PURPOSE_BY_CAP["passwordless"],
            {"rid": rid}))
        try:
            return await asyncio.wait_for(future, CONSOLE_TIMEOUT)
        except asyncio.TimeoutError:
            raise ConsoleProxyTimeout("that node did not answer in time") from None
        finally:
            self._session_calls.pop(rid, None)
            self._inflight.forget(rid)

    def _on_console_session(self, src: NodeID, principal, document: dict) -> None:
        """Agent side: mint one session for an operator granted the right.

        Both capabilities are required, and neither implies the other: without
        ``manage`` the token opens nothing here anyway, and minting one that
        could only be spent somewhere else is a secret handed out for no
        reason."""
        rid = _rid(document)
        if not self._admit(src, "passwordless", rid, job=False):
            return
        if not self._authorised(src, "manage", rid):
            return
        console = self._local_console
        if console is None or not console.available:
            self._fail(src, rid, "this node has no console to manage")
            return
        try:
            token = console.issue_session()
        except fleet_console.ConsoleError as exc:
            self._fail(src, rid, str(exc))
            return
        except Exception:                       # noqa: BLE001 — never crash a handler
            self._fail(src, rid, "the console issued no session")
            return
        # Remembered so the grant can be taken back with its consequences: a
        # revocation that leaves a live session open has revoked nothing until
        # it idles out. Bounded, oldest first — a peer asking again and again
        # must not grow a list here.
        held = self._granted_sessions.setdefault(src.raw.hex(), [])
        held.append(token)
        while len(held) > MAX_GRANT_SESSIONS:
            console.revoke_session(held.pop(0))
        self._reply(src, CONSOLE_SESSION_ISSUED, {"rid": rid, "token": token})

    def _drop_granted_sessions_of(self, src: NodeID) -> None:
        """End every passwordless session this peer holds on us."""
        held = self._granted_sessions.pop(src.raw.hex(), None)
        if not held or self._local_console is None:
            return
        for token in held:
            self._local_console.revoke_session(token)

    def _on_console_session_issued(self, src: NodeID, document: dict) -> None:
        if not self._claim_inflight(src, document, "session"):
            return
        future = self._session_calls.pop(_rid(document), None)
        if future is None or future.done():
            return
        token = document.get("token")
        if not isinstance(token, str) or not 0 < len(token) <= 256:
            future.set_exception(ConsoleProxyError("that node sent no session"))
            return
        future.set_result(token)

    def _on_console_request(self, src: NodeID, principal, document: dict) -> None:
        """Agent side: replay one call against our own console."""
        rid = _rid(document)
        if not self._admit(src, "manage", rid):
            return
        console = self._local_console
        if console is None or not console.available:
            self._fail(src, rid, "this node has no console to manage")
            return
        method = str(document.get("method", ""))[:8].upper()
        path = str(document.get("path", ""))[:CONSOLE_PATH_MAX]
        if method not in ("GET", "POST"):
            self._fail(src, rid, "unsupported method")
            return
        # The grants, read here and from the ledger — never from the document
        # that arrived. A peer describes what it wants done; what it is allowed
        # to ask for is ours to say, and saying it once, at the door, is what
        # keeps `govern`, `apps` and `full` from becoming words a caller writes.
        key = src.raw.hex()
        grants = {cap: self.state.allows(key, cap)
                  for cap in ("govern", "apps", "full")}
        refusal = console_path_refusal(path, apps=grants["apps"],
                                       full=grants["full"])
        if refusal:
            self._fail(src, rid, refusal)
            return
        # The next hop, when the operator reaches *through* this node to one it
        # manages. Only ever under `full`: anything less and this node is not a
        # jump host.
        then = document.get("node")
        if then is not None:
            if not grants["full"]:
                self._fail(src, rid, "reaching on through this node needs the "
                                     "full capability")
                return
            then = str(then).strip().lower()
            if not _is_node_hex(then):
                self._fail(src, rid, "bad node id")
                return
        body = None
        raw = document.get("body")
        if raw is not None:
            try:
                body = base64.b64decode(str(raw), validate=True)
            except (ValueError, TypeError):
                self._fail(src, rid, "malformed body")
                return
            if len(body) > CONSOLE_REQ_MAX:
                self._fail(src, rid, "request too large")
                return
        token = document.get("token")
        token = str(token)[:256] if isinstance(token, str) else None
        # A peer cannot make us open an unbounded number of local sockets.
        if self._console_hosted.get(key, 0) >= MAX_CONSOLE_CALLS:
            self._fail(src, rid, "too many calls in flight")
            return
        self._spawn(self._run_console_call(src, rid, method, path, body, token,
                                           grants, then),
                    _hold(self._console_hosted, key), peer=src)

    async def _run_console_call(self, src: NodeID, rid: str, method: str,
                                path: str, body: bytes | None,
                                token: str | None, grants=None,
                                then: str | None = None) -> None:
        grants = grants or {}
        try:
            status, ctype, payload = await fleet_console.bounded(
                lambda: self._local_console.call(
                    method, path, body, token,
                    govern=bool(grants.get("govern")),
                    apps=bool(grants.get("apps")),
                    full=bool(grants.get("full")), node=then),
                fleet_console.CALL_TIMEOUT)
        except fleet_console.ConsoleError as exc:
            status, ctype = 502, "application/json"
            payload = fleet_console.error_body(str(exc))
        except Exception:                       # noqa: BLE001 — never crash a handler
            status, ctype = 502, "application/json"
            payload = fleet_console.error_body("console call failed")
        # Truncating would hand back half a JSON document and no explanation;
        # say what happened instead.
        if len(payload) > CONSOLE_RESP_MAX:
            status, ctype = 502, "application/json"
            payload = fleet_console.error_body("that answer is too large to relay")
        # Chunked: one console snapshot on a busy node does not fit a frame.
        seq = 0
        while True:
            piece = payload[seq * CONSOLE_CHUNK:(seq + 1) * CONSOLE_CHUNK]
            more = len(payload) > (seq + 1) * CONSOLE_CHUNK
            self._reply(src, CONSOLE_REPLY, {
                "rid": rid, "status": status, "ctype": str(ctype)[:128],
                "seq": seq, "more": more,
                "body": base64.b64encode(piece).decode("ascii")})
            if not more:
                return
            seq += 1

    def _on_console_reply(self, src: NodeID, document: dict) -> None:
        """Operator side: gather the chunks of one answer."""
        rid = _rid(document)
        entry = self._console_calls.get(rid)
        if entry is None:
            return
        if self._inflight.find(src, rid, "console") is None:
            return                      # not an answer to a call we made to them
        try:
            piece = base64.b64decode(str(document.get("body", "")), validate=True)
        except (ValueError, TypeError):
            self._fail_console(rid, "malformed answer")
            return
        entry["size"] += len(piece)
        if entry["size"] > CONSOLE_RESP_MAX:
            self._fail_console(rid, "that answer is too large to relay")
            return
        entry["chunks"].append(piece)
        try:
            entry["status"] = int(document.get("status", 502))
        except (TypeError, ValueError):
            entry["status"] = 502
        entry["ctype"] = str(document.get("ctype", "application/json"))[:128]
        if document.get("more"):
            return
        self._inflight.forget(rid)
        future = entry["future"]
        if not future.done():
            future.set_result((entry["status"], entry["ctype"],
                               b"".join(entry["chunks"])))

    # ======================================================================
    # Status
    # ======================================================================

    async def request_status(self, target: NodeID) -> str:
        rid = self._new_rid(target, "status")
        await self._send(target, self._signed_frame(
            STATUS_REQUEST, target, PURPOSE_BY_CAP["status"], {"rid": rid}))
        return rid

    def _on_status_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "status", rid):
            return
        self._spawn(self._send_status(src, rid), peer=src)

    async def _send_status(self, src: NodeID, rid: str) -> None:
        try:
            status = await fleet_host.status(self.facts)
        except fleet_host.HostBusy as exc:
            self._fail(src, rid, str(exc))
            return
        self._reply(src, STATUS_REPORT, {"rid": rid, "status": status})

    def _on_status_report(self, src: NodeID, document: dict) -> None:
        if not self._claim_inflight(src, document, "status"):
            return
        status = clean_status(document.get("status"))
        if status is None:
            self._emit(Failure(src, _rid(document),
                               "that node sent a status nobody can read"))
            return
        self.state.record_status(src.raw.hex(), status)
        self._emit(StatusReceived(src, status, _rid(document)))

    # ======================================================================
    # Logs
    # ======================================================================
    #
    # The one capability whose answer is a *recording of the past*, which is why
    # it is a grant of its own and not a corner of `status`. A log says who this
    # machine talked to and when; handing that over is a decision, and the
    # machine that keeps the log is the one that decides.
    #
    # Two shapes, and one message type for both. A *question* — the ring through
    # filters, or everything after a sequence number — is answered once. A
    # *follow* is a standing answer: lines are pushed as they are recorded,
    # until the follow expires or the operator stops it. A follow is deliberately
    # not a second protocol: a pushed frame is the same reply carrying the same
    # rid, so an operator that never asked receives nothing it can make sense of.
    #
    # Nothing is buffered per follower here either. This node's ring *is* the
    # buffer, so an operator that was away comes back with the last sequence it
    # holds and asks for what it missed — which is what makes this work over a
    # mesh that partitions, rather than only over a link that stays up.

    async def request_logs(self, target: NodeID, *, op: str = "query",
                           seq: int = 0, run: str = "", **filters) -> str:
        """Ask a machine we manage for its log. Returns the request id."""
        rid = self._new_rid(target, "logs")
        document = {"rid": rid, "op": "since" if op == "since" else "query",
                    "seq": max(0, int(seq or 0)), "run": _log_run(run)}
        document.update({key: value for key, value in filters.items()
                         if key in ("level", "source", "topic", "contains",
                                    "since_time", "until_time", "limit")})
        await self._send(target, self._signed_frame(
            LOGS_REQUEST, target, PURPOSE_BY_CAP["logs"], document))
        return rid

    async def follow_logs(self, target: NodeID, on: bool = True, *,
                          level: str = "info", seq: int = 0,
                          run: str = "") -> str:
        """Start or stop being pushed a machine's lines as it records them.

        ``seq`` is what we already hold: a follow that starts by handing back
        what was missed is what makes a reconnection invisible to whoever is
        reading, and asking for it here costs one round trip rather than two."""
        node_hex = target.raw.hex()
        # Asked for again every minute: the last time gives its place to this one.
        self._inflight.forget(self._log_follows.get(node_hex, ""))
        rid = self._new_rid(target, "logs", quiet=not on)
        if on:
            self._log_follows[node_hex] = rid
            while len(self._log_follows) > MAX_INFLIGHT:
                self._log_follows.pop(next(iter(self._log_follows)), None)
        else:
            self._log_follows.pop(node_hex, None)
        await self._send(target, self._signed_frame(
            LOGS_REQUEST, target, PURPOSE_BY_CAP["logs"],
            {"rid": rid, "op": "follow", "on": bool(on),
             "level": str(level or "info")[:8], "seq": max(0, int(seq or 0)),
             "run": _log_run(run)}))
        return rid

    def following(self) -> list[str]:
        """The nodes we are following, as this node believes it."""
        return sorted(self._log_follows)

    def is_log_follow(self, node_hex: str, rid: str) -> bool:
        """Is this the request id of the follow we hold open with that node?"""
        return bool(rid) and self._log_follows.get(node_hex) == rid

    # -- the machine being read -------------------------------------------

    def _on_logs_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        op = str(document.get("op") or "query")
        if op == "follow" and not document.get("on"):
            # Before the door, not after: being too busy to answer is no reason
            # to go on sending what they just asked us to stop sending.
            self._log_followers.pop(src.raw.hex(), None)
        if not self._admit(src, "logs", rid):
            return
        if op == "follow":
            self._spawn(self._set_log_follower(src, rid, document), peer=src)
            return
        if op not in ("query", "since"):
            self._fail(src, rid, "no such log operation")
            return
        self._spawn(self._run_logs(src, rid, op, document), peer=src)

    async def _run_logs(self, src: NodeID, rid: str, op: str,
                        document: dict) -> None:
        """One question about our log, answered from the node's own ring.

        Read through the connector like everything else this app touches, which
        means it needs the node's `logs` grant — an app is not trusted with the
        machine's diary because it happens to be the fleet app."""
        asked = {key: document[key] for key in
                 ("level", "source", "topic", "contains", "since_time",
                  "until_time")
                 if key in document}
        asked["limit"] = MAX_LOG_LINES
        try:
            if op == "since":
                answer = await self._client.logs_since(
                    max(0, int(document.get("seq") or 0)),
                    run=_log_run(document.get("run")), **asked)
            else:
                answer = await self._client.logs_query(**asked)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fail(src, rid, "this node's log is unavailable")
            return
        if not self._authorised(src, "logs", rid):
            return          # taken back while the ring was being read
        if not isinstance(answer, dict) or answer.get("refused"):
            self._fail(src, rid, "this node has not granted its fleet app the "
                                 "right to read its log")
            return
        self._reply(src, LOGS_REPLY,
                    {"rid": rid, "op": op, "ok": True,
                     "lines": answer.get("lines") or [],
                     "lost": int(answer.get("lost") or 0),
                     "seq": int(answer.get("seq") or 0),
                     "run": _log_run(answer.get("run")),
                     "matched": int(answer.get("matched") or 0)},
                    "lines")

    async def _set_log_follower(self, src: NodeID, rid: str,
                                document: dict) -> None:
        node_hex = src.raw.hex()
        if not document.get("on"):
            self._log_followers.pop(node_hex, None)
            self._reply(src, LOGS_REPLY, {"rid": rid, "op": "follow",
                                          "ok": True, "following": False})
            return
        if (node_hex not in self._log_followers
                and len(self._log_followers) >= MAX_LOG_FOLLOWERS):
            self._fail(src, rid, "too many consoles are following this log")
            return
        if not await self._start_log_pump():
            self._fail(src, rid, "this node has not granted its fleet app the "
                                 "right to read its log")
            return
        if not self._authorised(src, "logs", rid):
            return          # taken back while the subscription was being opened
        self._log_followers[node_hex] = {
            "id": src, "rid": rid,
            "level": str(document.get("level") or "info")[:8],
            "until": time.monotonic() + LOG_FOLLOW_TTL,
        }
        self._reply(src, LOGS_REPLY, {"rid": rid, "op": "follow", "ok": True,
                                      "following": True,
                                      "ttl": LOG_FOLLOW_TTL})
        # What they missed, before anything new: a follow that begins at "now"
        # leaves a hole exactly where the operator stopped being able to look.
        # Sent as a *push* under the follow's own rid, because that is what the
        # far side is now expecting on it — answering it as a question would be
        # an answer to a question the operator's book has already closed.
        await self._push_backlog(src, rid, document.get("seq"),
                                 _log_run(document.get("run")))

    async def _push_backlog(self, src: NodeID, rid: str, seq,
                            run: str = "") -> None:
        """Hand a new follower what its ring missed. Best effort: a follow that
        is live is worth more than the backlog, so this never un-does it.

        ``run`` is the run the follower's number came from: after this machine
        restarted (an update ends in that), the number is from another life and
        the backlog is this run's from the start — it used to be "everything
        after 5000" asked of a ring at 3, which is nothing."""
        try:
            answer = await self._client.logs_since(
                max(0, int(seq or 0)), run=run, limit=MAX_LOG_LINES)
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        lines = answer.get("lines") if isinstance(answer, dict) else None
        if not lines and not (isinstance(answer, dict) and answer.get("lost")):
            return
        self._reply(src, LOGS_REPLY,
                    {"rid": rid, "op": "push", "ok": True,
                     "lines": lines or [],
                     "run": _log_run(answer.get("run")),
                     "lost": int(answer.get("lost") or 0)}, "lines")

    async def _start_log_pump(self) -> bool:
        """Subscribe to the node's lines, once, for however many followers."""
        if self._log_pump is not None and not self._log_pump.done():
            return True
        try:
            if not await self._client.logs_watch(True, level="debug"):
                return False
        except Exception:
            return False
        self._log_pump = asyncio.create_task(self._log_loop())
        return True

    async def _log_loop(self) -> None:
        """Hand the node's new lines to whoever is following.

        Polled rather than woken: the connector client has one reader, and a
        second coroutine waiting on the same event as `recv` is a lost wake-up
        — which here would be a follower that silently stops receiving. A
        quarter of a second is imperceptible on a log and free on a node that
        is saying nothing.

        It ends **itself** when the last follower goes, rather than being
        cancelled by whoever noticed: a task that cancels itself never reaches
        the line that unsubscribes, so the node would have gone on compressing
        and queueing lines for nobody."""
        try:
            while self._log_followers:
                await asyncio.sleep(0.25)
                self._push_to_followers(self._take_lines())
        except asyncio.CancelledError:
            raise
        finally:
            self._log_pump = None
            try:
                await self._client.logs_watch(False)
            except Exception:
                pass      # the subscription dies with the connection anyway

    def _take_lines(self) -> list:
        batch = []
        while len(batch) < LOG_LINES_PER_PUSH:
            line = self._client.next_log()
            if line is None:
                break
            batch.append(line)
        return batch

    def _push_to_followers(self, batch) -> None:
        """One turn: drop the follows that have run out, push to the rest.

        The grant is read again for every push. Taking a right back already ends
        its follow; this is what makes that true whatever path took it."""
        now = time.monotonic()
        for node_hex, entry in list(self._log_followers.items()):
            if entry["until"] <= now or not self.state.allows(node_hex, "logs"):
                self._log_followers.pop(node_hex, None)
                continue
            if not batch:
                continue
            floor = logbook.rank(entry["level"])
            wanted = [line for line in batch
                      if logbook.rank(line.get("level")) >= floor]
            if wanted:
                document = {"rid": entry["rid"], "op": "push", "ok": True,
                            "run": _log_run(getattr(self._client, "log_run",
                                                    "")),
                            "lines": wanted}
                # Pushes that gave way on a slow link are owned up to in the
                # next one: the page then shows a gap where there is a gap.
                lost = entry.pop("lost", 0)
                if lost:
                    document["lost"] = lost
                self._reply(entry["id"], LOGS_REPLY, document, "lines",
                            stream=True,
                            dropped=_lost_from(entry, len(wanted) + lost))

    # -- the operator reading ---------------------------------------------

    def _on_logs_reply(self, src: NodeID, document: dict) -> None:
        rid = _rid(document)
        lines = document.get("lines")
        lines = [line for line in lines if isinstance(line, dict)][:MAX_LOG_LINES] \
            if isinstance(lines, list) else []
        if document.get("op") == "push":
            # Unsolicited unless it carries the rid of the follow *we* opened
            # with this node. Anything else is a machine pushing us lines we
            # never asked for, which is the one thing this shape could become.
            if self._log_follows.get(src.raw.hex()) != rid:
                return
            self._emit(LogsReceived(src, rid, lines, pushed=True,
                                    lost=int(document.get("lost") or 0),
                                    run=_log_run(document.get("run"))))
            return
        if not self._claim_inflight(src, document, "logs"):
            return
        following = document.get("following")
        self._emit(LogsReceived(
            src, rid, lines, lost=int(document.get("lost") or 0),
            following=bool(following) if following is not None else None,
            run=_log_run(document.get("run"))))

    # ======================================================================
    # Links — the mesh map, past what one node can see
    # ======================================================================
    #
    # A node draws what it measures: its own links. Everything beyond is
    # somebody else's word, and this is how that word is asked for — by name,
    # under a capability of its own, from a machine the operator manages.
    #
    # A *standing* answer rather than a question repeated: what a machine is
    # connected to changes by itself, and a map refreshed on a timer is a map
    # that is wrong between two of them. So a follower is pushed the list when
    # it changes, and anyway every `LINKS_EVERY` seconds so that "nothing has
    # changed" is a thing the map is told rather than something it assumes.

    async def follow_links(self, target: NodeID, on: bool = True) -> str:
        """Be pushed that machine's links as they change, or stop."""
        node_hex = target.raw.hex()
        # Asked for again every few seconds: the last time gives its place to
        # this one, or a machine that is off would fill the book by itself.
        self._inflight.forget(self._link_follows.get(node_hex, ""))
        rid = self._new_rid(target, "links", quiet=True)
        if on:
            self._link_follows[node_hex] = rid
            while len(self._link_follows) > MAX_INFLIGHT:
                self._link_follows.pop(next(iter(self._link_follows)), None)
        else:
            self._link_follows.pop(node_hex, None)
        await self._send(target, self._signed_frame(
            LINKS_REQUEST, target, PURPOSE_BY_CAP["links"],
            {"rid": rid, "op": "follow", "on": bool(on)}))
        return rid

    def following_links(self) -> list[str]:
        return sorted(self._link_follows)

    # -- the machine being asked -------------------------------------------

    def _on_links_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if (document.get("op") == "follow") and not document.get("on"):
            self._link_followers.pop(src.raw.hex(), None)
        if not self._admit(src, "links", rid):
            return
        if str(document.get("op") or "get") == "follow":
            self._spawn(self._set_link_follower(src, rid, document), peer=src)
            return
        self._spawn(self._answer_links(src, rid), peer=src)

    async def _answer_links(self, src: NodeID, rid: str,
                            op: str = "get") -> list | None:
        """This node's own links, read through the connector like everything
        else this app touches — so it needs the node's `links` grant, and says
        so plainly when it does not have it."""
        try:
            answer = await self._client.links()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fail(src, rid, "this node's links are unavailable")
            return None
        if not self._authorised(src, "links", rid):
            return None     # taken back while they were being read
        if not isinstance(answer, dict) or answer.get("refused"):
            self._fail(src, rid, "this node has not granted its fleet app the "
                                 "right to read its links")
            return None
        links = list(answer.get("links") or [])[:MAX_LINK_LINES]
        self._reply(src, LINKS_REPLY,
                    {"rid": rid, "op": op, "ok": True, "links": links}, "links")
        return links

    async def _set_link_follower(self, src: NodeID, rid: str,
                                 document: dict) -> None:
        node_hex = src.raw.hex()
        if not document.get("on"):
            self._link_followers.pop(node_hex, None)
            self._reply(src, LINKS_REPLY, {"rid": rid, "op": "follow",
                                           "ok": True, "following": False})
            return
        if (node_hex not in self._link_followers
                and len(self._link_followers) >= MAX_LINK_FOLLOWERS):
            self._fail(src, rid, "too many consoles are following these links")
            return
        links = await self._answer_links(src, rid, "follow")
        if links is None:
            return          # refused, and said so: no follow on a dead question
        # The follow's own answer *is* the first send, so the pump starts from
        # it. Without this its first turn re-sent the same list a tick later,
        # to every follower, for nothing.
        self._link_said = links
        self._link_said_at = time.monotonic()
        self._link_followers[node_hex] = {
            "id": src, "rid": rid,
            "until": time.monotonic() + LINK_FOLLOW_TTL,
        }
        if self._link_pump is None or self._link_pump.done():
            self._link_pump = asyncio.create_task(self._link_loop())

    async def _link_loop(self) -> None:
        """Push the link list to whoever is following, when it changes.

        Compared rather than streamed: a link list is a state, so what is worth
        a frame is the fact that it is a different one. The unchanged list goes
        out anyway on the slow beat, because "still true" is something a map
        has to be *told* — a map that assumed it would be drawing a mesh nobody
        has confirmed for an hour."""
        try:
            while self._link_followers:
                await asyncio.sleep(LINKS_TICK)
                now = time.monotonic()
                for node_hex, entry in list(self._link_followers.items()):
                    if entry["until"] <= now:
                        self._link_followers.pop(node_hex, None)
                if not self._link_followers:
                    break
                try:
                    answer = await self._client.links()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue
                links = list((answer or {}).get("links") or [])[:MAX_LINK_LINES]
                changed = _link_shape(links) != _link_shape(self._link_said)
                if not changed and now - self._link_said_at < LINKS_EVERY:
                    continue
                self._link_said = links
                self._link_said_at = now
                for node_hex, entry in list(self._link_followers.items()):
                    # Read again after the wait above, for the reason the log
                    # does: a right taken back stops the very next push.
                    if not self.state.allows(node_hex, "links"):
                        self._link_followers.pop(node_hex, None)
                        continue
                    self._reply(entry["id"], LINKS_REPLY,
                                {"rid": entry["rid"], "op": "push", "ok": True,
                                 "links": links}, "links", stream=True)
        except asyncio.CancelledError:
            raise
        finally:
            self._link_pump = None

    # -- the operator reading ---------------------------------------------

    def _on_links_reply(self, src: NodeID, document: dict) -> None:
        rid = _rid(document)
        links = document.get("links")
        links = [link for link in links if isinstance(link, dict)][:MAX_LINK_LINES] \
            if isinstance(links, list) else []
        if document.get("op") == "push":
            if self._link_follows.get(src.raw.hex()) != rid:
                return          # a machine pushing links nobody asked it for
            self._emit(LinksReceived(src, rid, links, pushed=True))
            return
        if not self._claim_inflight(src, document, "links"):
            return
        following = document.get("following")
        self._emit(LinksReceived(
            src, rid, links,
            following=bool(following) if following is not None else None))

    # ======================================================================
    # Invitations minted on another node's behalf
    # ======================================================================
    #
    # An operator holding `manage` could already do this: drive that node's
    # console and press the button. But "let me add somebody to your mesh" and
    # "let me drive your console" are not the same ask, and granting the second
    # to obtain the first is exactly the kind of over-grant this ledger exists
    # to avoid. Hence a capability of its own — and the node that will honour
    # the invitation is the one that mints it, bounds it and can revoke the
    # right at any time.

    async def request_invite(self, target: NodeID, *, ttl: float | None = None,
                             ticket: bool = False) -> str:
        rid = self._new_rid(target, "invite")
        await self._send(target, self._signed_frame(
            INVITE_REQUEST, target, PURPOSE_BY_CAP["invite"],
            {"rid": rid, "ttl": _invite_ttl(ttl), "ticket": bool(ticket)}))
        return rid

    def _on_invite_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "invite", rid):
            return
        if self._mesh_invite is None:
            self._fail(src, rid, "this node cannot issue invitations")
            return
        self._spawn(self._issue_invitation(src, rid, document), peer=src)

    async def _issue_invitation(self, src: NodeID, rid: str,
                                document: dict) -> None:
        """Mint on the operator's behalf, off the receive loop.

        Off it because minting a scannable invitation leaves a rendezvous with a
        relay first — a round trip over the mesh — and the receive loop is not
        somewhere to wait for one."""
        # The operator asked for a window; this node decides what it is worth.
        ttl = _invite_ttl(document.get("ttl"))
        want_ticket = document.get("ticket") is True
        try:
            invitation = await self._mesh_invite(ttl=ttl, ticket=want_ticket)
        except ValueError as exc:
            # The node's own sentence about its own state, written to be read:
            # a membership that has run out is something somebody can act on.
            self._fail(src, rid, "that node could not make an invitation: "
                                 + (str(exc) or "it gave no reason"))
            return
        except Exception as exc:                # noqa: BLE001 — never crash here
            self._fail(src, rid, "that node could not make an invitation "
                                 f"({type(exc).__name__})")
            return
        if not isinstance(invitation, dict) or not invitation.get("code"):
            self._fail(src, rid, "that node could not make an invitation: it "
                                 "has no code to give")
            return
        uris = [uri for uri in (invitation.get("uris") or [])
                if isinstance(uri, str)][:8]
        self._reply(src, INVITE_ISSUED, {
            "rid": rid,
            "uris": uris,
            "code": str(invitation.get("code"))[:64],
            "ticket": str(invitation.get("ticket") or "")[:256],
            "expires_at": float(invitation.get("expires_at") or (time.time() + ttl)),
            "ttl": ttl,
        })

    def _on_invite_issued(self, src: NodeID, document: dict) -> None:
        if not self._claim_inflight(src, document, "invite"):
            return
        code = document.get("code")
        if not isinstance(code, str) or not code:
            self._emit(Failure(src, _rid(document),
                               "that node sent an invitation with no code in it"))
            return
        uris = document.get("uris")
        uris = [uri for uri in uris if isinstance(uri, str)][:8] \
            if isinstance(uris, list) else []
        ticket = document.get("ticket")
        self._emit(InviteIssued(
            src, _rid(document), uris, code[:64],
            ticket[:256] if isinstance(ticket, str) else "",
            _as_time(document.get("expires_at")),
            _invite_ttl(document.get("ttl"))))

    # ======================================================================
    # Update
    # ======================================================================

    async def request_update(self, target: NodeID, stacks=None) -> str:
        """Bring that machine up to date — its packages, and the docker stacks
        this console chose for it.

        The stack list rides the same signed request rather than a second one,
        so "update this machine" stays one act with one proof over its own
        bytes. It is honoured only if that node also granted ``docker``:
        recreating containers is a different power from running a package
        manager, and holding one is not holding the other."""
        rid = self._new_rid(target, "update")
        document = {"rid": rid}
        chosen = clean_stack_names(stacks)
        if chosen:
            document["stacks"] = chosen
        await self._send(target, self._signed_frame(
            UPDATE_REQUEST, target, PURPOSE_BY_CAP["update"], document))
        return rid

    def _on_update_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "update", rid):
            return
        # The second grant, checked separately. An `update` signature carries
        # the stack list in its own bytes, so it cannot be redirected — but the
        # act it asks for is one this node may never have agreed to.
        stacks = clean_stack_names(document.get("stacks"))
        if stacks and not self.state.allows(src.raw.hex(), "docker"):
            stacks = []
        commands = fleet_host.update_plan(self.facts)
        if commands is None and not stacks:
            # The machine's own explanation, not a guess: "sudo said something
            # about a kernel flag" is not something an operator can act on.
            self._fail(src, rid, self.facts.update_blocked
                       or "no package manager, or no path to root")
            return
        self._spawn(self._run_update(src, rid, commands or [], stacks), peer=src)

    async def _run_update(self, src: NodeID, rid: str,
                          commands: list[list[str]],
                          stacks: list[str] | None = None) -> None:
        """Run the host's own upgrade commands, then the chosen stacks,
        streaming output back.

        Each command is an argv list built by :mod:`src.apps.fleet_host` from a
        fixed table — nothing the operator sent reaches it, so there is no
        command string to inject into. A stack name did come from the operator,
        and is charset-checked and bounded before it reaches one."""
        stacks = stacks or []
        ok = True
        status = 0
        started = time.monotonic()
        total = len(commands) + len(stacks)
        done: list[str] = []
        failed = ""
        self._skipped[rid] = 0
        for index, command in enumerate(commands, start=1):
            # Announced before it runs, not after: an update is minutes long and
            # a progress line that only appears once a step is over is not
            # progress, it is a summary.
            self._reply(src, UPDATE_OUTPUT, {
                "rid": rid, "kind": "update", "text": "",
                "step": {"index": index, "total": total,
                         "name": _step_name(command),
                         "elapsed": round(time.monotonic() - started, 1)}})
            status = await self._stream_command(src, rid, command, "update",
                                                UPDATE_OUTPUT, UPDATE_TIMEOUT)
            if status != 0:
                ok = False
                break
        if ok:
            for offset, name in enumerate(stacks):
                index = len(commands) + offset + 1
                self._reply(src, UPDATE_OUTPUT, {
                    "rid": rid, "kind": "update", "text": "",
                    "step": {"index": index, "total": total,
                             "name": f"stack {name}",
                             "elapsed": round(time.monotonic() - started, 1)}})
                try:
                    await self._update_one_stack(name, src, rid)
                    done.append(name)
                except fleet_docker.DockerError as exc:
                    ok, status, failed = False, -1, f"{name}: {exc}"[:200]
                    self._reply(src, UPDATE_OUTPUT,
                                {"rid": rid, "kind": "update",
                                 "text": f"stack {failed}"})
                    break
                except Exception as exc:     # noqa: BLE001 — never crash a job
                    ok, status = False, -1
                    failed = f"{name}: that failed ({type(exc).__name__})"
                    break
        skipped = self._skipped.pop(rid, 0)
        if skipped:
            self._reply(src, UPDATE_OUTPUT, {
                "rid": rid, "kind": "update",
                "text": f"[{skipped} pieces of output skipped: this link is "
                        f"slower than the update talks]"})
        self._reply(src, UPDATE_RESULT, {
            "rid": rid, "ok": ok, "status": status,
            "stacks": done, "stack_error": failed,
            "elapsed": round(time.monotonic() - started, 1)})

    async def _stream_command(self, src: NodeID, rid: str, argv: list[str],
                              kind: str, out_type: int, timeout: float) -> int:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
                env=_clean_env())
        except (OSError, ValueError) as exc:
            self._reply(src, out_type,
                        {"rid": rid, "kind": kind, "text": f"cannot run: {exc}"[:256]})
            return -1

        def skipped() -> None:
            if rid in self._skipped:
                self._skipped[rid] += 1

        async def pump() -> None:
            while True:
                chunk = await proc.stdout.read(UPDATE_CHUNK)
                if not chunk:
                    return
                text = chunk.decode("utf-8", "replace")[:UPDATE_CHUNK]
                # The granted wrapper announces its own steps. Turn those into
                # progress rather than printing them as noise.
                step, text = _take_step_marker(text)
                document = {"rid": rid, "kind": kind, "text": text}
                if step is not None:
                    document["step"] = step
                if text or step is not None:
                    self._reply(src, out_type, document, stream=True,
                                dropped=skipped)

        pump_task = asyncio.create_task(pump())
        try:
            async with asyncio.timeout(timeout):
                return await proc.wait()
        except asyncio.TimeoutError:
            await fleet_ssh.kill_and_reap(proc)
            return -1
        finally:
            pump_task.cancel()
            try:
                await pump_task
            except (asyncio.CancelledError, Exception):
                pass

    def _on_update_output(self, src: NodeID, document: dict) -> None:
        rid = _rid(document)
        if self._inflight.find(src, rid, "update") is None:
            return
        step = document.get("step")
        self._emit(CommandOutput(src, rid, "update",
                                 str(document.get("text", ""))[:UPDATE_CHUNK],
                                 step if isinstance(step, dict) else None))

    def _on_update_result(self, src: NodeID, document: dict) -> None:
        if not self._claim_inflight(src, document, "update"):
            return
        stacks = document.get("stacks")
        self._emit(CommandResult(src, _rid(document), "update",
                                 bool(document.get("ok")),
                                 {"status": document.get("status"),
                                  "stacks": clean_stack_names(stacks),
                                  "stack_error": str(
                                      document.get("stack_error") or "")[:200]}))
        if self._auto_status:
            self._spawn(self.request_status(src))

    # ======================================================================
    # Docker
    # ======================================================================
    #
    # One request type carrying a named operation. The gate is the `docker`
    # capability, checked once, in front of every one of them — and it is worth
    # saying again what that capability is: a process that can talk to the
    # docker socket can start a privileged container bind-mounting `/`. Granting
    # it is granting root, which is why it is not folded into `update` or
    # `shell` and why an operator has to tick it deliberately.
    #
    # Each operation's arguments are validated in `fleet_docker` /
    # `fleet_portainer` before anything reaches a socket or an argv. Nothing
    # here builds a command string; nothing here forwards a dictionary an
    # operator wrote to the daemon.

    async def request_docker(self, target: NodeID, op: str,
                             **arguments) -> str:
        document = {"op": str(op)[:32]}
        # Kept with the request: what an answer is read as is ours to say.
        rid = self._new_rid(target, "docker", op=document["op"],
                            slow=_docker_slow(document["op"], arguments))
        document["rid"] = rid
        document.update(arguments)
        await self._send(target, self._signed_frame(
            DOCKER_REQUEST, target, PURPOSE_BY_CAP["docker"], document))
        return rid

    def _on_docker_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "docker", rid):
            return
        op = document.get("op")
        if not isinstance(op, str) or op not in _DOCKER_OPS:
            self._fail(src, rid, "that is not a docker operation")
            return
        # Bounded per peer, like the console relay and the file plane: a pull is
        # minutes of somebody else's disk and network, and "several at once" is
        # not something an operator ever wanted.
        slow = _docker_slow(op, document)
        held, held_slow = self._docker_calls.get(src.raw, (0, 0))
        if held >= MAX_DOCKER_CALLS or (slow and held_slow >= MAX_DOCKER_SLOW):
            self._fail(src, rid, "too many docker operations already running")
            return
        self._docker_calls[src.raw] = (held + 1, held_slow + int(slow))

        def release() -> None:
            held, held_slow = self._docker_calls.get(src.raw, (1, int(slow)))
            held, held_slow = held - 1, held_slow - int(slow)
            if held > 0:
                self._docker_calls[src.raw] = (held, max(held_slow, 0))
            else:
                self._docker_calls.pop(src.raw, None)

        self._spawn(self._run_docker(src, rid, op, document), release,
                    peer=src)

    async def _run_docker(self, src: NodeID, rid: str, op: str,
                          document: dict) -> None:
        try:
            data = await _DOCKER_OPS[op](self, src, rid, document)
        except fleet_docker.DockerError as exc:
            self._fail(src, rid, str(exc)[:256], exc.code)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:            # noqa: BLE001 — never crash a handler
            self._fail(src, rid, f"that failed ({type(exc).__name__})")
            return
        if data is None:
            return                          # the handler answered for itself
        reply = {"rid": rid, "op": op}
        reply.update(data)
        # `items` is a list and `text` is a log: both are the part of an answer
        # worth losing before the answer itself is.
        self._reply(src, DOCKER_REPLY, reply, "items", "text")

    def _on_docker_reply(self, src: NodeID, document: dict) -> None:
        asked = self._claim_inflight(src, document, "docker")
        if not asked:
            return
        op = asked.op
        self._emit(DockerReport(src, _rid(document), op, clean_docker(
            op, {key: value for key, value in document.items()
                 if key not in ("rid", "op")})))

    # -- the operations ---------------------------------------------------

    async def _docker_overview(self, _src, _rid, _document) -> dict:
        """What this machine's docker is, and what manages it — said rather
        than raised when there is none, because "no docker here" is an answer
        a page draws, not a failure it reports."""
        portainer = self._portainer_state()
        if not fleet_docker.available():
            return {"info": {"engine": False, "portainer": portainer,
                             "problem": "this machine runs no docker"}}
        try:
            info = await fleet_docker.overview()
            entries = await fleet_docker.raw_containers(True)
        except fleet_docker.DockerError as exc:
            return {"info": {"engine": False, "portainer": portainer,
                             "problem": str(exc)[:200]}}
        argv, version = await fleet_stacks.compose()
        found = fleet_stacks.find_portainer(entries)
        portainer.update(server=found["server"], agent=found["agent"])
        info.update(engine=True, compose=version if argv else "",
                    stacks=len(fleet_stacks.discover(entries, root=self._state_dir)),
                    portainer=portainer)
        return {"info": info}

    async def _docker_containers(self, _src, _rid, _document) -> dict:
        items = await fleet_docker.containers(True)
        await fleet_stacks.name_images(items, "id")
        return {"items": items}

    async def _docker_container(self, _src, _rid, document) -> dict:
        return {"info": await fleet_docker.inspect(document.get("id"))}

    async def _docker_logs(self, _src, _rid, document) -> dict:
        return {"text": await fleet_docker.logs(document.get("id"),
                                                document.get("tail") or 200)}

    async def _docker_act(self, _src, _rid, document) -> dict:
        return {"info": await fleet_docker.act(document.get("id"),
                                               str(document.get("action"))[:16])}

    async def _docker_images(self, _src, _rid, _document) -> dict:
        return {"items": await fleet_docker.images()}

    async def _docker_stats(self, _src, _rid, _document) -> dict:
        return {"info": await fleet_docker.stats()}

    async def _docker_volumes(self, _src, _rid, _document) -> dict:
        return {"items": await fleet_docker.volumes()}

    async def _docker_networks(self, _src, _rid, _document) -> dict:
        return {"items": await fleet_docker.networks()}

    async def _docker_remove_image(self, _src, _rid, document) -> dict:
        return {"info": await fleet_docker.remove_image(document.get("image"))}

    async def _docker_pull(self, _src, _rid, document) -> dict:
        return {"info": await fleet_docker.pull(document.get("image"))}

    async def _docker_deploy(self, _src, _rid, document) -> dict:
        spec = document.get("spec")
        return {"info": await fleet_docker.create(spec if isinstance(spec, dict) else {})}

    async def _docker_stacks(self, _src, _rid, _document) -> dict:
        """Every stack on this machine, each saying who owns it and how
        *Update* would bring it up to date."""
        entries = await fleet_docker.raw_containers(True)
        items = fleet_stacks.discover(entries, root=self._state_dir)
        for stack in items:
            await fleet_stacks.name_images(stack["services"])
        argv, version = await fleet_stacks.compose()
        listed, problem = await self._portainer_stacks()
        for stack in items:
            record = fleet_portainer.match(stack, listed) if listed is not None else None
            stack["portainer_api"] = record is not None
            if record is not None:
                stack["portainer_id"] = record["id"]
                stack["git"] = record["git"]
            stack.update(fleet_stacks.update_method(
                stack, portainer_api=record is not None, compose_argv=argv))
        # What Portainer holds and nothing runs: a stopped Portainer stack has
        # no container to be found by, and is still somebody's stack — if it
        # is this machine's. One Portainer manages other machines through
        # their agents, and their stacks are theirs.
        seen = {stack.get("portainer_id") for stack in items}
        local = await self._portainer_local(listed, seen)
        for record in listed or []:
            if record["id"] not in seen and not record["active"] \
                    and record["endpoint"] == local \
                    and len(items) < fleet_stacks.MAX_STACKS:
                items.append({"name": record["name"], "owner": "portainer",
                              "portainer_id": record["id"], "portainer_api": True,
                              "git": record["git"], "services": [], "running": 0,
                              "total": 0, "files": [], "workdir": "",
                              "files_ok": False, "nmesh": False,
                              "method": "portainer", "why": "stopped in Portainer"})
        return {"items": items,
                "info": {"compose": version if argv else "",
                         "portainer": self._portainer_state(),
                         "portainer_problem": problem}}

    async def _docker_check(self, _src, _rid, document) -> dict:
        entries = await fleet_docker.raw_containers(True)
        stack = document.get("stack")
        if isinstance(stack, str) and stack:
            entries = [entry for entry in entries
                       if (entry.get("Labels") or {}).get(fleet_stacks.LABEL_PROJECT) == stack]
        return {"info": await fleet_stacks.check(entries)}

    async def _docker_recreate(self, _src, _rid, document) -> dict:
        return {"info": await fleet_stacks.recreate(document.get("id"))}

    async def _docker_stack(self, src, rid, document) -> dict:
        name = clean_stack_names([document.get("stack")])
        if not name:
            raise fleet_docker.DockerError("that is not a stack")
        action = str(document.get("action"))[:16]
        if action not in ("start", "stop", "restart", "down", "update"):
            raise fleet_docker.DockerError("that is not something to do to a stack")
        return {"info": await self._stack_do(name[0], action)}

    async def _docker_stack_file(self, _src, _rid, document) -> dict:
        name = clean_stack_names([document.get("stack")])
        if not name:
            raise fleet_docker.DockerError("that is not a stack")
        stack = await self._stack_record(name[0])
        if stack.get("owner") == "portainer":
            portainer = self._portainer()
            listed, _problem = await self._portainer_stacks()
            record = fleet_portainer.match(stack, listed or [])
            if portainer is not None and record is not None:
                return {"info": {"path": f"Portainer stack {record['id']}",
                                 "text": await portainer.file(record["id"]),
                                 "source": "portainer"}}
            entries = await fleet_docker.raw_containers(True)
            server = fleet_stacks.find_portainer(entries)["server"]
            return {"info": await fleet_stacks.read_file(
                stack, server=server["id"] if server else "")}
        return {"info": await fleet_stacks.read_file(stack)}

    async def _docker_deploy_stack(self, _src, _rid, document) -> dict:
        name = clean_stack_names([document.get("stack")])
        if not name:
            raise fleet_docker.DockerError("that is not a stack name")
        if document.get("portainer") is True:
            portainer = self._require_portainer()
            endpoint = fleet_portainer.local_endpoint(await portainer.endpoints())
            done = await portainer.deploy(name[0], document.get("compose"), endpoint)
            done["through"] = "portainer"
            return {"info": done}
        return {"info": await fleet_stacks.deploy(
            name[0], document.get("compose"), root=self._state_dir,
            replace=document.get("replace") is True)}

    async def _docker_portainer_set(self, _src, rid, document) -> dict:
        """Record (or forget) where this machine's Portainer is.

        Write-only from the outside: what comes back says whether one is
        configured and where, never the token. A credential that could be read
        back would make this capability a way of *stealing* the Portainer rather
        than of using it."""
        if document.get("clear") is True:
            self._store_portainer(None)
            return {"info": self._portainer_state()}
        config = {
            "url": fleet_portainer.clean_url(document.get("url")),
            "token": fleet_portainer.clean_token(document.get("token")),
            "fingerprint": fleet_portainer.clean_fingerprint(
                document.get("fingerprint")),
        }
        if not config["url"] or not config["token"]:
            raise fleet_docker.DockerError(
                "a Portainer needs an https address (http only on this machine's "
                "loopback) and an access token")
        portainer = fleet_portainer.Portainer(
            config["url"], config["token"], fingerprint=config["fingerprint"])
        # Proved before it is stored: a configuration that has never worked is
        # a button that fails later, somewhere an operator is not looking.
        endpoints = await portainer.endpoints()
        self._store_portainer(config)
        return {"info": self._portainer_state(), "items": endpoints}

    async def _docker_portainer_probe(self, _src, _rid, document) -> dict:
        return {"info": await fleet_portainer.probe(document.get("url"))}

    # -- Portainer configuration (this node's own) -------------------------

    def _portainer_config(self) -> dict:
        raw = self.state.read_secret(_PORTAINER_KEY)
        return raw if isinstance(raw, dict) and raw.get("url") else {}

    def _portainer_state(self) -> dict:
        """What may be said about this node's Portainer: where, never how."""
        config = self._portainer_config()
        return {"connected": bool(config), "url": config.get("url", ""),
                "pinned": bool(config.get("fingerprint"))}

    def _store_portainer(self, config: dict | None) -> None:
        self.state.write_secret(_PORTAINER_KEY, config)

    def _portainer(self):
        config = self._portainer_config()
        if not config:
            return None
        try:
            return fleet_portainer.Portainer(
                config.get("url", ""), config.get("token", ""),
                fingerprint=config.get("fingerprint", ""))
        except fleet_docker.DockerError:
            return None

    def _require_portainer(self):
        portainer = self._portainer()
        if portainer is None:
            raise fleet_docker.DockerError("no Portainer is connected here")
        return portainer

    async def _portainer_stacks(self) -> tuple[list | None, str]:
        """Portainer's stacks, or None and why — an unreachable Portainer
        degrades a stack to the Engine's way of updating it, it does not hide
        the list."""
        portainer = self._portainer()
        if portainer is None:
            return None, ""
        try:
            return await portainer.stacks(), ""
        except fleet_docker.DockerError as exc:
            return None, str(exc)[:200]

    async def _portainer_local(self, listed, seen: set) -> int:
        """Which of Portainer's environments is this machine: the one holding
        a stack that runs here, else the one on this machine's socket."""
        for record in listed or []:
            if record["id"] in seen:
                return record["endpoint"]
        portainer = self._portainer()
        if not listed or portainer is None:
            return 0
        try:
            return fleet_portainer.local_endpoint(await portainer.endpoints())
        except fleet_docker.DockerError:
            return 0

    # -- one stack ----------------------------------------------------------

    async def _stack_record(self, name: str) -> dict:
        entries = await fleet_docker.raw_containers(True)
        for stack in fleet_stacks.discover(entries, root=self._state_dir):
            if stack["name"] == name:
                return stack
        raise fleet_docker.DockerError("no stack of that name runs here")

    async def _stack_do(self, name: str, action: str, say=None) -> dict:
        """Do one thing to a stack, the way whoever owns it would.

        Portainer first, when Portainer owns it and is connected: anything done
        behind its back leaves its record stale. Then compose, with the file
        the project came from. Then the Engine, container by container — which
        is all that is left when neither is there, and is said to be."""
        if name in self._stacks_busy:
            raise fleet_docker.DockerError("that stack is already being changed")
        self._stacks_busy.add(name)
        try:
            return await self._stack_do_now(name, action, say)
        finally:
            self._stacks_busy.discard(name)

    async def _stack_do_now(self, name: str, action: str, say) -> dict:
        listed, _problem = await self._portainer_stacks()
        try:
            stack = await self._stack_record(name)
        except fleet_docker.DockerError:
            # Stopped in Portainer: nothing runs, but Portainer can start it.
            named = [entry for entry in listed or [] if entry["name"] == name]
            if not named or action not in ("start", "update"):
                raise
            stack = {"name": name, "owner": "portainer", "portainer_id": named[0]["id"]}
        record = fleet_portainer.match(stack, listed) if listed is not None else None
        portainer = self._portainer() if record is not None else None
        if portainer is not None:
            if action == "update":
                return await portainer.redeploy(record)
            if action == "down":
                raise fleet_docker.DockerError(
                    "Portainer owns that stack; remove it in Portainer")
            if action == "restart":
                await portainer.act(record["id"], record["endpoint"], "stop")
                action = "start"
            done = await portainer.act(record["id"], record["endpoint"], action)
            done.update(stack=name, through="portainer")
            return done
        argv, _version = await fleet_stacks.compose()
        method = fleet_stacks.update_method(stack, portainer_api=False, compose_argv=argv)
        if action == "update":
            if method["method"] == "compose":
                return await fleet_stacks.compose_update(stack, say=say)
            done = await fleet_stacks.engine_update(stack, say=say)
            if done["failed"]:
                raise fleet_docker.DockerError("; ".join(
                    f"{step['service']}: {step.get('why', 'failed')}"
                    for step in done["steps"] if step["result"] == "failed")[:240])
            return done
        if method["method"] == "compose":
            return await fleet_stacks.compose_act(stack, action, say=say)
        if action == "down":
            raise fleet_docker.DockerError("taking a stack down needs its compose file")
        return await fleet_stacks.engine_act(stack, action)

    async def _update_one_stack(self, name: str, src: NodeID, rid: str) -> dict:
        """One stack of a node-wide *Update*, its progress streamed on the
        update's own channel — the docker plane has none: a reply there *is*
        the answer, and `_on_docker_reply` forgets the rid once it lands."""
        sent = [0]

        def say(line: str) -> None:
            if sent[0] >= _STACK_OUTPUT_LINES:
                return
            sent[0] += 1
            self._reply(src, UPDATE_OUTPUT,
                        {"rid": rid, "kind": "update", "text": line[:UPDATE_CHUNK]},
                        stream=True)

        return await self._stack_do(name, "update", say)

    # ======================================================================
    # Shell
    # ======================================================================

    async def open_shell(self, target: NodeID, *, cols: int = 80,
                         rows: int = 24) -> str:
        rid = self._new_rid(target, "shell")
        await self._send(target, self._signed_frame(
            SHELL_OPEN, target, PURPOSE_BY_CAP["shell"],
            {"rid": rid, "cols": _dim(cols), "rows": _dim(rows)}))
        return rid

    def _on_shell_open(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "shell", rid):
            return
        if len(self._shells) >= MAX_SHELLS and not self._free_a_shell():
            self._fail(src, rid, "too many open shells")
            return
        self._spawn(self._spawn_shell(src, rid, _dim(document.get("cols")),
                                      _dim(document.get("rows"))), peer=src)

    def _free_a_shell(self) -> bool:
        """Hang up the shell nobody has attended the longest, if there is one.

        Four forgotten ones used to keep everybody else out for as long as their
        programs went on printing. Only when the place is wanted: a console older
        than the empty input says nothing while its page is merely being read."""
        shell = min(self._shells.values(), key=lambda held: held.attended)
        if time.monotonic() - shell.attended < SHELL_YIELD:
            return False
        self._close_shell(shell.sid, status=-1)
        return True

    async def _spawn_shell(self, src: NodeID, rid: str, cols: int, rows: int) -> None:
        import pty
        shell_path = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
        master_fd, slave_fd = pty.openpty()
        try:
            _set_winsize(master_fd, cols, rows)
            proc = await asyncio.create_subprocess_exec(
                shell_path, "-i",
                stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                start_new_session=True, env=_shell_env(),
                preexec_fn=_make_controlling_tty(slave_fd))
        except BaseException as exc:
            os.close(master_fd)
            os.close(slave_fd)
            if not isinstance(exc, (OSError, ValueError)):
                raise
            self._fail(src, rid, f"cannot start shell: {exc}"[:128])
            return
        os.close(slave_fd)
        sid = secrets.token_bytes(SID_LEN)
        shell = _Shell(sid, src, proc, master_fd)
        if not self._authorised(src, "shell", rid):
            shell.close()       # taken back while the shell was starting
            return
        self._shells[sid] = shell
        # Sent here and waited for, not queued: what the shell prints goes out
        # on its own path, and output naming a session the operator has not been
        # told about is output they drop — which would be the first prompt.
        await self._send(src, bytes([SHELL_OPENED])
                         + _dump_json({"rid": rid, "sid": sid.hex()}))
        if self._shells.get(sid) is shell:
            self._pump_shell(shell)

    def _pump_shell(self, shell: _Shell) -> None:
        """Stream the pty back to its operator until it closes.

        Reader-based, never a thread: a blocking read on a pty is joined at
        asyncio shutdown and wedges it (``gotchas.md`` §2). And drained by one
        task rather than one per chunk, because order is the whole contract
        here — two sends in flight arrive in whichever order they finish."""
        def on_chunk(chunk: bytes) -> None:
            shell.last_active = time.monotonic()
            shell.feed(chunk)
            self._wake_sender(shell)

        def on_eof() -> None:
            shell.ending = asyncio.create_task(self._end_shell(shell))

        shell.stop_reader = fleet_ssh.watch_pty(shell.master_fd, on_chunk, on_eof)

    async def _end_shell(self, shell: _Shell) -> None:
        """The program is gone: send the rest of what it said, then hang up.

        Hanging up first threw away whatever was still waiting, which is the end
        of the output — the part that says why it stopped."""
        try:
            async with asyncio.timeout(SHELL_LAST_WORDS):
                if shell.sender is not None:
                    await asyncio.shield(shell.sender)
                await self._drain_shell(shell)
                await shell.proc.wait()
        except asyncio.TimeoutError:
            pass
        status = shell.proc.returncode
        shell.ending = None             # this task: closing must not cancel it
        if self._shells.get(shell.sid) is shell:
            self._close_shell(shell.sid, status=status if status is not None else 0)

    def _wake_sender(self, shell: _Shell) -> None:
        """One draining task per shell, started only when there is none."""
        if shell.sender is None or shell.sender.done():
            shell.sender = asyncio.create_task(self._drain_shell(shell))

    async def _drain_shell(self, shell: _Shell) -> None:
        """Send what the pty produced, in order, coalesced.

        Coalesced because a redraw arrives as a burst of 4 kB reads and one
        frame carries far more than that: the burst costs one packet rather
        than a dozen, and the screen is repainted once."""
        header = bytes([SHELL_OUTPUT]) + shell.sid
        while shell.out and self._shells.get(shell.sid) is shell:
            chunk = bytes(shell.out[:SHELL_CHUNK])
            del shell.out[:len(chunk)]
            await self._send(shell.owner, header + chunk)

    def _close_shell(self, sid: bytes, *, status: int = 0,
                     notify: bool = True) -> None:
        shell = self._shells.pop(sid, None)
        if shell is None:
            return
        owner = shell.owner
        shell.close()
        if notify:
            self._outbox.post(owner, bytes([SHELL_CLOSE]) + sid
                              + struct.pack("!h", max(-1, min(status, 255))))

    def _dispatch_shell_stream(self, src: NodeID, kind: int, body: bytes) -> None:
        if len(body) < SID_LEN:
            return
        sid, rest = body[:SID_LEN], body[SID_LEN:]
        if kind == SHELL_INPUT:
            shell = self._shells.get(sid)
            # Session-bound: only the operator the shell was opened for may type
            # into it. A different peer naming the same sid is dropped.
            if shell is None or shell.owner != src or len(rest) > SHELL_INPUT_MAX:
                return
            shell.attend()
            if not rest:
                return              # their console saying somebody is still there
            try:
                taken = shell.write(rest)
            except OSError:
                if shell.ending is None:
                    self._close_shell(sid, status=-1)
                return
            if not taken:
                shell.feed(b"\r\n[nmesh: the program is not reading, "
                           b"so what was typed last was dropped]\r\n")
                self._wake_sender(shell)
        elif kind == SHELL_RESIZE:
            shell = self._shells.get(sid)
            if shell is None or shell.owner != src or len(rest) != _WINSIZE.size:
                return
            shell.attend()
            cols, rows = _WINSIZE.unpack(rest)
            _set_winsize(shell.master_fd, _dim(cols), _dim(rows))
        elif kind == SHELL_OUTPUT:
            if self._open_shells.get(sid) == src:
                self._emit(ShellOutput(src, sid, rest[:SHELL_CHUNK]))
        elif kind == SHELL_CLOSE:
            if self._open_shells.get(sid) == src:
                # Operator side: the agent hung up on a shell we had open.
                self._open_shells.pop(sid, None)
                status = struct.unpack("!h", rest)[0] if len(rest) == 2 else 0
                self._emit(ShellClosed(src, sid, status))
                return
            # Agent side: the operator asked us to hang up on a shell we host.
            shell = self._shells.get(sid)
            if shell is not None and shell.owner == src:
                self._close_shell(sid, status=0, notify=False)

    def _on_shell_opened(self, src: NodeID, document: dict) -> None:
        if not self._claim_inflight(src, document, "shell"):
            return
        sid = _hex_bytes(document.get("sid"), SID_LEN)
        if sid is None:
            return
        self._open_shells[sid] = src
        self._emit(ShellOpened(src, _rid(document), sid))

    async def shell_input(self, target: NodeID, sid: bytes, data: bytes) -> bool:
        """Type ``data``, in as many frames as it takes. ``False`` when that
        shell is not open; raises :class:`ShellInputError` when it is too much.

        Every version refuses a frame past ``SHELL_INPUT_MAX``, and says nothing:
        a long paste used to be answered "ok" here and vanish."""
        if self._open_shells.get(sid) != target:
            return False
        if len(data) > SHELL_PASTE_MAX:
            raise ShellInputError(
                f"that is too much to paste at once ({len(data) // 1024} KiB; "
                f"{SHELL_PASTE_MAX // 1024} at most) — nothing was sent, send it "
                f"as a file instead")
        async with self._typing:          # whole: two pastes must not interleave
            for start in range(0, len(data) or 1, SHELL_INPUT_MAX):
                if self._open_shells.get(sid) != target:
                    return False          # it ended half way through
                await self._send(target, bytes([SHELL_INPUT]) + sid
                                 + data[start:start + SHELL_INPUT_MAX])
        return True

    async def attend_shell(self, sid: bytes) -> None:
        """Say that somebody is still reading that shell (an empty input, which
        an older version writes to its terminal as nothing at all)."""
        target = self._open_shells.get(sid)
        if target is not None:
            await self.shell_input(target, sid, b"")

    async def shell_resize(self, target: NodeID, sid: bytes, cols: int,
                           rows: int) -> bool:
        if self._open_shells.get(sid) != target:
            return False
        await self._send(target, bytes([SHELL_RESIZE]) + sid
                         + _WINSIZE.pack(_dim(cols), _dim(rows)))
        return True

    async def close_shell(self, target: NodeID, sid: bytes) -> bool:
        if self._open_shells.get(sid) != target:
            return False
        del self._open_shells[sid]
        await self._send(target, bytes([SHELL_CLOSE]) + sid + b"\x00\x00")
        return True

    # ======================================================================
    # Files (the same right as the shell)
    # ======================================================================
    #
    # `shell` already grants running commands as this node's user, so listing a
    # directory or moving a file grants nothing on top of it — what it adds is a
    # way to do those things from a phone, where `scp` is not an option and a
    # terminal is the wrong tool for "put this file over there". The
    # authorisation is therefore the same capability and the same three gates;
    # what is new is the bounds, and those live in `fleet_files`.

    async def file_op(self, target: NodeID, op: str, document: dict | None = None,
                      *, timeout: float = FILE_TIMEOUT) -> dict:
        """Operator side: run one file operation on ``target`` and wait for it.

        Returns the reply document. Raises ``FileTransferError`` when the node
        refused or never answered — the operator needs "denied" and "gone" to
        look different, exactly as they do for the console relay."""
        rid = self._new_rid(target, "file")
        loop = asyncio.get_running_loop()
        while len(self._file_calls) >= MAX_INFLIGHT:
            self._fail_file(next(iter(self._file_calls)),
                            "dropped: too many operations in flight")
        future: asyncio.Future = loop.create_future()
        self._file_calls[rid] = future
        body = dict(document or {})
        body.update({"rid": rid, "op": str(op)[:16]})
        await self._send(target, self._signed_frame(
            FILE_REQUEST, target, PURPOSE_BY_CAP["shell"], body))
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            raise FileTransferError("that node did not answer in time") from None
        finally:
            self._file_calls.pop(rid, None)
            self._inflight.forget(rid)

    async def list_files(self, target: NodeID, path: str = "") -> dict:
        return await self.file_op(target, "list", {"path": _file_path(path)})

    async def make_dir(self, target: NodeID, path: str, name: str) -> dict:
        return await self.file_op(target, "mkdir", {"path": _file_path(path),
                                                    "name": _file_name(name)})

    async def read_file(self, target: NodeID, path: str, offset: int = 0) -> dict:
        """One slice: ``{"name", "size", "offset", "eof", "data"}`` (raw bytes).

        The caller walks the file. A whole-file read that lived in here would be
        a whole file held in one frame's worth of hope."""
        reply = await self.file_op(target, "read", {"path": _file_path(path),
                                                    "offset": max(0, int(offset))})
        raw = reply.get("data")
        try:
            reply["data"] = base64.b64decode(str(raw or ""), validate=True)
        except (ValueError, TypeError):
            raise FileTransferError("that node sent an unreadable slice") from None
        return reply

    async def write_file(self, target: NodeID, path: str, name: str, uid: str,
                         offset: int, data: bytes, final: bool,
                         overwrite: bool = False) -> dict:
        """One slice of an upload. ``uid`` names the transfer on the far side,
        so two uploads to one node cannot land in each other's file.
        ``overwrite`` is somebody having said that a file already there may go."""
        if len(data) > fleet_files.WRITE_SLICE:
            raise FileTransferError("that slice is too large to send")
        return await self.file_op(target, "write", {
            "path": _file_path(path), "name": _file_name(name),
            "uid": str(uid)[:32], "offset": max(0, int(offset)),
            "final": bool(final), "overwrite": bool(overwrite),
            "data": base64.b64encode(data).decode("ascii")})

    def _fail_file(self, rid: str, message: str, code: str = "") -> None:
        future = self._file_calls.pop(rid, None)
        if future is not None and not future.done():
            future.set_exception(FileTransferError(message, code))

    def _on_file_request(self, src: NodeID, principal, document: dict) -> None:
        """Agent side: one file operation, for an operator granted ``shell``."""
        rid = _rid(document)
        if not self._admit(src, "shell", rid):
            return
        key = src.raw.hex()
        if self._file_hosted.get(key, 0) >= MAX_FILE_CALLS:
            self._fail(src, rid, "too many file operations in flight")
            return
        # Off the receive loop like every other job: a directory on a mount that
        # has gone away can take a long time to answer, and a link that stops
        # processing while it does is a node that looks dead (gotchas §10).
        self._spawn(self._run_file_op(src, rid, document),
                    _hold(self._file_hosted, key), peer=src)

    async def _run_file_op(self, src: NodeID, rid: str, document: dict) -> None:
        try:
            op = str(document.get("op", ""))[:16]
            if op == "write":
                await self._file_write(src, rid, document)
                return
            work = {"list": self._file_list, "mkdir": self._file_mkdir,
                    "read": self._file_read}.get(op)
            if work is None:
                self._fail(src, rid, "unknown file operation")
                return
            # In a thread: a slow disk holds that thread, never the loop every
            # link and every app runs on. Only the answer is ours to send.
            kind, body, *trim = await fleet_host.FILES.run(lambda: work(document))
            self._reply(src, kind, {"rid": rid, "op": op, **body}, *trim)
        except fleet_host.HostBusy as exc:
            self._fail(src, rid, str(exc))
        except fleet_files.FileError as exc:
            self._fail(src, rid, str(exc), exc.code)
        except Exception:                       # noqa: BLE001 — never crash a handler
            self._fail(src, rid, "that operation failed on this machine")

    # What each operation reads or changes on disk. They run in a thread, so
    # they touch nothing of the app's own: ``(frame, fields, *trim_keys)``.

    @staticmethod
    def _file_list(document: dict) -> tuple:
        return (FILE_REPLY,
                fleet_files.listing(fleet_files.clean_path(document.get("path"))),
                "entries")

    @staticmethod
    def _file_mkdir(document: dict) -> tuple:
        return FILE_REPLY, {"path": fleet_files.make_dir(
            fleet_files.clean_path(document.get("path")), document.get("name"))}

    @staticmethod
    def _file_read(document: dict) -> tuple:
        path = fleet_files.clean_path(document.get("path"))
        offset = document.get("offset")
        offset = offset if isinstance(offset, int) and not isinstance(offset, bool) else 0
        data, eof, info = fleet_files.read_slice(path, offset,
                                                 fleet_files.READ_SLICE)
        return FILE_DATA, {
            "path": path, "name": info["name"],
            "size": info["size"], "offset": offset, "eof": eof,
            "data": base64.b64encode(data).decode("ascii")}

    async def _file_write(self, src: NodeID, rid: str, document: dict) -> None:
        node_hex = src.raw.hex()
        key = (node_hex, str(document.get("uid", ""))[:32])
        offset = document.get("offset")
        offset = offset if isinstance(offset, int) and not isinstance(offset, bool) else -1
        try:
            data = base64.b64decode(str(document.get("data") or ""), validate=True)
        except (ValueError, TypeError):
            raise fleet_files.FileError("that slice is not readable")
        if len(data) > fleet_files.WRITE_SLICE:
            raise fleet_files.FileError("that slice is too large")
        # Taken out of the table while a thread writes to it: whoever drops
        # uploads meanwhile (a right taken back, the reaper) would otherwise
        # close a descriptor in use, and its number may already be another
        # file's.
        held = self._uploads.pop(key, None)
        if held is None and offset != 0:
            raise fleet_files.FileError("no upload to continue — start again")

        # An operator from before the flag asked its person and could not say so:
        # only an explicit "no" refuses.
        overwrite = document.get("overwrite") is not False

        def write() -> tuple:
            upload = held or fleet_files.Upload(
                fleet_files.clean_path(document.get("path")), document.get("name"),
                overwrite=overwrite)
            return upload, upload.write(offset, data)

        upload, written = await fleet_host.FILES.run(
            write, late=lambda done: done[0].abort(),
            unused=held.abort if held is not None else None)
        if not self.state.allows(node_hex, "shell") or key in self._uploads:
            fleet_host.discard(upload.abort)
            raise fleet_files.FileError("that upload was dropped")
        if document.get("final"):
            result = await fleet_host.FILES.run(upload.finish,
                                                unused=upload.abort)
            self._reply(src, FILE_REPLY, {"rid": rid, "op": "write", "done": True,
                                          **result})
            return
        self._reap_uploads(node_hex)
        self._uploads[key] = upload
        self._reply(src, FILE_REPLY, {"rid": rid, "op": "write",
                                      "written": written, "done": False})

    def _reap_uploads(self, node_hex: str) -> None:
        """Make room for a new upload, and drop the ones nobody is feeding.

        An upload holds an open file descriptor and a partial file on the
        target's disk; a transfer abandoned half way must not keep either for
        ever."""
        now = time.monotonic()
        for key, upload in list(self._uploads.items()):
            if now - upload.last_active > fleet_files.UPLOAD_IDLE:
                fleet_host.discard(upload.abort)
                self._uploads.pop(key, None)
        mine = [key for key in self._uploads if key[0] == node_hex]
        while len(mine) >= fleet_files.MAX_UPLOADS:
            oldest = mine.pop(0)
            upload = self._uploads.pop(oldest, None)
            if upload is not None:
                fleet_host.discard(upload.abort)

    def _drop_uploads_of(self, src: NodeID) -> None:
        """A right taken back takes its half-finished transfers with it."""
        node_hex = src.raw.hex()
        for key, upload in list(self._uploads.items()):
            if key[0] == node_hex:
                fleet_host.discard(upload.abort)
                self._uploads.pop(key, None)

    def _on_file_reply(self, src: NodeID, document: dict) -> None:
        """Operator side: the answer to one operation we asked for."""
        rid = _rid(document)
        future = self._file_calls.get(rid)
        if future is None:
            return
        if self._inflight.claim(src, rid, "file") is None:
            return                      # not an answer to something we asked
        self._file_calls.pop(rid, None)
        if not future.done():
            future.set_result(document)

    # ======================================================================
    # LAN scan
    # ======================================================================

    async def request_scan(self, target: NodeID,
                           targets: list[str] | None = None) -> str:
        """Ask ``target`` to look for SSH hosts. ``targets`` may name subnets
        *or* precise machines (``10.0.0.5``, ``nas.lan:2222``); empty means
        every network that node is attached to."""
        rid = self._new_rid(target, "scan")
        document = {"rid": rid}
        if targets:
            document["targets"] = [str(t)[:255] for t in targets][:64]
        await self._send(target, self._signed_frame(
            SCAN_REQUEST, target, PURPOSE_BY_CAP["scan"], document))
        return rid

    def _on_scan_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "scan", rid):
            return
        entries = document.get("targets")
        entries = [t for t in entries if isinstance(t, str)][:64] \
            if isinstance(entries, list) else None
        self._spawn(self._run_scan(src, rid, entries), peer=src)

    async def _run_scan(self, src: NodeID, rid: str,
                        entries: list[str] | None) -> None:
        try:
            async with asyncio.timeout(SCAN_TIMEOUT):
                hosts, rejected = await fleet_ssh.scan(entries)
        except (asyncio.TimeoutError, OSError):
            self._fail(src, rid, "scan timed out")
            return
        except Exception as exc:
            self._fail(src, rid, f"scan failed: {type(exc).__name__}")
            return
        # Fingerprints let the operator confirm host keys before provisioning,
        # which is what makes the later trust-on-first-use an informed one.
        # Bounded and concurrent: one ssh-keyscan per host, run in series with
        # no overall deadline, left a remote scan looking stalled for minutes
        # while the operator saw nothing at all.
        await fleet_ssh.attach_host_keys(hosts, timeout=KEYSCAN_TIMEOUT)
        self._reply(src, SCAN_RESULT, {
            "rid": rid, "hosts": hosts[:256],
            "targets": entries or fleet_ssh.local_subnets(),
            # Anything we could not make sense of comes back named, so a typo
            # reads as a typo instead of "nothing found".
            "rejected": rejected[:32],
            # What this node is actually attached to, prefix and interface
            # included, so the operator sees whether a big network was narrowed
            # rather than silently swept in part.
            "networks": [] if entries else fleet_ssh.detected_networks(),
            "ssh_client": fleet_ssh.ssh_available(),
        }, "hosts", "networks", "rejected", "targets")

    def _on_scan_result(self, src: NodeID, document: dict) -> None:
        if not self._claim_inflight(src, document, "scan"):
            return
        hosts = _clean_scan_hosts(document.get("hosts"))
        self._emit(ScanReceived(src, _rid(document),
                                hosts,
                                clean_networks(document.get("networks")),
                                clean_texts(document.get("rejected"), 32),
                                count(document.get("truncated"))))

    # ======================================================================
    # Provisioning
    # ======================================================================

    async def request_provision(self, target: NodeID, *, targets: list[dict],
                                username: str, password: str | None = None,
                                key_path: str | None = None,
                                key_data: str | None = None,
                                key_passphrase: str | None = None,
                                can_sudo: bool = True,
                                sudo_user: str | None = None,
                                sudo_password: str | None = None,
                                mode: str = "system",
                                caps: list[str] | None = None,
                                join_uris: list[str] | None = None,
                                join_code: str | None = None,
                                publishers: list[dict] | None = None,
                                options: dict | None = None) -> str:
        """Operator side: have ``target`` install NMesh on machines it can reach.

        The SSH credential travels inside the end-to-end-encrypted DATA payload
        to a node this operator explicitly trusts, and is wiped there as soon as
        the run ends. It is never written to disk on either side. That trust is
        already total — ``provision`` implies the far node runs code we send it —
        so this adds no exposure that enrolment did not already grant.

        ``publishers`` are whose releases the new machines should accept. They
        come from **this** node, not from the one doing the SSH: which code a
        machine we are having installed will take is our decision, and a relay
        holding `provision` never gets to add a key to it."""
        caps = _provision_caps(caps)
        targets = _clean_targets(targets)
        # What was asked for, kept with the question: which machines may be
        # adopted under it, and with which rights, is not for the answer to say.
        rid = self._new_rid(target, "provision", detail={
            "caps": caps, "digests": set(),
            "labels": [(entry["ip"], entry["label"]) for entry in targets]})
        document = {
            "rid": rid,
            "targets": targets,
            "username": str(username)[:64],
            "caps": caps,
            "publishers": fleet_provision.clean_publishers(publishers),
            "join_uris": [str(u)[:256] for u in (join_uris or [])][:8],
            "join_code": str(join_code or "")[:64],
            "mode": "user" if str(mode) == "user" else "system",
            "can_sudo": bool(can_sudo),
            # What the install itself should be: whether the new node may drive
            # that machine's docker, whether it keeps the update grant, where it
            # goes, and which apps come up. Cleaned here and cleaned again on the
            # far side — it ends on a command line on a third machine.
            "options": fleet_provision.clean_install_options(options),
        }
        if sudo_user:
            document["sudo_user"] = str(sudo_user)[:64]
        if sudo_password:
            # Same channel and same reasoning as the SSH password below: E2E
            # encrypted, to a node already trusted with `provision`, wiped there.
            document["sudo_password"] = str(sudo_password)
        if password:
            document["password"] = str(password)
        if key_path:
            document["key_path"] = str(key_path)[:512]
        if key_data:
            # A key the far node has no path for (uploaded through the console).
            # It rides the same end-to-end-encrypted payload as the password,
            # to a node already trusted with `provision`, and is wiped there.
            document["key_data"] = str(key_data)[:MAX_KEY_DATA]
        if key_passphrase:
            document["key_passphrase"] = str(key_passphrase)
        await self._send(target, self._signed_frame(
            PROVISION_REQUEST, target, PURPOSE_BY_CAP["provision"], document))
        return rid

    def _on_provision_request(self, src: NodeID, principal, document: dict) -> None:
        rid = _rid(document)
        if not self._admit(src, "provision", rid):
            return
        if self._repo_root is None:
            self._fail(src, rid, "no NMesh tree to push from this node")
            return
        if not fleet_ssh.ssh_available():
            self._fail(src, rid, "no ssh client on this node",
                       "ssh_client_missing")
            return
        self._spawn(self._run_provision(src, rid, document), peer=src)

    async def _run_provision(self, src: NodeID, rid: str, document: dict) -> None:
        targets = _clean_targets(document.get("targets"))
        if not targets:
            self._fail(src, rid, "no targets")
            return
        try:
            # Checked again on this side: an operator running an older version
            # sends an empty list for a selection it could not read.
            caps = _provision_caps(document.get("caps"))
        except fleet_provision.ProvisionError as exc:
            self._fail(src, rid, str(exc), exc.code)
            return
        try:
            creds = fleet_ssh.SshCredentials(
                str(document.get("username", "")),
                password=document.get("password"),
                key_path=document.get("key_path"),
                key_data=_key_material(document.get("key_data")),
                key_passphrase=document.get("key_passphrase"),
                can_sudo=bool(document.get("can_sudo", True)),
                sudo_user=document.get("sudo_user"),
                sudo_password=document.get("sudo_password"))
        except fleet_ssh.SshError as exc:
            self._fail(src, rid, str(exc), exc.code)
            return
        mode = "user" if document.get("mode") == "user" else "system"
        if mode == "system" and not creds.has_elevation:
            self._fail(src, rid, "a system install needs root on the target: "
                                 "the login account must be able to sudo, or "
                                 "another account must be named")
            return
        try:
            payload = fleet_provision.build_payload(self._repo_root)
        except fleet_provision.ProvisionError as exc:
            self._fail(src, rid, str(exc), exc.code)
            return

        options = fleet_provision.clean_install_options(document.get("options"))
        # The operator's list, re-cleaned here like anything else off the wire.
        # This node relays it; it never adds to it.
        publishers = fleet_provision.clean_publishers(document.get("publishers"))
        join_uris = document.get("join_uris")
        join_uris = [u for u in join_uris if isinstance(u, str)][:8] \
            if isinstance(join_uris, list) else []
        results = []
        try:
            for target in targets:
                results.append(await self._provision_one(
                    src, rid, target, creds, payload, caps, join_uris,
                    str(document.get("join_code") or ""), mode,
                    publishers=publishers, options=options))
        finally:
            creds.wipe()          # the secret does not outlive the run
        self._reply(src, PROVISION_RESULT, {"rid": rid, "results": results},
                    "results")

    async def _provision_one(self, src: NodeID, rid: str, target: dict,
                             creds, payload: bytes, caps: list[str],
                             join_uris: list[str], join_code: str,
                             mode: str = "system",
                             publishers: list[dict] | None = None,
                             options: dict | None = None) -> dict:
        """Provision one machine, reporting each step as it happens.

        The pre-authorisation is minted *here*, on the node doing the SSH, but
        it names the **operator** as the node to trust — the machine we install
        ends up managed by the human who asked, not by the relay that installed
        it."""
        host = target["ip"]
        # The mesh invitation comes from *this* node — the one running the scan
        # and the SSH. It is on the same LAN as the machine being installed, so
        # it is the one actually reachable, and the certificate it issues at the
        # handshake anchors the newcomer to the network. The operator is a
        # separate matter: it is who the machine will *obey*, carried by the
        # pre-authorisation, and it need not be reachable at first boot.
        uris, code = await self._fresh_invitation(join_uris, join_code)
        preauth, token = fleet_provision.make_preauth(
            src.raw, self._operator_key(src), capabilities=caps,
            join_uris=uris, join_code=code,
            label=target.get("label", host), publishers=publishers)
        self._reply(src, PROVISION_PROGRESS, {
            "rid": rid, "host": host, "step": "starting",
            "token_digest": fleet_provision.token_digest(token)})

        def on_progress(hostname: str, step: str) -> None:
            self._reply(src, PROVISION_PROGRESS,
                        {"rid": rid, "host": hostname, "step": step[:256]},
                        stream=True)

        result = await fleet_provision.provision_host(
            host, creds, payload=payload, preauth=preauth,
            port=int(target.get("port") or 22),
            known_hosts_lines=target.get("known_hosts"),
            mode=mode, options=options, on_progress=on_progress)
        result["token_digest"] = fleet_provision.token_digest(token)
        result["label"] = target.get("label", host)
        # Installed but with nowhere to join is a half-success worth naming: the
        # machine will run and never appear on the mesh.
        result["joins"] = bool(uris and code)
        return result

    async def _fresh_invitation(self, fallback_uris: list[str],
                                fallback_code: str) -> tuple[list[str], str]:
        """One single-use mesh invitation for one machine.

        Minted per target, never shared: an invitation is single-use by design,
        so one machine failing to come up must not burn another's. The window is
        long because the machine only redeems it *after* installing its
        dependencies, which can take a long while on a small box.

        Falls back to whatever the caller passed when this node cannot invite
        (no provider wired) — the machine is then installed but joins nothing,
        which the caller reports rather than hiding."""
        if self._mesh_invite is None:
            return fallback_uris, fallback_code
        try:
            invitation = await self._mesh_invite()
        except Exception:
            return fallback_uris, fallback_code
        if not isinstance(invitation, dict):
            return fallback_uris, fallback_code
        uris = invitation.get("uris")
        code = invitation.get("code")
        if not isinstance(code, str) or not code:
            return fallback_uris, fallback_code
        uris = [u for u in uris if isinstance(u, str)][:8] \
            if isinstance(uris, list) else []
        return (uris or fallback_uris), code

    def _operator_key(self, src: NodeID) -> bytes:
        entry = self.state.operator(src.raw.hex()) or {}
        try:
            return bytes.fromhex(entry.get("pub", ""))
        except ValueError:
            return b""

    def _on_provision_progress(self, src: NodeID, document: dict) -> None:
        rid = _rid(document)
        asked = self._inflight.find(src, rid, "provision")
        if asked is None:
            return
        # Remembered *now*: the new node may claim its token before the batch
        # finishes, and an unknown claim is dropped.
        self._expect(asked, document.get("host"), document.get("token_digest"))
        self._emit(CommandOutput(src, rid, "provision",
                                 f"{str(document.get('host', '?'))[:128]}: "
                                 f"{str(document.get('step', ''))[:256]}"))

    def _expect(self, asked, host, digest) -> None:
        """Expect the machine at ``host`` to claim the token of ``digest``.

        One token for each machine that *we* named, and the rights we chose for
        it: the node doing the installing reports, it does not get to add a
        machine to this fleet."""
        detail = asked.detail
        if (not isinstance(detail, dict) or not isinstance(digest, str)
                or len(digest) != 64 or digest in detail["digests"]):
            return
        named = next((entry for entry in detail["labels"] if entry[0] == host), None)
        if named is None:
            return              # not one of ours, or its token is already known
        detail["labels"].remove(named)
        detail["digests"].add(digest)
        self.state.add_provisioned(digest, host=named[0], caps=detail["caps"],
                                   label=named[1])

    def _on_provision_result(self, src: NodeID, document: dict) -> None:
        asked = self._claim_inflight(src, document, "provision")
        if not asked:
            return
        results = clean_results(document.get("results"))
        for entry in results:
            if entry.get("ok"):
                self._expect(asked, entry.get("host"), entry.get("token_digest"))
        self._emit(CommandResult(src, _rid(document), "provision",
                                 all(r.get("ok") for r in results) if results else False,
                                 {"results": results}))

    # ======================================================================
    # Local provisioning (this node's own LAN, no relay involved)
    # ======================================================================

    async def scan_local(self, entries: list[str] | None = None) -> dict:
        hosts, rejected = await fleet_ssh.scan(entries)
        await fleet_ssh.attach_host_keys(hosts, timeout=KEYSCAN_TIMEOUT)
        return {"hosts": hosts, "rejected": rejected[:32],
                "targets": entries or fleet_ssh.local_subnets(),
                "networks": [] if entries else fleet_ssh.detected_networks(),
                "ssh_client": fleet_ssh.ssh_available(),
                "keys": fleet_ssh.discover_private_keys()}

    def local_publishers(self, *, auto: bool = True) -> list[dict]:
        """Whose releases this node accepts — the list a machine we provision
        can be handed, so it starts life accepting the same code we do.

        ``auto`` decides what the *new* machine does with them, not what this
        one does: the pins here keep their own flag, and the answer to "should
        that box install them while nobody watches" belongs to the operator
        deploying it. Empty when this node cannot answer, which is not an error
        — a node that pins nobody has nothing to pass on."""
        if self._release_publishers is None:
            return []
        try:
            listed = self._release_publishers()
        except Exception:                       # noqa: BLE001 — never crash a caller
            return []
        publishers = fleet_provision.clean_publishers(listed)
        for entry in publishers:
            entry["auto"] = bool(auto)
        return publishers

    async def provision_local(self, targets: list[dict], *, username: str,
                              password: str | None = None,
                              key_path: str | None = None,
                              key_data: str | None = None,
                              key_passphrase: str | None = None,
                              can_sudo: bool = True,
                              sudo_user: str | None = None,
                              sudo_password: str | None = None,
                              mode: str = "system",
                              caps: list[str] | None = None,
                              join_uris: list[str] | None = None,
                              join_code: str | None = None,
                              publishers: list[dict] | None = None,
                              options: dict | None = None,
                              on_progress=None) -> list[dict]:
        """Provision machines on *our* LAN, from this node, for ourselves.

        ``mode`` decides where the node lands: ``"system"`` gives it the
        dedicated service account under ``/opt`` that a host machine should
        have, ``"user"`` installs under the login account for a machine where
        root is not available."""
        if self._repo_root is None:
            raise fleet_provision.ProvisionError("no NMesh tree to push")
        caps = _provision_caps(caps)
        targets = _clean_targets(targets)
        creds = fleet_ssh.SshCredentials(username, password=password,
                                         key_path=key_path, key_data=key_data,
                                         key_passphrase=key_passphrase,
                                         can_sudo=can_sudo,
                                         sudo_user=sudo_user,
                                         sudo_password=sudo_password)
        if mode == "system" and not creds.has_elevation:
            raise fleet_provision.ProvisionError(
                "a system install needs root on the target: either the login "
                "account can sudo, or name one that can — or install under the "
                "login account instead")
        payload = fleet_provision.build_payload(self._repo_root)
        publishers = fleet_provision.clean_publishers(publishers)
        results = []
        try:
            for target in targets:
                uris, code = await self._fresh_invitation(join_uris or [],
                                                          join_code or "")
                preauth, token = fleet_provision.make_preauth(
                    self.node_id.raw, self._auth.public_key,
                    capabilities=caps, join_uris=uris, join_code=code,
                    label=target.get("label", target["ip"]),
                    publishers=publishers)
                digest = fleet_provision.token_digest(token)
                self.state.add_provisioned(digest, host=target["ip"], caps=caps,
                                           label=target.get("label", target["ip"]))
                result = await fleet_provision.provision_host(
                    target["ip"], creds, payload=payload, preauth=preauth,
                    port=int(target.get("port") or 22),
                    known_hosts_lines=target.get("known_hosts"),
                    mode=mode, options=options, on_progress=on_progress)
                result["token_digest"] = digest
                result["joins"] = bool(uris and code)
                results.append(result)
        finally:
            creds.wipe()
        return results

    # -- in-flight request bookkeeping ------------------------------------

    def _new_rid(self, target: NodeID, kind: str, **told) -> str:
        return self._inflight.open(target, kind, **told)

    def _claim_inflight(self, src: NodeID, document: dict, kind: str):
        """A reply counts only if it answers a request *we* minted, for this
        kind, from the node we sent it to. Unsolicited replies are dropped."""
        return self._inflight.claim(src, _rid(document), kind)

    def _on_error(self, src: NodeID, document: dict) -> None:
        rid = _rid(document)
        request = self._inflight.claim(src, rid)
        if request is None:
            return
        message = str(document.get("error", ""))[:256]
        if request.kind == "notice":
            # Only the ledger says this, and only of somebody it does not hold.
            if message.startswith("not authorised"):
                self.state.notice_told(src.raw.hex())
                self._telling.pop(src.raw.hex(), None)
            return
        # A refused console call is waited on by a live request; failing the
        # future is what turns it into an answer instead of a timeout.
        if rid in self._console_calls or rid in self._session_calls:
            self._fail_console(rid, message or "refused")
            return
        code = clean_code(document.get("code"))
        if rid in self._file_calls:
            self._fail_file(rid, message or "refused", code)
            return
        self._emit(Failure(src, rid, message, code))


class FileTransferError(Exception):
    """A file operation could not be delivered, or came back unusable.

    Distinct from the node refusing it: "permission denied over there" and
    "that node never answered" are different facts, and an operator acts on
    them differently. ``code`` names one a page can act on."""

    def __init__(self, message: str = "", code: str = "") -> None:
        super().__init__(message)
        self.code = code


class ShellInputError(Exception):
    """What was typed was not sent, in words for whoever typed it."""


class ConsoleProxyError(Exception):
    """A proxied console call could not be delivered.

    Distinct from the remote console answering with a status: "403 from that
    node" and "that node never answered" are different facts, and an operator
    needs to be able to tell them apart."""


class ConsoleProxyTimeout(ConsoleProxyError):
    """Nothing came back at all — as opposed to the node refusing.

    The one of the two worth asking again: a node restarting onto an update
    is silent for a while and then answers, and a refusal will not change by
    being repeated."""


# What a remote operator may reach through the proxy. Everything under /api/ is
# the console's own surface and already behind its session — except three
# families, each opened by a grant of its own and by nothing less:
#
#   /api/chat/ and /api/contacts/
#                — someone else's conversations, and the people they know, are
#                  not part of managing their node: `apps` is the grant that
#                  says they are.
#   /api/fleet/  — a managed node is not a jump host. Without `full`, one grant
#                  would chain into every node *that* node manages.
#   /api/remote/ — the proxy driving the proxy, which is `full`'s too: the
#                  operator reaching on through this node.
_NEEDS_APPS = ("/api/chat/", "/api/contacts/")
_NEEDS_FULL = ("/api/fleet/", "/api/remote/")


def console_path_refusal(path: str, *, apps: bool = False,
                         full: bool = False) -> str:
    """Empty when the path may be proxied, otherwise the reason it may not.

    ``apps`` and ``full`` are grants read from a ledger by the caller — the
    agent's of its operator, the operator's of the node it is driving — never
    anything a request carried."""
    if not path.startswith("/api/"):
        return "only the console API can be driven remotely"
    if full:
        return ""
    family = path.split("/")[2] if path.count("/") >= 2 else ""
    if any(path.startswith(prefix) for prefix in _NEEDS_FULL):
        return f"{family} needs the full capability on that node"
    if not apps and any(path.startswith(prefix) for prefix in _NEEDS_APPS):
        return f"{family} needs the apps capability on that node"
    return ""


# ---------------------------------------------------------------------------
# Helpers — all hostile-input safe
# ---------------------------------------------------------------------------

def _hold(table: dict, key: str):
    """Count one piece of work against ``key``; returns what gives it back."""
    table[key] = table.get(key, 0) + 1

    def release() -> None:
        remaining = table.get(key, 1) - 1
        if remaining > 0:
            table[key] = remaining
        else:
            table.pop(key, None)
    return release


def _lost_from(follower: dict, lines: int):
    """What to do when a push gives way: remember it for the next one."""
    def dropped() -> None:
        follower["lost"] = follower.get("lost", 0) + lines
    return dropped


def _provision_caps(caps) -> list[str]:
    """What a machine about to be installed will grant whoever asked for it.

    Only ``None`` takes the default, because the default is *everything*: read
    any other way, an operator who unticked every box, or mistyped the one they
    wanted, would be handed the whole machine."""
    if caps is None:
        return list(PROVISION_CAPS)
    chosen = exact_caps(caps)
    if chosen is None:
        raise fleet_provision.ProvisionError(
            "that list names a right this node does not know")
    if not chosen:
        raise fleet_provision.ProvisionError(
            "choose at least one right for the machines to grant")
    return chosen


def _granted_of(asked, claimed) -> list[str]:
    """What a machine we installed grants us: what we chose, less whatever it
    says it holds back. Its word can take away from the list, never add to it."""
    asked, claimed = clean_caps(asked), clean_caps(claimed)
    allowed = effective_caps(asked)
    return [cap for cap in claimed if cap in allowed] or asked


def _file_path(value) -> str:
    """A path on its way *out*, checked here so the operator hears why now.

    Truncating it would be worse than refusing: a path cut at 4096 characters is
    a different file, and the operator would be told nothing. The far side
    checks it again — this one is for the person waiting."""
    text = "" if value is None else str(value)
    if len(text) > fleet_files.MAX_PATH or "\x00" in text:
        raise FileTransferError("that path cannot be used")
    return text


def _file_name(value) -> str:
    """One path component, refused rather than trimmed, for the same reason."""
    try:
        return fleet_files.clean_name(value)
    except fleet_files.FileError as exc:
        raise FileTransferError(str(exc), exc.code) from None


def _key_material(value) -> str | None:
    """Validate key material arriving from the network before it is written to
    a file. Shape check only — OpenSSH reads the file and is the real judge."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_KEY_DATA:
        return None
    return value if "PRIVATE KEY" in value else None


def _dump_json(document: dict, *trim_keys: str) -> bytes:
    """Serialise a reply so it fits one DATA frame.

    Cutting JSON at a byte offset produces something the far side cannot parse
    and therefore drops in silence — the worst possible failure for a reply the
    operator is waiting on. So we drop **entries**, never bytes: the named list
    keys are shortened until the frame fits, and ``truncated`` says how many
    went. A short answer beats an answer that never arrives.

    A named key holding **text** is cut at a character instead, from the front:
    a log or a command's output is read from its end, and the alternative is a
    guess at how much a terminal's escape bytes will grow under JSON escaping —
    where one ``ESC`` becomes six characters, so no fixed ceiling on the text is
    both safe and useful."""
    blob = _encode(document)
    if len(blob) <= MAX_BODY:
        return blob
    document = dict(document)
    dropped = 0
    for key in trim_keys:
        text = document.get(key)
        if isinstance(text, str) and text:
            keep = len(text)
            while keep > 0:
                keep = keep * 3 // 4 if keep > 64 else 0
                document[key] = text[len(text) - keep:]
                blob = _encode(document)
                if len(blob) <= MAX_BODY:
                    return blob
            document[key] = ""
            continue
        items = document.get(key)
        if not isinstance(items, list) or not items:
            continue
        keep = len(items)
        while keep > 0:
            keep = keep * 3 // 4 if keep > 4 else keep - 1
            document[key] = items[:keep]
            document["truncated"] = dropped + (len(items) - keep)
            blob = _encode(document)
            if len(blob) <= MAX_BODY:
                return blob
        dropped += len(items)
        document[key] = []
    # Even with every list emptied the fixed part is too big: say so rather
    # than send a frame nobody can read.
    return _encode({"rid": str(document.get("rid", ""))[:RID_LEN * 2],
                    "truncated": dropped, "error": "reply too large"})


def _encode(document: dict) -> bytes:
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


def _finite(text: str) -> float | None:
    value = float(text)
    return value if math.isfinite(value) else None


def _load_json(raw: bytes) -> dict | None:
    if not raw or len(raw) > MAX_BODY:
        return None
    try:
        # `NaN` and `Infinity` are Python's own words, not JSON: written back
        # into an answer they are a document no browser will read, so they never
        # get in. A number too large for a float is one of them.
        document = json.loads(raw.decode("utf-8"), parse_float=_finite,
                              parse_constant=lambda _word: None)
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def _link_shape(links) -> tuple:
    """What makes a link list a *different* link list.

    The identities and the media, and nothing that moves on its own: a latency
    changes on every probe, and a map that pushed a frame for that would be a
    map costing a frame a second per follower for ever."""
    return tuple(sorted((str(link.get("id") or ""),
                         str(link.get("transport") or ""))
                        for link in links if isinstance(link, dict)))



def _log_run(raw) -> str:
    """A log run as it may travel: short hex, or nothing. It names which life of
    a machine's log a number belongs to and is compared, never interpreted —
    so anything else is simply no run at all."""
    text = str(raw or "")[:32].lower()
    return text if text and all(c in "0123456789abcdef" for c in text) else ""

def _clean_console_password(raw) -> str:
    """A console password a claim carries, or ``""``. Held to the console's
    own rules (``console_auth.validate``) and to printable text, since it ends
    on a screen."""
    if not isinstance(raw, str) or not raw.isprintable():
        return ""
    try:
        return console_auth.validate(raw)
    except console_auth.CredentialError:
        return ""


def _rid(document: dict) -> str:
    rid = document.get("rid")
    return rid[:RID_LEN * 2] if isinstance(rid, str) else ""


def _invite_ttl(value) -> float:
    """A lifetime from anywhere — a page, the network — made safe.

    Bounded on both sides of the wire: the operator's number is a request, and
    the node that will honour the invitation is the one that decides what it is
    worth leaving live."""
    try:
        window = float(value)
    except (TypeError, ValueError):
        return INVITE_TTL_DEFAULT
    if window != window or window <= 0:          # NaN, zero, negative
        return INVITE_TTL_DEFAULT
    return min(window, INVITE_TTL_MAX)


def _as_time(value) -> float:
    try:
        moment = float(value)
    except (TypeError, ValueError):
        return 0.0
    return moment if 0 <= moment < 1e12 else 0.0


def _hex_bytes(value, length: int) -> bytes | None:
    if not isinstance(value, str) or len(value) != length * 2:
        return None
    try:
        return bytes.fromhex(value)
    except ValueError:
        return None


def _dim(value) -> int:
    """Clamp a terminal dimension. A hostile winsize must not reach ioctl raw."""
    try:
        return max(1, min(int(value), 1000))
    except (TypeError, ValueError):
        return 24


def _clean_targets(raw) -> list[dict]:
    """Validate a provisioning target list from the network."""
    if not isinstance(raw, list):
        return []
    out = []
    for entry in raw[:64]:
        if not isinstance(entry, dict):
            continue
        ip = entry.get("ip")
        # A literal address, not "any string". These arrive from a managed
        # node's LAN scan, and the operator picks from what comes back — so a
        # hostile scan could answer with `collector.attacker.example` under a
        # label reading `192.168.1.42`, and the SSH password typed for that
        # deploy would be offered to whatever answered. A scan produces
        # addresses; anything else is not a scan result.
        if not _is_literal_address(ip):
            continue
        try:
            port = int(entry.get("port") or 22)
        except (TypeError, ValueError):
            port = 22
        known = entry.get("known_hosts")
        out.append({
            "ip": ip,
            "port": port if 0 < port < 65536 else 22,
            "label": str(entry.get("label") or ip)[:128],
            "known_hosts": [k for k in known if isinstance(k, str)][:8]
                           if isinstance(known, list) else [],
        })
    return out


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    try:
        import fcntl
        import termios
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except Exception:
        pass


_STEP_MARKER = "::nmesh-step::"


def _step_name(command: list) -> str:
    """A human name for a step, from the command about to run."""
    if not command:
        return "step"
    tail = [part for part in command if not part.startswith("-")]
    binary = os.path.basename(tail[0]) if tail else os.path.basename(command[0])
    if binary in ("sudo", "doas") and len(tail) > 1:
        binary = os.path.basename(tail[1])
    verb = next((part for part in command[1:]
                 if not part.startswith("-") and "/" not in part), "")
    return f"{binary} {verb}".strip()


def _take_step_marker(text: str):
    """Split a chunk into ``(step, remaining text)``.

    The wrapper announces its own steps on stdout because it is the only thing
    that knows how many it has. Recognising them here keeps them out of the
    output pane, where they would read as noise."""
    if _STEP_MARKER not in text:
        return None, text
    step = None
    kept = []
    for line in text.splitlines(keepends=True):
        marker = line.strip()
        if marker.startswith(_STEP_MARKER):
            body = marker[len(_STEP_MARKER):].strip()
            if body == "done":
                continue
            index, _, name = body.partition(" ")
            position, _, total = index.partition("/")
            try:
                step = {"index": int(position), "total": int(total or position),
                        "name": name or "step"}
            except ValueError:
                step = None
            continue
        kept.append(line)
    return step, "".join(kept)


def _clean_env() -> dict:
    """A minimal environment for a spawned maintenance command. The node's own
    connector token lives in ``os.environ``; never hand it to a child."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "USER", "LOGNAME")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    env["DEBIAN_FRONTEND"] = "noninteractive"
    return env


def _shell_env() -> dict:
    """What an interactive shell is started with.

    ``TERM`` names the terminal at the *other* end, and that is always the
    console's emulator — never whatever the node process happened to inherit.
    A node started from a Linux console passed on ``TERM=linux``, and every
    program then drew with that console's sequences into an xterm-class
    emulator: ``top`` set a cursor shape the emulator read as a question, and
    answered itself into the program's input. The locale defaults to UTF-8 for
    the same reason: the emulator decodes UTF-8, and a box drawn in another
    encoding is a screen of replacement glyphs."""
    env = _clean_env()
    env.pop("DEBIAN_FRONTEND", None)
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    if "UTF-8" not in (env.get("LC_ALL") or env.get("LANG") or "").upper().replace("UTF8", "UTF-8"):
        env.pop("LC_ALL", None)
        env["LANG"] = "C.UTF-8"
    return env


# The docker operations, named once. A message type per container verb would be
# twenty entries in the dispatch table for one capability, and the capability is
# the gate — so the verb is a field, and an unknown one is refused here.
_DOCKER_OPS = {
    "overview": FleetApp._docker_overview,
    "containers": FleetApp._docker_containers,
    "container": FleetApp._docker_container,
    "logs": FleetApp._docker_logs,
    "act": FleetApp._docker_act,
    "images": FleetApp._docker_images,
    "stats": FleetApp._docker_stats,
    "volumes": FleetApp._docker_volumes,
    "networks": FleetApp._docker_networks,
    "remove_image": FleetApp._docker_remove_image,
    "pull": FleetApp._docker_pull,
    "deploy": FleetApp._docker_deploy,
    "stacks": FleetApp._docker_stacks,
    "stack": FleetApp._docker_stack,
    "stack_file": FleetApp._docker_stack_file,
    "check": FleetApp._docker_check,
    "recreate": FleetApp._docker_recreate,
    "deploy_stack": FleetApp._docker_deploy_stack,
    "portainer": FleetApp._docker_portainer_set,
    "portainer_probe": FleetApp._docker_portainer_probe,
}


def _docker_slow(op: str, document: dict) -> bool:
    """Whether an operation pulls images or waits on a redeploy — minutes,
    not a round trip."""
    return op in _DOCKER_SLOW_OPS or (op == "stack" and document.get("action") == "update")


# Dispatch tables, built once. Keeping them beside the handlers makes the set of
# accepted message types explicit: anything not listed here is dropped.
_SIGNED_INBOUND = {
    ENROL_REQUEST: FleetApp._on_enrol_request,
    ENROL_GRANT: FleetApp._on_enrol_grant,
    ENROL_DENY: FleetApp._on_enrol_deny,
    ENROL_REVOKE: FleetApp._on_revoke,
    ENROL_NARROW: FleetApp._on_cap_narrow,
    CONSOLE_REQUEST: FleetApp._on_console_request,
    CONSOLE_SESSION: FleetApp._on_console_session,
    FILE_REQUEST: FleetApp._on_file_request,
    PREAUTH_CLAIM: FleetApp._on_preauth_claim,
    STATUS_REQUEST: FleetApp._on_status_request,
    LOGS_REQUEST: FleetApp._on_logs_request,
    LINKS_REQUEST: FleetApp._on_links_request,
    INVITE_REQUEST: FleetApp._on_invite_request,
    UPDATE_REQUEST: FleetApp._on_update_request,
    DOCKER_REQUEST: FleetApp._on_docker_request,
    SHELL_OPEN: FleetApp._on_shell_open,
    SCAN_REQUEST: FleetApp._on_scan_request,
    PROVISION_REQUEST: FleetApp._on_provision_request,
}

_PURPOSE_FOR = {
    ENROL_REQUEST: PURPOSE_ENROL,
    ENROL_GRANT: PURPOSE_GRANT,
    ENROL_DENY: PURPOSE_GRANT,
    ENROL_REVOKE: PURPOSE_GRANT,
    ENROL_NARROW: PURPOSE_NARROW,
    CONSOLE_REQUEST: PURPOSE_BY_CAP["manage"],
    CONSOLE_SESSION: PURPOSE_BY_CAP["passwordless"],
    FILE_REQUEST: PURPOSE_BY_CAP["shell"],
    PREAUTH_CLAIM: PURPOSE_PREAUTH,
    STATUS_REQUEST: PURPOSE_BY_CAP["status"],
    LOGS_REQUEST: PURPOSE_BY_CAP["logs"],
    LINKS_REQUEST: PURPOSE_BY_CAP["links"],
    INVITE_REQUEST: PURPOSE_BY_CAP["invite"],
    UPDATE_REQUEST: PURPOSE_BY_CAP["update"],
    DOCKER_REQUEST: PURPOSE_BY_CAP["docker"],
    SHELL_OPEN: PURPOSE_BY_CAP["shell"],
    SCAN_REQUEST: PURPOSE_BY_CAP["scan"],
    PROVISION_REQUEST: PURPOSE_BY_CAP["provision"],
}

_REPLY_INBOUND = {
    STATUS_REPORT: FleetApp._on_status_report,
    INVITE_ISSUED: FleetApp._on_invite_issued,
    LOGS_REPLY: FleetApp._on_logs_reply,
    LINKS_REPLY: FleetApp._on_links_reply,
    UPDATE_OUTPUT: FleetApp._on_update_output,
    UPDATE_RESULT: FleetApp._on_update_result,
    DOCKER_REPLY: FleetApp._on_docker_reply,
    SHELL_OPENED: FleetApp._on_shell_opened,
    SCAN_RESULT: FleetApp._on_scan_result,
    PROVISION_PROGRESS: FleetApp._on_provision_progress,
    PROVISION_RESULT: FleetApp._on_provision_result,
    CONSOLE_REPLY: FleetApp._on_console_reply,
    CONSOLE_SESSION_ISSUED: FleetApp._on_console_session_issued,
    FILE_REPLY: FleetApp._on_file_reply,
    FILE_DATA: FleetApp._on_file_reply,
    ERROR: FleetApp._on_error,
}

"""
Console bridge for the fleet app.

Same shape as :mod:`src.apps.chat_web`: the HTTP front-end runs on the console's
server thread while the app lives on the event loop, so this class is the
thread-safe seam between them. It subscribes to the app's events, keeps a
bounded model the browser can poll, and marshals every action back onto the
loop.

A monotonic ``version`` counter drives polling: any change — a new enrolment
request, a status report, a line of update output, a byte of shell — bumps it, so
the front-end knows to redraw without diffing everything itself.

Everything the browser can reach is bounded: log lines, scan results, shell
backlog per session, and the number of live shells. A managed node that floods
its operator with output costs a bounded amount of memory and nothing more.
"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import threading
import time
from collections import OrderedDict, deque

from .. import app_api
from ..node_id import NodeID
from . import fleet_files, fleet_links, fleet_logs
from .. import console_feed
from .fleet_docker import DockerError
from .fleet import (
    CapsChanged, CommandOutput, CommandResult, ConsoleProxyError,
    ConsoleProxyTimeout, DockerReport,
    EnrolAnswered, EnrolRequested, Failure, FileTransferError, InviteIssued,
    LinksReceived, LogsReceived, NodeAdopted, Revoked, ScanReceived,
    ShellClosed, ShellOpened, ShellOutput, StatusReceived,
)
from .fleet_state import (CAP_DESCRIPTIONS, CAP_LEVEL, CAPABILITIES, LEVELS,
                          clean_caps, effective_caps)

MAX_LOG = 500                 # activity lines kept for the UI
MAX_SHELL_BACKLOG = 256 * 1024   # bytes buffered per shell session
MAX_SHELLS = 8                # shell sessions tracked at once
MAX_SCAN_HOSTS = 256
MAX_UPDATES = 64              # per-node update progress kept for the UI
MAX_INVITES = 32              # invitations held for the page, one per request
MAX_DOCKER_ANSWERS = 32       # docker answers held for the page that asked
# What a docker operation costs on the far side. The reads are one round trip;
# the ones that pull images are minutes, and a browser is not going to hold a
# request open for those — they are started, and the page asks for the answer
# (`op: "answer"`) until it is there.
_DOCKER_WAIT = 25.0
_DOCKER_SLOW = ("pull", "deploy", "deploy_stack", "check", "recreate")
_DOCKER_ACTS = ("act", "pull", "deploy", "stack", "deploy_stack", "recreate",
                "portainer")
# How long a caller waits for a managed node to answer with an invitation. A
# mesh hop and one signature, not a job: long enough for a slow path, short
# enough that a page is never left hanging on a node that went away.
_INVITE_WAIT = 20.0


def _dump(document) -> bytes:
    return json.dumps(document).encode("utf-8")


def _load(body: bytes) -> dict:
    try:
        document = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, AttributeError):
        return {}
    return document if isinstance(document, dict) else {}


def _step_line(step: dict) -> str:
    index, total = step.get("index") or 0, step.get("total") or 0
    name = str(step.get("name") or "step")[:64]
    position = f"{index}/{total}" if total else str(index)
    return f"step {position}: {name}"
# How much of a failed machine's own output reaches the activity log. Bounded
# because it comes from a machine we do not control, and because a log nobody
# can scroll is a log nobody reads.
_FAIL_LOG_LINES = 20
MAX_JOBS = 256                # tracked operations; the finished give way first
DONE_JOBS = 64                # finished ones kept for the page
_CALL_TIMEOUT = 30.0
# One file operation. Longer than an ordinary call because the far side may be
# reading from a slow disk, and short enough that a page never hangs on a node
# that has gone away.
_FILE_TIMEOUT = 40.0
# How often the follows are reconciled against the policies and renewed. Well
# inside `fleet.LOG_FOLLOW_TTL`, so a node never stops sending between two
# renewals, and long enough that following forty machines is forty frames a
# minute rather than a conversation.
_FOLLOW_INTERVAL = 60.0
# How long after a page last read a shell this console still says somebody is
# there. A held read lasts well under this, and a closed tab stops saying it.
_SHELL_WATCHED = 60.0
# The same for links, and far shorter: a link follow is meant to lapse quickly
# when nobody is drawing the map (`fleet.LINK_FOLLOW_TTL`), so it has to be
# renewed well inside that. Cheap while nothing is watching — with no page open
# this loop asks nothing at all.
_LINKS_INTERVAL = 12.0
MAX_REMOTE_SESSIONS = 8       # remote consoles one browser session may hold
REMOTE_IDLE = 3600.0          # a remote session forgotten after an hour idle
# Shortest gap between two attempts to get a fresh session from a node that
# dropped ours. A node restarting is silent for a while, and every page on the
# console is asking it something; one attempt per gap is enough to notice it is
# back.
REMOTE_REISSUE_EVERY = 5.0


def _login_refusal(data: dict) -> str:
    """Why a remote console refused a sign-in, for a person. Its two code words
    (`webconsole._handle_login`) are for that console's own page."""
    error = data.get("error")
    if error == "locked":
        wait = data.get("retry_after")
        return ("too many attempts on that console"
                + (f", try again in {wait} s" if type(wait) is int and wait > 0
                   else ", try again later"))
    if error == "busy":
        return "that console is busy, try again in a moment"
    return str(error or "that password was refused")[:200]


class FleetBridge:
    """Loop-thread-safe fleet state + actions for the console front-end."""

    def __init__(self, fleet_app) -> None:
        self._app = fleet_app
        self._loop: asyncio.AbstractEventLoop | None = None
        # A condition rather than a plain lock: every mutation already ends in
        # `_bump`, so "something moved" is a signal that costs nothing to send
        # and lets a reader park on it instead of asking again on a timer.
        self._lock = threading.Condition()
        # (local session token, node hex) -> {token, at}. Memory only.
        self._remote: OrderedDict = OrderedDict()
        self._version = 0
        self._log: deque = deque(maxlen=MAX_LOG)
        self._log_seq = 0
        self._scans: dict[str, dict] = {}          # node hex -> last scan result
        # rid -> the invitation a node minted for us. By request, so that two
        # people asking the same node each get their own. Held here
        # rather than logged: the code *is* the secret, and an activity log is
        # a long-lived list on a screen anybody walking past can read.
        self._invites: "OrderedDict[str, dict]" = OrderedDict()
        # node hex -> where its update has got to. An update runs for minutes;
        # the node list should say so rather than leaving a scrolling log as the
        # only sign of life.
        self._updates: "OrderedDict[str, dict]" = OrderedDict()
        self._shells: "OrderedDict[str, dict]" = OrderedDict()
        # rid -> the answer to one docker operation. Held here rather than in
        # the snapshot: a container list is what a page asked for once, not
        # something every poll should carry to every open tab.
        self._docker: "OrderedDict[str, dict]" = OrderedDict()
        # rid -> what we asked, of whom, and how it ended. A remote action
        # answers asynchronously; without this the page has no way to say
        # whether it succeeded, failed, or is still running.
        self._jobs: "OrderedDict[str, dict]" = OrderedDict()
        # Outcomes that arrived before the calling thread had recorded the rid.
        # A nearby peer can answer in under a millisecond, well before
        # ``_call`` returns, so completion must not depend on that ordering.
        self._done_early: "OrderedDict[str, tuple]" = OrderedDict()
        self._early_results: "OrderedDict[str, list]" = OrderedDict()
        self._notice: str = ""
        # The logs of the machines we manage, one bounded ring each
        # (`fleet_logs.LogArchive`). Memory only, like every ring in this
        # product: what an operator chose to *collect* is persisted in the
        # ledger, what was collected is not.
        self._logs = fleet_logs.LogArchive()
        self._logs.set_default_megabytes(
            self._app.state.log_defaults().get("megabytes"))
        self._follow_task: asyncio.Task | None = None
        self._links_task: asyncio.Task | None = None
        # What the machines we manage say they are connected to, while it is
        # still true (`fleet_links.LinkMap`). Held here rather than in the page
        # that draws it, so a reload does not empty the map and two tabs do not
        # each go asking every machine — and in memory, because a claim about
        # somebody else's neighbours is not something to still have after a
        # restart.
        self._links = fleet_links.LinkMap()

    # -- lifecycle --------------------------------------------------------

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._app.add_listener(self._on_event)
        # Armed *on* the loop, never from whatever thread called this: a task
        # created from another thread is created outside the loop's own
        # bookkeeping, and this is called from the console's start as readily
        # as from the node's.
        loop.call_soon_threadsafe(self._arm_follow_loop)

    def _arm_follow_loop(self) -> None:
        loop = asyncio.get_event_loop()
        if self._follow_task is None or self._follow_task.done():
            self._follow_task = loop.create_task(self._follow_loop())
        if self._links_task is None or self._links_task.done():
            self._links_task = loop.create_task(self._links_loop())

    def stop(self) -> None:
        self._app.remove_listener(self._on_event)
        for name in ("_follow_task", "_links_task"):
            task = getattr(self, name)
            if task is not None:
                task.cancel()
                setattr(self, name, None)

    @property
    def me(self) -> str:
        return self._app.node_id.raw.hex()

    def _bump(self) -> None:
        self._version += 1
        # Held under `_lock` by every caller, which is what makes this legal —
        # and what makes a waiter's check-then-wait free of a race.
        self._lock.notify_all()

    def _say(self, level: str, text: str, node: str = "") -> None:
        with self._lock:
            self._log_seq += 1
            self._log.append({"seq": self._log_seq, "at": time.time(),
                              "level": level, "text": text[:512], "node": node})
            self._bump()

    # -- events from the app ----------------------------------------------

    def _on_event(self, event) -> None:
        node = getattr(event, "src", None)
        node_hex = node.raw.hex() if isinstance(node, NodeID) else ""
        short = node_hex[:12]
        if isinstance(event, EnrolRequested):
            self._say("warn", f"{short}… asks to manage this node "
                              f"({', '.join(event.caps)})", node_hex)
        elif isinstance(event, EnrolAnswered):
            self._say("ok" if event.granted else "warn",
                      f"{short}… {'granted ' + ', '.join(event.caps) if event.granted else 'denied: ' + event.reason}",
                      node_hex)
        elif isinstance(event, NodeAdopted):
            if event.password:
                self._app.state.add_password(node_hex, event.password,
                                             host=event.host, label=event.label)
            self._say("ok", f"{event.host or short}… came online and joined "
                            f"the fleet" + (" — its console password is waiting "
                                            "to be read" if event.password
                                            else ""), node_hex)
        elif isinstance(event, Revoked):
            self._say("warn", short + {
                "operator": "… gave up its last right on this node",
                "managed": "… no longer lets us manage it",
            }.get(event.direction, "… revoked the relationship"), node_hex)
        elif isinstance(event, CapsChanged):
            what = ("may now" if event.direction == "operator"
                    else "now lets us")
            self._say("warn", f"{short}… {what} {', '.join(event.caps)}",
                      node_hex)
        elif isinstance(event, LinksReceived):
            if event.links or event.pushed or event.following:
                self._links.absorb(node_hex, event.links)
                with self._lock:
                    self._bump()
            if not event.pushed and event.following is None:
                self._finish(event.rid, "ok")
        elif isinstance(event, LogsReceived):
            kept = self._logs.absorb(node_hex, event.lines, lost=event.lost,
                                     run=event.run)
            if event.following is True and self._logs.clear_problem(node_hex):
                kept = kept or 1          # the page has news: it sends again
            if event.following is False:
                self._say("warn", f"{short}… stopped sending its log", node_hex)
            if kept or event.lost:
                with self._lock:
                    self._bump()
            if not event.pushed and event.following is None:
                self._finish(event.rid, "ok")
        elif isinstance(event, StatusReceived):
            self._finish(event.rid, "ok")
            with self._lock:
                self._bump()
        elif isinstance(event, CommandOutput):
            self._resume(event.rid)
            if event.step:
                self._note_update_step(node_hex, event.step)
                self._say("step", _step_line(event.step), node_hex)
            if event.text.strip():
                self._say("out", event.text.rstrip(), node_hex)
        elif isinstance(event, CommandResult):
            if event.kind == "update":
                self._finish_update(node_hex, event.ok,
                                    event.detail.get("elapsed")
                                    if isinstance(event.detail, dict) else None)
            detail = ""
            if event.kind == "provision":
                results = event.detail.get("results") or []
                good = sum(1 for entry in results if entry.get("ok"))
                detail = f"{good}/{len(results)} machine(s) installed"
                self._say_failures(results, node_hex)
                self._keep_results(event.rid, results)
            self._finish(event.rid, "ok" if event.ok else "failed", detail)
            self._say("ok" if event.ok else "err",
                      f"{event.kind} {'finished' if event.ok else 'failed'} "
                      f"on {short}…" + (f" — {detail}" if detail else ""),
                      node_hex)
        elif isinstance(event, ScanReceived):
            with self._lock:
                self._scans[node_hex] = {"at": time.time(),
                                         "hosts": event.hosts[:MAX_SCAN_HOSTS],
                                         "networks": event.networks[:32],
                                         "rejected": event.rejected[:32],
                                         "truncated": event.truncated}
                self._bump()
            self._finish(event.rid, "ok",
                         f"{len(event.hosts)} SSH host(s)")
            self._say("ok", f"{short}… swept {_describe(event.networks)} and "
                            f"found {len(event.hosts)} SSH host(s)", node_hex)
            for bad in event.rejected:
                self._say("warn", f"{short}… could not understand target "
                                  f"{bad!r}", node_hex)
        elif isinstance(event, InviteIssued):
            self._record_invite(node_hex, event)
            self._finish(event.rid, "ok", "invitation issued")
            # What it is worth, never what it is: the code goes to the dialog
            # that asked for it and nowhere else.
            self._say("ok", f"{short}… issued an invitation to its mesh, valid "
                            f"{_window(event.ttl)}", node_hex)
        elif isinstance(event, DockerReport):
            with self._lock:
                while len(self._docker) >= MAX_DOCKER_ANSWERS:
                    self._docker.popitem(last=False)
                self._docker[event.rid] = dict(event.data, node=node_hex,
                                               op=event.op, at=time.time())
                self._bump()
            self._finish(event.rid, "ok", _docker_line(event.op, event.data))
            # Only the acts are logged. A list of containers is a page asking a
            # question, and an activity log full of questions hides the answers.
            if event.op in _DOCKER_ACTS:
                self._say("ok", f"{short}…: {_docker_line(event.op, event.data)}",
                          node_hex)
        elif isinstance(event, ShellOpened):
            self._finish(event.rid, "ok")
            self._open_shell_record(event.sid.hex(), node_hex, event.rid)
            self._say("ok", f"shell opened on {short}…", node_hex)
        elif isinstance(event, ShellOutput):
            self._append_shell(event.sid.hex(), event.data)
        elif isinstance(event, ShellClosed):
            with self._lock:
                record = self._shells.get(event.sid.hex())
                if record is not None:
                    record["open"] = False
                    record["status"] = event.status
                self._bump()
            self._say("warn", f"shell closed on {short}…", node_hex)
        elif isinstance(event, Failure):
            if self._app.is_log_follow(node_hex, event.rid):
                # A follow refused — renewed every minute, so said once, on the
                # machine's own line in the log page, instead of an error in the
                # activity feed sixty times an hour.
                if self._logs.note_problem(node_hex, event.error):
                    self._say("warn", f"{short}… will not send its log: "
                                      f"{event.error}", node_hex)
                    with self._lock:
                        self._bump()
                return
            with self._lock:
                job = self._jobs.get(event.rid) or {}
            if job.get("kind") == "update":
                self._finish_update(node_hex, False, None)
            self._finish(event.rid, "failed", event.error, event.code)
            self._say("err", f"{short}…: {event.error}", node_hex)

    def _job(self, rid: str, kind: str, node_hex: str) -> str:
        """Record an operation as running. Returns the rid unchanged so callers
        can keep returning it."""
        if not rid:
            return rid
        with self._lock:
            # `why` is a word for a program — "no_answer" when that machine said
            # nothing at all, or the code it refused with — beside `detail`,
            # which is a sentence.
            job = {"rid": rid, "kind": kind, "node": node_hex,
                   "state": "running", "detail": "", "why": "", "at": time.time()}
            early = self._done_early.pop(rid, None)
            if early is not None:
                job.update(state=early[0], detail=early[1], why=early[2])
            results = self._early_results.pop(rid, None)
            if results is not None:
                job["results"] = results
            self._jobs[rid] = job
            done = [key for key, held in self._jobs.items()
                    if held["state"] != "running" and key != rid]
            for key in done[:max(0, len(done) - DONE_JOBS)]:
                del self._jobs[key]       # a job still running is not forgotten
            while len(self._jobs) > MAX_JOBS:
                self._jobs.popitem(last=False)
            self._bump()
        return rid

    def _resume(self, rid: str) -> None:
        """A machine given up on speaks after all: it is running, not silent."""
        with self._lock:
            job = self._jobs.get(rid)
            if job is not None and job["why"] == "no_answer":
                job.update(state="running", detail="", why="", at=time.time())
                self._bump()

    def _finish(self, rid: str, state: str, detail: str = "",
                why: str = "") -> None:
        """Close an operation. Safe in either order: an outcome that beats its
        own registration is parked and applied when the job appears."""
        if not rid:
            return
        with self._lock:
            job = self._jobs.get(rid)
            if job is None:
                while len(self._done_early) >= MAX_JOBS:
                    self._done_early.popitem(last=False)
                self._done_early[rid] = (state, detail[:256], why)
                return
            job.update(state=state, detail=detail[:256], why=why, at=time.time())
            self._bump()

    def _keep_results(self, rid: str, results: list) -> None:
        """What became of each machine of one installation, for the page that
        asked: which key to compare, what to type again. What the machines
        printed goes to the activity log; it is too long for every snapshot."""
        kept = [{key: entry[key] for key in
                 ("host", "label", "ok", "status", "error", "code", "keys")}
                for entry in results]
        with self._lock:
            job = self._jobs.get(rid)
            if job is not None:
                job["results"] = kept
                return
            while len(self._early_results) >= MAX_JOBS:
                self._early_results.popitem(last=False)
            self._early_results[rid] = kept

    def _say_failures(self, results: list, node_hex: str) -> None:
        """The target's own words about why it failed. Without these the log
        says only that something went wrong, which is where this whole feature
        used to leave the operator."""
        for entry in results:
            if entry.get("ok"):
                continue
            self._say("err", f"{entry.get('host')}: {entry.get('error')}", node_hex)
            for line in (entry.get("output") or [])[-_FAIL_LOG_LINES:]:
                self._say("out", f"{entry.get('host')}: {line}", node_hex)

    def _record_invite(self, node_hex: str, event) -> None:
        """Hold one invitation, with its QR drawn once.

        Once, because the snapshot is polled: an SVG re-encoded on every poll is
        the same picture paid for again and again."""
        svg = ""
        if event.ticket:
            try:
                from .. import qr
                svg = qr.svg_for(event.ticket)
            except Exception:
                svg = ""            # a ticket without a picture is still a ticket
        with self._lock:
            while len(self._invites) >= MAX_INVITES:
                self._invites.popitem(last=False)
            self._invites[event.rid] = {
                "node": node_hex, "at": time.time(), "rid": event.rid,
                "uris": list(event.uris), "code": event.code,
                "ticket": event.ticket, "qr_svg": svg,
                "expires_at": event.expires_at, "ttl": event.ttl,
            }
            self._bump()

    def waiting_passwords(self) -> list:
        """Which machines have a password waiting — never the password."""
        return self._app.state.passwords()

    def take_password(self, node_hex: str) -> dict | None:
        """A provisioned machine's console password. It is forgotten ten minutes
        after it was first handed over (``forget_at``), not at once: an answer
        can be lost with the tab that asked, and there is no other copy."""
        entry = self._app.state.read_password(str(node_hex))
        with self._lock:
            self._bump()
        return entry

    def take_invite(self, node_hex: str, rid: str = "") -> dict | None:
        """Hand the invitation to the page that asked, and forget it.

        Read once on purpose. It is a single-use secret, and a console that
        keeps re-serving it to every poll is a console that leaves it on the
        screen of whoever opens the fleet page next. With ``rid``, only the one
        that request asked for: it is looked at before it is taken."""
        with self._lock:
            held = next((key for key, entry in self._invites.items()
                         if entry["node"] == str(node_hex)
                         and (not rid or key == rid)), None)
            invite = self._invites.pop(held, None)
            if invite is not None:
                self._bump()
        return invite

    def _open_shell_record(self, sid: str, node_hex: str, rid: str = "") -> None:
        with self._lock:
            while len(self._shells) >= MAX_SHELLS:
                ended = next((key for key, held in self._shells.items()
                              if not held["open"]), next(iter(self._shells)))
                del self._shells[ended]
            # The request it answers is kept with it: that is how a page that
            # asked for a shell finds *that* shell, rather than whichever one on
            # the machine happens to be newest.
            self._shells[sid] = {"sid": sid, "node": node_hex, "open": True,
                                 "data": bytearray(), "seq": 0, "status": None,
                                 "rid": str(rid or ""), "at": time.time(),
                                 "read_at": time.monotonic()}
            self._bump()

    def _append_shell(self, sid: str, data: bytes) -> None:
        with self._lock:
            record = self._shells.get(sid)
            if record is None:
                return          # output for a session we are not showing
            buffer = record["data"]
            buffer += data
            if len(buffer) > MAX_SHELL_BACKLOG:
                # Keep the tail: a terminal's recent output is what matters.
                del buffer[:len(buffer) - MAX_SHELL_BACKLOG]
            record["seq"] += len(data)
            self._bump()

    # -- snapshot (what the browser polls) --------------------------------

    def snapshot(self, since: int = 0, *, have=None, proto: int = 1) -> dict:
        """What a page reads, in the shape it asked for.

        Split into named sections and handed to :mod:`src.console_feed`, which
        sends back only the ones whose content actually moved. A ledger of forty
        machines re-encoded and re-sent because one job finished is most of what
        a console costs, and on a relay it is the whole of it.

        The split is by *question*, not by size: "which machines do I manage",
        "what is running", "what has this node been told". A section is what a
        view redraws when it changes."""
        state = self._app.state
        with self._lock:
            version = self._version + state.version
            log = [entry for entry in self._log if entry["seq"] > since]
            scans = {node: dict(value) for node, value in self._scans.items()}
            updates = {node: dict(value) for node, value in self._updates.items()}
            shells = [{"sid": r["sid"], "node": r["node"], "open": r["open"],
                       "seq": r["seq"], "status": r["status"]}
                      for r in self._shells.values()]
            jobs = [dict(job) for job in self._jobs.values()]
        sections = {
            "me": self.me,
            # `caps` is what a human ticked, shown as such; `allows` is what
            # it lets through, `full` expanded — what a page asks before
            # offering an action.
            "managed": sorted((dict(entry, pseudo=self._name_of(entry["id"]),
                                    allows=effective_caps(entry.get("caps")),
                                    log_policy=state.log_policy(entry["id"]))
                               for entry in state.managed()),
                              key=lambda entry: entry.get("label")
                              or entry.get("pseudo") or entry["id"]),
            "operators": [dict(entry, pseudo=self._name_of(entry["id"]))
                          for entry in state.operators()],
            "pending_in": state.pending_in(),
            "pending_out": state.pending_out(),
            "turned_away": state.turned_away(),
            # Machines that may not have heard yet that a relation ended.
            "to_tell": state.notices(),
            "provisioned": state.provisioned(),
            "passwords": self.waiting_passwords(),
            # One membership list, and the page derives "which groups is this
            # node in?" from it. A second copy on each node is a second chance
            # for the two to disagree.
            "groups": state.groups(),
            "scans": scans,
            "updates": updates,
            "shells": shells,
            "jobs": jobs,
            "capabilities": _capabilities(),
            # The three choices a page offers, and the rights each one ticks.
            "levels": {name: list(caps) for name, caps in LEVELS.items()},
            "log_defaults": state.log_defaults(),
            "host": self._app.facts.as_dict(),
            "notice": self._notice,
        }
        # The log is already incremental — it is read by sequence, not by
        # revision — so it travels beside the sections rather than as one.
        return console_feed.build(sections, have=have, proto=proto, extra={
            "version": version,
            "log_seq": self._log_seq,
            "log": log,
        })

    def newest_shell(self, node_hex: str) -> str:
        """The sid of the live shell on that node, or "".

        Opening a shell answers asynchronously, so a page that had to find its
        own session in the full ledger snapshot needed the whole ledger to draw
        a terminal. Asked and answered here instead."""
        with self._lock:
            for record in reversed(list(self._shells.values())):
                if record["node"] == node_hex and record["open"]:
                    return record["sid"]
            return ""

    def wait_shell(self, sid: str, offset: int, timeout: float) -> dict | None:
        """``shell_data``, but held until there is something to say.

        A terminal read on a timer is a floor on latency: half the interval on
        average, and it is paid on every keystroke, because what a person sees
        after typing is the echo coming back. Parking here instead costs one
        idle request and answers the moment the pty produces a byte."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while True:
                record = self._shells.get(sid)
                if record is None:
                    return None
                record["read_at"] = time.monotonic()
                if record["seq"] > offset or not record["open"]:
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._lock.wait(left)
        return self.shell_data(sid, offset)

    def wait_shell_open(self, node_hex: str, timeout: float) -> str:
        """The sid of a live shell on that node, waiting for one to appear.

        Opening answers asynchronously over the mesh, so a page that asked for a
        shell and then asked for its bytes used to get a 404 and try again on a
        timer. It is the same wait either way; doing it here spends one request
        on it instead of several."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while True:
                for record in reversed(list(self._shells.values())):
                    if record["node"] == node_hex and record["open"]:
                        return record["sid"]
                left = deadline - time.monotonic()
                if left <= 0:
                    return ""
                self._lock.wait(left)

    def wait_shell_rid(self, rid: str, timeout: float) -> tuple[str, str]:
        """``(sid, "")`` once the shell opened by request ``rid`` exists, or
        ``("", reason)`` once that request has failed.

        A refusal from the far node — no right to a shell, too many open — used
        to be invisible to the page that asked: it read by node, found nothing,
        and tried again twenty times before saying the session was gone. The
        reason was in the job all along."""
        rid = str(rid or "")
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while True:
                for record in self._shells.values():
                    if rid and record.get("rid") == rid:
                        return record["sid"], ""
                job = self._jobs.get(rid)
                if job is not None and job.get("state") in ("failed", "refused"):
                    return "", job.get("detail") or "refused"
                left = deadline - time.monotonic()
                if left <= 0:
                    return "", ""
                self._lock.wait(left)

    def shell_data(self, sid: str, offset: int = 0) -> dict | None:
        """Terminal bytes since ``offset``, base64-encoded (a terminal stream is
        not text, and must not be mangled by JSON's encoding)."""
        with self._lock:
            record = self._shells.get(sid)
            if record is None:
                return None
            record["read_at"] = time.monotonic()
            buffer = record["data"]
            total = record["seq"]
            # The buffer holds the tail; map an absolute offset onto it. Sliced,
            # never copied whole: a terminal is read many times a second and
            # this buffer is a quarter of a megabyte — `bytes(buffer)` first was
            # megabytes a second of copying to hand back the last few hundred.
            start = max(0, len(buffer) - max(0, total - offset))
            return {"sid": sid, "seq": total, "open": record["open"],
                    "status": record["status"],
                    "data": base64.b64encode(buffer[start:]).decode("ascii")}

    # -- actions (marshalled onto the node's loop) ------------------------

    def _call(self, coro, timeout: float = _CALL_TIMEOUT):
        if self._loop is None:
            raise RuntimeError("fleet bridge not started")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    @staticmethod
    def _node(node_hex: str) -> NodeID:
        return NodeID.from_hex(str(node_hex))

    # -- the app API (see `src/app_api.py`) --------------------------------
    # Reaching fleet from another page changes nothing about who may do what:
    # `enrol` and `request` still end in a human on the *other* machine saying
    # yes. What this removes is the walk to the fleet page to ask.

    API = (
        # The one fleet operation an operator at another console may ask for.
        # It reads this node's ledger about a third node and changes nothing —
        # which is what somebody managing this machine needs to see. The three
        # below are refused from there on purpose: each *acts* through this
        # node's identity towards another, and a node one operator manages must
        # not become a way to reach the nodes it manages (`Docs/Apps/fleet`).
        app_api.operation(
            "relation", "How this node and that one stand: rights held, rights given",
            [app_api.param("node", "node")], remote=True),
        app_api.operation(
            "enrol", "Ask a node for the right to manage it",
            [app_api.param("node", "node"),
             app_api.param("caps", "tokens"),
             app_api.param("label", "text", required=False, default="")],
            changes=True),
        app_api.operation(
            "request", "Ask a node we already manage for extra rights",
            [app_api.param("node", "node"), app_api.param("caps", "tokens")],
            changes=True),
        # What this console collects from that machine, and the one decision
        # about it. Read travels with `relation` (it is part of how the two
        # nodes stand); the write does not, for the same reason `enrol` does
        # not — it is a decision *this* operator makes about their own console.
        app_api.operation(
            "logs_policy", "Whether this console collects that machine's log",
            [app_api.param("node", "node"),
             app_api.param("policy", "text", required=False, default=""),
             app_api.param("megabytes", "count", required=False, default=0)],
            changes=True),
        # The map, and the two questions it asks. Both read this console's own
        # ledger and nothing else, so both are cheap and neither reaches the
        # network. **Fleet only**, because growing a map means driving another
        # machine's console — the same authority as remote management, not
        # something every app gets to have.
        #
        # And **local only**, which is the harder half. Neither of these acts,
        # so the instinct is to let them travel like `relation`. But `relation`
        # answers about *one node the caller already named*, while these two
        # hand over the whole list of machines this node manages and can reach
        # — which is precisely how a node somebody manages becomes a way to
        # reach the nodes *it* manages (`Docs/Apps/fleet`). A map grows on the
        # console an operator is sitting at.
        app_api.operation(
            "map_targets", "Machines this console may grow the map through"),
        app_api.operation(
            "map_overlay", "What fleet knows about the nodes on the map"),
        # The map's own data, and the one thing that makes it worth holding
        # here: reading it is also how the page says somebody is looking, which
        # is what keeps the machines pushing. A map nobody has open costs
        # nothing at all.
        app_api.operation(
            "map_links", "What the machines we manage say they are linked to",
            changes=True),
        app_api.operation(
            "invite", "Have a node we manage mint an invitation to its mesh",
            [app_api.param("node", "node"),
             app_api.param("ttl", "count", required=False, default=0,
                           help="seconds it stays live; 0 takes the default"),
             app_api.param("ticket", "flag", required=False, default=False)],
            changes=True),
    )

    def api_relation(self, node: str) -> dict:
        """Both directions at once, because they are independent and confusing
        apart: what this node may do *to* that one, and what that one may do
        here. Read-only — it reports the ledger, it does not touch it."""
        state = self._app.state
        managed = state.managed_one(node) or {}
        operator = next((row for row in state.operators() if row["id"] == node), None)
        asked = next((row for row in state.pending_out() if row["id"] == node), None)
        inbound = next((row for row in state.pending_in() if row["id"] == node), None)
        return {
            "node": node,
            "managed": bool(managed),
            "caps": list(managed.get("caps") or []),
            "allows": effective_caps(managed.get("caps")) if managed else [],
            "label": managed.get("label", ""),
            "operator": operator is not None,
            "operator_caps": list((operator or {}).get("caps") or []),
            "waiting_on_them": asked is not None,
            "asked_caps": list((asked or {}).get("caps") or []),
            "waiting_on_us": inbound is not None,
            # What we collect from it, and what we hold. Part of how the two
            # nodes stand: "you hold `logs` on it" and "you are keeping its
            # log" are different sentences and an operator needs both.
            "logs": self._logs_relation(node) if managed else None,
            # Names *and* what each one lets through: a page offering a choice
            # of rights has to be able to say what it is asking for.
            "capabilities": _capabilities(),
            "levels": {name: list(caps) for name, caps in LEVELS.items()},
            "page": "/fleet#nodes",
        }

    # -- the map -----------------------------------------------------------

    def api_map_targets(self) -> dict:
        """Which machines the map may be grown through, and whether it can be
        now.

        Two conditions and they are different: the *grant* (`manage`, which the
        operator was given once) and the *session* (open now, or openable
        without a password because `passwordless` was granted too). A page that
        offered "expand" on a machine with no session would offer a button that
        always fails."""
        return {"targets": [{key: value for key, value in row.items()
                             if key != "connected"}
                            for row in self.remote_targets()]}

    def api_map_links(self) -> dict:
        """The links the machines we manage are reporting **right now**.

        Declared as changing state, which looks wrong for a read and is not:
        asking is what tells this node somebody is drawing the map, and that is
        what makes it follow those machines. A caller that asks for this is
        starting something, so it says so.

        Nothing here reaches the network: it answers from what has already been
        pushed to us, and anything a machine has not confirmed in the last
        `fleet_links.FRESH_FOR` seconds is not in the answer at all."""
        self._links.note_watching()
        answer = self._links.view()
        answer["following"] = self._app.following_links()
        answer["may_ask"] = [row["id"] for row in self._app.state.managed()
                             if "links" in effective_caps(row.get("caps"))]
        return answer

    def forget_links(self, node: str = "") -> dict:
        self._links.forget(str(node or ""))
        with self._lock:
            self._bump()
        return self._links.view()

    def api_map_overlay(self) -> dict:
        """What fleet knows about each node, for the map to draw beside it.

        Fleet's words, not the map's: the page renders the badges it is handed
        and holds no idea of what `govern` or a log policy is. That is what
        makes this the shape another app could fill later — and why nothing
        here is computed twice from what the ledger already answers."""
        out = {}
        following = set(self._app.following())
        for entry in self._app.state.managed():
            node = entry.get("id") or ""
            caps = list(entry.get("caps") or [])
            badges = ["managed"]
            if "logs" in effective_caps(caps) and node in following:
                badges.append("log")
            out[node] = {"badges": badges, "label": entry.get("label") or "",
                         "caps": caps, "tone": "ok"}
        for entry in self._app.state.operators():
            node = entry.get("id") or ""
            row = out.setdefault(node, {"badges": [], "label": "", "caps": [],
                                        "tone": ""})
            row["badges"] = row["badges"] + ["controls this node"]
            # An operator of *ours* outranks anything else this row says: it is
            # the one line on a map that an operator must never have to look
            # twice to see.
            row["tone"] = "warn"
        return {"nodes": out}

    def _logs_relation(self, node: str) -> dict:
        policy = self._app.state.log_policy(node)
        held = (self._logs.status()["nodes"] or {}).get(node) or {}
        return dict(policy,
                    following=node in self._app.following(),
                    records=held.get("records", 0),
                    used_bytes=held.get("used_bytes", 0),
                    policies=list(fleet_logs.POLICIES))

    def api_logs_policy(self, node: str, policy: str = "",
                        megabytes: int = 0) -> dict:
        """Set what this console does about that machine's log.

        Answered with the relation rather than with "ok": the caller is a panel
        that has just drawn the old answer, and asking again is how two
        descriptions of one decision start to disagree."""
        # "default" hands the machine back to whatever the default is, now and
        # when it changes — which setting it to today's default does not.
        answer = self.set_log_policy(node, policy or None, megabytes or None,
                                     inherit=policy == "default")
        if answer is None:
            return {"ok": False, "error": "that node is not managed here"}
        return {"ok": True, "logs": self._logs_relation(node)}

    def api_enrol(self, node: str, caps, label: str = "") -> dict:
        return {"sent": bool(self.enrol(node, caps, label))}

    def api_request(self, node: str, caps) -> dict:
        return {"sent": bool(self.request_caps(node, caps))}

    def api_invite(self, node: str, ttl=0, ticket=False) -> dict:
        """Ask, then wait for the answer to come back over the mesh.

        The other operations here return "sent" because a human on the far side
        decides what happens next. This one has no human in it: the node either
        holds the right or it does not, and a caller handed "sent" would have
        nothing to show. So the call waits for the reply it caused — bounded,
        and identified by the request id, so a reply to somebody else's ask can
        never be handed back here."""
        rid = self.invite(node, ttl or None, bool(ticket))
        deadline = time.monotonic() + _INVITE_WAIT
        while time.monotonic() < deadline:
            invite = self.take_invite(node, rid)
            if invite is not None:
                return invite
            failure = self._job_failure(rid)
            if failure is not None:
                return {"error": failure[0], "code": failure[1]}
            time.sleep(0.05)
        return {"error": "that node did not answer", "code": "no_answer"}

    def _job_failure(self, rid: str):
        with self._lock:
            job = self._jobs.get(rid)
            if job is None or job.get("state") not in ("failed", "refused"):
                return None
            return job.get("detail") or "refused", job.get("why") or ""

    def enrol(self, node_hex: str, caps, label: str = "") -> bool:
        caps = clean_caps(caps)
        if not caps:
            return False
        return self._call(self._app.request_enrolment(
            self._node(node_hex), caps=caps, label=str(label)[:128]))

    def approve(self, node_hex: str, caps=None) -> bool:
        return self._call(self._app.approve_enrolment(
            str(node_hex), caps))

    def deny(self, node_hex: str, reason: str = "") -> bool:
        return self._call(self._app.deny_enrolment(str(node_hex),
                                                   str(reason)[:256]))

    def revoke(self, node_hex: str) -> bool:
        return self._call(self._app.revoke(str(node_hex)))

    def request_caps(self, node_hex: str, caps) -> bool:
        """Ask a node we manage for extra rights — a human there answers."""
        caps = clean_caps(caps)
        if not caps:
            return False
        return self._call(self._app.request_capabilities(
            self._node(node_hex), caps))

    def drop_caps(self, node_hex: str, caps) -> bool:
        caps = clean_caps(caps)
        if not caps:
            return False
        return self._call(self._app.drop_capabilities(str(node_hex), caps))

    # -- remote consoles ---------------------------------------------------
    # The browser never sees the remote node's token. It stays here, in memory,
    # keyed by the *local* session that opened it: a stolen page cannot replay a
    # remote session it never held, and closing the local session closes them
    # all. Nothing about a remote console is ever written to disk.

    def _name_of(self, id_hex: str) -> str:
        """A node's own pseudo, from the cache the app keeps warm. Read-only and
        synchronous: this runs while a snapshot is being built."""
        fn = getattr(getattr(self._app, "_client", None), "name_of", None)
        return fn(id_hex) if fn is not None else ""

    def remote_targets(self, session: str | None = None) -> list:
        """Nodes that granted us ``manage``, and whether ``session`` — one
        browser's sign-in to this console — has a session open on each.

        A remote session belongs to the sign-in that opened it. "Connected" used
        to mean *anybody's*, so a second browser skipped the password step and
        was then refused by everything it asked. With no ``session`` it is
        still anybody's, for callers that ask about this console as a whole.

        ``passwordless`` rides along because the page has to know which of two
        things to ask for: a password, or nothing at all."""
        with self._lock:
            self._prune_remote()
            open_now = {node for (owner, node) in self._remote
                        if session is None or owner == session}
        return [
            {"id": entry["id"], "label": entry.get("label") or "",
             "pseudo": self._name_of(entry["id"]),
             "passwordless": "passwordless" in effective_caps(entry.get("caps")),
             # What a page may send there beyond the console: chat with
             # `apps`, fleet's own page and the relay itself with `full`. The
             # far node checks its ledger whatever this says — this only stops
             # a page asking for what will be refused.
             "caps": effective_caps(entry.get("caps")),
             "connected": entry["id"] in open_now}
            for entry in sorted(self._app.state.managed(),
                                key=lambda item: item.get("label") or item["id"])
            if "manage" in effective_caps(entry.get("caps"))
        ]

    def invite_issuers(self) -> list:
        """Nodes that granted us ``invite`` — who else can let somebody in.

        The point of the `invite` capability is that the node which will
        *honour* a code is the node that mints it. So an operator inviting
        somebody into a mesh they reach through another machine should be
        choosing that machine here, rather than handing out a code for a node
        the joiner may have no route to."""
        return [
            {"id": entry["id"], "label": entry.get("label") or "",
             "pseudo": self._name_of(entry["id"])}
            for entry in sorted(self._app.state.managed(),
                                key=lambda item: item.get("label") or item["id"])
            if "invite" in effective_caps(entry.get("caps"))
        ]

    def remote_connect(self, session: str, node_hex: str,
                       password: str | None = None) -> tuple:
        """Open a session on a remote node's console. ``(ok, detail)``.

        Two ways in, and the node decides which it offers. With a password: it
        is used once, here, and travels only inside the E2E mesh session — never
        stored, never logged, never handed back to the browser. With none: the
        node granted ``passwordless`` and mints the session against the fleet
        grant instead, which is the only thing an operator has on a machine they
        provisioned and never typed a password on."""
        if not self._app.state.may_use(node_hex, "manage"):
            return False, "that node has not granted remote management"
        if not password:
            if not self._app.state.may_use(node_hex, "passwordless"):
                return False, "that node wants its console password"
            try:
                token = self._call(self._app.console_session(self._node(node_hex)),
                                   timeout=_CALL_TIMEOUT)
            except ConsoleProxyError as exc:
                return False, str(exc)[:200]
            except ValueError:
                return False, "bad node id"
            except Exception as exc:            # noqa: BLE001 — never leak a trace
                return False, f"could not reach that node ({type(exc).__name__})"
        else:
            status, _ctype, body = self._remote_raw(
                node_hex, None, "POST", "/api/login",
                _dump({"password": password}))
            data = _load(body)
            token = data.get("token")
            if status != 200 or not isinstance(token, str):
                return False, _login_refusal(data)
        with self._lock:
            self._prune_remote()
            if len(self._remote) >= MAX_REMOTE_SESSIONS:
                self._remote.popitem(last=False)
            self._remote[(session, node_hex)] = {"token": token,
                                                 "at": time.monotonic()}
        return True, ""

    def remote_disconnect(self, session: str, node_hex: str) -> bool:
        with self._lock:
            return self._remote.pop((session, node_hex), None) is not None

    def remote_drop_session(self, session: str) -> None:
        """Every remote console this local session held dies with it."""
        with self._lock:
            for key in [k for k in self._remote if k[0] == session]:
                self._remote.pop(key, None)

    def granted(self, node_hex: str) -> list:
        """What ``node_hex`` granted us, ``full`` expanded — the rights a page
        driving it may lean on. The far node decides again from its own ledger;
        this only lets the near side refuse at once what that one will."""
        entry = self._app.state.managed_one(str(node_hex or "").lower())
        return effective_caps((entry or {}).get("caps"))

    def remote_call(self, session: str, node_hex: str, method: str, path: str,
                    body: bytes | None, then: str | None = None) -> tuple:
        """Relay one console call. ``(status, content_type, body)``.

        A node that granted ``passwordless`` keeps being driven across its own
        restart. Its console forgets every session when it comes back — which
        is what an update ends in — and the call answered 401, the page read
        that as "that node threw us out", and the operator was back on their
        own machine with a password field nobody had a password for. The grant
        is what minted the session in the first place, so it mints the next
        one: the same three gates on the far side, asked again."""
        with self._lock:
            self._prune_remote()
            entry = self._remote.get((session, node_hex))
            if entry is not None:
                entry["at"] = time.monotonic()
            token = entry["token"] if entry else None
        if entry is None:
            return 409, "application/json", _dump(
                {"error": "no session on that node — connect to it again"})
        if token is None:
            token = self._reissue_remote(session, node_hex)
            if token is None:
                return self._not_back_yet()
        status, ctype, payload = self._remote_raw(node_hex, token, method,
                                                  path, body, then)
        if status == 401:
            if self._app.state.may_use(node_hex, "passwordless"):
                fresh = self._reissue_remote(session, node_hex, force=True)
                if fresh is None:
                    return self._not_back_yet()
                return self._remote_raw(node_hex, fresh, method, path, body,
                                        then)
            # Its console dropped our session (restart, password change): forget
            # it here too, so the page asks for the password instead of looping.
            self.remote_disconnect(session, node_hex)
        return status, ctype, payload

    @staticmethod
    def _not_back_yet() -> tuple:
        return 502, "application/json", _dump(
            {"error": "that node is not answering — it will be picked up again "
                      "when it does"})

    def _reissue_remote(self, session: str, node_hex: str, *,
                        force: bool = False) -> str | None:
        """A fresh passwordless session on a node that dropped ours, or None.

        None while the node is silent (asked again on a later call, at most
        every `REMOTE_REISSUE_EVERY`), and the remote session is dropped
        outright when the node *refuses* — a grant taken back is not something
        to keep asking about."""
        key = (session, node_hex)
        now = time.monotonic()
        with self._lock:
            entry = self._remote.get(key)
            if entry is None:
                return None
            if not force and now - entry.get("reissued", 0.0) < REMOTE_REISSUE_EVERY:
                return None
            entry["reissued"] = now
            entry["token"] = None
        try:
            token = self._call(self._app.console_session(self._node(node_hex)),
                               timeout=_CALL_TIMEOUT)
        except ConsoleProxyTimeout:
            return None
        except Exception:                       # noqa: BLE001 — a refusal, or worse
            self.remote_disconnect(session, node_hex)
            return None
        with self._lock:
            entry = self._remote.get(key)
            if entry is None:
                return None              # the operator left meanwhile
            entry["token"] = token
        return token

    def _remote_raw(self, node_hex: str, token, method: str, path: str,
                    body: bytes | None, then: str | None = None) -> tuple:
        try:
            return self._call(self._app.console_call(
                self._node(node_hex), method, path, body, token, then),
                timeout=_CALL_TIMEOUT)
        except ConsoleProxyError as exc:
            return 502, "application/json", _dump({"error": str(exc)[:200]})
        except ValueError:
            return 400, "application/json", _dump({"error": "bad node id"})
        except Exception as exc:                # noqa: BLE001 — never leak a trace
            return 502, "application/json", _dump(
                {"error": f"could not reach that node ({type(exc).__name__})"})

    def _prune_remote(self) -> None:
        now = time.monotonic()
        for key, entry in list(self._remote.items()):
            if now - entry["at"] > REMOTE_IDLE:
                self._remote.pop(key, None)

    def set_operator_caps(self, node_hex: str, caps) -> bool:
        """Set what an operator may do to this node. The local human decides;
        an empty list ends it, and anything that is not a list of names we know
        is refused rather than read as one."""
        return self._call(self._app.set_operator_capabilities(
            str(node_hex), caps))

    def status(self, node_hex: str) -> str:
        return self._job(self._call(self._app.request_status(
            self._node(node_hex))), "status", node_hex)

    def update(self, node_hex: str) -> str:
        """Bring that machine up to date — packages, and the stacks chosen here.

        The stack list is ours: it is a choice an operator made on this console
        about that machine, so it is read from our own ledger rather than sent
        by whoever clicked. The far side still checks that it granted us
        ``docker`` before acting on any of it."""
        stacks = (self._app.state.update_stacks(node_hex)
                  if self._app.state.may_use(node_hex, "docker") else [])
        return self._job(self._call(self._app.request_update(
            self._node(node_hex), stacks)), "update", node_hex)

    def update_group(self, name: str) -> dict:
        """Update every node in a group, each with its own chosen stacks."""
        started, refused, why = [], [], {}
        for node_hex in self._app.state.group_nodes(name):
            if not self._app.state.may_use(node_hex, "update"):
                refused.append(node_hex)
                why[node_hex] = "that node has not granted updates"
                continue
            try:
                self.update(node_hex)
                started.append(node_hex)
            except Exception as exc:       # noqa: BLE001 — one node, not the group
                refused.append(node_hex)
                why[node_hex] = f"it could not be asked ({type(exc).__name__})"
        answer = {"group": name, "ok": bool(started), "started": started,
                  "refused": refused, "why": why}
        if not started:
            answer["error"] = ("no machine in that group lets this node update it"
                               if refused else "there is no machine in that group")
        if started:
            self._say("ok", f"update started on {len(started)} node(s) "
                            f"in {name!r}")
        return answer

    # -- the logs of the machines we manage ---------------------------------
    #
    # Collected rather than asked for, because the question a fleet has is
    # "what happened while nobody was looking" and a ring on a node that has
    # since rebooted cannot answer it. What is collected is a decision per node
    # (`fleet_logs`): every machine an operator actually watches, only the ones
    # with a page open, or none.

    async def _follow_loop(self) -> None:
        """Keep the follows matching the policies, and renew the ones we want.

        Renewed rather than opened once: a follow on the far side expires
        (`fleet.LOG_FOLLOW_TTL`), so a console that died stops costing that node
        anything without it having to notice. The price is this loop, and it is
        one signed frame per followed node per interval."""
        while True:
            await asyncio.sleep(_FOLLOW_INTERVAL)
            try:
                await self._reconcile_follows()
            except asyncio.CancelledError:
                raise
            except Exception:               # noqa: BLE001 — never the reason
                continue                    # the console stops updating

    async def _links_loop(self) -> None:
        """The same reconciliation for links, on a much faster beat.

        Its own loop rather than a second call inside the one above, and the
        numbers are why: a link follow lasts `fleet.LINK_FOLLOW_TTL` — forty
        seconds — so that a console which stopped drawing stops being pushed
        almost at once. Renewing that from a sixty-second loop would let every
        follow lapse for twenty seconds of every minute, and the map would
        blink. A bound at one layer is not a bound
        (`Docs/Architecture/gotchas.md`)."""
        while True:
            await asyncio.sleep(_LINKS_INTERVAL)
            try:
                await self._attend_shells()
                await self._reconcile_links()
            except asyncio.CancelledError:
                raise
            except Exception:               # noqa: BLE001 — never the reason
                continue

    async def _attend_shells(self) -> None:
        """Tell the machines whose shells a page is reading that it is: what a
        program prints says nothing about anybody watching, and a shell nobody
        attends is hung up (`fleet.SHELL_UNATTENDED`)."""
        now = time.monotonic()
        with self._lock:
            watched = [sid for sid, record in self._shells.items()
                       if record["open"] and now - record["read_at"] < _SHELL_WATCHED]
        for sid in watched:
            await self._app.attend_shell(bytes.fromhex(sid))

    async def _reconcile_links(self) -> None:
        """Follow the links of every machine we may ask, while somebody is
        drawing the map — and stop the moment nobody is.

        Tied to a page being open rather than to a stored policy, and that is
        the difference between this and the log beside it: a log is a recording
        an operator wants kept whether or not they are watching, and a map is
        only ever a picture of *now*. Nothing to keep means nothing to ask
        for."""
        state = self._app.state
        watched = self._links.watched()
        following = set(self._app.following_links())
        for row in state.managed():
            node_hex = row.get("id") or ""
            if not node_hex:
                continue
            wanted = watched and state.may_use(node_hex, "links")
            if wanted:
                # Renewed every pass: the follow on the far side outlives one
                # interval and not much more (`fleet.LINK_FOLLOW_TTL`), so a
                # console that stopped drawing stops being pushed almost at
                # once rather than at the next sweep.
                await self._app.follow_links(self._node(node_hex), True)
            elif node_hex in following:
                await self._app.follow_links(self._node(node_hex), False)
                self._links.forget(node_hex)

    async def _reconcile_follows(self) -> None:
        state = self._app.state
        following = set(self._app.following())
        for row in state.managed():
            node_hex = row.get("id") or ""
            if not node_hex:
                continue
            policy = state.log_policy(node_hex)
            wanted = (state.may_use(node_hex, "logs")
                      and self._logs.wants(node_hex, policy.get("policy")))
            if wanted:
                # Always, not only when it is new: this *is* the renewal, and
                # it carries what we hold so a node that restarted its ring, or
                # a link that was down, resumes without a gap.
                await self._app.follow_logs(self._node(node_hex), True,
                                            seq=self._logs.seen(node_hex),
                                            run=self._logs.run_of(node_hex))
            elif node_hex in following:
                await self._app.follow_logs(self._node(node_hex), False)

    def logs(self, node_hex: str = "", **filters) -> dict:
        """What we hold, for the fleet log page. Never asks the network."""
        answer = self._logs.query(node=str(node_hex or ""), **filters)
        answer["policies"] = {
            row["id"]: self._app.state.log_policy(row["id"])
            for row in self._app.state.managed()}
        answer["defaults"] = self._app.state.log_defaults()
        answer["following"] = self._app.following()
        answer["status"] = self._logs.status()
        return answer

    def logs_watching(self, node_hex: str) -> None:
        """A page is open on this node — which is what the `active` policy
        means. Said as it happens rather than stored: a page that was closed
        stops saying it, and so does a browser that crashed."""
        if node_hex:
            self._logs.note_active(str(node_hex))

    def logs_fetch(self, node_hex: str, **filters) -> str:
        """Ask a node for its log now, whatever its policy says about
        collecting it. This is the ``never`` policy's escape hatch, and the
        answer lands in that node's ring like any other."""
        return self._job(self._call(self._app.request_logs(
            self._node(node_hex), op="since",
            seq=self._logs.seen(node_hex), run=self._logs.run_of(node_hex),
            **filters)), "logs", node_hex)

    def set_log_policy(self, node_hex: str, policy=None, megabytes=None,
                       inherit: bool = False) -> dict | None:
        answer = self._app.state.set_log_policy(
            str(node_hex), policy=policy, megabytes=megabytes, inherit=inherit)
        if answer is not None:
            self._logs.set_megabytes(
                str(node_hex), 0 if inherit or "megabytes" not in
                (answer.get("own") or []) else answer.get("megabytes"))
            with self._lock:
                self._bump()
        return answer

    def set_log_defaults(self, policy=None, megabytes=None) -> dict:
        answer = self._app.state.set_log_defaults(policy=policy,
                                                  megabytes=megabytes)
        self._logs.set_default_megabytes(answer.get("megabytes"))
        with self._lock:
            self._bump()
        return answer

    def forget_logs(self, node_hex: str = "") -> dict:
        """Drop what we hold — one node's, or every node's."""
        if node_hex:
            self._logs.forget(str(node_hex))
        else:
            self._logs.clear()
        with self._lock:
            self._bump()
        return self._logs.status()

    def set_update_stacks(self, node_hex: str, stacks) -> list[str]:
        return self._app.state.set_update_stacks(node_hex, stacks)

    def set_group(self, name, nodes, *, create: bool = False) -> dict | None:
        """``create`` refuses a name already taken; :meth:`refusal` says so."""
        return self._app.state.set_group(name, nodes, create=create)

    def rename_group(self, name, new_name) -> dict | None:
        return self._app.state.rename_group(name, new_name)

    def refusal(self) -> str:
        """Why the ledger refused the last change it was asked for."""
        return self._app.state.refusal

    def remove_group(self, name) -> bool:
        return self._app.state.remove_group(name)

    def set_node_groups(self, node_hex: str, names) -> list[str]:
        return self._app.state.set_node_groups(node_hex, names)

    # -- docker -----------------------------------------------------------
    #
    # Every one of these refuses locally first, like the file plane: a request
    # that can only come back denied is a round trip over the mesh for nothing,
    # and "that node has not granted docker" read now beats "not authorised"
    # read thirty seconds later.

    def docker(self, node_hex: str, op: str, **arguments) -> dict:
        """One docker operation on a managed node, and its answer.

        The reads are waited on — a page with nothing to draw is not a page.
        The ones that pull images are started and their ``rid`` handed back
        instead: a browser is not going to hold a request open for minutes. The
        page then asks ``answer`` with that rid until the node has replied."""
        if not self._app.state.may_use(node_hex, "docker"):
            raise DockerError("that node has not granted docker")
        if op == "answer":
            return self._docker_answer(node_hex, str(arguments.get("rid") or "")[:64])
        rid = self._job(self._call(self._app.request_docker(
            self._node(node_hex), op, **arguments)), "docker", node_hex)
        if op in _DOCKER_SLOW or (op == "stack" and arguments.get("action") == "update"):
            return {"rid": rid, "started": True}
        deadline = time.monotonic() + _DOCKER_WAIT
        while time.monotonic() < deadline:
            answer = self.take_docker(rid)
            if answer is not None:
                return answer
            failure = self._job_failure(rid)
            if failure is not None:
                raise DockerError(*failure)
            time.sleep(0.05)
        raise DockerError("that node did not answer", "no_answer")

    def _docker_answer(self, node_hex: str, rid: str) -> dict:
        """A slow operation's answer once it is in, or that it is not yet.

        Only for the node it was asked of: a rid is not a credential, and an
        answer is handed to whoever asks about the machine it came from."""
        with self._lock:
            held = self._docker.get(rid)
            if held is not None and held.get("node") == node_hex:
                return self._docker.pop(rid)
            job = self._jobs.get(rid)
        if job is None or job.get("node") != node_hex:
            raise DockerError("no such operation")
        failure = self._job_failure(rid)
        if failure is not None:
            raise DockerError(*failure)
        return {"pending": True, "rid": rid}

    def take_docker(self, rid: str) -> dict | None:
        with self._lock:
            return self._docker.pop(str(rid), None)

    def invite(self, node_hex: str, ttl=None, ticket: bool = False) -> str:
        return self._job(self._call(self._app.request_invite(
            self._node(node_hex), ttl=ttl, ticket=ticket)), "invite", node_hex)

    def scan(self, node_hex: str, targets=None) -> str:
        return self._job(self._call(self._app.request_scan(
            self._node(node_hex), targets)), "scan", node_hex)

    def open_shell(self, node_hex: str, cols: int = 80, rows: int = 24) -> str:
        return self._job(self._call(self._app.open_shell(
            self._node(node_hex), cols=cols, rows=rows)), "shell", node_hex)

    def shell_input(self, node_hex: str, sid: str, data: bytes) -> bool:
        """``False`` when that shell is not open. Raises ``ShellInputError``, in
        words, for a paste too long to send."""
        raw = bytes.fromhex(sid) if _is_hex(sid) else b""
        if not raw or not data:
            return False
        return self._call(self._app.shell_input(self._node(node_hex), raw, data))

    def shell_resize(self, node_hex: str, sid: str, cols: int, rows: int) -> bool:
        raw = bytes.fromhex(sid) if _is_hex(sid) else b""
        if not raw:
            return False
        return self._call(self._app.shell_resize(self._node(node_hex), raw,
                                                 cols, rows))

    def close_shell(self, node_hex: str, sid: str) -> bool:
        raw = bytes.fromhex(sid) if _is_hex(sid) else b""
        if not raw:
            return False
        self._call(self._app.close_shell(self._node(node_hex), raw))
        with self._lock:
            record = self._shells.get(sid)
            if record is not None:
                record["open"] = False
            self._bump()
        return True

    # -- files (the same right as the shell) ------------------------------
    #
    # Every one of these refuses locally first. A request that can only come
    # back denied is a round trip over the mesh for nothing, and an operator
    # reading "that node has not granted a shell" learns more than one reading
    # "not authorised for shell" thirty seconds later.

    def _shell_granted(self, node_hex: str) -> None:
        if not self._app.state.may_use(node_hex, "shell"):
            raise FileTransferError("that node has not granted a shell")

    def files_list(self, node_hex: str, path: str = "") -> dict:
        self._shell_granted(node_hex)
        return self._call(self._app.list_files(self._node(node_hex), path),
                          timeout=_FILE_TIMEOUT)

    def files_mkdir(self, node_hex: str, path: str, name: str) -> dict:
        self._shell_granted(node_hex)
        return self._call(self._app.make_dir(self._node(node_hex), path, name),
                          timeout=_FILE_TIMEOUT)

    def files_download(self, node_hex: str, path: str) -> tuple:
        """``(name, bytes)`` — pulled slice by slice, bounded.

        The whole file is held here, in the console, because what happens next
        is one HTTP response to a browser. That is what bounds it: this is a
        file manager, not a way to stream a disk image through a web page."""
        self._shell_granted(node_hex)
        node = self._node(node_hex)
        parts, offset, name = bytearray(), 0, ""
        while True:
            slice_ = self._call(self._app.read_file(node, path, offset),
                                timeout=_FILE_TIMEOUT)
            name = name or str(slice_.get("name") or "file")[:255]
            data = slice_.get("data") or b""
            parts.extend(data)
            offset += len(data)
            if len(parts) > fleet_files.MAX_TRANSFER:
                raise FileTransferError("that file is too large to fetch this way")
            if slice_.get("eof") or not data:
                break
        return name, bytes(parts)

    def files_upload(self, node_hex: str, path: str, name: str,
                     data: bytes, overwrite: bool = False) -> dict:
        """Push one file into ``path`` on that node, slice by slice.

        A file already there is replaced only under ``overwrite``. The far node
        refuses otherwise — but one from before the flag replaces without a
        word, so the folder is read first."""
        self._shell_granted(node_hex)
        if len(data) > fleet_files.MAX_TRANSFER:
            raise FileTransferError("that file is too large to send this way")
        node = self._node(node_hex)
        if not overwrite:
            self._refuse_taken(node_hex, path, name)
        uid = secrets.token_hex(8)
        offset, result = 0, {}
        while True:
            piece = data[offset:offset + fleet_files.WRITE_SLICE]
            final = offset + len(piece) >= len(data)
            result = self._call(self._app.write_file(
                node, path, name, uid, offset, piece, final, overwrite),
                timeout=_FILE_TIMEOUT)
            offset += len(piece)
            if final:
                break
        return result

    def _refuse_taken(self, node_hex: str, path: str, name: str) -> None:
        folder = self.files_list(node_hex, path)
        taken = any(isinstance(entry, dict) and entry.get("name") == name
                    for entry in folder.get("entries") or [])
        if not taken and folder.get("truncated"):
            # A listing cut short cannot say a name is free; opening it can.
            try:
                self._call(self._app.read_file(
                    self._node(node_hex),
                    str(folder.get("path") or path).rstrip("/") + "/" + name),
                    timeout=_FILE_TIMEOUT)
                taken = True
            except FileTransferError as exc:
                taken = "no such file" not in str(exc)
        if taken:
            raise FileTransferError(fleet_files.TAKEN, "file_exists")

    def _note_update_step(self, node_hex: str, step: dict) -> None:
        """Remember where an update has got to, so the node list can show it.

        An update takes minutes; without this the only sign it is alive is a
        scrolling log, which says nothing about how far along it is."""
        with self._lock:
            self._updates[node_hex] = {
                "index": int(step.get("index") or 0),
                "total": int(step.get("total") or 0),
                "name": str(step.get("name") or "")[:64],
                "at": time.time(),
                "running": True,
            }
            while len(self._updates) > MAX_UPDATES:
                self._updates.pop(next(iter(self._updates)), None)
            self._bump()

    def _finish_update(self, node_hex: str, ok: bool, elapsed) -> None:
        with self._lock:
            entry = self._updates.get(node_hex)
            if entry is None:
                entry = {"index": 0, "total": 0, "name": ""}
                self._updates[node_hex] = entry
            entry.update({"running": False, "ok": bool(ok), "at": time.time(),
                          "elapsed": elapsed})
            self._bump()

    def provision(self, node_hex: str, targets, *, username: str,
                  password: str | None = None, key_path: str | None = None,
                  key_id: str | None = None,
                  key_passphrase: str | None = None,
                  can_sudo: bool = True, sudo_user: str | None = None,
                  sudo_password: str | None = None, mode: str = "system",
                  caps=None, auto_update: bool = True, options=None,
                  join_uris=None, join_code: str | None = None) -> str:
        """Kick off a provisioning run on a managed node.

        The credential passed in from the browser is handed straight to the app
        and never stored here — the bridge keeps a log of *steps*, never of the
        login that produced them.

        ``auto_update`` sends **this** node's publisher list along, so the new
        machines accept the same code we do and install it on their own. The
        relay running the SSH never contributes a key to that list."""
        path, material = self._resolve_key(key_id, key_path)
        return self._job(self._call(self._app.request_provision(
            self._node(node_hex), targets=targets, username=username,
            password=password, key_path=path, key_data=material,
            key_passphrase=key_passphrase, can_sudo=can_sudo,
            sudo_user=sudo_user, sudo_password=sudo_password, mode=mode,
            caps=caps,
            publishers=self._app.local_publishers() if auto_update else [],
            options=options,
            join_uris=join_uris, join_code=join_code)), "provision", node_hex)

    # -- local (this node's own LAN) --------------------------------------

    def scan_local(self, targets=None) -> dict:
        result = self._call(self._app.scan_local(targets), timeout=360.0)
        networks = result.get("networks") or []
        with self._lock:
            self._scans[self.me] = {"at": time.time(),
                                    "hosts": result["hosts"][:MAX_SCAN_HOSTS],
                                    "networks": networks[:32],
                                    "rejected": (result.get("rejected") or [])[:32],
                                    "truncated": result.get("truncated") or 0}
            self._bump()
        self._say("ok", f"local scan swept {_describe(networks, result.get('targets'))}"
                        f" and found {len(result['hosts'])} SSH host(s)", self.me)
        for bad in result.get("rejected") or []:
            self._say("warn", f"could not understand target {bad!r}", self.me)
        return result

    def provision_local(self, targets, *, username: str,
                        password: str | None = None, key_path: str | None = None,
                        key_id: str | None = None,
                        key_passphrase: str | None = None,
                        can_sudo: bool = True, sudo_user: str | None = None,
                        sudo_password: str | None = None,
                        mode: str = "system", caps=None,
                        auto_update: bool = True, options=None,
                        join_uris=None, join_code: str | None = None) -> list:
        def on_progress(host: str, step: str) -> None:
            self._say("out", f"{host}: {step}", self.me)

        path, material = self._resolve_key(key_id, key_path)
        results = self._call(self._app.provision_local(
            targets, username=username, password=password, key_path=path,
            key_data=material, key_passphrase=key_passphrase,
            can_sudo=can_sudo, sudo_user=sudo_user, sudo_password=sudo_password,
            mode=mode, caps=caps,
            publishers=self._app.local_publishers() if auto_update else [],
            options=options,
            join_uris=join_uris, join_code=join_code,
            on_progress=on_progress), timeout=3600.0)
        ok = sum(1 for entry in results if entry.get("ok"))
        self._say_failures(results, self.me)
        self._say("ok" if ok == len(results) else "err",
                  f"provisioned {ok}/{len(results)} machine(s)", self.me)
        return results

    def local_keys(self) -> list:
        """Keys the operator can pick: those found on disk, plus those uploaded
        into this node's encrypted drawer. Metadata only — never material."""
        from . import fleet_ssh
        found = [dict(entry, source="file", id="file:" + entry["path"])
                 for entry in fleet_ssh.discover_private_keys()]
        return found + self._app.state.ssh_keys()

    def add_key(self, name: str, material: str) -> dict | None:
        """Store an uploaded private key. Returns its metadata, never the key."""
        return self._app.state.add_ssh_key(name, material)

    def remove_key(self, key_id: str) -> bool:
        return self._app.state.remove_ssh_key(str(key_id))

    def _resolve_key(self, key_id, key_path):
        """Turn the operator's choice into what the run needs.

        A key found on disk travels as a *path*; an uploaded one has no path on
        the machine that will use it, so its material goes instead."""
        if isinstance(key_id, str) and key_id.startswith("file:"):
            return key_id[5:], None
        if isinstance(key_id, str) and key_id:
            return None, self._app.state.ssh_key_material(key_id)
        return (key_path or None), None


def _capabilities() -> list[dict]:
    """Every right, what it lets through in words, and the level it is worth —
    said in one place, so that no page has to hold an opinion of its own."""
    return [{"name": cap, "description": CAP_DESCRIPTIONS[cap],
             "level": CAP_LEVEL[cap]} for cap in CAPABILITIES]


def _docker_line(op: str, data: dict) -> str:
    """One line saying what a docker operation did, for a log and a job row."""
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else None
    if op == "act":
        return f"{info.get('action', 'acted on')} {str(info.get('container', ''))[:12]}"
    if op == "pull":
        return f"pulled {info.get('image', 'an image')}"
    if op == "deploy":
        return f"deployed {info.get('name') or info.get('image') or 'a container'}"
    if op == "recreate":
        return f"{info.get('name', 'a container')}: {info.get('result', 'done')}"
    if op in ("stack", "deploy_stack"):
        through = info.get("through")
        what = info.get("action") or ("deployed" if op == "deploy_stack" else "updated")
        if info.get("steps") is not None:
            what = f"updated ({info.get('updated', 0)} container(s) recreated)"
        return (f"stack {info.get('stack', '')} {what}"
                + (f" through {through}" if through else ""))
    if op == "portainer":
        return "Portainer connected" if info.get("connected") else "Portainer forgotten"
    if items is not None:
        return f"{len(items)} item(s)"
    return "done"


def _window(seconds) -> str:
    """A lifetime as an operator would say it: "5 minutes", "6 hours"."""
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "a short while"
    if total >= 3600:
        hours = total // 3600
        return f"{hours} hour" + ("s" if hours != 1 else "")
    if total >= 60:
        minutes = total // 60
        return f"{minutes} minute" + ("s" if minutes != 1 else "")
    return f"{max(total, 1)} seconds"


def _describe(networks, targets=None) -> str:
    """One line naming what a sweep covered, so "found nothing" is never
    ambiguous about *where* it looked."""
    if not networks:
        named = [str(t) for t in (targets or [])][:4]
        return ", ".join(named) if named else "the given targets"
    parts = []
    for entry in networks[:4]:
        text = str(entry.get("scan") or entry.get("cidr") or "?")
        if entry.get("interface"):
            text += f" ({entry['interface']})"
        if entry.get("narrowed"):
            text += " [narrowed]"
        parts.append(text)
    if len(networks) > 4:
        parts.append(f"+{len(networks) - 4} more")
    return ", ".join(parts)


def _is_hex(value) -> bool:
    if not isinstance(value, str) or len(value) % 2 or not value:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True

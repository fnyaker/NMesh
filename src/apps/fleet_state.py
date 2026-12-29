"""
Fleet trust ledger — who may manage us, and whom we may manage.

Two directions, deliberately kept apart, because they carry very different risk:

  - **operators**: nodes this machine has agreed to obey. Every entry here is a
    standing grant of remote code execution, so it only ever appears after an
    explicit local decision (a human accepting a request, or a pre-authorisation
    delivered over the provisioning channel) and it names the exact capabilities
    granted — trusting a node to report its disk usage is not trusting it to
    open a shell.
  - **managed**: nodes that have agreed to obey *us*. Losing this list costs
    convenience, not safety.

A grant is not frozen at enrolment, but the two directions of change are not
symmetric: :meth:`set_operator_caps` widens only for a caller that already holds
the authority locally, and offers ``narrow_only`` for the one case a remote peer
may drive — handing a right back.

Each entry keeps the **signed assertion** that created it (see
:mod:`src.app_auth`). That is what makes the ledger auditable rather than merely
stateful: months later, offline, one can still verify that the node holding a
grant really asked for it, with these capabilities, at that time. A record whose
proof no longer verifies is a record that should never have been there.

Persistence rides the node's encrypted per-app drawer, so the ledger is
encrypted at rest under the node identity, like every other app's state. **One
drawer entry per relation**: a relation that will not fit is refused when it is
made, never cut out of a document afterwards, and a damaged entry costs that
relation and no other. Requests waiting for a human have entries of their own
and are the first thing given up for room. ``fleet-state``, which used to hold
the whole ledger, is now a compact copy a node put back on an older version can
still read (`Docs/Apps/fleet`, "How the ledger is stored"). What cannot be read
grants nothing: forget who you trusted rather than trust a forged list.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time

from . import fleet_logs
from .fleet_report import clean_status

_log = logging.getLogger(__name__)

# What an operator may be granted. Ordered from harmless to total.
CAPABILITIES = ("status", "logs", "links", "invite", "update", "scan",
                "provision", "shell", "docker", "manage", "govern",
                "passwordless", "apps", "full")
# The one capability that implies the others: whoever holds it is answered as
# an operator sitting at this machine would be. Every check of a grant goes
# through `effective_caps`, so "holds `full`" and "holds everything" cannot be
# two answers.
FULL = "full"
CAP_DESCRIPTIONS = {
    "status": "read uptime, load, memory and disk usage",
    # Deliberately separate from "manage": handing somebody the whole console
    # so they can mint an invitation is a grant out of all proportion to the
    # thing they wanted. This one does that and nothing else.
    "invite": "mint a single-use invitation to this node's mesh, on its behalf",
    # Separate from `manage`, and deliberately near the bottom of the list: a
    # log is what the machine said about itself, which is closer to `status`
    # than to driving it. It is still a real grant — a log is routing metadata,
    # who this node talked to and when — so it is asked for by name and taken
    # back by name, and it does not arrive with anything else.
    "logs": "read this node's log, and follow it live",
    # The mesh map's third layer. Narrower than `manage` on purpose: an
    # operator drawing a map of their fleet needs to know who each machine
    # talks to, and needs nothing else about it.
    "links": "read which nodes this one is connected to, and follow it live",
    "update": "run the system package manager's upgrade",
    "scan": "sweep this machine's LAN for SSH hosts",
    "provision": "install NMesh on machines on this LAN (equivalent to full "
                 "control of this machine)",
    "shell": "open an interactive shell as this node's user, and its files "
             "(equivalent to full control of this machine)",
    # Root, said plainly. A process that can talk to the docker socket can start
    # a privileged container bind-mounting `/`, which is the machine — so this
    # is not "manage containers", it is "be root here", and the description has
    # to say the thing an operator is actually agreeing to.
    "docker": "drive this machine's docker: containers, images and stacks "
              "(equivalent to full control of this machine — the docker socket "
              "is root)",
    # Not a second way in: the operator still has to type this node's console
    # password. The grant opens the channel; the password opens the session.
    "manage": "drive this node's web console remotely (its console password is "
              "still required)",
    # The difference between *operating* a machine and *deciding what it
    # trusts*. `manage` covers everything an operator does to a node they look
    # after — its settings, its transports, its apps, its links. This covers the
    # handful of things that are not operation but judgement: which signing keys
    # this node accepts a program from, who it lets into its network, and which
    # private keys it holds. Those used to be reachable from nowhere but the
    # machine itself; they are reachable from a console now, and this is the
    # grant that makes them so — asked for on its own, and taken back on its
    # own. Useless without `manage`, which is what carries the call.
    "govern": "decide what this node trusts: pin signing keys, mint "
              "invitations, hold private keys (needs `manage` too)",
    # The one grant that removes a key instead of adding one. A machine nobody
    # ever typed a password on — one this operator provisioned — has a console
    # password only its own log ever saw, so without this the `manage` grant
    # opens a door nobody holds the second key to. Useless on its own: it mints
    # a session, and `manage` is what carries a call.
    "passwordless": "open this node's console with no password — the grant is "
                    "the only key (needs `manage` too)",
    # `manage` drives the console and stops at the apps: somebody else's
    # conversations were never part of managing their machine. This is the
    # grant that says they are — chat's page, and every operation an app
    # declares, reached on that node from the operator's console. Fleet's own
    # page stays out of it: acting through that node towards the nodes *it*
    # manages is `full`'s, not this one's.
    "apps": "use this node's apps from a remote console: chat, and every "
            "operation an app declares (needs `manage` too)",
    # Everything, said once. Every other capability, the console answered as
    # if the operator sat at this machine — operations that never travel
    # included — and the relay no longer stops at this node: through it, the
    # operator reaches the nodes it manages with the rights it holds there.
    "full": "everything: every capability above, every console operation as "
            "if at this machine, and the nodes this one manages through it",
}

# The three levels a page offers, and the rights each one ticks. The names on the
# wire and in the ledger stay the fourteen above: a level is a way of choosing
# them, never something granted.
LEVELS = {
    "see": ("status", "logs", "links"),
    "maintain": ("status", "logs", "links", "invite", "update", "scan", "manage"),
    "full": (FULL,),
}
# The level a right is really worth, whatever its name suggests. A shell, the
# docker socket and pushing a program over SSH are the machine; so is deciding
# whose signed code it runs.
CAP_LEVEL = {
    **{cap: "maintain" for cap in CAPABILITIES},
    **{cap: "see" for cap in LEVELS["see"]},
    **{cap: "full" for cap in ("shell", "docker", "provision", "govern", FULL)},
}

MAX_OPERATORS = 64
MAX_MANAGED = 4096
MAX_PENDING = 256                 # our own requests awaiting an answer
MAX_PENDING_IN = 32               # strangers' requests awaiting a human here
# Of which strangers of one sort may hold: those linked to this node directly,
# and those who are not. Identities are free, so either sort can be flooded; it
# then costs the other nothing, and a node we deal with already is never kept out.
MAX_STRANGERS = MAX_PENDING_IN // 2
PENDING_HOLD = 600.0              # a stranger's request is safe from others this long
MAX_NOTICES = 256                 # endings kept to be said again
NOTICE_TTL = 30 * 86400
MAX_PASSWORDS = 32                # generated console passwords kept to be read
PASSWORD_TTL = 30 * 86400         # unread this long, a password is given up
PASSWORD_GRACE = 600.0            # and this long after it was first read
MAX_PROVISION_RECORDS = 512
MAX_LABEL = 128
MAX_UPDATE_STACKS = 32            # stacks one node's Update may also bring up
MAX_GROUPS = 32                   # groups an operator may keep
MAX_GROUP_NODES = 512             # nodes in one group
_GROUP_RE = re.compile(r"\A[^\x00-\x1f]{1,48}\Z")
_STACK_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
MAX_SSH_KEYS = 8                  # uploaded private keys held at once
MAX_SSH_KEY_BYTES = 64 * 1024
_KEY_PREFIX = "sshkey:"           # drawer key holding one uploaded private key
_SECRET_PREFIX = "secret:"        # drawer key holding one credential we hold
MAX_SECRET_BYTES = 4096
_STATE_KEY = "fleet-state"        # the settings, and the copy older versions read
_STATE_FORMAT = 2                 # its mark: an older version writes it without
_COPY_BUDGET = 120 * 1024         # well under the 200 KiB older versions cut at
_LEFT_OUT_KEY = "fleet-left-out"  # what that copy had no room for
_STATUS_KEY = "fleet-status"      # last reports: rebuildable, so kept apart
_NOTICES_KEY = "fleet-notices"    # endings a machine may not have heard yet
_PASSWORDS_KEY = "fleet-passwords"  # generated console passwords nobody has read
_STATUS_BUDGET = 200 * 1024
_STATUS_ENTRY_MAX = 8 * 1024
_STATUS_SAVE_EVERY = 60.0         # seconds; a report must not cost a disk write
_MAX_PROBLEMS = 64
# Table -> (drawer key prefix, how many it may hold). One drawer entry per row.
_TABLES = {
    "operators": ("operator:", MAX_OPERATORS),
    "managed": ("managed:", MAX_MANAGED),
    "pending_in": ("pending:", MAX_PENDING_IN),
    "pending_out": ("asked:", MAX_PENDING),
    "provisioned": ("provisioned:", MAX_PROVISION_RECORDS),
    "ssh_keys": ("sshkey-info:", MAX_SSH_KEYS),
    "groups": ("group:", MAX_GROUPS),
}
# What the copy takes first when it cannot take everything: losing an operator
# locks somebody out, losing a managed node costs a re-enrolment.
_COPY_ORDER = ("ssh_keys", "operators", "managed", "groups", "pending_out",
               "provisioned")
# Bulky and only for audit or display: left out of the copy, and put back from
# the relation's own entry when an older version hands the copy back.
_PROOFS = ("proof", "grant", "status")
PENDING_TTL = 7 * 86400           # an unanswered request expires after a week
# What an ending still has left to say once part of it no longer holds:
# "operator" — that node may act here again, "managed" — we may act there, or are
# asking to.
_NOTICE_LEFT = {
    "operator": {"revoke": "gave-up", "ended": ""},
    "managed": {"revoke": "ended", "gave-up": "", "withdrawn": ""},
}
NOTICES = ("revoke", "ended", "gave-up", "withdrawn")


def effective_caps(caps) -> list[str]:
    """What a stored grant actually allows: ``full`` stands for every
    capability. Applied wherever a grant is *checked*, never where one is
    stored or shown — the ledger keeps what a human ticked."""
    held = clean_caps(caps)
    return list(CAPABILITIES) if FULL in held else held


def clean_caps(caps) -> list[str]:
    """Normalise a capability list from *anywhere* (network, UI, file).

    Unknown names are dropped rather than stored: a capability we do not
    understand must never sit in the ledger looking like a grant."""
    if not isinstance(caps, (list, tuple, set)):
        return []
    named = {cap for cap in caps if isinstance(cap, str)}
    return [cap for cap in CAPABILITIES if cap in named]


def exact_caps(caps) -> list[str] | None:
    """A capability list somebody *decided* on, or ``None`` when it is not one.

    :func:`clean_caps` drops what it does not know, which is right for a list
    that is only read. A list that is about to become a grant is different: a
    typo dropped in silence grants something else than what was ticked, so one
    unknown name refuses the whole list. An empty list comes back empty — it is
    a real answer ("nothing"), and never means "no answer"."""
    if not isinstance(caps, (list, tuple, set)):
        return None
    if any(not isinstance(cap, str) or cap not in CAPABILITIES for cap in caps):
        return None
    return clean_caps(caps)


def clean_group(name) -> str:
    """A group name from anywhere. A label, so it may hold anything printable —
    it never reaches a shell, a path or another machine."""
    if not isinstance(name, str):
        return ""
    text = " ".join(name.split())[:48]
    return text if text and _GROUP_RE.match(text) else ""


def clean_stack_names(raw) -> list[str]:
    """Stack names from anywhere, bounded and charset-checked.

    A stack name reaches an argv on the far side, so what is not a name is
    dropped rather than escaped — there is no escaping here to get wrong."""
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[str] = []
    for name in list(raw)[:MAX_UPDATE_STACKS]:
        if (isinstance(name, str) and _STACK_RE.match(name)
                and name not in out):
            out.append(name)
    return out


def clean_label(label) -> str:
    return str(label)[:MAX_LABEL] if isinstance(label, str) else ""


def _b64(raw: bytes | None) -> str:
    return base64.b64encode(raw).decode("ascii") if raw else ""


def _unb64(text) -> bytes:
    if not isinstance(text, str) or not text:
        return b""
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        return b""


class FleetState:
    """The ledger. Thread-safe: the app drives it from the event loop while the
    console front-end reads it from the server thread."""

    def __init__(self, store=None) -> None:
        self._store = store
        self._lock = threading.RLock()
        self._operators: dict[str, dict] = {}    # node hex -> grant we gave them
        self._managed: dict[str, dict] = {}      # node hex -> grant they gave us
        self._pending_in: dict[str, dict] = {}   # requests awaiting our decision
        self._pending_out: dict[str, dict] = {}  # our requests awaiting an answer
        self._provisioned: dict[str, dict] = {}  # token digest -> provisioning run
        self._ssh_keys: dict[str, dict] = {}     # key id -> metadata (never material)
        self._ram_keys: dict[str, str] = {}      # material when no drawer is wired
        self._ram_secrets: dict[str, bytes] = {}  # ditto, for held credentials
        # Group name -> the nodes in it. One membership list, not a field on
        # each node: two places saying who is in a group is two chances for
        # them to disagree, and the group is the thing an operator acts on.
        self._groups: dict[str, dict] = {}
        # What we collect from the machines we manage, and how much of it we
        # keep. A decision an operator made, so it is persisted here beside the
        # grants; what is *collected* is memory only (`fleet_logs.LogArchive`).
        self._log_defaults: dict = _clean_log_entry({})
        # Node -> {"kind", "at", "told"}: an ending to say again. Beside the
        # ledger and not in it: it grants nothing, and older versions ignore it.
        self._notices: dict[str, dict] = {}
        # Node -> the console password it generated, until somebody read it.
        self._passwords: dict[str, dict] = {}
        self._turned_away = 0                    # requests there was no room for
        self._version = 0
        self._written: dict[str, bytes] = {}     # drawer key -> digest stored
        self._unsaved: set[str] = set()          # rows changed and not yet stored
        self._copy: dict[str, bytes] = {}        # the copy's two entries, as stored
        self._status_saved: float | None = None
        self._refusal = ""
        self._problems: list[str] = []
        self._load()

    # -- lifecycle --------------------------------------------------------

    @property
    def version(self) -> int:
        """Bumped on every mutation, so a polling UI knows when to redraw."""
        with self._lock:
            return self._version

    @property
    def refusal(self) -> str:
        """Why the last relation offered was not recorded, or ``""``."""
        with self._lock:
            return self._refusal

    def problems(self) -> list[str]:
        """What could not be read or kept, in words for an operator."""
        with self._lock:
            return list(self._problems)

    def _report(self, message: str) -> None:
        if message not in self._problems:
            self._problems.append(message)
            del self._problems[:-_MAX_PROBLEMS]
            _log.warning("fleet ledger: %s", message)

    def _table(self, name: str) -> dict:
        return getattr(self, "_" + name)

    def _read_json(self, key: str):
        """``(found, value)``; a value that is not a JSON object is ``None``."""
        try:
            blob = self._store.get(key)
            if not blob:
                return False, None
            value = json.loads(blob.decode("utf-8"))
        except Exception:
            return True, None
        return True, value if isinstance(value, dict) else None

    def _load(self) -> None:
        if self._store is None:
            return
        try:
            keys = sorted(self._store.list_keys())
            blob = self._store.get(_STATE_KEY)
        except Exception:
            self._report("the app's drawer could not be read; nothing is trusted")
            return          # grants nothing, and writes nothing over it
        held: dict[str, dict] = {name: {} for name in _TABLES}
        for key in keys:
            for name, (prefix, _limit) in _TABLES.items():
                if not key.startswith(prefix):
                    continue
                _found, entry = self._read_json(key)
                if entry is None:
                    self._report(f"the entry {key[:72]!r} is damaged and was ignored")
                    break
                held[name][key[len(prefix):]] = entry
                self._written[key] = _digest(name, entry)
                break
        document, whole = _read_document(blob)
        if blob and document is None:
            self._report("the ledger's shared document is damaged; only what "
                         "has an entry of its own was kept")
            self._put(_STATE_KEY + "-damaged", blob)
        if document is not None and document.get("format") != _STATE_FORMAT:
            if len(whole) < len(_TABLES) + 1:
                self._report("the ledger had been cut by an older version; "
                             "what came before the cut was recovered")
            held = self._adopt(document, whole, held)
        document = document or {}
        for name, (_prefix, limit) in _TABLES.items():
            setattr(self, "_" + name, _load_map(_by_age(name, held[name]), limit))
        self._groups = {
            name: {"nodes": [node for node in _nodes(entry)
                             if _is_node_hex(node)][:MAX_GROUP_NODES],
                   "at": entry.get("at") or time.time()}
            for name, entry in self._groups.items() if clean_group(name)
        }
        defaults = document.get("log_defaults")
        self._log_defaults = _clean_log_entry(
            defaults if isinstance(defaults, dict) else {})
        _found, seen = self._read_json(_STATUS_KEY)
        for node, entry in (seen or {}).items():
            if node in self._managed and isinstance(entry, dict):
                self._managed[node].update(
                    {key: entry[key] for key in ("status", "last_seen")
                     if key in entry})
        for entry in self._managed.values():
            # What an earlier version saved is what that machine sent, as sent.
            entry["status"] = clean_status(entry.get("status"))
        self._expire_pending()
        self._load_notices()
        self._load_passwords()
        for key in (_STATE_KEY, _LEFT_OUT_KEY):
            try:
                self._copy[key] = self._store.get(key) or b""
            except Exception:
                self._copy[key] = b""
        # A first start on this version, or one after an older version wrote
        # the document: put every relation in its own entry now, before
        # anything can depend on the document again.
        if keys:
            self._save(*((name, key) for name in _TABLES for key in self._table(name)))

    def _adopt(self, document: dict, whole: set, held: dict) -> dict:
        """The ledger an **older version** left, merged with our own entries.

        That version knows only the document, so what it no longer lists it
        took away — a revocation made there has to hold here. Two exceptions:
        what the copy had no room for (it never saw those), and whatever came
        after the point where it cut its own document. For an operator that
        second doubt is settled against the grant."""
        _found, left = self._read_json(_LEFT_OUT_KEY)
        left = left or {}
        merged: dict[str, dict] = {}
        for name in _TABLES:
            theirs = document.get(name)
            theirs = theirs if isinstance(theirs, dict) else {}
            unseen = left.get(name)
            unseen = set(key for key in unseen if isinstance(key, str)) \
                if isinstance(unseen, list) else set()
            doubt = name not in whole and name != "operators"
            out = {key: entry for key, entry in held[name].items()
                   if key not in theirs
                   and (key in unseen or doubt or name == "pending_in")}
            for key, entry in theirs.items():
                if not isinstance(entry, dict):
                    continue
                ours = held[name].get(key) or {}
                out[key] = dict(entry, **{field: ours[field] for field in _PROOFS
                                          if ours.get(field) and not entry.get(field)})
            merged[name] = out
        return merged

    # -- writing ----------------------------------------------------------

    def _put(self, key: str, blob: bytes) -> bool:
        """Write one entry; when the drawer is full, strangers' requests make
        room for anything else. ``False`` leaves the reason in ``_refusal``."""
        try:
            if self._store.put(key, blob):
                return True
            if (not key.startswith(_TABLES["pending_in"][0]) and self._make_room()
                    and self._store.put(key, blob)):
                return True
            self._refusal = ("this node's fleet ledger is full: remove a "
                             "relation it no longer needs, then try again")
        except Exception as exc:
            self._refusal = ("this node could not write its fleet ledger "
                             f"({type(exc).__name__})")
        return False

    def _erase(self, key: str) -> None:
        try:
            self._store.delete(key)
        except Exception as exc:
            self._report(f"{key[:72]!r} could not be erased ({type(exc).__name__})")
            return
        self._written.pop(key, None)

    def _make_room(self) -> bool:
        """Give up the stored copies of strangers' requests. They stay on
        screen until a restart; an accepted relation matters more."""
        prefix = _TABLES["pending_in"][0]
        stored = [key for key in self._written if key.startswith(prefix)]
        for key in stored:
            self._erase(key)
        return bool(stored)

    def _admit(self, name: str, key: str, entry: dict) -> bool:
        """Store one row before it counts. ``False`` leaves the ledger as it
        was and says why in :attr:`refusal`."""
        self._refusal = ""
        if self._store is None:
            return True
        full = _TABLES[name][0] + key
        if not self._put(full, _encode(name, entry)):
            if full not in self._written:
                self._erase(full)     # a write that failed half way must not return
            return False
        self._written[full] = _digest(name, entry)
        return True

    def _save(self, *changed: tuple[str, str]) -> None:
        """Bring the drawer in step, writing only the entries that moved.

        Rows added or removed are found by their key; a row changed **in
        place** has to be named, as ``(table, key)`` — comparing every row's
        content on every change is work that grows with the fleet."""
        self._version += 1
        if self._store is None:
            return
        wanted = {prefix + key: (name, entry)
                  for name, (prefix, _limit) in _TABLES.items()
                  for key, entry in self._table(name).items()}
        self._unsaved.update(_TABLES[name][0] + key for name, key in changed)
        # What was taken away first: a revocation waits for nothing, and it is
        # what makes room for the rest.
        for key in [key for key in self._written if key not in wanted]:
            self._erase(key)
        for key, (name, entry) in wanted.items():
            if key in self._written and key not in self._unsaved:
                continue
            digest = _digest(name, entry)
            if self._written.get(key) == digest or self._put(key, _encode(name, entry)):
                self._written[key] = digest
                self._unsaved.discard(key)
            elif name != "pending_in":
                self._unsaved.add(key)          # tried again at the next change
                self._report(f"{key[:72]!r} is not saved: {self._refusal}")
        self._unsaved.intersection_update(wanted)
        if not changed or any(name != "pending_in" for name, _key in changed):
            self._save_copy()                   # which holds no request

    def _save_copy(self) -> None:
        """The settings, and the ledger as an older version reads it. Always a
        whole document: what does not fit is left out by name, never cut."""
        for budget in (_COPY_BUDGET, 0):
            document: dict = {name: {} for name in _TABLES}
            document["log_defaults"] = self._log_defaults
            document["format"] = _STATE_FORMAT
            left: dict[str, list] = {}
            room = budget
            for name in _COPY_ORDER:
                for key, entry in self._table(name).items():
                    if room < 64:             # smaller than any row
                        left.setdefault(name, []).append(key)
                        continue
                    slim = {field: value for field, value in entry.items()
                            if field not in _PROOFS and field != "last_seen"}
                    size = len(json.dumps(slim)) + len(json.dumps(key)) + 2
                    if size > room:
                        left.setdefault(name, []).append(key)
                        continue
                    room -= size
                    document[name][key] = slim
            # The names first: a copy without them would read, to the version
            # after next, as relations somebody took away.
            if self._put_copy(_LEFT_OUT_KEY, _dumps(left)) \
                    and self._put_copy(_STATE_KEY, _dumps(document)):
                return
        self._report(f"the shared settings are not saved: {self._refusal}")

    def _put_copy(self, key: str, blob: bytes) -> bool:
        if self._copy.get(key) == blob or self._put(key, blob):
            self._copy[key] = blob
            return True
        return False

    def _save_status(self) -> None:
        now = time.monotonic()
        if self._store is None or (self._status_saved is not None and
                                   now - self._status_saved < _STATUS_SAVE_EVERY):
            return
        self._status_saved = now
        seen, room = {}, _STATUS_BUDGET
        for node, entry in sorted(self._managed.items(), reverse=True,
                                  key=lambda item: _number(item[1].get("last_seen"))):
            row = {"status": entry.get("status"), "last_seen": entry.get("last_seen")}
            try:
                size = len(json.dumps(row)) + 48
            except (TypeError, ValueError):
                continue
            if size <= _STATUS_ENTRY_MAX and size <= room:
                seen[node] = row
                room -= size
        self._put(_STATUS_KEY, _dumps(seen))

    # -- operators (who may manage us) ------------------------------------

    def operator(self, node_hex: str) -> dict | None:
        with self._lock:
            return dict(self._operators.get(node_hex, {})) or None

    def operators(self) -> list[dict]:
        with self._lock:
            return [dict(entry, id=key) for key, entry in self._operators.items()]

    def is_operator(self, node_hex: str) -> bool:
        """Did a human here grant this node anything at all? Asked once per
        inbound frame, so it copies nothing."""
        with self._lock:
            return bool(self._operators.get(node_hex))

    def allows(self, node_hex: str, capability: str) -> bool:
        """The authorisation gate. Both the enrolment *and* the specific
        capability must be present — an enrolled operator is not an omnipotent
        one."""
        with self._lock:
            entry = self._operators.get(node_hex)
            return bool(entry) and capability in effective_caps(entry.get("caps"))

    def add_operator(self, node_hex: str, public_key: bytes, *,
                     caps: list[str], label: str = "",
                     proof: bytes = b"") -> dict | None:
        """Record a standing grant. ``proof`` is the operator's signed enrolment
        request, kept so the grant stays verifiable later. ``None`` when it was
        not recorded; :attr:`refusal` says why, and nothing changed."""
        caps = clean_caps(caps)
        if not caps or not _is_node_hex(node_hex) or not public_key:
            return None
        with self._lock:
            if (node_hex not in self._operators
                    and len(self._operators) >= MAX_OPERATORS):
                self._refusal = f"this node already obeys {MAX_OPERATORS} operators"
                return None
            entry = {
                "pub": public_key.hex(),
                "caps": caps,
                "label": clean_label(label),
                "enrolled_at": time.time(),
                "proof": _b64(proof),
            }
            if not self._admit("operators", node_hex, entry):
                return None
            self._operators[node_hex] = entry
            self._pending_in.pop(node_hex, None)
            self._settle_notice(node_hex, "operator")
            self._save()
            return dict(entry, id=node_hex)

    def set_operator_caps(self, node_hex: str, caps,
                          *, narrow_only: bool = False) -> list[str] | None:
        """Change what an existing operator may do, without re-enrolling them.

        Two callers, with deliberately different powers. A human on *this*
        machine may set any capability set: they already hold the authority the
        grant delegates, so there is nothing to escalate. A remote operator may
        only ever *narrow* (``narrow_only``) — giving a right up needs nobody's
        permission, taking one needs the human above.

        Returns the resulting list — empty when the last capability went and the
        operator was dropped — or ``None`` when there is no such operator."""
        caps = clean_caps(caps)
        with self._lock:
            entry = self._operators.get(node_hex)
            if entry is None:
                return None
            if narrow_only:
                held = entry.get("caps") or []
                caps = [cap for cap in caps if cap in held]
            if not caps:
                self._operators.pop(node_hex, None)
                self._save()
                return []
            entry["caps"] = caps
            entry["changed_at"] = time.time()
            self._save(("operators", node_hex))
            return list(caps)

    def remove_operator(self, node_hex: str) -> bool:
        with self._lock:
            gone = self._operators.pop(node_hex, None) is not None
            if gone:
                self._save()
            return gone

    # -- endings a machine may not have heard ------------------------------
    #
    # A machine that was off when it was cut off went on showing buttons that no
    # longer worked — or, worse for whoever sits at it, went on obeying somebody
    # who had left. The ending is kept, and said again until it is heard
    # (`FleetApp._tell_notices`).

    def add_notice(self, node_hex: str, kind: str) -> None:
        if kind not in NOTICES or not _is_node_hex(node_hex):
            return
        with self._lock:
            held = (self._notices.pop(node_hex, None) or {}).get("kind")
            if held == "revoke" or (held and held != kind
                                    and "ended" in (held, kind)):
                kind = "revoke"         # each says one half; this says both
            while len(self._notices) >= MAX_NOTICES:
                self._notices.pop(next(iter(self._notices)))
            self._notices[node_hex] = {"kind": kind, "at": time.time(),
                                       "told": False}
            self._save_notices()

    def notices(self) -> dict[str, str]:
        """Node -> what it still has to be told."""
        with self._lock:
            now = time.time()
            late = [node for node, entry in self._notices.items()
                    if now - entry["at"] > NOTICE_TTL]
            for node in late:
                del self._notices[node]
            if late:
                self._save_notices()
            return {node: entry["kind"] for node, entry in self._notices.items()
                    if not entry["told"]}

    def notice(self, node_hex: str) -> str:
        with self._lock:
            entry = self._notices.get(node_hex)
            return entry["kind"] if entry and not entry["told"] else ""

    def notice_told(self, node_hex: str) -> None:
        """That machine heard it. A request taken back is remembered all the
        same: a version that cannot take one back may still accept it."""
        with self._lock:
            entry = self._notices.get(node_hex)
            if entry is None:
                return
            if entry["kind"] == "withdrawn":
                entry["told"] = True
            else:
                del self._notices[node_hex]
            self._save_notices()

    def withdrawn(self, node_hex: str) -> bool:
        with self._lock:
            entry = self._notices.get(node_hex)
            return entry is not None and entry["kind"] == "withdrawn"

    def _settle_notice(self, node_hex: str, side: str) -> None:
        """A relation made again on one side: an ending said now would undo it."""
        entry = self._notices.get(node_hex)
        left = _NOTICE_LEFT[side].get(entry["kind"]) if entry else None
        if left is None:
            return
        if left:
            entry["kind"] = left
        else:
            del self._notices[node_hex]
        self._save_notices()

    def _save_notices(self) -> None:
        self._version += 1
        if self._store is not None and not self._put(_NOTICES_KEY,
                                                     _dumps(self._notices)):
            self._report(f"the endings to say again are not saved: {self._refusal}")

    def _load_notices(self) -> None:
        _found, held = self._read_json(_NOTICES_KEY)
        for node, entry in list((held or {}).items())[:MAX_NOTICES]:
            if (_is_node_hex(node) and isinstance(entry, dict)
                    and entry.get("kind") in NOTICES):
                self._notices[node] = {"kind": entry["kind"],
                                       "at": _number(entry.get("at")),
                                       "told": entry.get("told") is True}
        for node in list(self._notices):
            # Made again meanwhile, by a version that knows nothing of this.
            if node in self._operators:
                self._settle_notice(node, "operator")
            if node in self._managed or node in self._pending_out:
                self._settle_notice(node, "managed")

    # -- console passwords machines we installed generated ------------------
    #
    # Nobody else is ever told one, so losing it means reinstalling: it is kept
    # in the encrypted drawer until it is read, and a little after, because an
    # answer can be lost with the tab that asked for it.

    def add_password(self, node_hex: str, password: str, *, host: str = "",
                     label: str = "") -> None:
        with self._lock:
            self._passwords.pop(node_hex, None)
            while len(self._passwords) >= MAX_PASSWORDS:
                self._passwords.pop(next(iter(self._passwords)))
            self._passwords[node_hex] = {
                "at": time.time(), "read_at": 0.0, "host": str(host)[:128],
                "label": clean_label(label), "password": password}
            self._save_passwords()

    def passwords(self) -> list[dict]:
        """Which machines have one — never the password itself."""
        with self._lock:
            self._expire_passwords()
            return [{"node": node, "at": entry["at"], "read_at": entry["read_at"],
                     "forget_at": entry["read_at"] + PASSWORD_GRACE
                     if entry["read_at"] else 0,
                     "host": entry["host"], "label": entry["label"]}
                    for node, entry in self._passwords.items()]

    def read_password(self, node_hex: str) -> dict | None:
        with self._lock:
            self._expire_passwords()
            entry = self._passwords.get(node_hex)
            if entry is None:
                return None
            if not entry["read_at"]:
                entry["read_at"] = time.time()
                self._save_passwords()
            return dict(entry, node=node_hex,
                        forget_at=entry["read_at"] + PASSWORD_GRACE)

    def _expire_passwords(self) -> None:
        now = time.time()
        gone = [node for node, entry in self._passwords.items()
                if (entry["read_at"] and not
                    0 <= now - entry["read_at"] <= PASSWORD_GRACE)
                or now - entry["at"] > PASSWORD_TTL]
        for node in gone:
            del self._passwords[node]
        if gone:
            self._save_passwords()

    def _save_passwords(self) -> None:
        self._version += 1
        if self._store is None:
            return
        if not self._passwords:
            self._erase(_PASSWORDS_KEY)
        elif not self._put(_PASSWORDS_KEY, _dumps(self._passwords)):
            self._report(f"a console password is not saved: {self._refusal}")

    def _load_passwords(self) -> None:
        _found, held = self._read_json(_PASSWORDS_KEY)
        for node, entry in list((held or {}).items())[:MAX_PASSWORDS]:
            if (_is_node_hex(node) and isinstance(entry, dict)
                    and isinstance(entry.get("password"), str)):
                self._passwords[node] = {
                    "at": _number(entry.get("at")),
                    "read_at": _number(entry.get("read_at")),
                    "host": str(entry.get("host") or "")[:128],
                    "label": clean_label(entry.get("label")),
                    "password": entry["password"]}

    # -- managed (whom we may manage) -------------------------------------

    def managed(self) -> list[dict]:
        with self._lock:
            return [dict(entry, id=key) for key, entry in self._managed.items()]

    def managed_one(self, node_hex: str) -> dict | None:
        with self._lock:
            entry = self._managed.get(node_hex)
            return dict(entry, id=node_hex) if entry else None

    def add_managed(self, node_hex: str, *, caps: list[str], label: str = "",
                    grant: bytes = b"") -> dict | None:
        caps = clean_caps(caps)
        if not caps or not _is_node_hex(node_hex):
            return None
        with self._lock:
            if node_hex not in self._managed and len(self._managed) >= MAX_MANAGED:
                self._refusal = f"this node already manages {MAX_MANAGED} nodes"
                return None
            existing = self._managed.get(node_hex, {})
            entry = {
                "caps": caps,
                "label": clean_label(label) or existing.get("label", ""),
                "enrolled_at": existing.get("enrolled_at") or time.time(),
                "grant": _b64(grant),
                "status": existing.get("status"),
                "last_seen": time.time(),
                # Carried over rather than rebuilt: re-enrolment refreshes the
                # grant, and it would be a poor surprise for it to also forget
                # which stacks an operator had chosen to update.
                "update_stacks": existing.get("update_stacks") or [],
            }
            if not self._admit("managed", node_hex, entry):
                return None
            self._managed[node_hex] = entry
            self._pending_out.pop(node_hex, None)
            self._settle_notice(node_hex, "managed")
            self._save()
            return dict(entry, id=node_hex)

    def set_update_stacks(self, node_hex: str, stacks) -> list[str]:
        """Which of that node's docker stacks *Update* should also bring up.

        Ours, not theirs: it is a choice an operator made on this console about
        a machine, so it lives beside the grant we hold rather than travelling
        with every request."""
        clean = clean_stack_names(stacks)
        with self._lock:
            entry = self._managed.get(node_hex)
            if entry is None:
                return []
            entry["update_stacks"] = clean
            self._save(("managed", node_hex))
            return list(clean)

    def update_stacks(self, node_hex: str) -> list[str]:
        with self._lock:
            entry = self._managed.get(node_hex)
            return list(entry.get("update_stacks") or []) if entry else []

    # -- logs we collect from the machines we manage -----------------------
    #
    # Two decisions, and they are not the same one: *whether* to follow a node's
    # log, and *how much* of it to keep here. Both have a fleet-wide default and
    # a per-node override, because a fleet is not uniform — two machines an
    # operator actually watches, and four hundred they would rather not hear
    # from until something is wrong.

    def log_defaults(self) -> dict:
        with self._lock:
            return dict(self._log_defaults)

    def set_log_defaults(self, policy=None, megabytes=None) -> dict:
        with self._lock:
            entry = dict(self._log_defaults)
            if policy is not None:
                entry["policy"] = fleet_logs.clean_policy(policy)
            if megabytes is not None:
                entry["megabytes"] = fleet_logs.clean_megabytes(megabytes)
            self._log_defaults = _clean_log_entry(entry)
            self._save()
            return dict(self._log_defaults)

    def log_policy(self, node_hex: str) -> dict:
        """What we do about this node's log: the default, unless it has its own.

        Answered for a node we do not manage as well, and answered with the
        default: a policy is what we *would* do, and asking is not a way to find
        out who is in the ledger."""
        with self._lock:
            entry = self._managed.get(node_hex) or {}
            own = entry.get("logs")
            own = own if isinstance(own, dict) else {}
            merged = dict(self._log_defaults)
            merged.update({key: value for key, value in own.items()
                           if key in ("policy", "megabytes")})
            merged = _clean_log_entry(merged)
            merged["own"] = sorted(key for key in ("policy", "megabytes")
                                   if key in own)
            return merged

    def set_log_policy(self, node_hex: str, policy=None, megabytes=None,
                       *, inherit: bool = False) -> dict | None:
        """Give one node its own policy, or (``inherit``) hand it back to the
        default. Refused for a node we do not manage: a policy about a machine
        nobody granted us anything on is a row nothing will ever fill."""
        with self._lock:
            entry = self._managed.get(node_hex)
            if entry is None:
                return None
            if inherit:
                entry.pop("logs", None)
            else:
                own = entry.get("logs")
                own = dict(own) if isinstance(own, dict) else {}
                if policy is not None:
                    own["policy"] = fleet_logs.clean_policy(policy)
                if megabytes is not None:
                    own["megabytes"] = fleet_logs.clean_megabytes(megabytes)
                entry["logs"] = own
            self._save(("managed", node_hex))
        return self.log_policy(node_hex)

    # -- groups (an operator's own names for sets of machines) -------------
    #
    # Ours, not theirs: a group is a way of pointing at several machines at
    # once from this console, and says nothing to any of them. Membership lives
    # in one place — the group's list — so "which groups is this node in?" is
    # derived rather than stored a second time and allowed to disagree.

    def groups(self) -> list[dict]:
        with self._lock:
            return [{"name": name, "nodes": list(entry.get("nodes") or []),
                     "at": entry.get("at") or 0}
                    for name, entry in sorted(self._groups.items())]

    def group_nodes(self, name) -> list[str]:
        clean = clean_group(name)
        with self._lock:
            entry = self._groups.get(clean)
            # Only nodes we still manage: a group holding a node whose grant is
            # gone is a button that half works.
            return [node for node in (entry.get("nodes") or [])
                    if node in self._managed] if entry else []

    def set_group(self, name, nodes, *, create: bool = False) -> dict | None:
        """Create a group, or replace what is in one.

        ``create`` is somebody naming a *new* group: a name already taken is
        then refused, where it used to empty the group of that name without a
        word. ``None`` leaves everything as it was; :attr:`refusal` says why."""
        clean = clean_group(name)
        if not clean:
            self._refusal = "that group name is not usable"
            return None
        members = []
        if isinstance(nodes, (list, tuple, set)):
            for node in list(nodes)[:MAX_GROUP_NODES]:
                if _is_node_hex(node) and node not in members:
                    members.append(node)
        with self._lock:
            if create and clean in self._groups:
                self._refusal = "there is already a group with that name"
                return None
            if clean not in self._groups and len(self._groups) >= MAX_GROUPS:
                self._refusal = f"this console keeps {MAX_GROUPS} groups at most"
                return None
            entry = {"nodes": members,
                     "at": (self._groups.get(clean) or {}).get("at") or time.time()}
            if not self._admit("groups", clean, entry):
                return None
            self._groups[clean] = entry
            self._save()
            return {"name": clean, "nodes": list(members), "at": entry["at"]}

    def rename_group(self, name, new_name) -> dict | None:
        """Give a group another name, in one step: made under the new name
        before it leaves the old one, so a refusal loses nothing."""
        old, new = clean_group(name), clean_group(new_name)
        with self._lock:
            held = self._groups.get(old)
            if held is None:
                self._refusal = "there is no such group"
                return None
            if old == new:
                return {"name": old, "nodes": list(held["nodes"]), "at": held["at"]}
            entry = self.set_group(new, held["nodes"], create=True)
            if entry is not None:
                self._groups[new]["at"] = entry["at"] = held["at"]
                del self._groups[old]
                self._save(("groups", new))
            return entry

    def remove_group(self, name) -> bool:
        clean = clean_group(name)
        with self._lock:
            if self._groups.pop(clean, None) is None:
                return False
            self._save()
            return True

    def set_node_groups(self, node_hex: str, names) -> list[str]:
        """Put one node in exactly these groups — a node may be in several.

        Written through the same one list per group, so this is an edit of the
        membership rather than a second copy of it."""
        if not _is_node_hex(node_hex):
            return []
        wanted = []
        if isinstance(names, (list, tuple, set)):
            for name in list(names)[:MAX_GROUPS]:
                clean = clean_group(name)
                if clean and clean not in wanted:
                    wanted.append(clean)
        with self._lock:
            for name in wanted:
                if name not in self._groups and len(self._groups) >= MAX_GROUPS:
                    continue
                entry = self._groups.setdefault(name, {"nodes": [], "at": time.time()})
                if node_hex not in entry["nodes"]:
                    if len(entry["nodes"]) >= MAX_GROUP_NODES:
                        continue
                    entry["nodes"].append(node_hex)
            for name, entry in self._groups.items():
                if name not in wanted and node_hex in entry["nodes"]:
                    entry["nodes"].remove(node_hex)
            self._save(*(("groups", name) for name in self._groups))
            return [name for name, entry in sorted(self._groups.items())
                    if node_hex in entry["nodes"]]

    def may_use(self, node_hex: str, capability: str) -> bool:
        """Whether *that* node granted *us* this capability.

        The mirror of :meth:`allows`, and just as much a gate: an action we were
        never granted must not leave this node either — a request that can only
        be refused is noise the operator has to interpret."""
        with self._lock:
            entry = self._managed.get(node_hex)
            return bool(entry) and capability in effective_caps(entry.get("caps"))

    def remove_managed(self, node_hex: str) -> bool:
        with self._lock:
            gone = self._managed.pop(node_hex, None) is not None
            if gone:
                # Out of the groups too. A membership pointing at a node this
                # console no longer manages is a row that looks like a machine
                # and is not one.
                for entry in self._groups.values():
                    if node_hex in entry["nodes"]:
                        entry["nodes"].remove(node_hex)
                self._save(*(("groups", name) for name in self._groups))
            return gone

    def record_status(self, node_hex: str, status: dict) -> None:
        with self._lock:
            entry = self._managed.get(node_hex)
            if entry is None:
                return
            entry["status"] = clean_status(status)
            entry["last_seen"] = time.time()
            self._version += 1
            self._save_status()

    def grant_proof(self, node_hex: str) -> bytes:
        with self._lock:
            return _unb64((self._managed.get(node_hex) or {}).get("grant"))

    # -- pending decisions (the notification an operator's request raises) -

    def pending_in(self) -> list[dict]:
        with self._lock:
            self._expire_pending()
            return [dict(entry, id=key) for key, entry in self._pending_in.items()]

    def pending_out(self) -> list[dict]:
        with self._lock:
            self._expire_pending()
            return [dict(entry, id=key) for key, entry in self._pending_out.items()]

    def add_pending_in(self, node_hex: str, public_key: bytes, *,
                       caps: list[str], label: str, proof: bytes,
                       have: list[str] | None = None,
                       near: bool = False) -> dict | None:
        """Park an incoming enrolment request until a human decides.

        Re-requesting only refreshes the existing entry: a peer cannot fill the
        queue by asking repeatedly, and the queue is capped besides. A new
        identity costs nothing, so the cap alone let a few dozen of them keep
        everybody else out for a week. ``near`` is a node linked to this one
        directly: near and far strangers have places of their own, and in each a
        request that has waited :data:`PENDING_HOLD` gives way to a new one. A
        node we have a relation with is not kept waiting by either."""
        caps = clean_caps(caps)
        if not caps or not _is_node_hex(node_hex):
            return None
        with self._lock:
            self._expire_pending()
            if node_hex not in self._pending_in and not self._make_way(
                    self._known(node_hex), near):
                self._turned_away += 1
                self._version += 1
                return None
            entry = {
                "pub": public_key.hex(),
                "caps": caps,
                # What they hold already, so a human sees "asks for shell on
                # top of status" rather than an undifferentiated list.
                "have": clean_caps(have),
                "label": clean_label(label),
                "at": time.time(),
                # Asking again does not start it over, or a stranger could hold
                # a place for ever by asking every few minutes.
                "since": _number((self._pending_in.get(node_hex) or {}).get("since"))
                         or time.time(),
                "near": near,
                "proof": _b64(proof),
            }
            self._pending_in[node_hex] = entry
            self._save(("pending_in", node_hex))
            return dict(entry, id=node_hex)

    def _known(self, node_hex: str) -> bool:
        return node_hex in self._operators or node_hex in self._managed

    def _make_way(self, known: bool, near: bool) -> bool:
        """Find one more place in the queue of requests, or say there is none."""
        strangers = [key for key in self._pending_in if not self._known(key)]
        if known:
            if len(self._pending_in) < MAX_PENDING_IN:
                return True
            gives_way = strangers[:1]
        else:
            alike = [key for key in strangers
                     if bool(self._pending_in[key].get("near")) == near]
            if len(alike) < MAX_STRANGERS and len(self._pending_in) < MAX_PENDING_IN:
                return True
            gives_way = [key for key in alike
                         if time.time() - _number(self._pending_in[key].get("since"))
                         > PENDING_HOLD][:1]
        for key in gives_way:
            self._pending_in.pop(key)
        return bool(gives_way)

    def turned_away(self) -> int:
        """Requests this node had no room for since it started, so that whoever
        reads the queue knows it is not all of them."""
        with self._lock:
            return self._turned_away

    def take_pending_in(self, node_hex: str) -> dict | None:
        with self._lock:
            entry = self._pending_in.pop(node_hex, None)
            if entry is not None:
                self._save()
            return dict(entry, id=node_hex) if entry else None

    def add_pending_out(self, node_hex: str, *, caps: list[str],
                        label: str = "") -> dict | None:
        caps = clean_caps(caps)
        if not caps or not _is_node_hex(node_hex):
            return None
        with self._lock:
            self._expire_pending()
            if (node_hex not in self._pending_out
                    and len(self._pending_out) >= MAX_PENDING):
                return None
            entry = {"caps": caps, "label": clean_label(label), "at": time.time()}
            self._pending_out[node_hex] = entry
            self._settle_notice(node_hex, "managed")
            self._save(("pending_out", node_hex))
            return dict(entry, id=node_hex)

    def drop_pending_out(self, node_hex: str) -> bool:
        with self._lock:
            gone = self._pending_out.pop(node_hex, None) is not None
            if gone:
                self._save()
            return gone

    def _expire_pending(self) -> None:
        now = time.time()
        for table in (self._pending_in, self._pending_out):
            for key in [k for k, entry in table.items()
                        if now - float(entry.get("at") or 0) > PENDING_TTL]:
                table.pop(key, None)

    # -- provisioning runs awaiting their node ----------------------------

    def add_provisioned(self, digest: str, *, host: str, caps: list[str],
                        label: str = "") -> None:
        """Remember that we provisioned a machine and expect a node holding the
        matching token to show up. Keyed by the token *digest* — the token
        itself only ever exists on the machine we sent it to."""
        with self._lock:
            while len(self._provisioned) >= MAX_PROVISION_RECORDS:
                self._provisioned.pop(next(iter(self._provisioned)), None)
            self._provisioned[str(digest)[:64]] = {
                "host": str(host)[:128],
                "caps": clean_caps(caps),
                "label": clean_label(label),
                "at": time.time(),
            }
            self._save(("provisioned", str(digest)[:64]))

    def take_provisioned(self, digest: str) -> dict | None:
        """Consume a provisioning record. Single use: a token claimed twice is
        a replay, and the second claim finds nothing."""
        with self._lock:
            entry = self._provisioned.pop(str(digest)[:64], None)
            if entry is not None:
                self._save()
            return entry

    # -- uploaded SSH keys ------------------------------------------------
    #
    # A container has no ``~/.ssh``, so an operator needs a way to hand the node
    # a key. The material lives in the app's **encrypted drawer** (AES-256-GCM
    # under a key derived from the node identity — the same trust boundary as
    # the identity file itself), one drawer entry per key so the state blob
    # stays small. Metadata and material are kept apart on purpose: everything
    # the UI reads goes through :meth:`ssh_keys`, which never returns material.

    def add_ssh_key(self, name: str, material: str) -> dict | None:
        if not looks_like_private_key(material):
            return None
        key_id = _key_id(material)
        with self._lock:
            if key_id not in self._ssh_keys and len(self._ssh_keys) >= MAX_SSH_KEYS:
                return None
            entry = {
                "name": clean_label(name) or f"key-{key_id[:8]}",
                "encrypted": ("ENCRYPTED" in material
                              or ("OPENSSH PRIVATE KEY" in material
                                  and "bcrypt" in material)),
                "at": time.time(),
            }
            if self._store is not None:
                try:
                    if not self._store.put(_KEY_PREFIX + key_id,
                                           material.encode("utf-8")):
                        return None      # drawer full — refuse, do not half-store
                except Exception:
                    return None
            else:
                self._ram_keys[key_id] = material
            if not self._admit("ssh_keys", key_id, entry):
                self._erase(_KEY_PREFIX + key_id)
                return None
            self._ssh_keys[key_id] = entry
            self._save()
            return dict(entry, id=key_id)

    def ssh_keys(self) -> list[dict]:
        """Metadata only — never the key material."""
        with self._lock:
            return [dict(entry, id=key_id, source="uploaded")
                    for key_id, entry in self._ssh_keys.items()]

    def ssh_key_material(self, key_id: str) -> str | None:
        with self._lock:
            if key_id not in self._ssh_keys:
                return None
            if self._store is None:
                return self._ram_keys.get(key_id)
            try:
                blob = self._store.get(_KEY_PREFIX + key_id)
            except Exception:
                return None
            return blob.decode("utf-8", "replace") if blob else None

    def remove_ssh_key(self, key_id: str) -> bool:
        with self._lock:
            if self._ssh_keys.pop(str(key_id), None) is None:
                return False
            self._ram_keys.pop(key_id, None)
            if self._store is not None:
                try:
                    self._store.delete(_KEY_PREFIX + key_id)
                except Exception:
                    pass
            self._save()
            return True

    # -- a credential this node holds for something else -------------------
    #
    # One drawer entry per name, encrypted at rest under the node identity like
    # every other app's state, and deliberately **not** in the ledger blob: the
    # ledger is read by the console on every poll, and a token has no business
    # travelling that path. Nothing reads one of these back over the mesh —
    # what a console is told is that one is configured, and where.

    def write_secret(self, name: str, value: dict | None) -> bool:
        key = _SECRET_PREFIX + str(name)[:32]
        with self._lock:
            if value is None:
                self._ram_secrets.pop(key, None)
                if self._store is not None:
                    try:
                        self._store.delete(key)
                    except Exception:
                        pass
                self._save()
                return True
            try:
                blob = json.dumps(value, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError):
                return False
            if len(blob) > MAX_SECRET_BYTES:
                return False
            if self._store is None:
                self._ram_secrets[key] = blob
            else:
                try:
                    if not self._store.put(key, blob):
                        return False
                except Exception:
                    return False
            self._save()
            return True

    def read_secret(self, name: str) -> dict | None:
        key = _SECRET_PREFIX + str(name)[:32]
        with self._lock:
            if self._store is None:
                blob = self._ram_secrets.get(key)
            else:
                try:
                    blob = self._store.get(key)
                except Exception:
                    blob = None
            if not blob:
                return None
            try:
                value = json.loads(blob.decode("utf-8"))
            except Exception:
                return None
            return value if isinstance(value, dict) else None

    def provisioned(self) -> list[dict]:
        with self._lock:
            return [dict(entry, digest=key)
                    for key, entry in self._provisioned.items()]


def _key_id(material: str) -> str:
    """Content-derived id, so uploading the same key twice is one entry."""
    return hashlib.sha256(material.encode("utf-8", "replace")).hexdigest()[:16]


def looks_like_private_key(material) -> bool:
    """Cheap shape check before anything is stored. Not a parse: OpenSSH reads
    the file itself at connect time and is the real judge."""
    return (isinstance(material, str) and 0 < len(material) <= MAX_SSH_KEY_BYTES
            and "PRIVATE KEY" in material)


def _is_node_hex(value) -> bool:
    if not isinstance(value, str) or len(value) != 40:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def _clean_log_entry(raw) -> dict:
    """A log policy from anywhere — a file, a page, the network. Both fields
    always present and always valid, so no reader has to guess a default."""
    entry = raw if isinstance(raw, dict) else {}
    return {"policy": fleet_logs.clean_policy(entry.get("policy")),
            "megabytes": fleet_logs.clean_megabytes(entry.get("megabytes"))}


def _dumps(document) -> bytes:
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


def _encode(name: str, entry: dict) -> bytes:
    """One row as its drawer entry. A managed node's last report is not in it:
    it changes every few seconds and has an entry of its own."""
    if name == "managed":
        entry = {key: value for key, value in entry.items()
                 if key not in ("status", "last_seen")}
    return _dumps(entry)


def _digest(name: str, entry: dict) -> bytes:
    """What a row has to differ by to be written again. A request repeated with
    nothing new in it is not a reason to: whoever repeats it is a stranger."""
    if name == "pending_in":
        entry = {key: value for key, value in entry.items()
                 if key not in ("proof", "at")}
    return hashlib.sha256(_encode(name, entry)).digest()


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def _nodes(entry: dict) -> list:
    nodes = entry.get("nodes")
    return nodes if isinstance(nodes, list) else []


def _by_age(name: str, table: dict) -> dict:
    """Oldest first, as they were made — the drawer lists them by name. Of
    strangers' requests, only the newest are worth carrying over."""
    rows = sorted(((key, entry) for key, entry in table.items()
                   if isinstance(entry, dict)),
                  key=lambda row: _number(row[1].get("enrolled_at")
                                          or row[1].get("at")))
    return dict(rows[-MAX_PENDING_IN:] if name == "pending_in" else rows)


def _read_document(blob) -> tuple[dict | None, set]:
    """The shared document, and which of its parts are complete.

    Versions before this one cut it at 200 KiB, mid-row, and could not read
    their own file back. Rows before the cut are whole, and operators and
    managed nodes were written first, so they are read one at a time."""
    if not blob:
        return None, set()
    text = bytes(blob).decode("utf-8", "ignore")
    parts = set(_TABLES) | {"log_defaults"}
    try:
        document = json.loads(text)
        return (document, parts) if isinstance(document, dict) else (None, set())
    except (ValueError, RecursionError):
        pass
    decoder = json.JSONDecoder()
    found: dict = {}
    whole: set = set()

    def take(at: int, wanted: str) -> int:
        if text[at] not in wanted:
            raise ValueError
        return at + 1

    try:
        at = take(0, "{")
        while True:
            name, at = decoder.raw_decode(text, at)
            at = take(take(at, ":"), "{")
            rows = found.setdefault(name, {})
            while text[at] != "}":
                key, at = decoder.raw_decode(text, at)
                rows[key], at = decoder.raw_decode(text, take(at, ":"))
                if text[at] != "}":
                    at = take(at, ",")
            whole.add(name)
            at = take(at + 1, ",")
    except (ValueError, IndexError, TypeError, RecursionError):
        pass
    return (found, whole) if found else (None, set())


def _load_map(raw, limit: int) -> dict[str, dict]:
    """Rebuild one table from a persisted document, dropping bad entries
    individually — one corrupt record must not cost the whole ledger."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for key, entry in raw.items():
        if len(out) >= limit or not isinstance(entry, dict):
            continue
        if not isinstance(key, str) or len(key) > 64:
            continue
        cleaned = dict(entry)
        if "caps" in cleaned:
            cleaned["caps"] = clean_caps(cleaned.get("caps"))
        if "label" in cleaned:
            cleaned["label"] = clean_label(cleaned.get("label"))
        out[key] = cleaned
    return out

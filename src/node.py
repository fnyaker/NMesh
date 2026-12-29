import asyncio
import base64
import functools
import hashlib
import heapq
import hmac
import json
import os
import random
import re
import socket
import struct
import threading
import time
from collections import OrderedDict
from .app_auth import AppAuth
from . import logbook
from . import alerts
from .alerts import AlertBook
from .logbook import LogBook
from .trace import Trace
from .node_id import NodeID
from . import faults
from .transports import medium
from . import routed
from .routing import RoutingTable, NodeEntry
from .transports.contract import BaseTransport, LinkBusy
from .packet import Packet
from .seen import SeenSet
from .activity import Activity
from .crypto import CryptoIdentity, SessionKey
from .invite import (InviteManager, WHY_BUSY, WHY_MEMBERSHIP, WHY_TAKEN,
                     WHY_UNKNOWN, REFUSED_UNSAID, compute_response,
                     refusal_text, source_key)
from .cert import Certificate, FINGERPRINT_LEN
from .cert_store import CertStore
from . import revocation
from . import stop_relay
from .revocation import MAX_RECORD as _REVOCATION_MAX
from . import accusation
from .accusation import MAX_RECORD as _ACCUSATION_MAX
from .reputation import (DEFAULT_HALFLIFE, DEFAULT_HOSTILE, DEFAULT_SUSPECT,
                         HOSTILE, OK, SUSPECT, RateGate, Reputation)
from . import behaviour
from . import features
from . import mlo
from .features import MAX_RECORD as _FEATURES_MAX
from .transports.manager import TransportManager
from .metrics import NodeMetrics, Counters, LinkQuality
from .dht import ContentStore
from .ip_utils import (link_source, link_stranded, on_a_network_of,
                       probe_local_ip_addresses, route_addresses,
                       expand_listen_uri, announcement_order,
                       split_host_port, is_global_ip, listen_families, _fmt_host)
from .net_monitor import NetMonitor
from . import own_addresses
from .own_addresses import OwnAddresses, family_of, network_of, plain_ip
from .app_package import (
    build as _app_build, parse_manifest as _app_parse_manifest,
    reassemble as _app_reassemble, chunk_keys as _app_chunk_keys,
    content_key as _content_key, AppPackageError,
    pack_root as _app_pack_root, parse_root as _app_parse_root,
    reassemble_bytes as _app_reassemble_bytes,
    build_release as _app_build_release, parse_release as _app_parse_release,
)
from .app_channel import deployed_id as _app_deployed_id
from .app_dht import frame as _app_dht_frame, read as _app_dht_read, AppDHTError
from .app_catalog import AppCatalog, InstalledApps
from .version import is_newer as _is_newer
from .publisher_key import (KeyStore as PublisherKeyStore,
                            PublisherKeyError,
                            load as _publisher_key_load,
                            publisher_id as _key_id)
from .core_release import (AutoInstallJournal, PROJECT_NAME as _CORE_NAME,
                           ReleaseBook, ReleaseStore,
                           TrustedPublishers, MAX_AUTO_ATTEMPTS,
                           ReleaseError, PUBLISHER_ID_LEN as _RELEASE_ID_LEN,
                           build_package as _core_build_package,
                           build_release as _core_build_release,
                           catalogue_entry as _core_catalogue_entry,
                           descriptor_key as _core_descriptor_key,
                           check_tree as _core_check_tree,
                           open_package as _core_open_package,
                           parse_release as _core_parse_release,
                           publisher_id as _core_publisher_id,
                           read_tree as _core_read_tree,
                           release_id as _core_release_id,
                           version_of as _core_version_of)
from .subscriptions import (Subscriptions, SubscriptionError,
                            subscription_id as _subscription_id)
from . import key_share as _key_share
from .key_share import KeyShareError
from .pkg_dir import (PackageBook, PackageDirError,
                      MAX_RECORD as _MAX_PKG_RECORD,
                      KIND_CORE as _PKG_CORE, KIND_APP as _PKG_APP,
                      build_record as _pkg_build,
                      parse_record as _pkg_parse,
                      entry_key as _pkg_entry_key,
                      encode_records as _pkg_encode,
                      decode_records as _pkg_decode,
                      name_key as _pkg_name_key,
                      node_key as _pkg_node_key,
                      release_key as _pkg_release_key,
                      identity_id as _pkg_identity_id,
                      source_digest as _pkg_source_digest,
                      canonical_name as _pkg_canonical_name)
from .pseudo import canonical as _pseudo_canonical, fold as _pseudo_fold
from .pseudo_dir import (PseudoBook, MAX_CLAIM as _MAX_CLAIM, dir_key as _dir_key,
                         dir_keys as _dir_keys,
                         build_claim as _dir_build_claim,
                         parse_claim as _dir_parse_claim,
                         encode_claims as _dir_encode, decode_claims as _dir_decode,
                         PseudoDirError)
from .uri import _validate_uri, uri_scheme, _MAX_URI_LEN, _MAX_ADDRESSES

# The core's parts live in their own modules now — the message vocabulary
# (``src/mesh/messages.py``), the bounds (``src/mesh/constants.py``), the wire codecs
# (``src/mesh/codecs.py``) and the link object (``src/mesh/peers.py``). They are re-exported
# here on purpose: this module is the node's public surface, and ``DATA``,
# ``_decode_chain`` and ``_Peer`` have always been imported from ``src.node``.
# Moving a definition is not a reason to move the door — see
# ``Docs/Architecture/README.md``. New code should import the module that owns
# the name; this block exists for what already imports it from here.
from . import mesh
from .mesh import codecs as _codecs
from .mesh import constants as _constants
from .mesh import messages as _messages
from .mesh import peers as _peers
from .mesh import traffic as _traffic

# Re-exported by their own ``__all__`` rather than with ``import *``: a star
# import at module level would put these names in ``node.py``'s namespace but
# leave ``dir()`` and any later audit unable to say which module owns them.
for _part in (_messages, _constants, _codecs, _peers):
    for _name in _part.__all__:
        globals()[_name] = getattr(_part, _name)
del _part, _name


def _slept_total() -> float | None:
    """Seconds this machine has spent asleep since it booted, or None where
    there is no clock that keeps counting through a sleep.

    Both clocks are read by name: a test that pins ``time.monotonic`` must not
    look like a machine that slept."""
    try:
        return (time.clock_gettime(time.CLOCK_BOOTTIME)
                - time.clock_gettime(time.CLOCK_MONOTONIC))
    except (AttributeError, OSError):
        return None


# Field names a medium's note may not use: the line's own.
_NOTE_RESERVED = frozenset({"message", "source", "level", "topic", "node", "link"})


def _running_version() -> str:
    """The version this process is running.

    Read through the module rather than captured at import: a test (and an
    operator reading the console after an install) needs "what am I running"
    to be one lookup, not a constant copied at startup."""
    from .version import __version__
    return __version__


def _newest_release_first(left: dict, right: dict) -> int:
    """Order two catalogue entries newest version first, then newest
    signature — the order an unattended install wants to try them in."""
    if _is_newer(left["version"], right["version"]):
        return -1
    if _is_newer(right["version"], left["version"]):
        return 1
    return (right.get("ts") or 0) - (left.get("ts") or 0)

# ---------------------------------------------------------------------------
# MeshNode
# ---------------------------------------------------------------------------

class MeshNode:

    def __init__(self,
                 transport_manager: TransportManager,
                 identity_path: str | None = None,
                 cert_store_path: str | None = None,
                 session_store_path: str | None = None,
                 pseudo_store_path: str | None = None,
                 app_storage_path: str | None = None,
                 app_store_dir: str | None = None,
                 release_dir: str | None = None,
                 pseudo: str | None = None,
                 dht_max_bytes: int | None = None,
                 abuse_suspect: float = DEFAULT_SUSPECT,
                 abuse_hostile: float = DEFAULT_HOSTILE,
                 abuse_halflife: float = DEFAULT_HALFLIFE,
                 gossip_abuse: bool = True,
                 release_quorum: int = 0,
                 release_auto_publish: bool = False,
                 update_check_minutes: int = 5,
                 update_when_active: bool = False,
                 recommend_version: bool = False) -> None:
        if identity_path:
            self._identity = CryptoIdentity.load(identity_path)
            self._identity.save(identity_path)
        else:
            self._identity = CryptoIdentity()
        self._id = NodeID.from_public_key(self._identity.dsa_public_key)
        self._routing = RoutingTable(self._id)
        self._addresses: list[str] = []      # configured listen URIs (may be wildcard)
        self._local_ips: list[str] = []      # cached host addresses (for expansion)
        # Every address of ours that is not an interface's: who told us, and
        # what proves it (`own_addresses.py`).
        self._own = OwnAddresses()
        # Transports on which we have accepted an inbound authenticated
        # connection — passive, zero-cost proof of reachability (relay-capable).
        self._inbound_schemes: set[str] = set()
        # When a listener last accepted anything, and last accepted something
        # from off our networks: {scheme: (any, off)}. What an answer to a
        # reachability probe is held against — see `_reach_witnessed`.
        self._inbound_at: dict[str, tuple[float, float]] = {}
        self._autonat_task: asyncio.Task | None = None
        self._autonat_wakeup = asyncio.Event()
        self._autonat_next: float = 0.0
        self._autonat_rounds: int = 0
        self._autonat_at: float = float("-inf")
        self._autonat_asked: OrderedDict[bytes, float] = OrderedDict()
        # Relayed-invitation state (INVITE_SEEK). All bounded.
        self._rdv: OrderedDict[bytes, tuple] = OrderedDict()      # seeker_id -> (peer, exp)
        self._seek_rate: OrderedDict[bytes, tuple] = OrderedDict()  # _rate_key(peer) -> (count, window)
        self._pending_seeks: OrderedDict[bytes, dict] = OrderedDict()  # seeker_id -> record
        # Rendezvous offers other nodes left with us: h_code -> what a seek for
        # that code needs to become. Bounded, expiring, and only ever written by
        # an authenticated peer about *itself*.
        # Keyed by issuer *and* code, so nobody can replace somebody else's.
        self._offers: OrderedDict[tuple[bytes, bytes], dict] = OrderedDict()
        # (relay id, h_code) -> the answer to an offer of ours, while it is due.
        self._offer_answers: dict[tuple[bytes, bytes], asyncio.Future] = {}
        self._offer_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._carry_rate: OrderedDict[bytes, tuple] = OrderedDict()     # _rate_key(peer) -> (count, window)
        self._relay_peers: dict[bytes, _Peer] = {}   # remote_id -> virtual peer (tunnelled)
        self._lan_discovery = None                    # LanDiscovery answerer (opt-in)
        self._reach_probe_rate: OrderedDict[bytes, tuple] = OrderedDict()  # _rate_key(peer)->(n,win)
        self._reach_dials_active = 0                   # concurrent dial-backs (bounded)
        # (peer id, scheme) -> (expiry, port, asked at): probes we sent and are
        # still willing to believe an answer to. See _note_reach_probe.
        self._reach_pending: OrderedDict[tuple, tuple] = OrderedDict()
        # Listeners that were asked for and did not start: uri -> why.
        self._listen_failures: OrderedDict[str, dict] = OrderedDict()
        self._listen_retry_task: asyncio.Task | None = None
        self._running = False
        self._peers: list[_Peer] = []
        # remote address -> until: see _end_double_accept.
        self._double_accepted: OrderedDict[str, float] = OrderedDict()
        self._invite = InviteManager()
        self._cert_store_path = cert_store_path
        self._cert_store = (CertStore.load(cert_store_path, self._id)
                            if cert_store_path else CertStore(self._id))
        self._cert_store.add(self._identity.self_signed_cert())
        # What this node thinks of the nodes it talks to. A membership says an
        # issuer vouched for an identity once; it says nothing about how that
        # identity behaves afterwards, and an authenticated peer is precisely
        # the adversary the threat model names. See `reputation.py`.
        self._reputation = Reputation(suspect=abuse_suspect,
                                      hostile=abuse_hostile,
                                      halflife=abuse_halflife)
        # Nodes whose accusations count as if we had seen it ourselves. Empty by
        # default and only ever filled by a local decision — the natural entries
        # are the operators this node is enrolled with in Fleet, which is where
        # "I trust this specific node" already lives.
        self._witnesses: set[bytes] = set()
        self._accusations_sent: OrderedDict[bytes, float] = OrderedDict()
        self._abuse_rate: OrderedDict[bytes, tuple] = OrderedDict()
        # Accusations already absorbed, by digest. This is what makes the
        # epidemic terminate — and what stops one record being counted twice,
        # which for a designated witness would otherwise be an unbounded score
        # from a single signature replayed all hour.
        self._abuse_seen: OrderedDict[bytes, None] = OrderedDict()
        self._gossip_abuse = gossip_abuse
        # Endorsed publishers that must independently sign one release before it
        # may install itself. 0 — the default — means that route is closed and
        # only a key pinned for automatic install can replace this node's code.
        self._release_quorum = max(0, int(release_quorum))
        # Publishing our own code unattended. Off unless an operator asked:
        # this signs a release with the identity the node keeps unlocked, and a
        # release is the one payload that replaces somebody else's program.
        self._release_auto_publish = bool(release_auto_publish)
        # How often the node goes looking, and whether it bothers when nobody
        # is here. An announcement still wakes the pass either way: this is the
        # sweep that covers what a missed announcement dropped, and on a phone
        # it is the difference between a battery spent every five minutes and
        # one spent when somebody opens the console.
        self._update_check_seconds = max(0, int(update_check_minutes)) * 60
        self._update_when_active = bool(update_when_active)
        # Whether this node says which release id it runs. A recommendation
        # points at somebody else's bytes and carries no authority — see
        # :mod:`src.pkg_dir`.
        self._recommend_version = bool(recommend_version)
        self._recommended: str = ""
        # The version we last tried to publish, and when. One attempt per
        # version per `_AUTO_PUBLISH_RETRY`: reading and hashing the tree is
        # not free, and a tree that cannot be published will not start being
        # publishable because we asked again a second later.
        self._auto_published: tuple[str, float] | None = None
        # The behavioural rules, run on the keepalive sweep. Holds no per-peer
        # state: the counters live on the links, and a second place for a peer's
        # history would be a second answer.
        self._behaviour = behaviour.BehaviourWatch()
        # (node id, rule) → what to show the operator. Bounded and
        # de-duplicated: a habit change stays visible for as long as the old
        # average survives, and a notice repeated every sweep is one nobody
        # reads.
        self._behaviour_notices: OrderedDict[tuple, dict] = OrderedDict()
        # (issuer, subject) pairs first seen since the last sweep — rule A1's
        # only input, and drained by it. A set, so one subject counts once
        # however many times it is offered.
        self._cert_arrivals: set[tuple[bytes, bytes]] = set()
        self._seen_msgs = SeenSet(_MSG_DEDUP_MAX)
        self._data_queue: asyncio.Queue[tuple[NodeID, bytes]] = asyncio.Queue(
            _MAX_DATA_QUEUE)
        self._e2e_sessions: dict[NodeID, SessionKey] = {}
        self._e2e_pending_kem: dict[NodeID, bytes] = {}
        self._e2e_pending_nonce: dict[NodeID, bytes] = {}
        self._e2e_pending_data: dict[NodeID, list[bytes]] = {}
        self._leaf_last: list[NodeID] = []              # the nearest nodes known at the last cycle
        self._leaf_size = _LEAF_SIZE                    # nearest nodes we insist on a link with
        self._finger_links = _FINGER_LINKS              # links per distance band
        self._link_idle = _LINK_IDLE_SECONDS            # seconds a link nobody needs is kept; 0 = never closed
        self._idle_closed: OrderedDict[NodeID, float] = OrderedDict()   # links we closed for being idle
        self._e2e_attempt: dict[NodeID, float] = {}   # target -> last handshake attempt (monotonic)
        # Responder-side re-key candidates: peer -> (candidate session, expiry).
        # Promoted only by a DATA packet that decrypts under the candidate.
        # Never persisted: a candidate is proof-of-completion awaited *now*;
        # across a restart the peer re-handshakes anyway.
        self._e2e_rekey: dict[NodeID, tuple[SessionKey, float]] = {}
        # (peer, nonce) -> (ML-KEM secret, expiry) for attempts a retry replaced.
        self._e2e_replaced_kem: OrderedDict = OrderedDict()
        self._e2e_retry_task: asyncio.Task | None = None
        # Persisted state is written by one background task, not by whoever
        # happened to change it — see _persist_state.
        self._state_dirty: bool = False
        self._certs_dirty: bool = False
        self._state_task: asyncio.Task | None = None
        # Set by whoever marks something dirty. The writer waits on it instead
        # of on a clock: at rest there is nothing to find, and a tick that
        # exists to find nothing is one the node pays for every two seconds
        # for as long as it runs.
        # Who is doing what, by name. Declared once per loop when it starts;
        # a pass is two attribute writes. Never touched by the packet path.
        self._activity = Activity()
        self._state_wakeup = asyncio.Event()
        # The writer's thread and a join's write the same files.
        self._disk_lock = threading.Lock()
        self._write_failed = False      # the disk refused the last pass
        # Set when data is queued for a peer we have no session with, and when
        # a route appears that a stalled handshake may now travel.
        self._e2e_wakeup = asyncio.Event()
        # Set when a link drops (its addresses are retryable again) or a
        # medium's retry setting changes.
        self._retry_wakeup = asyncio.Event()
        # Set when address steering is switched on: it is off by default, so
        # the loop should wait on the switch rather than on a clock.
        self._steer_wakeup = asyncio.Event()
        # Set when the keepalive sweep names a link that is losing too much to
        # still be a link, so the rescue pass does not wait out its ceiling.
        self._rescue_wakeup = asyncio.Event()
        # Set when a link's probe cadence changes under the keepalive loop —
        # a link authenticated, an accord moved, a peer asked us to slow down.
        # Without it a link that just negotiated a hundred-millisecond cadence
        # would wait out whatever was left of a twenty-second sleep first.
        self._keepalive_wakeup = asyncio.Event()
        # Certificate renewal: the sweep that keeps our own membership alive,
        # and — as an issuer — when we last re-signed for each subject. Keyed by
        # subject rather than by link, so reconnecting buys no fresh allowance.
        self._cert_task: asyncio.Task | None = None
        self._renewals_served: dict[bytes, float] = {}
        # When we last asked our root to sign us directly (`_compact_own_chain`):
        # its answer is taken for `_COMPACT_ANSWER` after that, and never unasked.
        self._compact_asked_at: float | None = None
        self._compact_asked_to: NodeID | None = None
        # Asks made without the chain getting shorter, and when the next one is
        # due: the round goes root first, then down the chain, then backs off.
        self._compact_misses: int = 0
        self._compact_not_before: float = 0.0
        self._pending_connections: dict[NodeID, asyncio.Event] = {}
        # One dial per (node, address) at a time; a second caller waits on the
        # first one's outcome. Each entry lives for one dial, so the table is
        # bounded by how many dials can be in flight at once.
        self._dials_in_flight: dict[tuple[str, str], asyncio.Future] = {}
        self._pending_lookups: dict[NodeID, asyncio.Event] = {}
        self._pending_finds: dict[bytes, asyncio.Future] = {}
        # Nodes whose FOUND_NODE carried `_HINTS_OK`, so we may send them
        # certificate fingerprints. Bounded, least-recently-answered evicted.
        self._cert_hint_peers: "OrderedDict[bytes, bool]" = OrderedDict()
        # What this node caches for the network. Filled entirely by what peers
        # STORE, so it is memory given away — the operator decides how much
        # (`dht_max_mb`), and the default is what a small machine can lose.
        self._dht_store = (ContentStore(max_bytes=dht_max_bytes)
                           if dht_max_bytes else ContentStore())
        self._pending_values: dict[bytes, asyncio.Future] = {}
        # Per-app local secure store ("drawers"). Encryption keys derive from the
        # identity; persistence is opt-in (RAM-only without a path).
        from .app_storage import AppStorage
        self._app_storage = AppStorage(app_storage_path, self._identity)
        # App store: the network catalog (gossiped, in-memory) and the local
        # installed set (persisted). Rate-limit catalog gossip per ingress link.
        self._catalog = AppCatalog()
        installed_path = (os.path.join(app_store_dir, "installed.json")
                          if app_store_dir else None)
        apps_dir = os.path.join(app_store_dir, "apps") if app_store_dir else None
        self._installed = InstalledApps(installed_path, apps_dir)
        self._catalog_rate: OrderedDict[bytes, tuple] = OrderedDict()  # _rate_key(peer)->(n,win)
        # Mesh-native releases: what the network offers (gossiped, in-memory)
        # and whose signature this operator accepts (pinned, persisted). The
        # pins are the only thing that decides what may replace this node's own
        # code, so nothing arriving from the network writes to them.
        self._publishers = TrustedPublishers(
            os.path.join(release_dir, "publishers.json") if release_dir else None)
        # The publisher keys this node can sign *with* — its own, and any it was
        # handed. Beside the pins deliberately: one says whose code we accept,
        # the other whose name we can publish under, and confusing them is the
        # mistake worth making hard to make.
        self._publisher_keys = PublisherKeyStore(
            os.path.join(release_dir, "publisher-keys") if release_dir else None)
        self._releases = ReleaseBook()
        # The packages we hold and can serve, and who else said they hold one.
        self._packages = ReleaseStore(
            os.path.join(release_dir, "packages") if release_dir else None)
        self._release_sources: OrderedDict[str, list] = OrderedDict()
        self._pending_slices: dict[tuple, asyncio.Future] = {}
        self._release_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._release_serve_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._release_task: asyncio.Task | None = None
        self._directory_task: asyncio.Task | None = None
        # Release id → (failures, monotonic time it may be tried again). A
        # failure is tried again later rather than never: most of them are the
        # mesh's, not the release's. `inf` is "not again in this process" — a
        # release installed and waiting for a restart, or one the journal gave
        # up on.
        self._release_tried: OrderedDict[bytes, tuple[int, float]] = OrderedDict()
        self._release_log: list[dict] = []
        # What the tree this node runs hashes to, once per version: the source
        # digest a hold record carries, and the SHA-256 of the package it packs
        # to — which is how a node that never fetched its own release finds out
        # it can serve it anyway. Reading and packing the tree is not free.
        self._own_tree: tuple[str, bytes, str] | None = None
        # An automatic install only takes effect when the node comes back on
        # the tree it wrote, so the loop restarts the node — and the journal is
        # what stops that pair from becoming a loop: it survives the exit the
        # in-memory `_release_tried` cannot.
        self._auto_journal = AutoInstallJournal(
            os.path.join(release_dir, "autoinstall.json") if release_dir else None)
        # The packages this operator watches for a new version, and what they
        # let one install on its own. Local, deliberate, never writable from the
        # network — like the pins beside it. See :mod:`src.subscriptions`.
        self._subscriptions = Subscriptions(
            os.path.join(release_dir, "subscriptions.json") if release_dir else None)
        from . import updater
        for version in self._auto_journal.settle(
                _running_version(),
                on_trial=updater.pending_version() == _running_version()):
            self._note_release(version, "did not take",
                               "installed automatically, but this node came "
                               f"back on {_running_version()}")
        self._release_wake = asyncio.Event()
        self._directory_wake = asyncio.Event()
        self._restart_hook = None
        self._pending_echo: OrderedDict[bytes, tuple[NodeID, asyncio.Future]] = OrderedDict()
        # Echoes we have answered, per identity, per window. The speedtest is
        # the one plane whose purpose is to spend a link, so the side being
        # measured keeps its own ceiling and the side measuring cannot raise it.
        self._speed_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._speed_seen: OrderedDict[bytes, float] = OrderedDict()
        # The same count kept by the side measuring, per target: see
        # _speed_spend.
        self._speed_spent: OrderedDict[bytes, tuple] = OrderedDict()
        # Pseudos: the changeable name beside the unchangeable id. One book
        # holds every claim we have verified — our own included — and answers
        # both "what is this node called?" and "who is called this?".
        self._pseudo_book = PseudoBook()
        self._pseudo = ""
        self._pseudo_claim: bytes | None = None
        self._pending_dir: dict[bytes, asyncio.Future] = {}   # query_id -> future
        self._dir_rate: OrderedDict[bytes, tuple] = OrderedDict()      # _rate_key(peer)->(n,win)
        self._pseudo_rate: OrderedDict[bytes, tuple] = OrderedDict()   # _rate_key(peer)->(n,win)
        # Packages: who publishes what, findable by name and by node. Same
        # shape as the pseudo book above, and for the same reason — a record is
        # signed by the key it names, so a stranger's is safe to hold and
        # re-serve. See :mod:`src.pkg_dir`.
        self._package_book = PackageBook()
        self._package_records: dict[bytes, bytes] = {}   # ours, by entry id
        # Handing a publisher key to somebody else. Three tables, all bounded
        # and all short-lived: an offer waiting for a human here, an offer we
        # made that is holding an unlocked secret until it is answered, and an
        # acceptance whose passphrase we are holding until the grant lands.
        # See :mod:`src.key_share`.
        self._key_offers_in: OrderedDict[bytes, dict] = OrderedDict()
        self._key_offers_out: OrderedDict[bytes, dict] = OrderedDict()
        self._key_accepts: OrderedDict[bytes, dict] = OrderedDict()
        self._key_share_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._pending_pkg: dict[bytes, asyncio.Future] = {}
        self._pkg_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._revoke_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._e2e_rate: OrderedDict[bytes, tuple] = OrderedDict()
        # Oldest window first: an entry keeps its place while it counts.
        self._e2e_sender_rate: OrderedDict[tuple, tuple] = OrderedDict()
        self._detached: set = set()   # fire-and-forget tasks, bounded
        self._closing: set = set()    # …those of them closing a link: never refused
        self._transport_manager = transport_manager
        self._metrics = NodeMetrics()
        # Off until an operator turns it on. Handed to every peer so the two
        # packet funnels (_Peer.send and _Peer._loop) can record without the
        # node having to know anything about tracing.
        self.trace = Trace()
        # What this node *said*, beside what it sent. Off exactly like the
        # trace, bounded in megabytes rather than in lines, and cleared when it
        # stops — a ring of what a node was thinking, left in memory after
        # somebody stopped looking, is a record it has no business holding
        # (`src/logbook.py`).
        self.logs = LogBook()
        # A trace keeps the log on while it runs (`trace.set`); this is the
        # other end of that hold, for a trace that runs out on its own as well
        # as one somebody stopped.
        self.trace.on_stop = lambda: self.logs.release(logbook.TRACE)
        # Keys of the lines written at most once per `_LOG_THROTTLE`, and what
        # was folded into each since (`_log_throttled`).
        self._log_folds: OrderedDict = OrderedDict()
        # What is wrong here, as a human would want it said — a notice board
        # rather than a recording, so it is always on and deliberately poorer
        # than the ring beside it (`src/alerts.py`). An operator must be able to
        # learn that this node has a problem without having had the foresight
        # to start a log first.
        self.alerts = AlertBook()
        # Every failure a guard swallows lands in the ring as well as on
        # stderr. Those are the ones with no other reader at all
        # (`src/faults.py`), which makes them the lines an operator turning a
        # log on is most often looking for.
        faults.watch(self._note_fault)
        # Opt-in E2E session persistence (encrypted at rest). Off by default:
        # keys stay in RAM only. When enabled, resume prior sessions on start.
        self._session_store = None
        if session_store_path:
            from .session_store import SessionStore
            self._session_store = SessionStore(session_store_path, self._identity)
            restored = self._session_store.load()
            self._e2e_sessions.update(restored.e2e_sessions)
            self._e2e_pending_kem.update(restored.pending_kem)
            self._e2e_pending_nonce.update(restored.pending_nonce)
            self._e2e_pending_data.update(restored.pending_data)
            # Restore known peers so links can be rebuilt on demand after a
            # restart — re-authenticated via the persisted cert store, so no
            # re-invitation is needed.
            self._routing.import_entries(restored.routing)
        # Names, kept apart from the session blob (see PseudoStore). Restored
        # before anything can rename this node, so `set_pseudo` below sees the
        # timestamp of the claim we published last time and moves past it.
        self._pseudo_store = None
        self._pseudo_dirty = False
        self._on_change = None        # see set_change_listener
        if pseudo_store_path:
            from .session_store import PseudoStore
            self._pseudo_store = PseudoStore(pseudo_store_path, self._identity)
            self._restore_pseudos(self._pseudo_store.load())
        transport_manager.on_new_connection = self._on_new_transport
        transport_manager.on_settings_changed = self._wake_address_retry
        # UDP hole-punching state
        self._udp_server: 'UDPServer | None' = None
        self._udp_listen_uri: str | None = None
        self._punch_pending: dict[NodeID, _PunchState] = {}
        self._punch_stats = {"attempted": 0, "completed": 0,
                             "failed": 0, "keepalives": 0}
        self._punch_enabled: bool = True   # hole punching on by default
        # Continuous mode: keep the UDP listener's NAT mapping open so the node
        # stays reachable (and can relay for others) even behind NAT. Opt-in.
        self._punch_keepalive: bool = False
        self._punch_keepalive_task: asyncio.Task | None = None
        # Periodic PING that keeps idle authenticated links from timing out.
        self._keepalive_task: asyncio.Task | None = None
        self._neighbor_task: asyncio.Task | None = None
        self._neighbor_wakeup = asyncio.Event()
        # Consecutive maintenance cycles that discovered nothing. Drives the
        # backoff, and tells the keepalive loop to stop nudging a search that
        # has nothing left to find.
        self._neighbor_idle_cycles = 0
        self._neighbor_retry: OrderedDict[NodeID, tuple[int, float]] = OrderedDict()
        # Candidate neighbours spotted in transit (node_id -> observation time).
        self._neighbor_watch: OrderedDict[NodeID, float] = OrderedDict()
        # Nodes whose established link died under us, and what we owe them:
        # node_id -> (attempts, next_try, give_up_at). Bounded and LRU — a
        # partition that costs us every link must not cost us memory too.
        self._reconnect: OrderedDict[NodeID, tuple[int, float, float]] = OrderedDict()
        self._reconnect_task: asyncio.Task | None = None
        self._reconnect_wakeup = asyncio.Event()
        # The dials that book has open, one per node.
        self._reconnect_dials: dict[NodeID, asyncio.Task] = {}
        # When this machine last changed network; ``None`` if it never did.
        self._moved_at: float | None = None
        # The next write learnt addresses may ask for, and the timer that asks.
        self._address_save_at = 0.0
        self._address_save_timer: asyncio.TimerHandle | None = None
        # The identities lost recently, and when. Not a second copy of the book
        # above: that one answers "what do we owe this node", this one answers
        # the question no single loss can — "did several go at once", which is
        # evidence about our own addressing rather than about any of them.
        self._recent_losses: OrderedDict[NodeID, float] = OrderedDict()
        # When the last burst was *acted on*, or ``None`` if none ever was.
        # ``None`` and not ``0.0``: the cooldown below is measured against
        # ``time.monotonic()``, whose zero is the machine's boot, so a 0.0
        # sentinel is not "never" — it is "a burst at boot", which suppresses
        # the first real one for the first `_LOSS_BURST_COOLDOWN` seconds of
        # uptime. A node started on a freshly booted machine therefore missed
        # the one thing this mechanism exists to catch.
        self._last_loss_burst: float | None = None
        # The time this machine had spent asleep when last looked at
        # (`_check_slept`).
        self._slept_mark: float | None = _slept_total()
        # Source node id -> (authenticated local first hop it reached us over,
        # observation time). Learned from inbound traffic only, so it records a
        # path that provably carried a packet; no remote relay identities are
        # inferred from this local observation.
        self._route_hints: OrderedDict[NodeID, tuple[NodeID, float]] = OrderedDict()
        # replay key -> (identities the packet arrived from, identities it left to)
        self._fwd_book: OrderedDict[int, tuple[list[bytes], list[bytes]]] = OrderedDict()
        # …and what that guess is being replaced by: first hops we have
        # actually probed end to end. See `routed.py`.
        self._paths = routed.PathBook()
        self._path_task: asyncio.Task | None = None
        self._path_wakeup = asyncio.Event()
        # node hex -> {uri: {outcome, detail, at, ms}} — what each address did
        # last time it was dialled. Bounded on both axes.
        self._dial_log: OrderedDict[str, OrderedDict] = OrderedDict()
        # reason -> {count, at, peer}: why handshakes were refused. Reject by
        # default is the rule, and it stays the rule — but a node that refuses
        # in silence leaves its operator with a mesh that will not connect and
        # nothing anywhere saying which test failed. Keyed by our own words, so
        # a peer cannot grow it.
        self._handshake_refusals: OrderedDict[str, dict] = OrderedDict()
        self._retry_task: asyncio.Task | None = None
        self._steer_task: asyncio.Task | None = None
        # Moving a link to a lower-latency address is off unless someone asks
        # for it: it is a trade (a dial and a handshake against a few
        # milliseconds), and only the operator knows whether it is worth it.
        self._dynamic_address: bool = False
        # -- multi-link operation (see mlo.py) ------------------------------
        # Which media may be bundled is the transport's own `mlo` setting; what
        # lives here is everything that is not the medium's business.
        self._mlo_always: bool = False
        self._mlo_settings = mlo.MLOSettings()
        # identity -> Bundle. One per node we hold links to, bounded by the
        # link ceiling and dropped with the last link to that identity.
        self._bundles: OrderedDict[NodeID, mlo.Bundle] = OrderedDict()
        # What apps said their traffic to a node needs (`set_traffic_profile`).
        self._traffic = _traffic.TrafficProfiles()
        # Routed identity -> (the first hop it is reached through, since when).
        # See `_route_lead`.
        self._route_hold: float = _ROUTE_HOLD_DEFAULT
        self._route_leads: OrderedDict[NodeID, tuple[NodeID, float]] = OrderedDict()
        # Identities one link short of a bundle, and how the last ask for that
        # second link went. Filled by `_update_bundles` (which is the one place
        # that decides who could be bundled), spent by `_mlo_dial_loop`.
        self._mlo_short: OrderedDict[NodeID, None] = OrderedDict()
        self._mlo_dial_log: OrderedDict[NodeID, tuple] = OrderedDict()
        self._mlo_dial_task: asyncio.Task | None = None
        self._mlo_dial_wakeup = asyncio.Event()
        # source -> when it last said somebody was here, and source -> a probe
        # that answers whether it is open right now. MLO is a trade — a probe
        # ten times a second against latency and throughput — and it is only
        # worth making while the node is actually being used.
        self._awake_since: OrderedDict[str, float] = OrderedDict()
        self._awake_holds: OrderedDict[str, object] = OrderedDict()
        # What this node offers when two of them negotiate their cadences: a
        # range per mode, four numbers (`mlo.Bounds`).
        self._ka_bounds = mlo.Bounds()
        # What the operator set; `_ka_bounds` is what is offered, which may have
        # a higher fast floor while many links probe fast (`_rebalance_probe_floor`).
        self._ka_configured = mlo.Bounds()
        # Cadence requests, metered per link like every other plane that costs
        # the receiver something.
        self._ka_request_rate: OrderedDict[bytes, tuple] = OrderedDict()
        # node hex -> {uri: measured at} — so a candidate that turned out no
        # better is not measured again on the next pass.
        self._steer_seen: OrderedDict[str, OrderedDict] = OrderedDict()
        # Identities whose only usable link is losing too much to be one, and
        # how the last rescue of each went. Filled by the keepalive sweep —
        # which is the one place a link's probe history is judged — and spent
        # by `_rescue_loop`.
        self._rescue: OrderedDict[NodeID, None] = OrderedDict()
        self._rescue_log: OrderedDict[NodeID, tuple] = OrderedDict()
        self._rescue_task: asyncio.Task | None = None
        self._transport_balance: int = _BALANCE_DEFAULT
        # Background route acquisitions started from a receive loop (bounded).
        self._deferred_routes: set = set()
        self._query_rate: OrderedDict[bytes, tuple] = OrderedDict()  # _rate_key(peer)->(n,win)
        self._store_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._punch_req_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._punch_relay_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._punch_dgram_total: tuple = (0, 0.0)
        # Raw UDP punch datagrams, keyed by source address: they arrive with no
        # link, no session and no handshake, so there is no peer to key on.
        self._punch_dgram_rate: OrderedDict[bytes, tuple] = OrderedDict()
        self._last_announced: tuple[str, ...] | None = None
        # `advertised_uris` memoised on the three lists it derives from. See
        # there for why the key is the whole of the input and not a flag.
        self._advertised_key: tuple | None = None
        self._advertised: list[str] = []
        self._announced: dict = {}
        self._announce_tasks: set = set()
        self._observed_udp_addr: tuple[str, int] | None = None  # from keepalive STUN
        # STUN transaction id -> (server ip, expiry). Requests we sent and are
        # still willing to believe an answer to. See _note_stun_request.
        self._stun_pending: OrderedDict[bytes, tuple] = OrderedDict()
        # Manual hole-punch targets → {"sent": int, "started": float, "task": Task}
        self._manual_holes: OrderedDict[tuple[str, int], dict] = OrderedDict()
        self._stun_enabled: bool = False
        # Per-target cooldown for relayed→direct path upgrade attempts
        self._upgrade_last: OrderedDict[NodeID, float] = OrderedDict()
        # Stop-relay (`stop_relay.py`). As a relay: (blocked src, destination)
        # -> the rule a destination signed. As a destination: (blocked src,
        # the node that delivered it) -> when we asked. Both bounded.
        self._stop_rules: OrderedDict[tuple[bytes, bytes], dict] = OrderedDict()
        self._stops_asked: OrderedDict[tuple[bytes, bytes], dict] = OrderedDict()
        self._stop_rate: OrderedDict[bytes, tuple] = OrderedDict()
        # Invite-block join state (driven from the console)
        self._join_task: asyncio.Task | None = None
        self._join_status: dict | None = None
        self._join_try_timeout: float = _JOIN_TRY_TIMEOUT
        self._relay_join_timeout: float = _RELAY_JOIN_TIMEOUT
        # Keeps local/public addressing fresh (created on start(), needs a loop)
        self._net_monitor: NetMonitor | None = None
        if pseudo:
            # Raises on a name that cannot be one, rather than quietly running
            # unnamed: the configuration layer validates first (see
            # ``config.SETTINGS``), so reaching here with a bad one is a caller
            # bug and deserves to be visible.
            self.set_pseudo(pseudo)

    @property
    def id(self) -> NodeID:
        return self._id

    @property
    def session(self) -> SessionKey | None:
        return next((p.session for p in self._peers if p.session is not None), None)

    def generate_invite(self, ttl_seconds: float | None = None) -> str:
        """Issue an invitation code. ``ttl_seconds`` widens the window (bounded
        by `_INVITE_MAX_TTL`) for invitations that are not typed by hand —
        typically the one left on a machine being provisioned, which will not
        use it until the install is done.

        Raises ``ValueError`` when this node has no network to invite into."""
        self._require_membership()
        return self._invite.generate_code(ttl_seconds)

    def _membership_expired(self) -> bool:
        """Were we admitted to a network, and are we not any more?

        Whoever we invited then would be signed into a chain that ends at us:
        their join succeeds and every other member refuses them. A node that
        never joined anything is a different case — it is founding a network."""
        return self.trust_status()["standing"] == "expired"

    def _require_membership(self) -> None:
        if self._membership_expired():
            raise ValueError(
                "this node's own membership has expired, so whoever it invited "
                "would be refused by everybody else — it has to rejoin its "
                "network first")

    async def start(self, addresses: list[str]) -> None:
        self._running = True
        for uri in addresses:
            try:
                await self._transport_manager.listen(uri)
                self._addresses.append(uri)
            except Exception as exc:        # noqa: BLE001 — a node still runs
                if uri not in self._transport_manager.listening_uris():
                    self._note_listen_failure(uri, exc)
        self._local_ips = await probe_local_ip_addresses()
        # Background monitor: re-verifies local/public IPs on triggers
        # (interface change, suspend/resume, peer events) and periodically.
        if self._net_monitor is None:
            self._net_monitor = NetMonitor(
                probe_local_ips=probe_local_ip_addresses,
                probe_route=self._watch_route,
                probe_public_ip=self.discover_public_ip,
                probe_stun=self._probe_stun_if_udp,
                on_change=self._on_network_change,
            )
            self._net_monitor.start()
        self._ensure_link_keepalive()
        self._ensure_e2e_retry()
        self._ensure_neighbor_maintenance()
        self._ensure_reconnect()
        self._ensure_address_retry()
        self._ensure_address_steering()
        self._ensure_link_rescue()
        self._ensure_path_probe()
        self._ensure_autonat()
        self._ensure_mlo_dial()
        self._ensure_release_watch()
        self._ensure_directory_publish()
        self._ensure_cert_renewal()
        self._announce_own_pseudo()   # peers that were already up learn our name

    def _on_network_change(self, status: dict, changes: dict) -> None:
        """Applied when the monitor sees our addressing move.

        What was proved falls with the address it was proved about, and with
        nothing else. A bridge coming up, a monitor that found the internet
        again or a STUN answer from another port changes none of it, and
        clearing the proof for any of them left the node naming its LAN address
        in the invitations it made meanwhile."""
        self._note_network_move(changes)
        if "local_ips" in changes:
            before = self._local_ips
            self._local_ips = list(status["local_ips"])
            self._own.interfaces_changed(before, self._local_ips)
        if "public_ip" in changes and changes["public_ip"][1]:
            self._own.learn(changes["public_ip"][1], own_addresses.HTTP)
        self._announce_addresses_soon("network-change")
        if self._autonat_due():
            self._ask_autonat_soon()
        self._note_change("reach")

    def _poke_net(self, reason: str, *, urgent: bool = False) -> None:
        """Ask the monitor to re-check our addressing.

        ``urgent`` says the ordinary rate limit is the wrong answer here: it is
        for pokes that merely *might* mean something moved (a peer connected,
        an observed address arrived), and one of the callers below has real
        evidence that something did. It does not remove a bound, it swaps one
        for a shorter one the monitor owns (see `net_monitor.py`)."""
        if self._net_monitor is not None:
            self._net_monitor.poke(reason, urgent=urgent)

    async def _probe_stun_if_udp(self) -> tuple[str, int] | None:
        """STUN only makes sense (and is only worth the observable traffic)
        when a UDP listener is up for hole punching."""
        if self._udp_server is None:
            return None
        found = await self.discover_public_udp_addr()
        if found is not None:
            self._own.learn(found[0], own_addresses.STUN)
        return found

    async def add_listen(self, uri: str) -> None:
        """Start listening on another address at runtime (e.g. add a port)."""
        await self._transport_manager.listen(uri)
        self._forget_listen_failure(uri)
        if uri not in self._addresses:
            self._addresses.append(uri)
        self._running = True
        self._local_ips = await probe_local_ip_addresses()
        self._poke_net("listener-added")
        await self._announce_addresses("listener-added")

    async def remove_listen(self, uri: str) -> bool:
        """Stop listening on an address at runtime."""
        ok = await self._transport_manager.stop_listen(uri)
        # One that never started is not wanted any more either.
        ok = self._forget_listen_failure(uri) or ok
        if uri in self._addresses:
            self._addresses.remove(uri)
        self._own.keep_only(self._proof_targets())
        if ok:
            await self._announce_addresses("listener-removed")
        return ok

    async def start_udp(self, port: int, host: str = "0.0.0.0", *,
                        keep_trying: bool = False) -> None:
        """Start a UDP listener for hole-punching and direct UDP links.

        Raises when the port cannot be had, and nothing is kept of the attempt:
        the next call starts afresh. ``keep_trying`` is for a listener the
        configuration asks for — the failure is recorded where an operator
        looks and the node goes on trying (`_note_listen_failure`)."""
        from .transports.udp import UDPServer
        uri = f"udp://[{host}]:{port}" if ":" in host else f"udp://{host}:{port}"
        if self._udp_server is not None:
            return  # already listening
        server = UDPServer()
        server.on_new_connection = self._on_new_transport
        server.on_raw_datagram = self.handle_udp_datagram
        try:
            await server.listen(uri.split("://", 1)[1])
        except Exception as exc:
            if keep_trying:
                self._note_listen_failure(uri, exc)
            raise
        if self._udp_server is not None:    # somebody else's attempt won
            await server.close()
            return
        self._udp_server = server
        self._forget_listen_failure(uri)
        self._udp_listen_uri = uri
        if uri not in self._addresses:
            self._addresses.append(uri)
        self._poke_net("udp-listener-added")
        # Resume continuous keepalive if it was requested while UDP was down.
        if self._punch_keepalive:
            self._start_punch_keepalive()

    async def stop_udp(self) -> None:
        """Stop the UDP listener."""
        await self._stop_punch_keepalive()
        self._cancel_manual_holes()
        self._observed_udp_addr = None
        for uri in [u for u in self._listen_failures if uri_scheme(u) == "udp"]:
            self._forget_listen_failure(uri)
        if self._udp_server is None:
            return
        await self._udp_server.close()
        self._udp_server = None
        if self._udp_listen_uri and self._udp_listen_uri in self._addresses:
            self._addresses.remove(self._udp_listen_uri)
        self._udp_listen_uri = None
        self._own.keep_only(self._proof_targets())

    # -- listeners that would not start -------------------------------------

    def listening_uris(self) -> list[str]:
        """What this node really listens on — asked of the listeners."""
        return (self._transport_manager.listening_uris()
                + ([self._udp_listen_uri] if self._udp_listen_uri else []))

    def listen_failures(self) -> list[dict]:
        """The listeners that were asked for and are not up, each with why."""
        now = time.monotonic()
        return [{"uri": uri, "reason": row["reason"], "retrying": row["retry"],
                 "age": now - row["at"]}
                for uri, row in self._listen_failures.items()]

    def _note_listen_failure(self, uri: str, exc: BaseException) -> None:
        """A listener that is not there is said out loud, once, and tried again.

        Starting without it is right — a node with no open port still dials out,
        relays and answers its console — and starting without saying so is not:
        nobody can reach the machine and nothing on it says why."""
        reason = (os.strerror(exc.errno) if isinstance(exc, OSError) and exc.errno
                  else str(exc) or type(exc).__name__)[:120]
        known = self._listen_failures.pop(uri, None)
        while len(self._listen_failures) >= _LISTEN_FAILURES_MAX:
            self._listen_failures.popitem(last=False)
        self._listen_failures[uri] = {
            "reason": reason, "retry": isinstance(exc, OSError),
            "at": known["at"] if known is not None else time.monotonic()}
        if known is None or known["reason"] != reason:
            self.alert(f"listen:{uri}", f"not listening on {uri}",
                       level=alerts.ERROR, source="network", detail=reason)
            self.log("a listener did not start", source="network",
                     level=logbook.ERROR, topic="listen", address=uri[:96],
                     detail=reason)
            self._note_change("reach")
        if (self._listen_failures[uri]["retry"]
                and (self._listen_retry_task is None
                     or self._listen_retry_task.done())):
            self._listen_retry_task = asyncio.create_task(self._listen_retry_loop())

    def _forget_listen_failure(self, uri: str) -> bool:
        """It is up, or nobody wants it any more: no problem left to show."""
        if self._listen_failures.pop(uri, None) is None:
            return False
        self.alerts.drop(f"listen:{uri}")
        return True

    async def _listen_retry_loop(self) -> None:
        """Try the missing listeners again until none is left, then end."""
        job = self._activity.register(
            "listen-retry", "tries a listener again whose port was taken",
            "a listener did not start")
        delay = _LISTEN_RETRY_MIN
        while self._running and any(
                row["retry"] for row in self._listen_failures.values()):
            await asyncio.sleep(delay)
            delay = min(_LISTEN_RETRY_MAX, delay * 2)
            job.ran()
            await self.retry_listeners()

    async def retry_listeners(self) -> int:
        """One attempt at every listener that is missing. Returns how many came
        up. Never raises: each one that fails again keeps its reason."""
        came_up = 0
        for uri, row in list(self._listen_failures.items()):
            if not row["retry"] or uri not in self._listen_failures:
                continue
            try:
                if uri_scheme(uri) == "udp":
                    host, port = split_host_port(uri[len("udp://"):])
                    await self.start_udp(int(port), host, keep_trying=True)
                else:
                    await self.add_listen(uri)
                came_up += 1
            except Exception as exc:                    # noqa: BLE001
                if uri in self._listen_failures:
                    self._note_listen_failure(uri, exc)
        return came_up

    # -- continuous hole-punch keepalive ------------------------------------

    def console_set_punch_keepalive(self, enabled: bool) -> bool:
        """Continuous mode: keep the UDP NAT mapping open so this node stays
        reachable behind NAT and can act as a relay. Requires a UDP listener
        and hole punching enabled to actually emit traffic."""
        self._punch_keepalive = bool(enabled)
        if self._punch_keepalive:
            self._start_punch_keepalive()
        else:
            asyncio.ensure_future(self._stop_punch_keepalive())
        return self._punch_keepalive

    def _start_punch_keepalive(self) -> None:
        if (self._punch_keepalive_task is None
                or self._punch_keepalive_task.done()):
            self._punch_keepalive_task = asyncio.create_task(
                self._punch_keepalive_loop())

    async def _stop_punch_keepalive(self) -> None:
        task = self._punch_keepalive_task
        self._punch_keepalive_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _punch_keepalive_loop(self) -> None:
        """Refresh the listener's NAT mapping on a timer while continuous mode
        is on. Never raises out — a broken probe must not kill the loop."""
        job = self._activity.register(
            "punch-keepalive",
            "refreshes the NAT mapping on the UDP listener so a punched path stays open",
            "a 20 s timer")
        while self._punch_keepalive and self._running:
            try:
                await self._send_nat_keepalive()
            except Exception:
                pass
            job.ran()
            await asyncio.sleep(_PUNCH_KEEPALIVE_INTERVAL)

    async def _send_nat_keepalive(self) -> None:
        """Send a STUN Binding Request from the *listener* socket. The outbound
        packet keeps the NAT mapping alive; the response (dispatched back to
        handle_udp_datagram) tells us the listener's public reflexive address.

        Uses the listener socket itself — not a fresh socket like the net
        monitor — because only that socket's mapping is the one peers reach."""
        if not self._punch_enabled or self._udp_server is None:
            return
        from .stun import _build_binding_request, DEFAULT_STUN_SERVERS
        from .ip_utils import bounded_getaddrinfo
        for host, port in DEFAULT_STUN_SERVERS:
            try:
                # Not `loop.getaddrinfo`: that runs on asyncio's default
                # executor, which is *joined* at shutdown, so a lookup that
                # hangs on a restricted network wedges interpreter exit
                # (gotchas §2). This was the one call site in the tree still
                # doing it.
                infos = await bounded_getaddrinfo(
                    host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
            except (OSError, socket.gaierror, asyncio.TimeoutError):
                continue
            if not infos:
                continue
            request = _build_binding_request()
            if not self._udp_server.send_raw(request, infos[0][4]):
                continue
            self._punch_stats["keepalives"] += 1
            # Remember what we asked, and who we asked. Without this the
            # response check compares the datagram's transaction id against
            # itself, so any datagram carrying the STUN magic cookie set our
            # believed public address — which we then advertise to the mesh.
            self._note_stun_request(request[8:20], infos[0][4][0])
            return  # one server is enough per interval

    def _note_stun_request(self, txn_id: bytes, server_ip: str) -> None:
        now = time.monotonic()
        for key in [k for k, (_, exp) in self._stun_pending.items() if exp <= now]:
            del self._stun_pending[key]
        while len(self._stun_pending) >= _STUN_PENDING_MAX:
            self._stun_pending.popitem(last=False)
        self._stun_pending[bytes(txn_id)] = (server_ip, now + _STUN_PENDING_TTL)

    def udp_port(self) -> int | None:
        """The port our UDP server is listening on, if any."""
        if self._udp_server is None:
            return None
        bound = self._udp_server.bound_endpoint()
        return bound[1] if bound is not None else None

    async def discover_public_udp_addr(self) -> tuple[str, int] | None:
        """Use STUN to discover our public UDP reflexive address (fallback)."""
        from .stun import discover_public_addr
        return await discover_public_addr()

    async def discover_public_ip(self) -> str | None:
        """Discover our public IP address via HTTP services (ip.me, etc.).

        The probe is blocking stdlib socket I/O (DNS + TLS connect), so it runs
        in a *daemon* thread we abandon on timeout — never blocking the event
        loop, and never joined at shutdown. A restricted network (CI, air-gapped)
        where DNS or egress hangs would otherwise either freeze the loop or wedge
        interpreter shutdown on the executor join — the real cause of a node
        (or test run) that appears to hang forever. run_in_executor is unsafe
        here precisely because asyncio joins the default executor on shutdown.
        On success the address is remembered as ours (`own_addresses`); it is
        announced on a transport once something proves it reaches us there.
        """
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()

        def _worker() -> None:
            try:
                result = self._blocking_public_ip_probe()
            except Exception:
                result = None
            if not loop.is_closed():
                loop.call_soon_threadsafe(
                    lambda: fut.done() or fut.set_result(result))

        threading.Thread(target=_worker, name="nmesh-pubip", daemon=True).start()
        try:
            ip = await asyncio.wait_for(fut, timeout=_PUBLIC_IP_TIMEOUT)
        except (asyncio.TimeoutError, Exception):
            return None
        if ip and _is_ip_address(ip):
            self._own.learn(ip, own_addresses.HTTP)
            return ip
        return None

    def _blocking_public_ip_probe(self) -> str | None:
        """Synchronous public-IP probe — always called inside an executor.

        Each service gets a per-socket timeout AND we cap the DNS lookup, so a
        single stuck host can't consume the whole overall budget."""
        # Imported here, not at module scope: `ssl` costs about five
        # milliseconds to import and this is the only line in the file that
        # touches it — a probe that runs at most once a network change, in an
        # executor. Every node paid that on the way up.
        import http.client
        import ssl
        services = [
            ("ip.me", "/"),
            ("ifconfig.me", "/"),
            ("icanhazip.com", "/"),
        ]
        for host, path in services:
            try:
                # Force IPv4: resolve A record only, connect on AF_INET
                infos = socket.getaddrinfo(
                    host, 443, socket.AF_INET, socket.SOCK_STREAM)
                if not infos:
                    continue
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(3)
                ctx = ssl.create_default_context()
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                sock = ctx.wrap_socket(sock, server_hostname=host)
                sock.connect(infos[0][4])
                conn = http.client.HTTPSConnection(host, timeout=3)
                conn.sock = sock
                try:
                    conn.request("GET", path, headers={"User-Agent": "curl/8"})
                    resp = conn.getresponse()
                    ip = resp.read().decode("ascii").strip()
                finally:
                    conn.close()
                if _is_ip_address(ip):
                    return ip
            except Exception:
                continue
        return None

    async def request_hole_punch(self, relay_peer: '_Peer',
                                  target: NodeID) -> None:
        """Request a relay to coordinate a UDP hole punch to *target*.

        Sends PUNCH_REQUEST to the relay peer (over the existing TCP link).
        The relay will respond with PUNCH_RELAY to both us and the target,
        after which both sides send UDP probes simultaneously.
        """
        if not self._punch_enabled:
            return
        if relay_peer.authenticated_id is None or relay_peer.session is None:
            return
        if len(self._punch_pending) >= _PUNCH_MAX_PENDING:
            return
        udp_port = self.udp_port()
        if udp_port is None:
            return  # no UDP listener — can't punch
        payload = _encode_punch_request(target.raw, udp_port)
        pkt = Packet.create(PUNCH_REQUEST, self._id.raw,
                            relay_peer.authenticated_id.raw, payload)
        await relay_peer.send(pkt)

    def _is_own_address(self, uri: str) -> bool:
        """Is this one of the addresses we answer on?

        Comparing the strings is comparing the same thing rather than two
        spellings of it: a URI travels the mesh verbatim, as some node's own
        `advertised_uris()` entry relayed onwards, so what we would dial is
        exactly what we would have published."""
        return uri in self.advertised_uris()

    def set_public_addresses(self, text: str) -> list[str]:
        """What the operator says our public addresses are (`public_address`).

        Announced as they are given: this is the one source that needs no proof,
        because the person who wrote it answers for it. It is still never called
        confirmed until somebody has dialled it."""
        entries = own_addresses.parse_configured(text)
        self._own.configure(entries)
        self._announce_addresses_soon("public-address-configured")
        self._note_change("reach")
        return [host if port is None else f"{_fmt_host(host)}:{port}"
                for host, port in entries]

    def advertised_uris(self) -> list[str]:
        """Concrete, connectable URIs a peer can reach us at — each configured
        listen URI expanded over the host's addresses, and over a discovered
        external address **only while a live proof covers that address on that
        port**: somebody off our networks dialled it and we answered
        (`own_addresses`). Wildcards become one URI per address of the families
        they listen on.

        That condition is the whole of the fix described at `_AUTONAT_FIRST`: a
        public IP paired with our own listener port is a claim about somebody
        else's NAT, and two nodes behind one public IP used to make the same
        claim and then tear each other's entry down over it. A local address
        needs no such proof — it is an address of an interface on this machine,
        and a peer that cannot reach it simply fails to.

        An operator who knows their forwarding works says so: with the
        ``public_address`` setting, or with a **concrete** listen URI, which is
        returned unchanged.

        Cached on exactly what it is derived from, and on nothing else. This is
        a pure function of three things, and it was being recomputed on every
        probe, every `FIND_NODE` answer and every announce — 15 µs of regex and
        per-character work to produce the same five strings, ten times a second
        per bundled link. Comparing the three inputs costs a fraction of that
        and cannot go stale: there is no fourth thing to forget to invalidate,
        which is the failure mode a cache normally buys.

        The copy on the way out is not an oversight. Callers have always been
        handed a list of their own, and handing back the cached one would make
        this a shared mutable — a bug that would surface as addresses appearing
        or vanishing somewhere entirely unrelated."""
        key = (tuple(self._addresses), tuple(self._local_ips),
               self._own.revision)
        if key != self._advertised_key:
            out: list[str] = []
            seen: set[str] = set()
            for uri in self._addresses:
                scheme, port = self._scheme_and_port(uri)
                proved = (self._own.proved_external(scheme, port)
                          if port is not None else ())
                configured = (self._own.configured_uris(scheme, port)
                              if port is not None else [])
                for u in expand_listen_uri(uri, self._local_ips, proved) + configured:
                    if u not in seen:
                        seen.add(u)
                        out.append(u)
            self._advertised_key, self._advertised = key, out
        return list(self._advertised)

    def announced_uris(self, limit: int = _MAX_ADDRESSES) -> list[str]:
        """What a bounded announcement of our addresses carries: `advertised_uris`
        cut to ``limit`` by `announcement_order`, so every medium keeps a share."""
        advertised = self.advertised_uris()
        key = (self._advertised_key, limit)
        if self._announced.get("key") != key:
            self._announced = {"key": key,
                               "uris": announcement_order(advertised, limit)}
        return list(self._announced["uris"])

    async def join(self, address: str, code: str,
                   expected: NodeID | None = None) -> '_Peer':
        """Open a link and present ``code`` on it. ``expected`` is the inviter
        the invitation names, when it names one: an answer from any other node
        is then refused before a certificate or a root is taken from it."""
        transport = await self._connect_for_join(address)
        peer = self._new_peer(transport, is_client_side=True)
        peer.remote_addr = address
        peer.join_code = code
        peer.expected_id = expected
        self._peers.append(peer)
        self._running = True
        self._ensure_link_keepalive()
        self._ensure_e2e_retry()
        # A node that joined over one link is the node that most needs it back.
        self._ensure_reconnect()
        await peer.start(self._handle_packet)
        return peer

    async def console_join(self, address: str, code: str,
                           timeout: float | None = None,
                           expected: NodeID | None = None) -> dict:
        """Join through one address, and say what actually happened.

        `join` opens the link and returns; the handshake it starts finishes, or
        fails, some time afterwards. The console reported that return as success
        — so a node refused for every reason there is (a code already spent, an
        address that answers as somebody else, a far end that never replied) was
        told "Joined", and then sat there with nothing connected and nothing to
        read. Every one of those looks like a broken network to the person
        holding the ticket.

        So: wait for the session, bounded, and when it does not come name which
        way it failed. The link is torn down unless it authenticated — a
        half-open join is not a link, it is a leak, and it is exactly what the
        node would go on to count under "connected"."""
        allowed = timeout or self._join_try_timeout
        before = {row["reason"]: row["count"] for row in self.handshake_refusals()}
        try:
            # Opening the link is bounded on its own: a medium's own connect
            # timeout may be longer than anybody waiting on this answer.
            peer = await asyncio.wait_for(self.join(address, code, expected),
                                          allowed)
        except Exception as exc:
            return {"ok": False, "reason": "that address could not be reached",
                    "detail": self._why_unreachable(exc)}
        deadline = time.monotonic() + allowed
        try:
            while time.monotonic() < deadline:
                if peer.session is not None and peer.authenticated_id is not None:
                    return {"ok": True, "node": peer.authenticated_id.raw.hex()}
                if peer.invite_refused:
                    return {"ok": False, "reason": "the invitation was refused",
                            "detail": peer.invite_refusal or REFUSED_UNSAID}
                if peer not in self._peers:
                    return {"ok": False, "reason": "the other node closed the link"}
                await asyncio.sleep(_AUTH_POLL_INTERVAL)
            # Refusals are counted per reason, so what grew during this attempt
            # is what this node objected to in the answer. Nothing grew means
            # the far end simply never finished — which is the one case where
            # this side genuinely knows nothing.
            fresh = [row["reason"] for row in self.handshake_refusals()
                     if row["count"] > before.get(row["reason"], 0)]
            if fresh:
                return {"ok": False, "reason": "this node refused the answer",
                        "detail": "; ".join(fresh[:3])}
            return {"ok": False, "reason": "the handshake was never finished",
                    "detail": self._why_unfinished(peer)}
        finally:
            if peer.session is None:
                self._log_link_end(peer, "the join through this address failed")
                await self._safe_stop_peer(peer)

    @staticmethod
    def _why_unreachable(exc: BaseException) -> str:
        """What a failed connect says to a person. The class of an exception is
        the last thing it can mean to one, and several media raise with nothing
        else in them."""
        said = " ".join(str(exc).split()).removeprefix("connect failed:").strip()
        return said[:120] or "nothing answered in time"

    @staticmethod
    def _why_unfinished(peer: '_Peer') -> str:
        if peer.joined_by_invite:
            # Not an accusation: this end cannot tell a refusal from a lost
            # answer. The other end wrote down which it was.
            return ("the code was accepted, then the other node said nothing "
                    "more; its own console lists what it refused, and the same "
                    "code can be tried again from this machine")
        return "the address answered but proved nothing"

    async def _connect_for_join(self, address: str) -> BaseTransport:
        """Open a transport for a join. A ``udp://`` target reuses the shared
        listener socket (not a fresh one) so it traverses any NAT hole already
        opened toward the peer — the whole point of manual hole punching. Other
        schemes go through the normal transport manager."""
        parsed = _validate_uri(address)
        if (parsed is not None and parsed[0] == "udp"
                and self._udp_server is not None
                and self._udp_server.bound_endpoint() is not None):
            transport = await self._udp_listener_transport(parsed[1])
            if transport is not None:
                return transport
        # Either not udp://, or the shared listener could not take it (it is
        # full, it went away between the check above and the call, or it speaks
        # the other address family) — so let
        # the manager open an ordinary link rather than fail the join.
        return await self._transport_manager.connect(address)

    async def _udp_listener_transport(self, address: str) -> BaseTransport | None:
        """Create a UDP transport to ``address`` (``host:port``) on the *listener*
        socket and register it so the peer's replies route to it. Sends an
        initial keepalive burst to open our mapping and prod the peer to accept."""
        transport = await self._udp_server.dial(address)
        if transport is None:
            return None
        asyncio.create_task(self._udp_join_bridge(transport))
        return transport

    async def _udp_join_bridge(self, transport) -> None:
        """Send a short burst of keepalives so the peer accepts even if the two
        operators didn't open their holes at exactly the same instant."""
        for _ in range(10):
            if transport.is_closed():
                return
            if not transport.keepalive():
                return
            await asyncio.sleep(0.5)

    def console_open_hole(self, host: str, port: int,
                          duration: float = _HOLE_OPEN_DEFAULT) -> dict:
        """Manually punch a NAT hole toward a peer's public UDP endpoint.

        No relay: two operators exchange their public UDP addresses out of
        band, each opens a hole toward the other, then one joins. This side
        only opens *our* mapping — the peer must do the same. Datagrams keep
        flowing at a low cadence for ``duration`` seconds (or until a link to
        the endpoint appears) so the hole survives the copy-paste round-trip."""
        if self._udp_server is None:
            raise ValueError("start UDP first")
        if not isinstance(host, str) or not _is_ip_address(host):
            raise ValueError("invalid IP address — expected ip:port")
        if not isinstance(port, int) or not (0 < port < 65536):
            raise ValueError("invalid port")
        key = (host, port)
        existing = self._manual_holes.pop(key, None)
        if existing is not None and not existing["task"].done():
            existing["task"].cancel()
        while len(self._manual_holes) >= _MANUAL_HOLE_MAX:
            _, old = self._manual_holes.popitem(last=False)
            if not old["task"].done():
                old["task"].cancel()
        deadline = time.monotonic() + max(0.0, float(duration))
        task = asyncio.create_task(self._open_hole_task(host, port, deadline))
        self._manual_holes[key] = {"sent": 0, "started": time.monotonic(),
                                   "task": task}
        return {"host": host, "port": port}

    async def _open_hole_task(self, host: str, port: int, deadline: float) -> None:
        """Keep a NAT hole open by sending hole-open datagrams from the listener
        socket until the deadline — or until a transport to this endpoint
        exists (the connection is happening). The receiver ignores them; they
        only open *our* mapping."""
        key = (host, port)
        while time.monotonic() < deadline:
            server = self._udp_server
            if server is None:
                break
            if server.holds(key):
                break  # a link to this endpoint is forming — stop opening
            if not server.send_raw(_HOLE_OPEN_MAGIC, key):
                break
            entry = self._manual_holes.get(key)
            if entry is not None:
                entry["sent"] += 1
            await asyncio.sleep(_HOLE_OPEN_INTERVAL)

    def _cancel_manual_holes(self) -> None:
        for entry in self._manual_holes.values():
            if not entry["task"].done():
                entry["task"].cancel()
        self._manual_holes.clear()

    async def stop(self) -> None:
        self._running = False
        # Before anything else, and unconditionally: what the node kept about
        # who it talked to goes with the node. `LogBook.stop` drops the ring
        # rather than leaving it readable, which is the whole reason it is not
        # `Trace`.
        faults.unwatch(self._note_fault)
        self.logs.stop()
        self._persist_state()
        # Cancel any in-flight address-gossip tasks before tearing down links.
        tasks = list(self._announce_tasks)
        self._announce_tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._stop_link_keepalive()
        await self._stop_e2e_retry()
        await self._stop_neighbor_maintenance()
        await self._stop_reconnect()
        await self._stop_address_retry()
        await self._stop_address_steering()
        await self._stop_link_rescue()
        await self._stop_path_probe()
        await self._stop_autonat()
        if self._listen_retry_task is not None:
            self._listen_retry_task.cancel()
            await asyncio.gather(self._listen_retry_task, return_exceptions=True)
            self._listen_retry_task = None
        await self._stop_mlo_dial()
        await self._stop_release_watch()
        await self._stop_directory_publish()
        await self._stop_cert_renewal()
        await self._stop_deferred_routes()
        await self._stop_state_writer()
        if self._join_task is not None and not self._join_task.done():
            self._join_task.cancel()
            await asyncio.gather(self._join_task, return_exceptions=True)
        # Concurrently: each peer.stop() is individually bounded, and stopping
        # 128 links one after another would stack those bounds into minutes.
        await asyncio.gather(*(peer.stop() for peer in list(self._peers)),
                             return_exceptions=True)
        self._peers.clear()
        await self._transport_manager.close_all()
        await self._stop_punch_keepalive()
        self._cancel_manual_holes()
        await self.stop_lan_discovery()
        if self._udp_server is not None:
            await self._udp_server.close()
            self._udp_server = None
        self._punch_pending.clear()
        if self._net_monitor is not None:
            await self._net_monitor.stop()
            self._net_monitor = None

    async def wait_for_session(self, timeout: float = 10.0) -> None:
        deadline = asyncio.get_event_loop().time() + timeout
        while not any(p.session is not None for p in self._peers):
            if asyncio.get_event_loop().time() >= deadline:
                raise TimeoutError("session not established in time")
            await asyncio.sleep(0.05)

    async def send_data(self, target: NodeID, payload: bytes) -> None:
        if target == self._id:
            raise ValueError("cannot send to self")
        if target not in self._e2e_sessions:
            pending = self._e2e_pending_data
            # Cap half-open destinations so an app flooding unreachable targets
            # can't exhaust memory; evict the oldest destination if needed.
            if target not in pending and len(pending) >= _MAX_PENDING_TARGETS:
                self._forget_e2e(next(iter(pending)))
            queue = pending.setdefault(target, [])
            queue.append(payload)
            if len(queue) > _MAX_PENDING_PER_TARGET:
                del queue[0]  # drop oldest — bounded backlog per target
            if self._should_initiate_e2e(target):
                await self._initiate_e2e_handshake(target)
            self._wake_e2e_retry()   # schedule the next attempt on its own clock
            self._persist_state()
            return
        session = self._e2e_sessions[target]
        packet = Packet.create_encrypted(DATA, self._id.raw, target.raw, payload, session)
        await self._route_outbound(packet)

    async def receive_data(self) -> tuple[NodeID, bytes]:
        return await self._data_queue.get()

    async def ping(self, peer: _Peer) -> None:
        """Probe one link, and say when the next probe is due.

        The tail is only added for a peer that announced the `keepalive`
        feature. Not because it would break anybody — a build without it has
        always ignored whatever followed the addresses — but because the answer
        has to echo the token back: a peer that cannot would leave every probe
        unmatched, and `LinkQuality.expire` would then charge every one of them
        as a loss on a link that is answering perfectly.

        **The addresses ride a probe, they are not what a probe is for.** That
        distinction cost nothing while every link was probed every twenty
        seconds and it is most of the packet at ten a second: measured, five
        advertised addresses are 221 of a PING's 312 bytes and half of what
        answering one costs. So they go out when the peer might not have them —
        our set changed, or `_ADDR_GOSSIP_INTERVAL` has passed — and the rest of
        the time the probe is a probe.

        Sending none is not a new kind of packet: a node with nothing
        announceable has always sent exactly this, and every build reads it the
        same way (`_handle_ping` merges an empty list and keeps the recency).
        So there is nothing here to negotiate and nothing to be older than."""
        now = time.monotonic()
        current = tuple(self.announced_uris())
        if (current != peer.addrs_sent
                or now - peer.addrs_sent_at >= _ADDR_GOSSIP_INTERVAL):
            payload = _encode_addresses(list(current))
            peer.addrs_sent, peer.addrs_sent_at = current, now
        else:
            payload = _NO_ADDRESSES
        token = None
        if self.peer_announces(peer, features.KEEPALIVE):
            interval = self._keepalive_interval(peer)
            token = int.from_bytes(os.urandom(8), "big")
            payload += _encode_ping_tail(round(interval * 1000), token)
            peer.ka_due = now + interval
        else:
            peer.ka_due = now + _LINK_KEEPALIVE_INTERVAL
        packet = Packet.create(PING, self._id.raw, NodeID(b"\xff" * 20).raw, payload)
        peer.ping_sent_at = now   # for RTT measurement on the PONG
        if token is None:
            peer.quality.on_ping()
        else:
            peer.quality.sent(token, now)
        await peer.send(packet)

    def _recent_authed_peers(self, limit: int) -> list['_Peer']:
        peers = [p for p in self._peers
                 if p.authenticated_id is not None and p.session is not None]
        def seen(p):
            e = self._routing.get(p.authenticated_id)
            return e.last_seen if e is not None else 0.0
        peers.sort(key=seen, reverse=True)
        return peers[:limit]

    async def _announce_addresses(self, reason: str) -> None:
        """Push our advertised address set to the most-recently-seen peers when
        it changes (targeted Kademlia-style gossip). A PING already carries
        advertised_uris. Skips an unchanged set (no storm); never raises."""
        current = tuple(self.announced_uris())
        if current == self._last_announced:
            return
        self._last_announced = current
        for peer in self._recent_authed_peers(_ANNOUNCE_FANOUT):
            try:
                await self.ping(peer)
            except Exception:
                pass

    def _announce_addresses_soon(self, reason: str) -> None:
        """Fire-and-forget address announce for sync contexts (the
        network-change callback, a handshake confirming what we are reachable
        on). The task is tracked so stop() can cancel it — an untracked
        announce awaiting a PING write would otherwise wedge teardown.

        Never raises. It says "for sync contexts" and one of those contexts is
        a receive loop's handshake handler: a helper that can throw from there
        turns telling the mesh our address changed into a link that does not
        come up. With no loop running there is nothing to schedule on, which is
        a node that is not serving anybody either."""
        if not self._running:
            return
        coro = self._announce_addresses(reason)
        try:
            task = asyncio.ensure_future(coro)
        except RuntimeError:
            coro.close()
            return
        self._announce_tasks.add(task)
        task.add_done_callback(self._announce_tasks.discard)

    async def console_ping_peers(self) -> dict:
        """Console action: PING every authenticated peer now (refreshes RTT and
        liveness). Returns how many pings were sent; per-peer RTT surfaces in the
        next snapshot."""
        sent = 0
        for peer in list(self._peers):
            if peer.authenticated_id is None or peer.session is None:
                continue
            try:
                await self.ping(peer)
                sent += 1
            except Exception:
                pass
        return {"sent": sent}

    async def console_ping_node(self, node_id_hex: str) -> dict:
        """Console action: ping one known node by id and measure the round-trip.

        If it isn't a direct peer, establish a link on demand first (bounded).
        Returns reachability + RTT so the console can show liveness per node."""
        try:
            nid = NodeID(bytes.fromhex(node_id_hex))
        except (ValueError, TypeError):
            return {"ok": False, "error": "bad id"}
        if nid == self._id:
            return {"ok": False, "error": "self"}
        peer = self._link_to(nid)
        if peer is not None:
            await self.ping(peer)
            deadline = time.monotonic() + _DIRECT_PING_TIMEOUT
            while peer.ping_sent_at is not None and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            if peer.ping_sent_at is None:
                # PONG received inside the window — the link provably works.
                rtt = (round(peer.last_rtt * 1000, 1)
                       if peer.last_rtt is not None else None)
                return {"ok": True, "reachable": True, "rtt_ms": rtt, "via": "direct"}
            # No PONG: the direct link is suspect (half-dead punched link, or a
            # peer that never answers PINGs). Don't claim reachability on
            # suspicion — fall through to the routed ECHO probe, which always
            # gets a reply from a live node wherever the answer comes from.
        # Not a direct peer: probe over the mesh (multi-hop, relayed) rather than
        # only trying to form a direct link. This is what makes reaching a node by
        # id work when it's only reachable through a relay (remote / behind NAT).
        rtt = await self._routed_ping(nid)
        if rtt is None:
            # Last resort: try to form a direct/punched link, then ping it.
            peer = await self._ensure_route_to(nid)
            if peer is not None and peer.authenticated_id == nid and peer.session is not None:
                rtt = await self._routed_ping(nid)
        if rtt is None:
            return {"ok": True, "reachable": False}
        return {"ok": True, "reachable": True, "rtt_ms": rtt, "via": "route"}

    async def console_forget_node(self, node_id_hex: str) -> bool:
        """Console action: forget a known node — drop its routing-table (address
        book) entry and any E2E/session state, and close a live link to it if one
        exists. Persists so the deletion survives restart.

        Also stops any reconnection chase running for it: dialling a node back
        twice a second is not forgetting it.

        Not a permanent ban: gossip/PONG merge (any authenticated contact) and
        neighbour maintenance can re-learn the node later if it's still
        reachable — see gotchas.md."""
        try:
            nid = NodeID(bytes.fromhex(node_id_hex))
        except (ValueError, TypeError):
            return False
        if nid == self._id:
            return False
        existed = self._routing.contains(nid)
        self._routing.remove(nid)
        self._e2e_sessions.pop(nid, None)
        self._e2e_pending_kem.pop(nid, None)
        self._e2e_pending_nonce.pop(nid, None)
        self._e2e_pending_data.pop(nid, None)
        self._route_hints.pop(nid, None)
        self._stop_chasing(nid)
        for peer in list(self._peers):
            if peer.authenticated_id == nid:
                existed = True
                self._log_link_end(peer, "the operator forgot this node")
                try:
                    await peer.stop()
                except Exception:
                    pass
                if peer in self._peers:
                    self._peers.remove(peer)
        self._persist_state()
        if existed:
            self._note_change("nodes")
            self._note_change("links")
        return existed

    async def _routed_ping(self, target: NodeID, timeout: float = 5.0) -> float | None:
        """Liveness probe that travels the mesh multi-hop: an ECHO_REQUEST routed
        to ``target`` (forwarded hop by hop, across any transport), which replies
        with an ECHO_REPLY routed back. Returns the round-trip in ms, or None."""
        qid = os.urandom(_QID_LEN)
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        while len(self._pending_echo) >= _PENDING_ECHO_MAX:
            _, (_, old) = self._pending_echo.popitem(last=False)
            if not old.done():
                old.cancel()
        self._pending_echo[qid] = (target, fut)
        t0 = time.monotonic()
        try:
            await self._route_outbound(
                Packet.create(ECHO_REQUEST, self._id.raw, target.raw, qid))
            await asyncio.wait_for(asyncio.shield(fut), timeout)
            return round((time.monotonic() - t0) * 1000, 1)
        except Exception:
            self._forget_route_hint(target)   # unanswered — re-pick next time
            return None
        finally:
            self._pending_echo.pop(qid, None)
            if not fut.done():
                fut.cancel()

    # -- measuring a link by loading it ------------------------------------
    #
    # Everything else here measures a link by *watching* it: round trips, loss,
    # the bytes that happened to flow. That answers "is it alive" and never "how
    # fast is it", which the charter names a principle and nothing measured.
    #
    # So: padding out, the same padding back, timed. The whole design is in what
    # it refuses. It is answered **only on a direct, authenticated link** — never
    # routed, never before a handshake — so a stranger cannot make this node
    # speak to a victim, and the pair is one-for-one so it is not an amplifier
    # even between peers. The answering side keeps its own ceiling per identity,
    # which is the bound that matters: the side asking cannot raise it, and a
    # peer that reconnects to shed it is counted by identity like every other
    # abuse here.

    def _speed_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._speed_rate, peer,
                                    _SPEED_WINDOW, _SPEED_MAX_PER_WINDOW,
                                    plane="speed")

    async def _handle_speed_probe(self, peer: _Peer, packet: Packet) -> None:
        """Answer one probe with exactly what it carried, or answer nothing."""
        if peer.authenticated_id is None or peer.session is None:
            # Pre-auth this is a stranger asking us to generate traffic. There
            # is no version of that worth serving.
            return
        if packet.dst_id != self._id.raw:
            return          # not addressed to us: never reflected onward
        if not packet.payload or len(packet.payload) > _SPEED_CHUNK:
            self._charge_abuse(peer)
            return
        if not self._speed_allowed(peer):
            return          # silently: a peer told it hit a ceiling learns it
        await peer.send(Packet.create(SPEED_ECHO, self._id.raw,
                                      peer.authenticated_id.raw,
                                      packet.payload))

    async def _handle_speed_echo(self, peer: _Peer, packet: Packet) -> None:
        """One answer back. The measurement is kept by whoever asked."""
        if peer.authenticated_id is None or peer.session is None:
            return
        if len(packet.payload) < _QID_LEN:
            self._charge_abuse(peer)
            return
        pending = self._pending_echo.get(packet.payload[:_QID_LEN])
        if pending is None:
            return          # late, or never ours: not an accusation either way
        target, fut = pending
        if packet.src_id != target.raw or fut.done():
            return
        fut.set_result(len(packet.payload))

    def _speed_members(self, target: NodeID) -> list['_Peer']:
        """The direct links in the active bundle to ``target``. Routed members
        are left out: a probe through a neighbour measures the neighbour's
        links, and the far end refuses one that does not arrive directly."""
        bundle = self._bundles.get(target)
        if bundle is None or not bundle.active:
            return []
        return [member for member in bundle.keys
                if not isinstance(member, routed.Path)
                and member.session is not None
                and member.authenticated_id == target]

    def _speed_spend(self, target: NodeID, probes: int) -> int:
        """Count ``probes`` against what ``target`` will answer this window,
        or say in how many seconds it would: ``0`` when counted.

        The far end stops echoing at `_SPEED_MAX_PER_WINDOW`, silently, so a
        test run past it reads the ceiling as loss on a link that lost
        nothing. A negative count gives back what a test reserved and did not
        send. The window is held a second longer than the far end's, whose
        own starts when our first probe arrives."""
        now = time.monotonic()
        span = _SPEED_WINDOW + 1.0
        for key in [k for k, (_, ws) in self._speed_spent.items()
                    if now - ws > span]:
            del self._speed_spent[key]
        while (len(self._speed_spent) >= _MAX_PEERS
               and target.raw not in self._speed_spent):
            self._speed_spent.popitem(last=False)
        count, started = self._speed_spent.get(target.raw, (0, now))
        if probes > 0 and count + probes > _SPEED_MAX_PER_WINDOW:
            return max(1, int(started + span - now) + 1)
        self._speed_spent[target.raw] = (max(0, count + probes), started)
        return 0

    async def console_speedtest(self, node_id_hex: str,
                                bundle: bool = False,
                                profile: str = "bulk") -> dict:
        """Load the link to one node and say how fast it actually is.

        Bounded twice over — by bytes and by seconds, whichever ends first — so
        a fast link cannot be asked for an unbounded amount and a dead one
        cannot hold the caller. Direct links only: routing a speedtest would
        measure somebody else's link and spend it to do so.

        Two phases: a few probes one at a time for the latency at rest, then a
        sliding window for the rate and the latency under load. The gap
        between those two latencies is what a queue somewhere on the path
        adds when the link is busy — the one number a "how fast" figure alone
        hides.

        The window opens as the link shows it can take more: one probe more
        per echo, until the round trip under load passes twice the one at rest
        (a queue is filling: the link is full) or a probe is lost. A window
        reads at most itself per round trip, so a fixed one is a ceiling on the
        answer — eight is about 1 MB/s at 130 ms — whatever the link carries.

        ``bundle`` loads every direct member of the node's active bundle at
        once, each with a window of its own, and reports them together and one
        by one: what multi-link operation adds is the sum, and no single link
        can show it.

        ``profile`` is ``"bulk"`` unless asked otherwise: a speed test asks how
        much a link carries, which is what bulk traffic is set up to get out of
        it (`set_traffic_profile`). ``"default"`` measures the link as traffic
        nobody declared finds it."""
        if profile not in ("bulk", "default"):
            return {"ok": False, "error": "profile is bulk or default"}
        try:
            nid = NodeID(bytes.fromhex(node_id_hex))
        except (ValueError, TypeError):
            return {"ok": False, "error": "bad id"}
        if nid == self._id:
            return {"ok": False, "error": "a node cannot measure itself"}
        if bundle:
            members = self._speed_members(nid)
            if len(members) < 2:
                return {"ok": False,
                        "error": "no bundle of two direct links to that node"}
        else:
            peer = self._link_to(nid)
            if peer is None or peer.session is None:
                return {"ok": False, "error": "no direct link to that node"}
            members = [peer]
        if not self.peer_announces(members[0], features.SPEEDTEST):
            return {"ok": False, "error": "that node does not run speed tests"}
        reserved = (_SPEED_MAX_BYTES // _SPEED_CHUNK
                    + _SPEED_IDLE_PROBES * len(members))
        wait = self._speed_spend(nid, reserved)
        if wait:
            return {"ok": False, "retry_after": wait,
                    "error": f"that node answers at most {_SPEED_MAX_PER_WINDOW}"
                             f" probes a minute and this one would pass it:"
                             f" try again in {wait} s"}

        payload = os.urandom(_SPEED_CHUNK - _QID_LEN)
        loop = asyncio.get_running_loop()
        inflight: dict[bytes, tuple] = {}
        books = [{"link": member, "window": _SPEED_INFLIGHT,
                  "peak": _SPEED_INFLIGHT, "grow": True, "flying": 0,
                  "idle": [], "loaded": [], "echoed": 0, "lost": 0}
                 for member in members]

        async def launch(book: dict) -> None:
            qid = os.urandom(_QID_LEN)
            future: asyncio.Future = loop.create_future()
            while len(self._pending_echo) >= _PENDING_ECHO_MAX:
                _, (_, old) = self._pending_echo.popitem(last=False)
                if not old.done():
                    old.cancel()
            self._pending_echo[qid] = (nid, future)
            inflight[qid] = (future, time.monotonic(), book)
            book["flying"] += 1
            await book["link"].send(Packet.create(SPEED_PROBE, self._id.raw,
                                                  nid.raw, qid + payload))

        def settle(qid) -> None:
            future, _at, book = inflight.pop(qid)
            book["flying"] -= 1
            self._pending_echo.pop(qid, None)
            if not future.done():
                future.cancel()

        def landed(book: dict, rtt_ms: float) -> None:
            book["loaded"].append(rtt_ms)
            if not book["grow"]:
                return
            if book["idle"] and rtt_ms > (2.0 * min(book["idle"])
                                          + _SPEED_QUEUE_SLACK_MS):
                book["grow"] = False
                return
            book["window"] = min(book["window"] + 1, _SPEED_INFLIGHT_MAX)
            book["peak"] = max(book["peak"], book["window"])

        def lost_one(book: dict) -> None:
            book["lost"] += 1
            book["grow"] = False
            book["window"] = max(_SPEED_INFLIGHT, book["window"] // 2)

        sent = echoed = lost = 0
        first_echo = last_echo = None
        first_size = 0
        started = time.monotonic()
        deadline = started + _SPEED_MAX_SECONDS
        if profile == "bulk":
            self.set_traffic_profile(_SPEED_APP_ID, nid, "bulk",
                                     _SPEED_MAX_SECONDS + _SPEED_PROBE_TIMEOUT + 5)
        try:
            # At rest first, one probe at a time: the latency of the link with
            # nothing queued on it, which is what "under load" is compared to.
            for book in books:
                for _ in range(_SPEED_IDLE_PROBES):
                    await launch(book)
                    sent += _SPEED_CHUNK
                    [(qid, (future, at, _book))] = inflight.items()
                    try:
                        size = await asyncio.wait_for(
                            asyncio.shield(future),
                            min(_SPEED_PROBE_TIMEOUT,
                                max(0.05, deadline - time.monotonic())))
                        echoed += int(size)
                        book["echoed"] += int(size)
                        book["idle"].append((time.monotonic() - at) * 1000.0)
                    except Exception:
                        lost += 1
                        book["lost"] += 1
                    finally:
                        settle(qid)
            load_started = time.monotonic()
            # Then a sliding window: a probe leaves as each echo lands, so the
            # link is never idle waiting for the slowest of a batch, and a lost
            # probe costs its own slot for `_SPEED_PROBE_TIMEOUT`, not the test.
            # Past the deadline nothing new leaves, and what is already on the
            # wire gets a moment to land: counting a full window as lost just
            # because the clock ran out would invent a loss the link never had.
            drain_until = None
            while True:
                now = time.monotonic()
                if now >= deadline and drain_until is None:
                    drain_until = now + min(1.0, _SPEED_PROBE_TIMEOUT)
                if drain_until is not None and now >= drain_until:
                    break
                for book in books:
                    while (drain_until is None and book["flying"] < book["window"]
                           and sent < _SPEED_MAX_BYTES):
                        await launch(book)
                        sent += _SPEED_CHUNK
                if not inflight:
                    break
                now = time.monotonic()
                limit = deadline if drain_until is None else drain_until
                wait = min(_SPEED_PROBE_TIMEOUT, max(0.01, limit - now))
                await asyncio.wait([future for future, _, _ in inflight.values()],
                                   timeout=wait,
                                   return_when=asyncio.FIRST_COMPLETED)
                now = time.monotonic()
                for qid, (future, at, book) in list(inflight.items()):
                    if future.done() and not future.cancelled():
                        size = int(future.result())
                        echoed += size
                        book["echoed"] += size
                        landed(book, (now - at) * 1000.0)
                        if first_echo is None:
                            first_echo, first_size = now, size
                        last_echo = now
                        settle(qid)
                    elif now - at >= _SPEED_PROBE_TIMEOUT or future.done():
                        lost += 1
                        lost_one(book)
                        settle(qid)
        except Exception:
            return {"ok": False, "error": "the link failed during the test"}
        finally:
            lost += len(inflight)
            for qid in list(inflight):
                inflight[qid][2]["lost"] += 1
                settle(qid)
            self._speed_spend(nid, sent // _SPEED_CHUNK - reserved)
            if profile == "bulk":
                self.set_traffic_profile(_SPEED_APP_ID, nid, None)
        idle = [ms for book in books for ms in book["idle"]]
        loaded = [ms for book in books for ms in book["loaded"]]
        elapsed = max(1e-6, time.monotonic() - started)
        loading = max(1e-6, time.monotonic() - load_started)
        # The rate is read between the first echo of the load and the last:
        # before the first, the window is still filling and nothing *can* have
        # come back, and counting that as slowness under-reads a long link by
        # its whole round trip. Too few echoes to have a between, and the plain
        # average over the load is the honest figure.
        if (first_echo is not None and len(loaded) >= 8
                and last_echo - first_echo > 0.05):
            one_way = ((echoed - _SPEED_CHUNK * len(idle) - first_size)
                       / (last_echo - first_echo))
        else:
            one_way = max(0, echoed - _SPEED_CHUNK * len(idle)) / loading
        one_way_bps = round(max(0.0, one_way))
        probes = sent // _SPEED_CHUNK
        everything = idle + loaded
        # Each way, because an echo carries every byte twice: what one
        # direction sustains is the figure an application would see, and the
        # sum over both is what the link actually moved.
        return {
            "ok": True,
            "node": nid.raw.hex(),
            "seconds": round(elapsed, 2),
            "profile": profile,
            "sent_bytes": sent,
            "echoed_bytes": echoed,
            "lost_bytes": max(0, sent - echoed),
            "probes": probes,
            "lost_probes": lost,
            "loss_percent": round(lost * 100.0 / probes, 1) if probes else 0.0,
            "one_way_bps": one_way_bps,
            "round_trip_bps": 2 * one_way_bps,
            "idle_ms": round(min(idle), 1) if idle else None,
            "rtt_ms": (round(sum(loaded) / len(loaded), 1) if loaded
                       else None),
            "best_ms": round(min(everything), 1) if everything else None,
            "transport": "+".join(self._peer_scheme(book["link"])
                                  for book in books),
            "links": [{
                "link": self._label(book["link"]),
                "transport": self._peer_scheme(book["link"]),
                "echoed_bytes": book["echoed"],
                "lost_probes": book["lost"],
                "idle_ms": round(min(book["idle"]), 1) if book["idle"] else None,
                "rtt_ms": (round(sum(book["loaded"]) / len(book["loaded"]), 1)
                           if book["loaded"] else None),
                "window": book["peak"],
            } for book in books],
        }

    async def _handle_echo_request(self, peer: _Peer, packet: Packet) -> None:
        # Delivered here because dst==self (forwarding routed it to us). Reply
        # routed back to the origin so the round-trip crosses the same mesh path.
        if len(packet.payload) != _QID_LEN:
            return
        await self._route_outbound(
            Packet.create(ECHO_REPLY, self._id.raw, packet.src_id, packet.payload),
            blocking=False)   # we are in a receive loop — never acquire inline

    async def _handle_echo_reply(self, peer: _Peer, packet: Packet) -> None:
        if len(packet.payload) != _QID_LEN:
            return
        pending = self._pending_echo.get(packet.payload)
        if pending is None:
            return
        target, fut = pending
        if packet.src_id != target.raw or packet.dst_id != self._id.raw:
            return
        self._pending_echo.pop(packet.payload, None)
        if not fut.done():
            fut.set_result(True)

    def _ensure_link_keepalive(self) -> None:
        """Start the link-keepalive loop if it isn't already running."""
        if self._keepalive_task is None or self._keepalive_task.done():
            self._keepalive_task = asyncio.create_task(self._link_keepalive_loop())

    async def _link_keepalive_loop(self) -> None:
        """Probe every established link on the cadence *that link* negotiated,
        so a healthy but idle one is not torn down by the transport's read
        timeout. Both sides run this, so each link sees inbound traffic in both
        directions. Never raises: a link that is genuinely dead is reaped by its
        own receive loop.

        Two clocks, and keeping them apart is the shape of this loop.

        - **Each link has its own due time.** A bundle member needs a probe ten
          times a second (the accord's fast cadence) and every other link must go
          on costing one wake-up every twenty seconds. One interval could serve
          either of those, never both.
        - **The sweep stays on `_LINK_KEEPALIVE_INTERVAL`.** Reaping the silent,
          expiring tarpits, re-forming the bundles and judging behaviour are
          per-*node* work with nothing to do with how fast one link is probed,
          and running them ten times a second would make MLO cost more than what
          it buys.

        The maintained set (`_neighbor_slots`) is probed first: those are the
        links the node commits to, so they must never be starved by a slow or
        dead peer earlier in the list. Dropping below the floor puts maintenance
        back into its searching regime immediately."""
        job = self._activity.register(
            "keepalive",
            "probes each link on the cadence that link negotiated, then reaps"
            " the silent ones, re-forms the bundles and sweeps behaviour",
            "each link's own due time, a 20 s sweep timer, and the keepalive"
            " wake-up")
        next_sweep = time.monotonic() + _LINK_KEEPALIVE_INTERVAL
        while self._running:
            await self._keepalive_sleep(next_sweep)
            job.ran()
            self._check_slept()
            now = time.monotonic()
            slots = self._neighbor_slots()
            peers = sorted(self._peers,
                           key=lambda p: 0 if p.authenticated_id in slots else 1)
            for peer in peers:
                if peer.authenticated_id is None or peer.session is None:
                    continue
                if peer.tarpit_until:
                    continue     # a tarpitted link is not kept alive, only held
                # A probe nobody answered is charged as lost rather than left
                # pending: the recent window is what benches a bundle member,
                # and a window that only ever grows by *answers* reads a link
                # losing everything as a link nobody is probing.
                #
                # Three times *this link's own* cadence, never a constant. A
                # fixed three seconds would mark every probe on a slow medium
                # lost while the link works perfectly, and the number that then
                # reads "100% loss" is on a screen an operator believes. Same
                # rule as the UDP keepalive timeout: a death verdict is at least
                # three times the largest legitimate cadence (gotchas §7).
                peer.quality.expire(now, max(_KA_PROBE_DEADLINE,
                                             3.0 * self._keepalive_interval(peer)))
                if peer.ka_due > now:
                    continue
                try:
                    # Bounded, because the links are probed one after another:
                    # a send that waits is a wait every link after it pays.
                    # One full UDP queue used to stop every probe on every link
                    # for ten seconds (`_SEND_WAIT`), healthy ones included.
                    async with asyncio.timeout(_KA_SEND_WAIT):
                        await self.ping(peer)
                except Exception as exc:
                    # `ping` sets the next due before it sends, so a send that
                    # failed must not leave this link due for ever. A probe that
                    # was refused is not withdrawn: it expires as lost, which
                    # is what it is — the link could not carry it.
                    if peer.ka_due <= now:
                        peer.ka_due = now + _LINK_KEEPALIVE_INTERVAL
                    self._note_probe_failed(peer, exc)
            if now >= next_sweep:
                next_sweep = now + _LINK_KEEPALIVE_INTERVAL
                self._reap_silent_links()
                self._prune_idle_links()
                self._reap_mute_accepted()
                self._reap_expired_tarpits()
                self._update_bundles()
                self._rebalance_probe_floor()
                self._apply_traffic_profiles()
                self._note_failing_links()
                if self._rescue:
                    # Here and not inside `_note_failing_links`: an asyncio
                    # event belongs to the loop, and this sweep is on it.
                    self._rescue_wakeup.set()
                if self._mlo_short:
                    # Here rather than inside `_update_bundles`: that also runs
                    # from the console's thread, and an asyncio event is the
                    # loop's. This sweep is what filled the book.
                    self._mlo_dial_wakeup.set()
                self._behaviour_sweep()
                # Only nudge maintenance while it is still finding things. A
                # mesh smaller than the floor is below it permanently, and
                # nudging every keepalive there means a certificate-carrying
                # lookup every 20 s that can only ever learn what we already
                # know. Real events (a peer lost or gained, an identity we had
                # not seen) wake the loop directly and reset its backoff, so
                # nothing is missed by staying quiet here.
                if (len(self._live_neighbors()) < _NEIGHBOR_FLOOR
                        and self._neighbor_idle_cycles == 0):
                    self._wake_neighbor_maintenance()

    def _note_probe_failed(self, peer: '_Peer', exc: BaseException) -> None:
        """A probe could not be put on a link. Once a minute per link."""
        if not self.logs.enabled:
            return
        now = time.monotonic()
        if now - getattr(peer, "busy_noted_at", 0.0) < 60.0:
            return
        peer.busy_noted_at = now
        if isinstance(exc, TimeoutError):
            what = f"not queued within {_KA_SEND_WAIT:g} s"
        elif isinstance(exc, LinkBusy):
            what = "the link is full"
        else:
            what = f"{type(exc).__name__}: {' '.join(str(exc).split())[:80]}"
        self.log("a probe could not be sent", source="peers",
                 level=logbook.WARN, topic="link",
                 node=self._short_id(peer.authenticated_id), link=self._label(peer),
                 why=what, **self._link_figures(peer))

    def _keepalive_wait(self, next_sweep: float) -> float:
        """How long until the next thing this loop owes anybody.

        The floor is not decoration. This is a due-time loop, and the due times
        come from a cadence a *peer* takes part in choosing — so a pass that
        computes zero is not an arithmetic slip, it is a peer holding this
        node's core (see `gotchas.md`)."""
        now = time.monotonic()
        soonest = next_sweep
        for peer in self._peers:
            if peer.authenticated_id is None or peer.session is None:
                continue
            if peer.tarpit_until:
                continue
            if peer.ka_due < soonest:
                soonest = peer.ka_due
        return max(_KA_TICK_FLOOR, soonest - now)

    async def _keepalive_sleep(self, next_sweep: float) -> None:
        """Wait for the next due time, or for something that moves it.

        Clear, then read, then wait: the other order loses a wake that lands
        between the read and the clear, and the loop then sleeps through the
        very thing it was told about."""
        self._keepalive_wakeup.clear()
        wait = self._keepalive_wait(next_sweep)
        started = time.monotonic()
        try:
            async with asyncio.timeout(wait):
                await self._keepalive_wakeup.wait()
        except TimeoutError:
            # How much later than asked: the event loop's own lag, read off a
            # timer that already runs. Every link on this node waits that long
            # too, and a far end reads it as loss.
            late = time.monotonic() - started - wait
            if late >= _LOOP_LAG_WARN:
                self._log_throttled(
                    "loop-lag", "the event loop ran late", source="node",
                    level=logbook.WARN, topic="load",
                    late_ms=round(late * 1000), links=len(self._peers))
            return
        # Woken early. **A wake may shorten this wait, never remove it.** What
        # sets the event is reachable from a peer — a capability record, a
        # cadence proposal — and no loop driven by what a peer sends may run
        # flat out (gotchas §12). Without this floor a peer re-announcing in a
        # loop would have this one sorting and walking every link at whatever
        # rate it chose to send at.
        await asyncio.sleep(_KA_TICK_FLOOR)

    def _wake_keepalive(self) -> None:
        """A link arrived, or its cadence changed: do not wait out the tick."""
        self._keepalive_wakeup.set()

    def _links_held_for_good(self) -> set[NodeID]:
        """The identities whose links are the structure of the mesh: the nearest
        nodes (`_leaf_last`) and, in each band of distance, the
        `_finger_links` oldest links. Everything else is there because a
        conversation or a lookup put it there."""
        keep = set(self._leaf_last)
        bands: dict[int, list] = {}
        for peer in self._authenticated_peers():
            band = self._id.distance(peer.authenticated_id).bit_length()
            bands.setdefault(band, []).append(peer)
        for peers in bands.values():
            peers.sort(key=lambda p: p.serial)
            keep.update(p.authenticated_id for p in peers[:self._finger_links])
        return keep

    def _likely_in_their_leaf(self, node_id: NodeID) -> bool:
        """Whether we are probably one of the nearest nodes of ``node_id``,
        from our own table: closing a link its other end insists on only makes
        it dial back."""
        mine = node_id.distance(self._id)
        nearer = 0
        for entry in self._routing.all_entries():
            if node_id.distance(entry.node_id) < mine:
                nearer += 1
                if nearer >= self._leaf_size:
                    return False
        return True

    def _prune_idle_links(self) -> None:
        """Close the links nobody needs. Never raises, never awaits.

        A link stays open for ever unless something closes it, and every open
        link costs a probe each way every twenty seconds: at rest that is the
        whole traffic of a node (measured on 1000 nodes, 36 links and 3.6
        packets per second, all of it PING and PONG). What a node needs open is
        its structure — the nearest nodes and a link or two per band of
        distance — and the links it is using. The rest is closed after
        `_link_idle` seconds without a conversation, a couple per sweep.

        Left alone: a node we hold several links to (a bundle), a link we are
        probing or relaying on, one the far end redialled after we closed it,
        and the last few links we have. A link closed here is **not chased**:
        it was closed on purpose."""
        idle = self._link_idle
        if not idle or not self._leaf_last:
            return
        links = self._authenticated_peers()
        if len(links) <= max(_NEIGHBOR_FLOOR, self._leaf_size):
            return
        now = time.monotonic()
        keep = self._links_held_for_good()
        per_node: dict[NodeID, int] = {}
        for peer in self._peers:
            if peer.authenticated_id is not None:
                per_node[peer.authenticated_id] = per_node.get(peer.authenticated_id, 0) + 1
        closing = []
        for peer in sorted(links, key=lambda p: p.last_used):
            node_id = peer.authenticated_id
            if (now - peer.last_used < idle or node_id in keep or peer.peer_wants
                    or peer.relay_only or peer.probation or per_node.get(node_id, 0) > 1
                    or self._likely_in_their_leaf(node_id)):
                continue
            closing.append(peer)
            if len(closing) >= _PRUNE_PER_SWEEP:
                break
        for peer in closing:
            if peer not in self._peers:
                continue
            self._peers.remove(peer)
            self._forget_bundle(peer)
            self._idle_closed[peer.authenticated_id] = now
            while len(self._idle_closed) > _IDLE_CLOSED_MAX:
                self._idle_closed.popitem(last=False)
            reason = f"closed: nobody needed it for {now - peer.last_used:.0f} s"
            self._log_link_end(peer, reason)
            self._spawn_closing(self._release_and_stop(peer, reason))
        if closing:
            self._note_change("links")
            self._note_change("nodes")

    async def _release_and_stop(self, peer: '_Peer', reason: str) -> None:
        """Say the link is being closed on purpose, to a peer that understands
        it, and close it."""
        if self.peer_announces(peer, features.LINK_RELEASE):
            try:
                async with asyncio.timeout(1.0):
                    await peer.send(Packet.create(LINK_RELEASE, self._id.raw,
                                                  peer.authenticated_id.raw, b""))
            except Exception:                       # noqa: BLE001 — closing anyway
                pass
        await self._safe_stop_peer(peer, reason)

    def _reap_silent_links(self) -> None:
        """Cut the links that answer nothing. Never raises, never awaits.

        A link is judged on its own probes only, so cutting one says nothing
        about the rest and a node reached over two media keeps the medium that
        works. The identity is not forgotten — its addresses stay known and
        maintenance dials it again — so this heals the link rather than losing
        the node.

        Relayed links carry no probes of their own and are left alone.

        **A run of probes is not a timeout once the cadence is negotiable.**
        Four unanswered probes was over a minute of silence when every link was
        probed every twenty seconds; on a bundle member probed ten times a
        second it is four hundred milliseconds, and cutting a link for that
        would undo the whole point of benching one instead. So the run is
        joined by the thing it always stood for — `_DEAD_LINK_SILENCE` of
        actual silence — and a link has to fail both."""
        now = time.monotonic()
        dead = []
        for peer in list(self._peers):
            if peer.authenticated_id is None or peer.session is None:
                continue
            if peer.relay_only or peer.probation:
                continue
            try:
                silent = peer.quality.since_pong
                quiet_for = now - peer.quality.answered_at
            except Exception:
                continue
            if silent >= _DEAD_LINK_PROBES and quiet_for >= _DEAD_LINK_SILENCE:
                dead.append(peer)
        reasons = {
            id(peer): (f"cut: {peer.quality.since_pong} probes unanswered, "
                       f"nothing back for {now - peer.quality.answered_at:.0f} s")
            for peer in dead}
        for peer in dead:
            self._log_link_end(peer, reasons[id(peer)])
            if peer in self._peers:
                self._peers.remove(peer)
        # Removed first, then judged: two dead links to one node would each see
        # the other still listed and conclude the node was still reached.
        for peer in dead:
            self._note_node_lost(peer)
            self._spawn_closing(self._safe_stop_peer(peer, reasons[id(peer)]))
        if dead:
            self._note_change("links")
            self._note_change("nodes")
            self._wake_neighbor_maintenance()

    async def _stop_link_keepalive(self) -> None:
        task = self._keepalive_task
        self._keepalive_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    # -----------------------------------------------------------------------
    # Is anybody actually using this node?
    # -----------------------------------------------------------------------
    #
    # MLO is a trade: a probe ten times a second on every bundled link, against
    # throughput and a link that is left behind in seconds rather than at the
    # next sweep. It is worth making while somebody is looking at this node and
    # not worth making while it is a relay in a cupboard — so the node has to
    # know the difference, and it cannot guess it from traffic (a relay carries
    # plenty and wants none of this).
    #
    # So the things that *are* somebody say so, in one of two shapes — because
    # "somebody is here" arrives as two different facts and collapsing them
    # loses one of them.
    #
    #   - a **moment**: a page asks the console for something, and that is what
    #     a page being open *is*. It happened, and it stops being evidence once
    #     it is old enough.
    #   - a **state**: an app somebody is at holds a connector socket open, and
    #     that says so however long it has been sitting there with nothing to
    #     send. A node with a chat window open and nobody typing is being used.
    #
    # What neither of them is: a socket this node opened for itself. The node
    # attaches its own built-in apps at boot, so "a client is attached" is true
    # on a machine nobody has touched in a week — see
    # `DataConnector.attended_clients`, which is where that was counted wrong.
    #
    # Nothing here is on the packet path, and nothing a peer sends can reach
    # it — which is the point: waking this node up must not be something the
    # network can do to it.

    def note_awake(self, source: str) -> None:
        """Something just happened that means somebody is here.

        Bounded, and never called from a packet handler: what a peer sends must
        never be able to wake this node up, or the network decides how much
        battery it spends."""
        key = str(source)[:32]
        self._awake_since[key] = time.monotonic()
        self._awake_since.move_to_end(key)
        while len(self._awake_since) > _MLO_SOURCES_MAX:
            self._awake_since.popitem(last=False)

    def hold_awake(self, source: str, probe) -> None:
        """Register something that can say whether it is open *right now*.

        ``probe`` is called on the loop, from the keepalive sweep and from the
        console snapshot — never per packet. One that raises is read as "not
        open": a component that cannot answer does not get to hold the node
        awake on the strength of its own bug."""
        key = str(source)[:32]
        self._awake_holds[key] = probe
        while len(self._awake_holds) > _MLO_SOURCES_MAX:
            self._awake_holds.popitem(last=False)

    def drop_awake(self, source: str) -> None:
        self._awake_holds.pop(str(source)[:32], None)

    def awake(self) -> bool:
        """Is anybody using this node?"""
        return bool(self.awake_sources())

    def awake_sources(self) -> list[str]:
        """Who says so — for an operator asking why this node is spending a
        probe every hundred milliseconds. Holds first, then the freshest
        moments: a state outranks a memory."""
        now = time.monotonic()
        held = []
        for name, probe in list(self._awake_holds.items()):
            try:
                if probe():
                    held.append(name)
            except Exception:
                pass
        rows = [(name, now - at) for name, at in self._awake_since.items()
                if now - at <= _MLO_AWAKE_TTL and name not in held]
        rows.sort(key=lambda row: row[1])
        return held + [name for name, _ in rows]

    # -----------------------------------------------------------------------
    # The keepalive accord
    # -----------------------------------------------------------------------
    #
    # Two nodes state the range of cadences they can work with and both compute
    # the intersection; nothing is exchanged to settle it (`mlo.accord`). Every
    # probe then announces when the next one is due, and an announcement outside
    # the accord is a finding (rule K1) rather than an error — the point of the
    # window is that it makes "faster than we agreed" a thing that can be said
    # about a peer at all.

    def peer_announces(self, peer: '_Peer', feature: str) -> bool:
        """Did this peer *say* it speaks ``feature``?

        The strict twin of :meth:`peer_speaks`, and the difference matters for
        exactly the planes added after the negotiation existed. There, silence
        is a peer that has never heard of the name — so sending it the new
        thing is not "what it received before", it is a message it drops and an
        answer we then wait for. See `features.SINCE_NEGOTIATION`."""
        return peer.agreed is not None and feature in peer.agreed

    def keepalive_bounds(self) -> mlo.Bounds:
        """What this node is willing to be held to on a link: a range per mode.

        Deliberately *not* a function of whether the node is awake. These are
        what this node will agree to be **asked** for; choosing between the two
        modes is `_keepalive_interval`, and a sleeping node picks its slow
        cadence without narrowing what it offers. Bounds that moved with the
        node's mood would need re-proposing every time somebody opened the
        console, and every one of those crossings is a window in which the two
        ends disagree about what was agreed."""
        return self._ka_bounds

    def set_keepalive_bounds(self, fast_min_ms=None, fast_max_ms=None,
                             slow_min_ms=None, slow_max_ms=None, *,
                             strict: bool = False) -> mlo.Bounds:
        """Change what this node offers, and tell every link about it.

        The re-proposal goes out **before** anything probes at a new cadence,
        which is what keeps this from being read as a K1 violation on the far
        side.

        Four values out of order are sorted, as a peer's are. ``strict`` (what
        `network.mlo` asks, which reports nothing else of what it applied)
        refuses instead, naming the order. `config.save` sorts and reports what
        it stored (`adjusted`); the start-up path sorts and logs it, since a
        node that will not start over a hand-edited file is worse."""
        held = self._ka_configured
        asked = (held.fast_min if fast_min_ms is None else fast_min_ms,
                 held.fast_max if fast_max_ms is None else fast_max_ms,
                 held.slow_min if slow_min_ms is None else slow_min_ms,
                 held.slow_max if slow_max_ms is None else slow_max_ms)
        if not mlo.well_formed(*asked):
            if strict:
                raise ValueError(
                    "keepalive bounds must read fast_min < fast_max,"
                    " slow_min < slow_max, and fast below slow at both ends;"
                    " asked for fast %s–%s ms, slow %s–%s ms" % asked)
            self.log("keepalive bounds out of order: read as sorted",
                     source="node", level=logbook.WARN, topic="keepalive",
                     asked="%s %s %s %s" % asked)
        self._ka_configured = mlo.clamp_bounds(*asked)
        self._offer_keepalive_bounds(
            mlo.loaded_bounds(self._ka_configured, self._fast_links()))
        return self._ka_bounds

    def _offer_keepalive_bounds(self, bounds: mlo.Bounds) -> None:
        """Offer ``bounds`` on every link: re-agree, and re-propose before
        anything probes at a new cadence."""
        self._ka_bounds = bounds
        for peer in list(self._peers):
            if peer.authenticated_id is None or peer.session is None:
                continue
            if peer.ka_window is not None:
                peer.ka_accord = mlo.accord(self._ka_bounds, peer.ka_window)
                peer.ka_accord_at = time.monotonic()
            self._spawn_bounded(self._announce_keepalive(peer))
        self._wake_keepalive()

    def _fast_links(self) -> int:
        """Links whose far end announced it is probing us at a fast cadence."""
        ceiling = self._ka_configured.fast_max
        return sum(1 for peer in self._peers
                   if peer.session is not None and peer.ka_next_ms is not None
                   and peer.ka_next_ms <= ceiling)

    def _rebalance_probe_floor(self) -> None:
        """On the sweep: raise or lower the fast floor we offer with how many
        links are probing us fast, so the answers stay under
        `mlo.FAST_PROBE_BUDGET` (`mlo.loaded_bounds`). A no-op until the floor
        actually moves, which the rounding keeps rare."""
        offered = mlo.loaded_bounds(self._ka_configured, self._fast_links())
        if offered == self._ka_bounds:
            return
        self.log("keepalive floor moved with load", source="mlo", topic="keepalive",
                 fast_min_ms=offered.fast_min, links=self._fast_links())
        self._offer_keepalive_bounds(offered)

    def _accord_with(self, peer: '_Peer') -> mlo.Accord:
        """The cadences this link is held to.

        A peer that has proposed nothing is a node from before this existed: it
        keeps the cadence it has always had, in both modes, and can never be
        bundled — expressed as an accord rather than as a special case, so
        every caller reads one shape."""
        if peer.ka_accord is None:
            classic = int(_LINK_KEEPALIVE_INTERVAL * 1000)
            return mlo.Accord(fast_ms=classic, slow_ms=classic, fast_ok=False)
        return peer.ka_accord

    def _idle_ceiling(self, peer: '_Peer') -> float:
        """The slowest this link may idle before its own medium reaps it, in
        milliseconds — or ``None`` where the medium has no such timeout.

        The medium declares (`BaseTransport.idle_timeout`), the core divides.
        Two nodes that agreed to idle at five minutes over a transport that
        reaps at sixty seconds have agreed to lose the link, and neither of
        them can see that from the accord: it is a fact about the wire under
        it. Applied locally rather than folded into the accord for exactly that
        reason — the two ends may run different transports settings, and each
        one is right about its own."""
        timeout = medium.idle_timeout(peer.transport)
        if timeout is None:
            return None
        return timeout * 1000.0 * mlo.IDLE_TIMEOUT_SHARE

    def _keepalive_interval(self, peer: '_Peer') -> float:
        """Seconds until this link's next probe. O(1): the role this link plays
        was decided by `_update_bundles`, on the sweep, not here.

        The two agreed cadences are the two answers and the link's role picks
        between them. Three things may then only ever make it **slower** — a
        peer's standing request, this node's own idle floor, the medium's
        tolerance — and nothing anywhere may make it faster than the pair
        agreed. That is the property the whole plane rests on, and it is why
        every step below is a `max` or a bounded `min`."""
        agreed = self._accord_with(peer)
        wanted = (agreed.fast_ms if peer.ka_wanted_ms is not None
                  else agreed.slow_ms)
        if (peer.ka_told_ms is not None
                and time.monotonic() - peer.ka_told_at <= _KA_TOLD_TTL):
            # A request is honoured in **both** modes — "stop probing me so
            # hard" is worth nothing if striping ignores it — and it lapses on
            # its own rather than holding for ever. A peer that still wants the
            # quiet repeats it; the next probe after that announces the fast
            # cadence again, which is exactly the refusal this protocol
            # defines. The durable way to not be probed hard is the *declared*
            # fast range, which no request can override.
            wanted = max(wanted, peer.ka_told_ms)
        ceiling = self._idle_ceiling(peer)
        if ceiling is not None:
            # Never past what the medium under this link will tolerate, and
            # never faster than the pair agreed either: the clamp may only ever
            # take back what the medium cannot afford.
            wanted = max(agreed.fast_ms, min(wanted, ceiling))
        return wanted / 1000.0

    def _note_announced_cadence(self, peer: '_Peer', next_ms: int) -> None:
        """A peer said when its next probe is due. Rules K1 and K2 read this.

        Runs in the receive loop, so it sets one integer and bumps at most one
        counter — nothing is computed, nothing is sent, nothing is decided."""
        peer.ka_next_ms = int(next_ms)
        if peer.ka_accord is None:
            return          # nothing agreed: there is nothing to be outside of
        window = peer.ka_accord.window
        now = time.monotonic()
        if now - peer.ka_accord_at < _KA_GRACE:
            return          # the accord just moved; a crossing is not a lie
        if not mlo.inside(next_ms, window):
            peer.ka_outside += 1
            self._log_throttled(("ka-outside", self._serial(peer)),
                                "a peer announced a cadence outside the accord",
                                level=logbook.WARN, topic="keepalive",
                                node=self._short_id(peer.authenticated_id),
                                link=self._label(peer), next_ms=int(next_ms),
                                window=f"{window[0]}..{window[1]}")
            return
        if peer.ka_asked_ms is None:
            return
        if next_ms >= peer.ka_asked_ms:
            peer.ka_asked_ms = None                 # honoured
        elif next_ms <= window[0]:
            # The one refusal the protocol allows: "I want the fast lane back",
            # said out loud and inside the accord. It cancels the request.
            peer.ka_asked_ms = None
        elif now - peer.ka_asked_at >= _KA_GRACE:
            # Neither the cadence we asked for nor the announcement that
            # refuses it. Counted once — asking again is what re-arms it.
            peer.ka_ignored += 1
            peer.ka_asked_ms = None

    def _ka_negotiation_allowed(self, peer: '_Peer') -> bool:
        """Per-link valve on the keepalive negotiation plane.

        Every other plane that makes us change what we do on a peer's say-so
        has one. This one is four bytes in and a change of cadence out, which
        makes it the cheapest thing here to send and among the more annoying to
        receive."""
        now = time.monotonic()
        for key in [k for k, (_, ws) in self._ka_request_rate.items()
                    if now - ws > _KA_REQUEST_WINDOW]:
            del self._ka_request_rate[key]
        while len(self._ka_request_rate) > _MAX_PEERS:
            self._ka_request_rate.popitem(last=False)
        key = self._rate_key(peer)
        count, started = self._ka_request_rate.get(key, (0, now))
        if now - started > _KA_REQUEST_WINDOW:
            count, started = 0, now
        if count >= _KA_REQUEST_MAX:
            self._ka_request_rate[key] = (count, started)
            return False
        self._ka_request_rate[key] = (count + 1, started)
        return True

    async def _announce_keepalive(self, peer: '_Peer') -> None:
        """Tell one link what cadences this node can work with. Never fatal."""
        if not self.peer_announces(peer, features.KEEPALIVE):
            return
        try:
            await peer.send(Packet.create(
                KA_PROPOSE, self._id.raw, _BROADCAST_ID,
                _KA_BOUNDS.pack(*self.keepalive_bounds().as_tuple())))
        except Exception:
            pass

    async def _handle_ka_propose(self, peer: '_Peer', packet: Packet) -> None:
        """A peer states the cadences it can work with.

        Both ends run `mlo.accord` over the same two windows and get the same
        answer, so there is no acceptance message and no state where one end
        thinks something was agreed and the other does not."""
        # Too short is malformed; longer is a newer build saying more than this
        # one knows how to read. See `_handle_pong`.
        if len(packet.payload) < _KA_BOUNDS.size:
            return self._charge_abuse(peer)
        if not self._ka_negotiation_allowed(peer):
            return
        declared = _KA_BOUNDS.unpack_from(packet.payload, 0)
        if not mlo.well_formed(*declared):
            # A mode whose floor is not below its ceiling, or a "fast" mode
            # slower than the "slow" one: claims that cannot be true. Counted
            # (rule K3) and the proposal dropped — adopting a declaration we
            # have just called impossible would be the accusation and the
            # compliance in one breath.
            peer.ka_impossible += 1
            self._log_throttled(("ka-impossible", self._serial(peer)),
                                "keepalive window refused: it cannot be true",
                                level=logbook.WARN, topic="keepalive",
                                node=self._short_id(peer.authenticated_id),
                                link=self._label(peer), declared=str(declared)[:64])
            return
        window = mlo.clamp_bounds(*declared)
        accord = mlo.accord(self.keepalive_bounds(), window)
        if window == peer.ka_window and accord == peer.ka_accord:
            return                      # a re-proposal that changed nothing
        peer.ka_window = window
        peer.ka_accord = accord
        peer.ka_accord_at = time.monotonic()
        self.log("keepalive accord", source="peers", topic="keepalive",
                 node=self._short_id(peer.authenticated_id), link=self._label(peer),
                 fast_ms=accord.fast_ms, slow_ms=accord.slow_ms,
                 fast_ok=accord.fast_ok)
        # What we were doing may now sit outside what the two of us agreed, and
        # the peer will judge our next announcement against exactly this. Bring
        # the next probe in, but never nearer than one full interval: a peer
        # re-proposing in a loop must not be able to set our probe rate.
        peer.ka_due = min(peer.ka_due,
                          peer.ka_accord_at + self._keepalive_interval(peer))
        self._wake_keepalive()

    async def _handle_link_release(self, peer: '_Peer', packet: Packet) -> None:
        """The far end is closing this link on purpose and says so, so that its
        ending is not taken for a loss and chased.

        All it can do is stop us redialling: the flag is read when the link
        ends, and a peer that says it and does not close costs us nothing."""
        if peer.authenticated_id is None or peer.session is None:
            return
        if packet.payload:
            return self._charge_abuse(peer)         # it carries nothing
        peer.released = True

    async def _handle_ka_request(self, peer: '_Peer', packet: Packet) -> None:
        """A peer asks this node to slow its probes down on this link.

        **A request can only ever ask for less.** Granting one that asks for
        more would make a four-byte packet a way to spend somebody else's
        battery and bandwidth, on a plane that exists precisely to stop that —
        so a request at or below what we are already doing is dropped, and the
        peer is told nothing it did not already know."""
        if len(packet.payload) < _KA_WANTED.size:
            return self._charge_abuse(peer)     # see `_handle_pong`
        if not self._ka_negotiation_allowed(peer):
            return
        low, high = self._accord_with(peer).window
        wanted = min(max(int(_KA_WANTED.unpack_from(packet.payload, 0)[0]),
                         low), high)
        if wanted <= self._keepalive_interval(peer) * 1000.0:
            return
        peer.ka_told_ms = wanted
        peer.ka_told_at = time.monotonic()
        self._wake_keepalive()

    async def request_keepalive(self, target: NodeID, wanted_ms: int) -> bool:
        """Ask a peer to slow its probes on the link we share. Returns whether
        the request went out.

        Deliberate, never automatic, and that is a design decision rather than
        an omission: a node that asked automatically would meet a node that
        automatically takes the fast lane back — one announces the floor, the
        other asks again — and the pair would spend the link arguing about how
        often to probe it. Somebody decides, and it is the operator or an app
        that knows the machine is going to sleep."""
        peer = self._link_to(target)
        if peer is None or not self.peer_announces(peer, features.KEEPALIVE):
            return False
        low, high = self._accord_with(peer).window
        wanted = min(max(int(wanted_ms), low), high)
        try:
            await peer.send(Packet.create(KA_REQUEST, self._id.raw,
                                          _BROADCAST_ID,
                                          _KA_WANTED.pack(wanted)))
        except Exception:
            return False
        peer.ka_asked_ms = wanted
        peer.ka_asked_at = time.monotonic()
        return True

    # -----------------------------------------------------------------------
    # Bundles — two links carrying one node's traffic together
    # -----------------------------------------------------------------------

    def mlo_active(self) -> bool:
        """Is this node bundling links at all right now?

        Two switches, and they answer different questions. A *medium* says
        whether a probe ten times a second is cheap on it (`tcp.mlo`,
        `udp.mlo`) — a transport that does not declare the option at all can
        never be bundled, which is the right answer for store-and-forward. The
        *node* says whether it is awake enough to be worth it."""
        return self._mlo_always or self.awake()

    def _mlo_medium_ready(self, peer: '_Peer') -> bool:
        scheme = self._peer_scheme(peer)
        if not scheme:
            return False
        try:
            return bool(self._transport_manager.setting(scheme, "mlo"))
        except Exception:
            return False

    def _mlo_ready_link(self, peer: '_Peer') -> bool:
        """Could this link ever be a bundle member?

        Everything here is a property of the link itself. Whether there are
        *two* of them is `_update_bundles`'s question, and whether the node is
        awake is `mlo_active`'s."""
        if peer.authenticated_id is None or peer.session is None:
            return False
        if peer.relay_only or peer.probation or peer.tarpit_until:
            return False
        if isinstance(peer.transport, RelayedTransport):
            return False        # a tunnelled link has no medium of its own
        if not self.peer_announces(peer, features.MLO):
            return False
        if not self.peer_announces(peer, features.KEEPALIVE):
            return False        # without the accord there is no fast probe
        if peer.ka_accord is None or not peer.ka_accord.fast_ok:
            # No cadence *both* of us would call fast. Bundling anyway would
            # measure the pair at whatever the slower one tolerates and call it
            # multi-link operation: fifty probes at twenty seconds is
            # seventeen minutes of history, so "this link started losing"
            # arrives long after the traffic did. A node opts out by declaring
            # a fast range that does not reach the other's, and that opt-out
            # has to work — it is the whole of "do not drain the other's
            # battery for something neither of us gets anything from".
            return False
        return self._mlo_medium_ready(peer)

    def _forget_bundle(self, peer: '_Peer') -> None:
        """A link went: drop the bundle it may have been in.

        The next sweep rebuilds it from whatever is left. Dropping it now is
        what stops a packet being handed to a member that has already gone."""
        if peer.authenticated_id is not None:
            self._bundles.pop(peer.authenticated_id, None)

    def _update_bundles(self) -> None:
        """Re-form every bundle, and set what cadence each link's role calls
        for. Runs on the keepalive sweep; never raises, never awaits.

        This is the one place candidacy is decided, and that is deliberate:
        `_keepalive_interval` runs per probe and must stay O(1), so the answer
        is written onto the link here rather than recomputed there."""
        try:
            live: dict[NodeID, list[_Peer]] = {}
            for peer in self._peers:
                peer.ka_wanted_ms = None
                if self._mlo_ready_link(peer):
                    live.setdefault(peer.authenticated_id, []).append(peer)
            # A routed path is a way to reach an identity too, so an identity
            # we hold one of is an identity a bundle could exist for — even
            # with no direct link at all (MRLO), and beside one (HMLO). The
            # bundle does not have to be told which kind a member is: it reads
            # three numbers off each and `_member_peer` turns whichever it
            # picked back into a link to send down.
            paths: dict[NodeID, list] = {}
            for target in self._paths.targets() if self._route_hold <= 0 else ():
                usable = [path for path in self._paths.live(target)
                          if self._link_to(path.via) is not None]
                if usable:
                    paths[target] = usable
                    live.setdefault(target, [])
            for target in [t for t in self._bundles if t not in live]:
                del self._bundles[target]
            if not self.mlo_active():
                self._bundles.clear()
                self._mlo_short.clear()   # nobody is here; ask nobody for one
                return
            now = time.monotonic()
            for target, links in live.items():
                members = list(links) + paths.get(target, [])
                if len(members) < 2:
                    # One way there is not a bundle, and must not pay for one —
                    # but it is what every bundle is made from, and nothing
                    # else in this node will ever open the second one. Say so;
                    # asking is `_mlo_dial_loop`'s, because it dials and this
                    # cannot. (A routed path is asked for elsewhere, by
                    # `_path_due`, which is the loop that can open one.)
                    self._bundles.pop(target, None)
                    if links:
                        self._want_second_link(target)
                    continue
                self._mlo_short.pop(target, None)
                bundle = self._bundles.get(target)
                if bundle is None:
                    bundle = self._bundles[target] = mlo.Bundle(self._mlo_settings)
                    while len(self._bundles) > _MAX_PEERS:
                        self._bundles.popitem(last=False)
                before = (bundle.keys, bundle.benched())
                bundle.update(
                    mlo.Candidate(key=member,
                                  mean_ms=member.quality.recent_ms(),
                                  drop=member.quality.recent_loss(),
                                  probes=member.quality.recent_probes())
                    for member in members)
                if (bundle.keys, bundle.benched()) != before:
                    self._log_bundle(target, bundle)
                for peer in links:
                    # Candidacy, not membership, is what buys the fast probe: a
                    # link only earns its place by being *measured* at that
                    # cadence, so waiting for membership first is waiting for
                    # something that can never happen. The cadence itself is
                    # the one the pair agreed, never a constant — that is the
                    # whole point of negotiating a fast *range*.
                    peer.ka_wanted_ms = self._accord_with(peer).fast_ms
                    due = now + self._keepalive_interval(peer)
                    if due < peer.ka_due:
                        peer.ka_due = due
        except Exception:
            pass

    def _log_bundle(self, target: NodeID, bundle) -> None:
        """A bundle changed: who carries, who is benched. Only on a change —
        the sweep re-forms every bundle every twenty seconds."""
        if not self.logs.enabled:
            return

        def name(member) -> str:
            label = getattr(member, "label", None)
            if label:
                return label
            return "via " + self._short_id(getattr(member, "via", None))

        self.log("bundle changed", source="mlo", topic="mlo",
                 node=self._short_id(target),
                 members=" ".join(name(m) for m in bundle.keys) or "none",
                 benched=" ".join(name(m) for m in bundle.benched()) or "none",
                 skew_ms=round(bundle.skew_ms, 1))

    # -- opening the second link a bundle is made of ------------------------
    #
    # MLO worked and *started* by accident. A bundle needs two links to one
    # identity, and a node holds one: `_ensure_route_to` stops at the first
    # address that answers, and the address-retry loop skips a node it is
    # already linked to. Neither is wrong — one link is all routing needs — so
    # the second one existed only when the pair happened to dial each other
    # over two media, or when an operator pressed "retry every address".
    #
    # So MLO asks for it. Every bound here is one the rest of the node already
    # dials under: one dial per pass, a floor between passes, a backoff per
    # identity, a book that cannot grow. And it only ever asks while somebody
    # is using this node (`mlo_active`), because the link it opens exists to be
    # probed ten times a second.

    def _want_second_link(self, target: NodeID) -> None:
        """Note that one identity is one link short of a bundle.

        Records only. `_update_bundles` also runs from the console's thread
        (`set_mlo_always`), and an asyncio event is the loop's — so the wake is
        set by the keepalive sweep, which is on the loop and is what filled
        this book in the first place."""
        if target in self._mlo_short:
            return
        self._mlo_short[target] = None
        while len(self._mlo_short) > _MLO_DIAL_TRACKED:
            self._mlo_short.popitem(last=False)

    def _mlo_second_address(self, target: NodeID) -> str | None:
        """An address of ``target`` that could carry the other half of a
        bundle, or ``None``.

        Two rules, and neither is a preference.

        **Another scheme.** Two links to one identity over one medium are
        collapsed as redundant the moment the second authenticates
        (`_redundant_links`), so dialling one is asking for the link we already
        have to be closed. This is also why a bundle is a LAN address *and* a
        punched UDP path rather than two addresses of one transport.

        **A medium that declares `mlo`.** Exactly what the link we hold had to
        prove: the second link is probed ten times a second too, and only the
        operator knows whether that is cheap on it.

        Among those, one that already failed since the last success goes
        behind every one that has not: a peer may announce an address that is
        only reachable from its own network, and taking the first every time
        would ask it alone, at every backoff, for as long as the node ran."""
        held = {self._peer_scheme(peer)
                for peer in self._direct_links_to(target)}
        failed = self._mlo_dial_log.get(target, (0, 0.0, ()))[2:3]
        failed = failed[0] if failed else ()
        candidates = []
        for uri in self._known_addresses(target):
            result = _validate_uri(uri)
            if result is None:
                continue
            scheme = result[0]
            if scheme in held:
                continue
            if not self._transport_manager.is_supported(scheme):
                continue
            try:
                if not self._transport_manager.setting(scheme, "mlo"):
                    continue
            except Exception:
                continue
            if uri not in failed:
                return uri
            candidates.append(uri)
        return candidates[0] if candidates else None

    def _note_mlo_dial(self, target: NodeID, linked: bool,
                       uri: str | None = None) -> None:
        """How the last ask went, so a second address that never answers is not
        dialled every sweep for the life of the node — and is not the one
        asked next time either (`_mlo_second_address`)."""
        if linked:
            self._mlo_dial_log.pop(target, None)
            return
        previous = self._mlo_dial_log.get(target, (0, 0.0, ()))
        failures = previous[0] + 1
        failed = tuple(previous[2]) if len(previous) > 2 else ()
        if uri is not None and uri not in failed:
            failed = (failed + (uri,))[-_MAX_ADDRESSES:]
        delay = min(_MLO_DIAL_MAX, _MLO_DIAL_MIN * (2 ** min(failures - 1, 7)))
        self._mlo_dial_log[target] = (failures, time.monotonic() + delay, failed)
        self._mlo_dial_log.move_to_end(target)
        while len(self._mlo_dial_log) > _MLO_DIAL_TRACKED:
            self._mlo_dial_log.popitem(last=False)

    async def _mlo_second_link_pass(self) -> int:
        """One bounded round of asking. Returns how many dials it made.

        Every condition is re-read here rather than trusted from the sweep that
        filled the book: a link may have gone, a second one may have arrived on
        its own, and the node may have gone back to sleep between the two."""
        made = 0
        while self._mlo_short and made < _MLO_DIAL_PER_PASS:
            target, _ = self._mlo_short.popitem(last=False)
            if not self.mlo_active():
                self._mlo_short.clear()
                return made
            links = [peer for peer in self._direct_links_to(target)
                     if self._mlo_ready_link(peer)]
            if len(links) != 1:
                continue        # gone, or a second one arrived by itself
            if time.monotonic() < self._mlo_dial_log.get(target, (0, 0.0))[1]:
                continue        # this one is serving a backoff
            uri = self._mlo_second_address(target)
            if uri is None:
                continue        # no address a bundle could be made of
            made += 1
            peer = await self._dial_uri(target, uri, _RETRY_DIAL_TIMEOUT)
            self._note_mlo_dial(target, peer is not None, uri)
            if peer is not None:
                # Candidacy is what buys the fast probe, and a bundle is formed
                # from measurements: start both now rather than at the next
                # sweep, or the pair spends twenty seconds unmeasured.
                self._update_bundles()
                self._wake_keepalive()
        return made

    def _ensure_mlo_dial(self) -> None:
        if self._mlo_dial_task is None or self._mlo_dial_task.done():
            self._mlo_dial_task = asyncio.create_task(self._mlo_dial_loop())

    async def _stop_mlo_dial(self) -> None:
        task = self._mlo_dial_task
        self._mlo_dial_task = None
        self._mlo_dial_wakeup.set()
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _mlo_dial_loop(self) -> None:
        """Ask for the second link of every identity that is one short.

        Waits on the book being filled and on nothing else: a node with no
        bundleable pair — every node with one medium, and every node nobody is
        using — never wakes here at all. The ceiling is only so that a wake
        somehow missed costs a delay rather than the feature.

        Never raises: this loop dying would mean MLO silently stopped starting,
        which is the bug it exists to fix."""
        job = self._activity.register(
            "mlo-second-link",
            "opens the second link a bundle needs, one dial at a time",
            "a keepalive sweep found a node one link short of a bundle")
        while self._running:
            self._mlo_dial_wakeup.clear()
            job.ran()
            if not self._mlo_short:
                try:
                    async with asyncio.timeout(_MLO_DIAL_IDLE_MAX):
                        await self._mlo_dial_wakeup.wait()
                except TimeoutError:
                    pass
                continue
            try:
                await self._mlo_second_link_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            # A dial is a handshake and a peer took part in asking for it: the
            # floor is what stops a node whose second address flaps from
            # buying one per sweep of this loop.
            await asyncio.sleep(_MLO_DIAL_FLOOR)

    def _member_peer(self, member, exclude: '_Peer | None' = None) -> '_Peer | None':
        """The link to actually send down for one bundle member.

        A bundle member is a *way to reach an identity*, and there are two
        kinds: a direct link, which is the link; and a routed path, which is a
        first hop — the same packet, addressed to the same id, handed to a
        different neighbour. Resolving the second one here is the whole of what
        it takes for a bundle to be hybrid, because everything above this line
        already deals in "whose turn is it"."""
        if isinstance(member, routed.Path):
            return self._link_to(member.via, exclude=exclude)
        if member is exclude or member.session is None:
            return None
        return member

    def _stripe(self, target: NodeID, peers: list['_Peer'],
                exclude: '_Peer | None' = None) -> list['_Peer']:
        """Hand the lead to whichever bundle member's turn it is.

        Sits on the send path of every packet, so the cost when nothing is
        bundled — the normal case — is one truthiness test on an empty dict.

        Keyed by the **target**, not by whatever happens to lead the list. It
        used to read `peers[0].authenticated_id`, which is the target only
        while the head is a direct link to it — true of every bundle that
        existed then, and false of every routed one (`routed.py`), where the
        head is a neighbour that is not the destination at all.

        Only the *head* is swapped. The rest of the list is what it always was:
        a fallback order, and the member that lost this turn is still in it.

        ``exclude`` is not optional in spirit: a bundle knows which ways lead to
        an identity and knows nothing about where the packet came from, so
        without it the turn could land on the very link a forward is excluding
        and send the packet straight back where it came from. The caller
        already filtered its list; this has to filter the one thing it adds."""
        if not self._bundles or not peers:
            return peers
        bundle = self._bundles.get(target)
        if bundle is None or not bundle.active:
            return peers
        # Realtime traffic is not spread: striped packets arrive out of order,
        # and whatever plays them in order waits for the slower link's — a
        # call hears that wait as jitter. It goes down the best link alone.
        if self._traffic and self._traffic.realtime(target.raw):
            return peers
        turn = bundle.next_key()
        if turn is None:
            return peers
        lead = self._member_peer(turn, exclude)
        if lead is None or lead is peers[0]:
            return peers
        return [lead] + [peer for peer in peers if peer is not lead]

    def set_traffic_profile(self, app_id: bytes, target: NodeID,
                            profile: str | None,
                            ttl: float = _traffic.DEFAULT_TTL) -> bool:
        """Say what one app's traffic to ``target`` needs, for ``ttl`` seconds:
        ``"realtime"``, ``"bulk"``, or ``None`` to take it back. Declared again
        to keep it. False when refused (an unknown profile, a full table).

        Optional by design: what it changes costs something somebody else
        pays — resends of frames that were only late, a congestion control
        that does not back off for others the way the default does — so it is
        only done for traffic an app says wants it."""
        accepted = self._traffic.declare(app_id, target.raw, profile, ttl,
                                         time.monotonic())
        if accepted:
            self._apply_traffic_profiles()
        return accepted

    def forget_traffic_profiles(self, app_id: bytes) -> None:
        """An app has gone: whatever it declared goes with it."""
        self._traffic.forget_app(app_id)
        self._apply_traffic_profiles()

    def traffic_profile(self, target: NodeID) -> frozenset:
        return self._traffic.of(target.raw)

    def _apply_traffic_profiles(self) -> None:
        """Tell every link what the traffic it carries asks of it.

        A profile is declared for a **target**, and the links that carry it are
        the links to whichever node leads the way there: the target itself when
        we hold a link to it, the first hop otherwise. Every link to that node,
        not only the best, since a bundle spreads over all of them. Run when a
        declaration changes, when a link comes up, and on the keepalive sweep
        (which is where expiry and a changed route are noticed); a link is only
        told when what it carries changed."""
        self._traffic.expire(time.monotonic())
        wanted: dict[NodeID, set] = {}
        for raw in self._traffic.targets():
            target = NodeID(raw)
            candidates = self._route_candidates(target)
            if not candidates or candidates[0].authenticated_id is None:
                continue
            wanted.setdefault(candidates[0].authenticated_id, set()).update(
                self._traffic.of(raw))
        for peer in self._peers:
            if peer.authenticated_id is None:
                continue
            want = frozenset(wanted.get(peer.authenticated_id, ()))
            if peer.traffic_profile != want:
                peer.traffic_profile = want
                medium.set_profile(peer.transport, want)

    def mlo_status(self) -> dict:
        """What multi-link operation is doing, for an operator.

        Every number here is read off the same places the decisions were made,
        never recomputed: a screen that derives a bundle's skew for itself is a
        screen that can disagree with the bundle."""
        bundles = []
        for target, bundle in self._bundles.items():
            members = [self._mlo_member_row(member, bundle)
                       for member in list(bundle.keys) + list(bundle.benched())]
            # An accord is a property of a **link**, so it is read off the
            # first member that is one. A bundle can be entirely routed, and
            # then there is no accord to show rather than one to invent.
            agreed = next((self._accord_with(member) for member in bundle.keys
                           if not isinstance(member, routed.Path)), None)
            bundles.append({
                "node": target.raw.hex(),
                "pseudo": self.pseudo_of(target),
                "active": bundle.active,
                # What the pair agreed. What each link runs at is on the
                # member row, because the medium may have taken some of it
                # back and the two are not the same claim.
                "agreed_fast_ms": agreed.fast_ms if agreed else None,
                "agreed_slow_ms": agreed.slow_ms if agreed else None,
                "skew_ms": round(bundle.skew_ms, 2),
                "apart_ms": (None if bundle.apart_ms is None
                             else round(bundle.apart_ms, 2)),
                "reorder_ms": round(bundle.reorder_ms, 2),
                "members": members,
            })
        return {
            "active": self.mlo_active(),
            "always": self._mlo_always,
            "awake": self.awake(),
            "awake_sources": self.awake_sources(),
            "skew_ms": self._mlo_settings.skew_ms,
            "drop_percent": self._mlo_settings.drop_percent,
            # What is one link short of a bundle, and the address MLO would
            # open it on. "Why is nothing bundled?" had no answer on the page
            # at all, and the honest one is usually "there is only one link to
            # that node, and I am working on it".
            "waiting": [{"node": target.raw.hex(),
                         "pseudo": self.pseudo_of(target),
                         "address": self._mlo_second_address(target)}
                        for target in list(self._mlo_short)],
            # What this node offers, and what each link actually settled on.
            # Both, because "why is this link probed every twenty seconds when
            # I asked for a hundred milliseconds" is answered by the difference
            # between them and by nothing else.
            "bounds_ms": dict(zip(("fast_min", "fast_max",
                                   "slow_min", "slow_max"),
                                  self.keepalive_bounds().as_tuple())),
            "bundles": bundles,
        }

    def _mlo_member_row(self, member, bundle) -> dict:
        """One bundle member, described as what it actually is.

        **A member is a way to reach an identity, and there are two kinds** —
        `_member_peer` says so in its own docstring: a direct link, which is a
        `_Peer`; and a routed path, which is a `routed.Path` naming a first hop.
        This read called every one of them ``peer`` and asked each for
        `remote_addr`, so the moment a node held a hybrid bundle
        (`routed.py`, MRLO/HMLO) `console_snapshot` raised `AttributeError` —
        and with it every `node.state`, which is the whole console. One name
        for two things, and the screen it fed went dark.

        A routed path measures itself (`Path.quality`), so its numbers come off
        the path. What it *rides* is the link to its first hop, which is where
        a cadence lives — there is one accord per link, not per path."""
        routed_path = isinstance(member, routed.Path)
        quality = member.quality
        # The link a cadence can be read from: a direct member is one; a routed
        # member rides the link to its first hop, which may be gone.
        link = self._link_to(member.via) if routed_path else member
        recent_ms = quality.recent_ms()
        recent_loss = quality.recent_loss()
        return {
            "scheme": "routed" if routed_path else self._peer_scheme(member),
            # Where this member goes. For a path that is the neighbour it goes
            # through, said as an id rather than an address: a first hop is a
            # node, and printing its socket would be printing the wrong thing.
            # For a link, the far end its transport reports — `remote_addr` is
            # what we *dialled*, and an accepted link dialled nothing.
            "remote": (member.via.raw.hex() if routed_path
                       else medium.endpoints(member.transport).get("remote")
                       or member.remote_addr),
            "via": member.via.raw.hex() if routed_path else None,
            "mean_ms": None if recent_ms is None else round(recent_ms, 1),
            "loss": None if recent_loss is None else round(recent_loss, 3),
            "probes": quality.recent_probes(),
            # What this link is *actually* probed at, not what the accord
            # agreed: the medium under it can take that back (`_idle_ceiling`),
            # and a screen showing the agreement beside a link running at
            # something else is a label that lies. One expression, read off the
            # same function the loop schedules with.
            "probe_ms": (round(self._keepalive_interval(link) * 1000)
                         if link is not None else None),
            "carrying": member in bundle.keys,
        }

    def set_mlo_always(self, enabled: bool) -> bool:
        """Keep bundling even when nothing is using this node."""
        self._mlo_always = bool(enabled)
        self._update_bundles()
        self._wake_keepalive()
        return self._mlo_always

    def set_mlo_settings(self, *, skew_ms: int | None = None,
                         drop_percent: int | None = None) -> dict:
        """The two numbers a bundle is judged on."""
        current = self._mlo_settings
        skew = current.skew_ms if skew_ms is None else max(1, min(10000, int(skew_ms)))
        drop = (current.drop_percent if drop_percent is None
                else max(1, min(100, int(drop_percent))))
        self._mlo_settings = mlo.MLOSettings(skew_ms=skew, drop_percent=drop)
        # Existing bundles hold the old settings object; rebuilding them is one
        # sweep's work and keeps one answer to "what is this bundle judged on".
        self._bundles.clear()
        self._update_bundles()
        return {"skew_ms": skew, "drop_percent": drop}

    def reorder_budget_ms(self, target: NodeID) -> float:
        """How far out of order packets from ``target`` may arrive.

        Zero when nothing is bundled towards it — which is not a promise of
        ordered delivery: a mesh routes, and a routed reply has never been
        obliged to arrive after the one before it. This is how much *this
        node* is deliberately adding, and an app sizing a buffer wants the
        number rather than the reassurance."""
        bundle = self._bundles.get(target)
        return bundle.reorder_ms if bundle is not None else 0.0

    # -- choosing between the links to one node ---------------------------
    #
    # A node may be reached over several media at once, and they are not
    # equally good: one of them may be losing every probe. Everywhere that used
    # to write `next(p for p in self._peers if p.authenticated_id == …)` picked
    # *the first one opened*, which with two links is a coin toss — and half
    # the traffic went down the dead one. There is one rule now, and one place
    # holding it.

    def _loss_factor(self, peer: '_Peer') -> float:
        """What losing probes does to a link's score, 0..1.

        Read off the **recent window** while it holds anything, and off the
        lifetime share only until then. Every question this factor is asked is
        about now — which of these links do I send down, is this one worth
        replacing, did the candidate beat the incumbent — and the lifetime
        share cannot answer any of them: a link that carried traffic for an
        hour and then died still shows a share near zero, because a thousand
        good probes outvote the dead ones. It was the better-behaved link on
        every screen and in every choice, right up to the point where nothing
        came back from it at all.

        ``None`` — fewer than two outcomes either way — is not "no loss" and
        not "all of it": it is unknown, and an unproven link is neither
        rewarded nor punished for being new."""
        try:
            loss = peer.quality.recent_loss()
            if loss is None:
                loss = peer.quality.loss()
        except Exception:
            return 1.0
        if loss is None:
            return 1.0
        return max(0.0, 1.0 - loss) ** _LOSS_PENALTY_EXP

    def _link_score(self, peer: '_Peer') -> float:
        """How good a live link is, 0..1 — the address score, cut by loss.

        The same score the dial order uses, so "prefer this medium", "this
        address is faster" and "this link works" are settled on one scale
        rather than by three rules that can disagree."""
        uri = peer.remote_addr
        if not uri:
            scheme = self._peer_scheme(peer)
            uri = f"{scheme}://link:1" if scheme else ""
        rtt = None if peer.last_rtt is None else peer.last_rtt * 1000.0
        return self._address_score(uri, rtt) * self._loss_factor(peer)

    def _link_to(self, target: NodeID, *,
                 exclude: '_Peer | None' = None) -> '_Peer | None':
        """The best live authenticated link to ``target``, or ``None``."""
        best, best_score = None, -1.0
        for peer in self._peers:
            if (peer is exclude or peer.authenticated_id != target
                    or peer.session is None):
                continue
            score = self._link_score(peer)
            if score > best_score:
                best, best_score = peer, score
        return best

    def _authenticated_peers(self, *, exclude: _Peer | None = None) -> list[_Peer]:
        """One live authenticated link per identity — the **best** one.

        Identities keep the order they were first seen in, so a list on a
        screen does not reshuffle itself because two links swapped rank."""
        best: dict[NodeID, _Peer] = {}
        scores: dict[NodeID, float] = {}
        order: list[NodeID] = []
        for peer in self._peers:
            if (peer is exclude or peer.authenticated_id is None
                    or peer.session is None):
                continue
            node_id = peer.authenticated_id
            held = best.get(node_id)
            if held is None:
                order.append(node_id)
                best[node_id] = peer
                continue
            # A score only ever settles a choice between two links to one
            # identity, and this runs for every routed packet over every link:
            # scoring each link as it is met was most of what forwarding cost.
            if node_id not in scores:
                scores[node_id] = self._link_score(held)
            score = self._link_score(peer)
            if score > scores[node_id]:
                best[node_id] = peer
                scores[node_id] = score
        return [best[node_id] for node_id in order]

    # -- redundant links --------------------------------------------------
    #
    # Two nodes that dial each other at the same moment end up with two links
    # each: same pair, same medium, both authenticated, both kept — because
    # nothing ever looked. The console then shows one node twice on one port,
    # the keepalive pays for both, and half the traffic goes down a link the
    # other end is not using.
    #
    # Which of the two survives cannot be decided locally: if each end drops
    # the other's, the pair is left with none. So it is decided from the two
    # identities, which both ends already know — **the canonical link is the
    # one dialled by the larger id**. Same rule as the hole punch's initiator
    # (`_complete_punch`), for the same reason: one number, one answer, no
    # exchange.
    #
    # Only same-scheme duplicates are collapsed. A node reached over both tcp
    # and udp holds one link on each and that is the point of the design; two
    # tcp links to one node is the accident.
    #
    # The rule holds only while both ends see the same two links, and that is
    # what a simultaneous dial is. It is bounded in time: the two dials cross
    # within one open-and-authenticate, which this node already bounds at
    # `_HANDSHAKE_DEADLINE`. A link much older than that when a new one
    # authenticates is not the other half of anything — it is a link the far
    # end no longer has (it restarted, its address moved, its TCP went
    # half-open) and is telling us so by dialling us again. Applying the
    # canonical rule there answered a live link by closing it, and left the
    # pair with nothing.

    def _direct_links_to(self, target: NodeID) -> list['_Peer']:
        """Every live link this node holds *to* one identity, of its own.

        The list `_authenticated_peers` reduces to one and a bundle widens back
        out, and the set `_redundant_links` collapses within. Written once
        because those are one claim — which links are this node's own way to
        that node — and two expressions for it are two chances to disagree."""
        return [peer for peer in self._peers
                if peer.authenticated_id == target and peer.session is not None
                and not peer.relay_only]

    def _redundant_links(self, peer: '_Peer') -> list['_Peer']:
        """The links that ``peer``'s arrival makes redundant, if any."""
        target = peer.authenticated_id
        scheme = self._peer_scheme(peer)
        if target is None or scheme is None or peer.probation:
            return []
        same = [p for p in self._direct_links_to(target)
                if self._peer_scheme(p) == scheme]
        if len(same) < 2:
            return []
        # A link being measured against another (address steering) is a second
        # link on purpose, and the pass that opened it closes the loser itself.
        if any(p.probation for p in same):
            return []
        we_dial = self._id.raw > target.raw
        keep = next((p for p in same if p.is_client_side == we_dial), None)
        if keep is None:
            # Both links run the same way — we dialled twice, or were dialled
            # twice. The far end sees the same pair from the other side and
            # orders them the same way, so the older one is the agreed survivor.
            keep = min(same, key=lambda p: p.connected_at)
        newest = max(same, key=lambda p: p.connected_at)
        if newest.connected_at - keep.connected_at > _HANDSHAKE_DEADLINE:
            keep = newest      # the keeper is a ghost; the newest one is proven
        return [p for p in same if p is not keep]

    def _collapse_redundant_links(self, peer: '_Peer') -> bool:
        """Close whatever ``peer`` supersedes, and say whether ``peer`` itself
        survived. Never raises, never awaits: it is called from the handshake
        handlers, which run on the receive loop.

        The answer is what the caller owes the link. A fresh link is owed the
        capability record and the four catch-up syncs — but only if it will
        still be there to use them, and ``peer`` is the loser whenever the
        canonical link already stands (see `_redundant_links` for which one
        that is). Handing them out regardless is what made a node redial a peer
        it already held and resend the whole catalogue to it: ~60 kB out and
        ~33 kB in per attempt, five attempts in twenty seconds, for a link
        closed moments later. See `gotchas.md`."""
        superseded = False
        losers = self._redundant_links(peer)
        keeper = next((p for p in self._direct_links_to(peer.authenticated_id)
                       if p not in losers
                       and self._peer_scheme(p) == self._peer_scheme(peer)),
                      None) if losers else None
        for loser in losers:
            if loser is peer:
                superseded = True
            self._spawn_closing(self._safe_stop_peer(
                loser, "redundant: another link to this node over the same "
                       f"medium is kept ({self._label(keeper) or '?'})"))
        return not superseded

    def _live_neighbors(self) -> list[NodeID]:
        """Identities we hold a live authenticated link with, nearest first."""
        ids = [p.authenticated_id for p in self._authenticated_peers()
               if p.authenticated_id is not None]
        ids.sort(key=self._id.distance)
        return ids

    def _finger_candidates(self) -> list[NodeID]:
        """Identities that would give this node a link in a distance band it
        holds too few in.

        A band is the bit length of the XOR distance to us: half the id space is
        in the farthest, a quarter in the next, and so on down to the few nodes
        nearest us. Greedy forwarding picks the neighbour nearest the target, and
        it only makes progress when every band that has nodes in it has a link —
        otherwise a packet reaches the node nearest the target *among our
        neighbours* and stops. Links bought by lookups are not spread that way:
        they are wherever the questions went.

        One identity per short band, the one seen most recently, at most
        `_FINGER_DIALS` of them, farthest band first (the one a wrong guess
        costs the most hops in)."""
        now = time.monotonic()
        linked = {p.authenticated_id for p in self._authenticated_peers()}
        held: dict[int, int] = {}
        for node_id in linked:
            band = self._id.distance(node_id).bit_length()
            held[band] = held.get(band, 0) + 1
        best: dict[int, NodeEntry] = {}
        for entry in self._routing.all_entries():
            if entry.node_id in linked or entry.node_id == self._id \
                    or self._routing.is_silent(entry):
                continue
            # One that just refused us is not offered again until its back-off
            # is over, or a band with one unwilling node in it is never filled.
            if now < self._neighbor_retry.get(entry.node_id, (0, 0.0))[1]:
                continue
            band = self._id.distance(entry.node_id).bit_length()
            if held.get(band, 0) >= self._finger_links:
                continue
            if band not in best or entry.last_seen > best[band].last_seen:
                best[band] = entry
        return [best[band].node_id for band in sorted(best, reverse=True)[:_FINGER_DIALS]]

    def _neighbor_slots(self) -> list[NodeID]:
        """The maintained set: the `_NEIGHBOR_FLOOR` XOR-nearest live links.

        These are the links the node insists on: they get the keepalive first
        and losing one puts maintenance back into its searching regime.
        """
        return self._live_neighbors()[:_NEIGHBOR_FLOOR]

    def _neighbor_cutoff(self) -> int | None:
        """Distance of the least interesting maintained slot, or None while the
        set is not full — below the floor every identity is worth having."""
        slots = self._neighbor_slots()
        if len(slots) < _NEIGHBOR_FLOOR:
            return None
        return self._id.distance(slots[-1])

    def _note_neighbor_candidate(self, node_id: NodeID) -> None:
        """A packet from ``node_id`` just came through. Remember it when it is a
        better neighbour than the worst slot we maintain, so the next
        maintenance cycle dials it and it takes that slot.

        Deliberately does *not* wake maintenance: the loop already runs every
        `_NEIGHBOR_REFRESH`, and dialling on a packet's arrival would let anyone
        who picks a source id close to ours set our dialling pace. The src id of
        a routed packet is unauthenticated — it can only ever cost one
        backed-off dial to an identity that then has to prove itself in the
        handshake (NodeID = hash of its DSA key).
        """
        if node_id == self._id:
            return
        if any(p.authenticated_id == node_id and p.session is not None
               for p in self._peers):
            return
        cutoff = self._neighbor_cutoff()
        if cutoff is not None and self._id.distance(node_id) >= cutoff:
            return
        self._neighbor_watch[node_id] = time.monotonic()
        self._neighbor_watch.move_to_end(node_id)
        while len(self._neighbor_watch) > _NEIGHBOR_WATCH_TRACKED:
            self._neighbor_watch.popitem(last=False)

    def _neighbor_promotions(self) -> list[NodeID]:
        """Watched candidates still worth dialling, nearest first. Entries that
        became live, or that a closer slot has since made uninteresting, are
        dropped here — the watch list never keeps stale work."""
        cutoff = self._neighbor_cutoff()
        live = set(self._live_neighbors())
        out: list[NodeID] = []
        for node_id in list(self._neighbor_watch):
            if node_id in live or (cutoff is not None
                                   and self._id.distance(node_id) >= cutoff):
                del self._neighbor_watch[node_id]
                continue
            out.append(node_id)
        out.sort(key=self._id.distance)
        return out[:_NEIGHBOR_TARGET]

    def _wake_neighbor_maintenance(self) -> None:
        """Something changed — look again soon, and from a clean backoff.

        Resetting here is the half that makes the backoff safe: it may grow to
        five minutes while nothing is happening, but any real event brings it
        straight back to the normal cadence."""
        if self._running:
            self._neighbor_idle_cycles = 0
            self._neighbor_wakeup.set()

    def _ensure_neighbor_maintenance(self) -> None:
        if self._neighbor_task is None or self._neighbor_task.done():
            self._neighbor_task = asyncio.create_task(
                self._neighbor_maintenance_loop())

    async def _stop_neighbor_maintenance(self) -> None:
        task = self._neighbor_task
        self._neighbor_task = None
        self._neighbor_wakeup.set()
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _neighbor_maintenance_loop(self) -> None:
        """Recover an empty node and maintain its five XOR-nearest known links.

        Two bounds sit on this loop, and both exist because of the same failure:
        a cycle asks FIND_NODE, the answer wakes the loop, and the next cycle
        starts with no delay at all — a two-node mesh sat at ~3 Mbit/s of
        certificate chains doing nothing.

        `_NEIGHBOR_MIN_INTERVAL` is the floor a wake cannot go below. The
        backoff is for the other half: a mesh smaller than `_NEIGHBOR_FLOOR`
        can never reach it, so searching never ends on its own. Cycles that
        turn up nothing new stretch the wait out to `_NEIGHBOR_IDLE_MAX`; a
        real change — a peer gained or lost, an identity we had not seen —
        wakes the loop and resets it."""
        job = self._activity.register(
            "neighbours",
            "keeps a target neighbourhood: looks up, dials, and promotes what is"
            " closer than the worst slot held",
            "a link or an identity changed, backing off while nothing does")
        while self._running:
            self._neighbor_wakeup.clear()
            job.ran()
            before = len(self._live_neighbors())
            known_before = len(self._routing.all_entries())
            try:
                await self._maintain_neighbors()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            productive = (len(self._live_neighbors()) != before
                          or len(self._routing.all_entries()) != known_before)
            self._neighbor_idle_cycles = (
                0 if productive else min(self._neighbor_idle_cycles + 1, 8))
            wait = min(_NEIGHBOR_IDLE_MAX,
                       _NEIGHBOR_REFRESH * (2 ** self._neighbor_idle_cycles))
            try:
                async with asyncio.timeout(wait):
                    await self._neighbor_wakeup.wait()
                # Woken early. Honour the floor anyway: the wake says there is
                # something to do, not that it must be done this instant.
                await asyncio.sleep(_NEIGHBOR_MIN_INTERVAL)
            except TimeoutError:
                pass

    async def _maintain_neighbors(self, *, force: bool = False) -> None:
        """Run one bounded discovery/reconnect cycle.

        Two regimes. Below `_NEIGHBOR_FLOOR` live links the node is *searching*:
        an iterative lookup refreshes its own neighborhood, then it dials the
        XOR-nearest identities it knows (with no known or discoverable identity
        there is intentionally nothing to dial). At or above the floor it is
        joined and stays quiet — no lookup, no dial — except for *promotions*:
        identities seen carrying traffic that are closer to us than the least
        interesting slot we hold. Dialling one makes it a maintained neighbour
        and pushes that worst slot out of the set.

        ``force`` runs a full searching cycle whatever we hold; join/bootstrap
        use it to populate a fresh table.
        """
        live = self._live_neighbors()
        searching = force or len(live) < _NEIGHBOR_FLOOR
        promotions = self._neighbor_promotions()
        fingers = self._finger_candidates()
        # The leaf set: the `_LEAF_SIZE` nearest nodes we know. Greedy routing
        # ends at the node nearest the target, and that node can only hand a
        # packet on if it holds a link with the target; and a lookup can only
        # find a node that its nearest neighbours know. Both need every node
        # linked to its true nearest, and a node that held three links by luck
        # of its join was known to three nodes and could be reached by nobody
        # else. While the set is not all linked, or is not what it was last
        # cycle, the cycle searches: a lookup of our own id (which is also how
        # those nodes learn of us) and a dial of what it turned up.
        leaf = [e.node_id for e in self._routing.get_closest(self._id, self._leaf_size)]
        linked = {p.authenticated_id for p in self._authenticated_peers()}
        # One that has refused three times in a row is not waited for: an entry
        # nobody can reach must not keep the node searching for ever.
        unsettled = leaf != self._leaf_last or any(
            i not in linked and self._neighbor_retry.get(i, (0, 0.0))[0] < _LEAF_GIVE_UP
            for i in leaf)
        self._leaf_last = leaf
        if not searching and not promotions and not fingers and not unsettled:
            return
        searching = searching or unsettled

        if searching and self._authenticated_peers():
            try:
                async with asyncio.timeout(_KAD_LOOKUP_TIMEOUT
                                           * _KAD_LOOKUP_MAX_ROUNDS):
                    await self.kad_lookup(self._id, k=20, alpha=3,
                                          max_rounds=_KAD_LOOKUP_MAX_ROUNDS)
            except (TimeoutError, Exception):
                pass

        now = time.monotonic()
        live_ids = {p.authenticated_id for p in self._authenticated_peers()}
        desired = list(promotions) + fingers + [i for i in leaf if i not in live_ids]
        if searching:
            desired += [entry.node_id for entry in
                        self._routing.get_closest(self._id, _NEIGHBOR_TARGET)]
        attempts = []
        seen: set[NodeID] = set()
        for node_id in desired:
            if node_id in live_ids:
                self._neighbor_retry.pop(node_id, None)
                continue
            if node_id in seen:
                continue
            seen.add(node_id)
            _, next_try = self._neighbor_retry.get(node_id, (0, 0.0))
            if now >= next_try:
                attempts.append(node_id)
        if not attempts:
            return

        results = await asyncio.gather(
            # A maintenance dial is background work: nothing is queued behind
            # it, so it gets the budget a dial actually needs rather than the
            # one sized for a packet that is waiting (`_RECOVERY_TIMEOUT`).
            *(self._ensure_route_to(node_id, _RECOVERY_TIMEOUT)
              for node_id in attempts),
            return_exceptions=True,
        )
        now = time.monotonic()
        for node_id, result in zip(attempts, results):
            if isinstance(result, _Peer) and result.session is not None:
                self._neighbor_retry.pop(node_id, None)
                continue
            failures = self._neighbor_retry.get(node_id, (0, 0.0))[0] + 1
            delay = min(_NEIGHBOR_RETRY_MAX,
                        _NEIGHBOR_RETRY_MIN * (2 ** min(failures - 1, 5)))
            self._neighbor_retry[node_id] = (failures, now + delay)
            self._neighbor_retry.move_to_end(node_id)
            while len(self._neighbor_retry) > _NEIGHBOR_RETRY_TRACKED:
                self._neighbor_retry.popitem(last=False)

    # -- getting back a node whose link just died ---------------------------
    #
    # What is chased here is the **node**, not the link: a node reached over
    # two media has lost nothing while one of them stands, and `_ensure_route_to`
    # already works down every address we hold for it and then tries a hole
    # punch, so one entry covers every way back there is.
    #
    # Only a link that was established and lost *involuntarily* enrols. A link
    # we cut ourselves is never chased: dialling back a peer we just tarpitted
    # would undo the cut and tell it what we noticed, which is the one thing
    # worth taking away from it (see `_tarpit`).

    def _note_node_lost(self, peer: '_Peer') -> None:
        """An established link died under us — chase that identity for a while.

        Never raises, never awaits: every caller is a teardown path and one of
        them is a receive loop.

        An identity already in the book keeps its schedule. Re-arming it on each
        loss would hand a peer that connects and drops a fresh dial per drop,
        and no loop driven by what a peer does may run flat out."""
        if peer.authenticated_id is not None and peer.session is not None:
            self._activity.note(
                "link", "link lost with " + peer.authenticated_id.raw.hex()[:16])
        # A bundle naming a link that has gone would keep handing it packets
        # until the next sweep. The sweep rebuilds it from what is left.
        self._forget_bundle(peer)
        # Whatever we decide below, a link just went: the addresses behind it
        # can come due again, so the retry loop's schedule is stale. The wake
        # only asks it to recompute — `_retry_pass` still applies its own rules
        # to every address, and the floor still applies to the loop.
        self._wake_address_retry()
        node_id = peer.authenticated_id
        if node_id is None or peer.session is None or node_id == self._id:
            return                      # never was a link to a node we can dial
        if peer.relay_only or peer.probation:
            return                      # not this node's link to that node
        if peer.released:
            return                      # it told us it was closing this on purpose
        if peer.tarpit_until or peer._malformed > _MAX_MALFORMED:
            return                      # we cut this one; getting it back is not a goal
        if self._cert_store.is_disowned(node_id):
            return                      # its issuer took the membership back
        if not self._running or self._link_to(node_id, exclude=peer) is not None:
            return                      # still reached — the node is not lost
        if self._reputation.direct_standing(node_id) != OK:
            return                      # what we saw ourselves says do not chase
        # Every test above had to pass for this to be a node genuinely lost
        # under us rather than a link we let go of, and that is exactly the
        # population the burst below has to be counted over: a tarpit expiring
        # and a revocation enforced are this node cutting links on purpose, and
        # counting those as evidence about our own addressing would have a node
        # re-probing STUN every time it cut an abuser.
        self._note_loss_burst(node_id)
        now = time.monotonic()
        held = self._reconnect.get(node_id)
        if held is not None:
            self._reconnect[node_id] = (held[0], held[1], now + _RECONNECT_WINDOW)
            return
        self._reconnect[node_id] = (0, now + _RECONNECT_FIRST_DELAY,
                                    now + _RECONNECT_WINDOW)
        while len(self._reconnect) > _RECONNECT_NODES_TRACKED:
            self._reconnect.popitem(last=False)
        self._reconnect_wakeup.set()
        self.log("node lost: it will be dialled again", source="peers",
                 topic="reconnect", node=self._short_id(node_id),
                 link=self._label(peer))

    def _note_loss_burst(self, node_id: NodeID) -> None:
        """Count one node lost, and re-verify our own addressing if several
        just were. Never raises, never awaits: every caller is a teardown path
        and one of them is a receive loop.

        Losing one node says that node went away. Losing three inside twenty
        seconds says something none of the three says alone — they cannot all
        have gone down together, so what moved is **us**. A lease renewed, a
        VPN dropped, a resume on another network: our local set is stale, the
        addresses we advertise are wrong, and the reconnect ladder is about to
        spend five minutes dialling patiently out of a hole.

        The monitor answers that question already; what it will not do on its
        own is answer it *now*, because an ordinary poke is rate-limited to one
        network check every `_MIN_FULL_GAP` precisely so that a peer flapping
        its link cannot make us hammer STUN. So this asks urgently, and pays
        for the privilege with a cooldown of its own — two bounds, since the
        thing that triggers it is still something a peer can do."""
        now = time.monotonic()
        self._recent_losses.pop(node_id, None)
        self._recent_losses[node_id] = now
        for lost, at in list(self._recent_losses.items()):
            if now - at > _LOSS_BURST_WINDOW:
                del self._recent_losses[lost]
        while len(self._recent_losses) > _LOSS_BURST_TRACKED:
            self._recent_losses.popitem(last=False)
        if len(self._recent_losses) < _LOSS_BURST_NODES:
            return
        # `is not None` first: the sentinel means no burst has ever been acted
        # on, and an unstarted cooldown must not read as an expired one — see
        # the initialiser.
        if (self._last_loss_burst is not None
                and now - self._last_loss_burst < _LOSS_BURST_COOLDOWN):
            return
        self._last_loss_burst = now
        self._activity.note(
            "link", "lost " + str(len(self._recent_losses))
            + " nodes at once — re-checking our own addresses")
        self._poke_net("links-lost-at-once", urgent=True)
        # Whatever the check finds, the addresses we hold for those nodes are
        # worth trying again from wherever we now are, and the reconnect book
        # is what holds them. `_on_network_change` re-announces ours if they
        # moved; it cannot know that theirs should be re-dialled.
        self._wake_address_retry()

    def _stop_chasing(self, node_id: NodeID | None) -> None:
        """Drop an identity from the book — the link is back, or there is no
        longer a reason to want it (the operator forgot the node, its issuer
        took the membership back)."""
        if node_id is not None:
            self._reconnect.pop(node_id, None)

    def _ensure_reconnect(self) -> None:
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def _stop_reconnect(self) -> None:
        task = self._reconnect_task
        self._reconnect_task = None
        self._reconnect_wakeup.set()
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        dials = list(self._reconnect_dials.values())
        for dial in dials:
            dial.cancel()
        await asyncio.gather(*dials, return_exceptions=True)

    async def _reconnect_loop(self) -> None:
        """Dial the nodes in the book as their attempts come due.

        Never raises: this loop dying would be a silent loss of recovery. It
        sleeps on the book's own next due time, so an empty book costs one
        wait rather than a tick a second."""
        job = self._activity.register(
            "reconnect",
            "dials back the nodes whose link died, on the book's own schedule",
            "a link died, or the next entry falls due")
        while self._running:
            self._reconnect_wakeup.clear()
            job.ran()
            try:
                self._reconnect_pass()      # started, never waited for
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                async with asyncio.timeout(self._reconnect_wait()):
                    await self._reconnect_wakeup.wait()
            except TimeoutError:
                pass

    def _reconnect_wait(self) -> float:
        """Seconds until the next attempt is due, never below the tick floor.

        An empty book waits the longest gap the book can ever hold rather than
        indefinitely: `_note_node_lost` wakes this loop, and the ceiling is
        only so that a wake somehow missed costs a delay and not the feature."""
        waiting = [entry[1] for node_id, entry in self._reconnect.items()
                   if node_id not in self._reconnect_dials]
        if not waiting or len(self._reconnect_dials) >= _RECONNECT_MAX_IN_FLIGHT:
            return _RECONNECT_PATIENT_MAX       # a dial that ends wakes the loop
        due = min(waiting)
        return max(_RECONNECT_MIN_TICK, due - time.monotonic())

    def _reconnect_delay(self, attempts: int, urgent: bool) -> float:
        """How long before the next attempt on an identity that did not answer.

        A ladder, and then a heartbeat. Inside the window the gap doubles per
        failure to `_RECONNECT_BACKOFF_MAX`, which is the shape of "it might be
        back any second now". Past it the answer is one flat
        `_RECONNECT_PATIENT_MAX`: two minutes of failed attempts have already
        established that this node is not coming back in a hurry, and what is
        owed to it after that is persistence, not urgency.

        Flat, and deliberately not the same ladder continued. An attempt count
        stands in for elapsed time only while attempts are cheap, and a dial is
        not: on `_RECOVERY_TIMEOUT` a node whose every address times out buys
        one attempt a minute, so the count at the end of the window says how
        expensive the dials were and not how long we have been trying. A
        cadence must not be read off a number that means something else."""
        if not urgent:
            return _RECONNECT_PATIENT_MAX
        return min(_RECONNECT_BACKOFF_MAX,
                   _RECONNECT_FIRST_DELAY * (2 ** min(attempts - 1, 10)))

    def _reconnect_due(self, now: float) -> list[NodeID]:
        """The identities to dial this pass — and the place the book is pruned.

        An entry goes when the node is reached again by any other path (an app
        dialled it, or it dialled us). The end of the window is **not** one of
        those reasons, and used to be: the identity then left the book into the
        care of a loop no stock node runs (see `_RECONNECT_PATIENT_MAX`). What
        bounds the book instead is what always bounded it — `_stop_chasing`
        (the link is back, the operator forgot the node, its membership was
        taken back) and `_RECONNECT_NODES_TRACKED` entries, LRU. Sixteen
        identities at one dial each per `_RECONNECT_PATIENT_MAX` is a cost that
        does not grow, and it is the whole of what a node that vanished for an
        afternoon costs us to be waiting for."""
        due: list[tuple[int, NodeID]] = []
        for node_id, (attempts, next_try, _urgent_until) in list(self._reconnect.items()):
            if self._link_to(node_id) is not None:
                del self._reconnect[node_id]
                continue
            if now >= next_try and node_id not in self._reconnect_dials:
                due.append((attempts, node_id))
        # Fewest failures first: nodes that never answer must not hold every
        # slot while one that would is waiting for its turn.
        due.sort(key=lambda row: row[0])
        free = max(0, _RECONNECT_MAX_IN_FLIGHT - len(self._reconnect_dials))
        return [node_id for _, node_id in due[:free]]

    def _reconnect_pass(self) -> asyncio.Future:
        """Start a dial for each node that is due, `_RECONNECT_MAX_IN_FLIGHT`
        at a time and one per node. Returns a future for the ones started; the
        loop does not wait on it, because a node that is switched off takes a
        minute to give up on and the others are not to wait for that."""
        started = []
        for node_id in self._reconnect_due(time.monotonic()):
            dial = asyncio.create_task(self._reconnect_node(node_id))
            self._reconnect_dials[node_id] = dial
            dial.add_done_callback(
                lambda _done, node_id=node_id: self._reconnect_ended(node_id))
            started.append(dial)
        return asyncio.gather(*started, return_exceptions=True)

    async def _reconnect_node(self, node_id: NodeID) -> None:
        """One attempt on one node of the book, and what it leaves in it.

        Cancelled when this machine changes network (`_wake_reconnect`): the
        entry is then already due again, and is left as it was put."""
        result = None
        error = ""
        try:
            result = await self._ensure_route_to(node_id, _RECOVERY_TIMEOUT)
        except Exception as exc:            # noqa: BLE001 — a failed attempt
            error = type(exc).__name__
        if isinstance(result, _Peer) and result.session is not None:
            self._reconnect.pop(node_id, None)
            self.log("reconnected", source="peers", topic="reconnect",
                     node=self._short_id(node_id), link=self._label(result))
            return
        held = self._reconnect.get(node_id)
        if held is None:
            return              # the link came back while we were dialling
        attempts = held[0] + 1
        # Scheduled from *after* the dial: it takes seconds, and a delay
        # counted from before would already have expired on arrival — the
        # backoff would exist on paper only.
        now = time.monotonic()
        delay = self._reconnect_delay(attempts, now < held[2])
        self._reconnect[node_id] = (attempts, now + delay, held[2])
        self.log("reconnect attempt failed", source="peers",
                 level=logbook.WARN, topic="reconnect",
                 node=self._short_id(node_id), attempts=attempts,
                 next_in_s=round(delay), error=error)

    def _reconnect_ended(self, node_id: NodeID) -> None:
        """A callback and not a `finally`: a task cancelled before its first
        step never runs one, and its node would never be dialled again."""
        self._reconnect_dials.pop(node_id, None)
        self._reconnect_wakeup.set()

    # -- this machine changed network --------------------------------------

    def _watch_route(self) -> list[str]:
        """What the monitor looks at every few seconds: where our packets leave
        from. A machine that slept is noticed on the same tick."""
        self._check_slept()
        return route_addresses()

    def _note_network_move(self, changes: dict) -> None:
        """Our own addresses changed: does that put us on another network?

        Judged on our interfaces and on the public address in front of them,
        never on what a peer says. The monitor's first look, which only confirms
        what the node started with, is not a move."""
        moved = False
        if "local_ips" in changes:
            old, new = changes["local_ips"]
            moved = list(old or self._local_ips) != list(new)
        if "public_ip" in changes:
            old, new = changes["public_ip"]
            moved = moved or bool(old and new and old != new)
        if moved:
            self._network_moved("our addresses changed")

    def _network_moved(self, why: str) -> None:
        """Start again from where we now are. Never raises, never awaits.

        Links that ran from an address we no longer hold are ended — they would
        look alive for over a minute — and the others are left alone. What the
        last network taught us about private addresses is dropped, and every node
        we are missing is dialled now, not when its back-off says so."""
        self._moved_at = time.monotonic()
        for peer in list(self._peers):
            if link_stranded(peer.local_source, medium.endpoints(peer.transport)):
                self._end_link(peer, "the address this link ran from is gone")
        self._routing.forget_local_wrong()
        self._neighbor_retry.clear()
        self._wake_neighbor_maintenance()
        self._wake_reconnect()
        self.log("this machine changed network", source="node", topic="reach",
                 why=why, dialling=len(self._reconnect))

    def _wake_reconnect(self) -> None:
        """Every node in the book is due now, from the bottom of the ladder.

        For a change on **our** side only: a loss a peer can cause keeps its
        schedule (`_note_node_lost`). A dial under way set out from an address
        that may be gone, so it is dropped and made again."""
        now = time.monotonic()
        for node_id in self._reconnect:
            self._reconnect[node_id] = (0, now, now + _RECONNECT_WINDOW)
        for dial in self._reconnect_dials.values():
            dial.cancel()
        self._reconnect_wakeup.set()

    def _network_settling(self) -> bool:
        return (self._moved_at is not None
                and time.monotonic() - self._moved_at < _NETWORK_SETTLE)

    async def find_node(self, target: NodeID) -> None:
        qid = os.urandom(_QID_LEN)
        for peer in self._peers:
            packet = Packet.create(FIND_NODE, self._id.raw,
                                   NodeID(b"\xff" * 20).raw, target.raw + qid)
            await peer.send(packet)

    async def initiate_handshake(self, peer: _Peer) -> None:
        kem_pub, kem_secret = self._identity.generate_kem_keypair()
        peer.pending_kem_secret = kem_secret
        dsa_pub   = self._identity.dsa_public_key
        challenge = peer.received_challenge if peer.received_challenge is not None else os.urandom(32)
        chain     = self._cert_store.get_chain_to_root(self._id) or []
        signature = self._identity.sign(challenge + kem_pub + dsa_pub)
        payload   = _encode_handshake(kem_pub, dsa_pub, chain, signature)
        packet    = Packet.create(HANDSHAKE, self._id.raw,
                                  NodeID(b"\xff" * 20).raw, payload)
        await peer.send(packet)

    async def _wait_for_peer_authenticated(self, peer: _Peer,
                                            target: NodeID,
                                            timeout: float) -> bool:
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            if peer not in self._peers:
                return False
            if peer.authenticated_id == target and peer.session is not None:
                return True
            if peer.answered_as is not None and peer.answered_as != target:
                return False
            if asyncio.get_event_loop().time() >= deadline:
                return False
            await asyncio.sleep(_AUTH_POLL_INTERVAL)

    async def _kademlia_lookup(self, target: NodeID, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        existing = self._pending_lookups.get(target)
        if existing is not None:
            try:
                await asyncio.wait_for(existing.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return self._routing.contains(target)
            if self._routing.contains(target):
                return True
            # That lookup answered a different question: it started from another
            # shortlist, at another time. Reporting its failure as ours would
            # give up on an id we never actually asked about — run our own with
            # what is left of the budget. Only once: if someone else has taken
            # the slot again meanwhile we stop, so two nodes can never chain
            # lookups into each other indefinitely.
            timeout = deadline - time.monotonic()
            if timeout <= 0 or self._pending_lookups.get(target) is not None:
                return False

        event = asyncio.Event()
        self._pending_lookups[target] = event
        try:
            try:
                async with asyncio.timeout(timeout):
                    await self.kad_lookup(target, k=20, alpha=3,
                                          max_rounds=_KAD_LOOKUP_MAX_ROUNDS)
            except TimeoutError:
                pass
            return self._routing.contains(target)
        finally:
            event.set()
            self._pending_lookups.pop(target, None)

    async def _ensure_route_to(self, target: NodeID,
                                timeout: float = _ON_DEMAND_TIMEOUT) -> _Peer | None:
        if target == self._id:
            return None
        existing = self._link_to(target)
        if existing is not None:
            return existing
        pending = self._pending_connections.get(target)
        if pending is not None:
            try:
                await asyncio.wait_for(pending.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return None
            return self._link_to(target)
        event = asyncio.Event()
        self._pending_connections[target] = event
        deadline = asyncio.get_event_loop().time() + timeout
        try:
            if not self._routing.contains(target):
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    return None
                await self._kademlia_lookup(target, remaining)
                if not self._routing.contains(target):
                    return None
            peer = await self._connect_routing(target, deadline)
            if peer is not None:
                return peer
            # Use only the remaining whole-operation budget for NAT traversal.
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return None
            return await self._punch_route_to(target, min(remaining, _PUNCH_WAIT))
        finally:
            event.set()
            self._pending_connections.pop(target, None)

    async def _punch_route_to(self, target: NodeID,
                              timeout: float = _ON_DEMAND_TIMEOUT) -> _Peer | None:
        """NAT traversal fallback: ask shared relays to coordinate a UDP hole
        punch to *target*, then wait for the punched link to authenticate.

        Requires an active UDP listener and punching enabled. Relays tried are
        bounded; a hostile or ignorant relay just wastes one wait slot."""
        if not self._punch_enabled or self._udp_server is None:
            return None
        if self.udp_port() is None:
            return None
        relays = [p for p in self._peers
                  if p.session is not None and p.authenticated_id is not None
                  and p.authenticated_id != target]
        sent = 0
        for relay in relays[:_PUNCH_MAX_RELAYS]:
            try:
                await self.request_hole_punch(relay, target)
                sent += 1
            except Exception:
                pass
        if sent == 0:
            return None
        # All requests are in flight; concurrent PUNCH_RELAY answers dedupe
        # on _punch_pending. One bounded wait covers them all.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            peer = self._link_to(target)
            if peer is not None:
                return peer
            await asyncio.sleep(_AUTH_POLL_INTERVAL)
        return None

    def _maybe_upgrade_path(self, target: NodeID, conversation: bool = True) -> None:
        """Fire-and-forget attempt to turn a relayed path into a direct link
        (direct connect first, hole punch as fallback — both inside
        _ensure_route_to). Rate-limited per target so a chatty flow doesn't
        turn into a connect/punch storm."""
        if target == self._id or target in self._pending_connections:
            return
        # Past a soft number of links, only a node that would join the set of
        # nearest neighbours is worth a direct link for the sake of a lookup:
        # every lookup answered through a relay otherwise ends in a dial, and a
        # mesh where each node dials each node it asks about is a full mesh.
        # What people say to each other still gets its direct link.
        if not conversation and len(self._peers) >= _UPGRADE_LINK_SOFT:
            cutoff = self._neighbor_cutoff()
            if cutoff is None or self._id.distance(target) >= cutoff:
                return
        now = time.monotonic()
        last = self._upgrade_last.get(target)
        if last is not None and now - last < _UPGRADE_COOLDOWN:
            return
        if len(self._upgrade_last) >= _UPGRADE_MAX_TRACKED:
            self._upgrade_last.popitem(last=False)
        self._upgrade_last[target] = now
        self._track_route_task(self._ensure_route_to(target))

    def _note_cert_hints(self, node_raw: bytes) -> None:
        """This node's answer said it will accept fingerprints.

        Learned from the answer rather than from a link negotiation, because a
        lookup is routed: the node that answers may be several hops away, and
        the features two *links* agreed on say nothing about it. Bounded and
        least-recently-answered first, like every other table fed by the
        network."""
        self._cert_hint_peers.pop(node_raw, None)
        while len(self._cert_hint_peers) >= _HINT_PEERS_MAX:
            self._cert_hint_peers.popitem(last=False)
        self._cert_hint_peers[node_raw] = True

    async def _kad_query_node(self, node_id: NodeID, target: NodeID,
                               timeout: float = 5.0) -> list[NodeEntry] | None:
        query_id = os.urandom(_QID_LEN)
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_finds[query_id] = future
        # Only to a node that has told us it understands them. A build that has
        # not heard of fingerprints checks the payload length exactly and drops
        # anything longer, so asking one of those with a tail is not a wasted
        # few hundred bytes — it is a lookup that never happens.
        tail = b""
        if node_id.raw in self._cert_hint_peers:
            tail = _encode_cert_hints(self._cert_store.fingerprints(_CERT_HINT_MAX))
        # Addressed to node_id and routed: a direct peer gets it in one hop, an
        # id reachable only through relays gets it multi-hop. The FOUND_NODE
        # reply routes back to us the same way.
        packet = Packet.create(FIND_NODE, self._id.raw, node_id.raw,
                               target.raw + query_id + tail)
        try:
            await self._route_outbound(packet)
            return await asyncio.wait_for(asyncio.shield(future), timeout)
        except (asyncio.TimeoutError, Exception):
            # Unanswered: whatever first hop we used is not carrying traffic to
            # this id any more. Forget it so the next try re-picks by proximity.
            # `None`, not an empty list: a node that answers with nothing has
            # still answered, and telling the two apart is what lets the caller
            # stop asking after an id that never once replied.
            self._forget_route_hint(node_id)
            return None
        finally:
            self._pending_finds.pop(query_id, None)
            if not future.done():
                future.cancel()

    async def kad_lookup(self, target: NodeID, k: int = 20, alpha: int = 3,
                         max_rounds: int = 10) -> list[NodeID]:
        shortlist: set[NodeID] = {e.node_id for e in self._routing.get_closest(target, k)}
        for p in self._peers:
            if p.authenticated_id is not None and p.session is not None:
                shortlist.add(p.authenticated_id)
        queried: set[NodeID] = set()
        answered: set[NodeID] = set()
        best_answered: NodeID | None = None
        for _ in range(max_rounds):
            candidates = sorted(
                (nid for nid in shortlist if nid not in queried),
                key=lambda n: target.distance(n),
            )[:alpha]
            if not candidates:
                break
            queried.update(candidates)
            results = await asyncio.gather(
                *[self._kad_query_node(nid, target) for nid in candidates],
                return_exceptions=True,
            )
            # Who answered, and who never does. An empty answer is still an
            # answer — a node with nothing to say about this target has said so
            # — which is why `_kad_query_node` distinguishes `[]` from `None`.
            for node_id, result in zip(candidates, results):
                if isinstance(result, list):
                    self._routing.note_answered(node_id)
                    answered.add(node_id)
                else:
                    self._routing.note_unanswered(node_id)
            self._note_answer_overlap(candidates, results)
            for r in results:
                if isinstance(r, list):
                    for entry in r:
                        # An id we have stopped asking (`is_silent`) is not
                        # asked again because a peer still names it: peers
                        # name a node long after it has gone.
                        known = self._routing.get(entry.node_id)
                        if (entry.node_id != self._id
                                and (known is None
                                     or not self._routing.is_silent(known))):
                            shortlist.add(entry.node_id)
            sorted_ids = sorted(shortlist, key=lambda n: target.distance(n))[:k]
            shortlist = set(sorted_ids)
            # Kademlia's end, not "the closest name stopped changing": that one
            # stops on the round whose candidates were all offline, which in a
            # sparse table with churn is most rounds (`scale.md`, point 1).
            # Stop when the closest node that *answered* did not improve and
            # nothing left to ask is closer than it.
            if target in answered:
                break
            closest = (min(answered, key=lambda n: target.distance(n))
                       if answered else None)
            if closest is not None and closest == best_answered and all(
                    target.distance(n) > target.distance(closest)
                    for n in shortlist if n not in queried):
                break
            best_answered = closest
        return sorted(shortlist, key=lambda n: target.distance(n))

    def _note_answer_overlap(self, asked, results) -> None:
        """Rule E2: whose answer to this question shared almost nothing with
        anybody else's.

        Only ever asked once a round has already gone out to several peers, so
        it costs the lookup nothing it was not already doing: the answers are in
        hand and the comparison is a set intersection over at most a few dozen
        ids, on the timer of a lookup rather than of a packet.

        Three restrictions, all of them about accusing the right node:

        *An answer of fewer than `MIN_ANSWER_SIZE` ids is not judged.* Two
        honest nodes may name two different closest candidates, and there is
        nothing to disagree about yet.

        *Only a peer we hold a direct link to is counted.* An answer that
        reached us through relays was handled by nodes other than the one that
        signed it, and charging the far end for what the path did would name
        whoever is innocent.

        *Overlap is measured as a share, not as emptiness.* A peer steering us
        into a region it controls can always pad its answer with one id
        everybody knows, and a test for an empty intersection is cleared by
        exactly that."""
        answers = [(node_id, {e.node_id for e in entries})
                   for node_id, entries in zip(asked, results)
                   if isinstance(entries, list) and entries]
        if len(answers) < 2:
            return          # one answer is not disjoint from anything
        for index, (node_id, mine) in enumerate(answers):
            if len(mine) < behaviour.MIN_ANSWER_SIZE:
                continue    # two nodes may legitimately name two closest ids
            peer = self._link_to(node_id)
            if peer is None or peer.authenticated_id is None:
                continue
            others: set = set()
            for other, (_id, theirs) in enumerate(answers):
                if other != index:
                    others |= theirs
            if not others:
                continue
            peer.answers_judged += 1
            if len(mine & others) / len(mine) < behaviour.DISJOINT_OVERLAP:
                peer.answers_disjoint += 1

    async def bootstrap(self) -> None:
        """Kademlia join: advertise own addresses then iteratively populate routing table."""
        if not self._authenticated_peers():
            await self._maintain_neighbors(force=True)
        if not self._authenticated_peers():
            return
        for peer in list(self._peers):
            if peer.session is not None and self._addresses:
                await self.ping(peer)
        await self._maintain_neighbors(force=True)

    def _learn_reverse_path(self, peer: _Peer, packet: Packet) -> None:
        """A routable packet just arrived from ``packet.src_id`` over ``peer``:
        that link is a path back to that node id which *demonstrably carries
        traffic*. XOR proximity is only a guess about an overlay we may not have
        finished learning, so replies (FOUND_NODE, ECHO_REPLY, the E2E ack, DATA)
        used to be routed by a fresh guess that could walk into a dead end while
        the request's own path sat unused. Remember the ingress link instead.

        Only ever *reorders* peers we have already authenticated, so it can
        never introduce an unauthenticated next hop; bounded and TTL'd, and
        dropped again as soon as a query through it goes unanswered."""
        if peer.authenticated_id is None or packet.dst_id == _BROADCAST_ID:
            return
        src = NodeID(packet.src_id)
        if src == self._id:
            return
        if peer.authenticated_id == src:
            # We have the link ourselves; any hint could only be a longer path.
            self._route_hints.pop(src, None)
            return
        # Traffic from a node we have no link to: it may be a better neighbour
        # than the worst slot we maintain (see _note_neighbor_candidate).
        self._note_neighbor_candidate(src)
        self._route_hints[src] = (peer.authenticated_id, time.monotonic())
        self._route_hints.move_to_end(src)
        while len(self._route_hints) > _ROUTE_HINT_MAX:
            self._route_hints.popitem(last=False)

    def _forget_route_hint(self, target: NodeID) -> None:
        """Drop the learned first hop for ``target``. Called when a routed query
        through it goes unanswered, so the next attempt falls back to XOR
        proximity instead of retrying a hop that went dark (or is lying)."""
        self._route_hints.pop(target, None)

    def _forget_hints_via(self, node_id: NodeID | None) -> None:
        """Forget every hint whose first hop was ``node_id`` — that link is gone,
        so the paths behind it are no longer known to work."""
        if node_id is None:
            return
        for target in [t for t, (via, _) in self._route_hints.items()
                       if via == node_id]:
            del self._route_hints[target]

    def _route_hint_peer(self, target: NodeID,
                         exclude: _Peer | None = None) -> _Peer | None:
        """The live peer a packet from ``target`` last reached us through."""
        hint = self._route_hints.get(target)
        if hint is None:
            return None
        via, seen_at = hint
        if time.monotonic() - seen_at > _ROUTE_HINT_TTL:
            del self._route_hints[target]
            return None
        return self._link_to(via, exclude=exclude)

    # -- routed paths: measured, not assumed --------------------------------
    #
    # See `routed.py` for why this exists. What lives here is the half that
    # needs a mesh: sending the probe, charging the ones nobody answered, and
    # handing the send path first hops it has evidence about.

    def _note_path_interest(self, target: NodeID) -> None:
        """Something addressed this id through the mesh. Never raises: this is
        on the send path of every routed packet."""
        try:
            self._paths.note_interest(target)
            if not self._paths.has(target):
                self._path_wakeup.set()
        except Exception:
            pass

    def _path_first_hops(self, target: NodeID) -> list[NodeID]:
        """First hops worth *trying* for this id, best guess first.

        The book holds what has been measured; this is where a new candidate
        comes from, and it is deliberately the same two guesses the send path
        used to rely on alone — the peer traffic from that id last arrived
        through, then XOR proximity. A guess is a fine way to pick something to
        measure. It was only ever a bad way to pick something to send down."""
        out: list[NodeID] = []
        hint = self._route_hints.get(target)
        if hint is not None and time.monotonic() - hint[1] <= _ROUTE_HINT_TTL:
            out.append(hint[0])
        for peer in self._authenticated_peers():
            node_id = peer.authenticated_id
            if node_id is None or node_id == target or node_id in out:
                continue
            out.append(node_id)
        # A hop we have already given up on for this id is not a candidate
        # again yet. Without that, the pass that drops a dead path re-opens it
        # on the next one — the thing that chose it has not changed and cannot,
        # so giving up has to be remembered or it is a loop rather than a
        # decision.
        out = [node_id for node_id in out
               if not self._paths.shunned(target, node_id)]
        return sorted(out, key=target.distance)[:routed.MAX_PER_TARGET]

    def _measured_first_hops(self, target: NodeID,
                             exclude: '_Peer | None' = None) -> list['_Peer']:
        """The peers to send down for this id, in the order the measurements
        put them. Empty when nothing has been measured, which is the normal
        state of an id nobody is routing to — and is why this costs one dict
        lookup on the packet path."""
        if not self._paths.has(target):
            return []
        if all(path.unproven() for path in self._paths.live(target)):
            # Opened, probed at best, answered on never. Sent down as if it had
            # been measured, the first message of a conversation went to a
            # neighbour with no way there, and nobody told the sender.
            return []
        out: list[_Peer] = []
        lead = self._route_lead(target)
        if lead is not None:
            peer = self._link_to(lead, exclude=exclude)
            if peer is not None:
                out.append(peer)
        for path in self._paths.live(target):
            peer = self._link_to(path.via, exclude=exclude)
            if peer is not None and peer not in out:
                out.append(peer)
        return out

    def set_link_budget(self, *, leaf_size: int, finger_links: int, idle_minutes: int) -> dict:
        """How many links this node holds for good, and how long it keeps the
        others. See `_prune_idle_links`. Bounded here, so a setting that is
        wrong costs a refusal and not a mesh."""
        leaf, fingers, idle = int(leaf_size), int(finger_links), int(idle_minutes)
        if not 2 <= leaf <= 32:
            raise ValueError("between 2 and 32 nearest nodes")
        if not 1 <= fingers <= 4:
            raise ValueError("between 1 and 4 links per band")
        if not 0 <= idle <= 1440:
            raise ValueError("between 0 and 1440 minutes")
        self._leaf_size, self._finger_links, self._link_idle = leaf, fingers, idle * 60.0
        self._wake_neighbor_maintenance()
        return {"leaf_size": leaf, "finger_links": fingers, "idle_minutes": idle}

    def set_route_hold(self, seconds: float) -> float:
        """How long a routed identity keeps its first hop; 0 spreads it over
        every measured path. See `_route_lead`."""
        value = float(seconds)
        if not 0 <= value <= _ROUTE_HOLD_MAX:
            raise ValueError(f"between 0 and {int(_ROUTE_HOLD_MAX)} seconds")
        self._route_hold = value
        self._route_leads.clear()
        self._update_bundles()
        return self._route_hold

    def _route_lead(self, target: NodeID, now: float | None = None) -> NodeID | None:
        """The first hop a routed identity is sent through, held for a while.

        Spread over every relay that measures well, a conversation changes way
        with every packet. Held, one hop carries it for `_route_hold` seconds, then
        it moves to another healthy one if there is one — a relay that keeps a
        conversation for ever is a relay that sees all of it. A hop that stops
        delivering (dead, or losing more than a link may) is left at once,
        whatever the hold says. ``None`` while nothing is measured, or with the
        hold at zero, where the bundle spreads the traffic instead."""
        if self._route_hold <= 0:
            return None
        live = [path for path in self._paths.live(target)
                if self._link_to(path.via) is not None]
        if not live:
            self._route_leads.pop(target, None)
            return None
        stamp = time.monotonic() if now is None else now
        healthy = [path for path in live
                   if (path.loss() or 0.0) <= _LOSS_RESCUE_SHARE]
        held = self._route_leads.get(target)
        if held is not None:
            via, since = held
            current = next((path for path in healthy if path.via == via), None)
            if current is not None:
                if stamp - since < self._route_hold:
                    return via
                others = [path for path in healthy if path.via != via]
                if not others:
                    self._route_leads[target] = (via, stamp)
                    return via
                return self._lead_through(target, others[0].via, stamp, "rotated")
        pick = (healthy or live)[0]
        return self._lead_through(target, pick.via, stamp,
                                  "failover" if held is not None else "chosen")

    def _lead_through(self, target: NodeID, via: NodeID, now: float,
                      why: str) -> NodeID:
        self._route_leads.pop(target, None)
        self._route_leads[target] = (via, now)
        while len(self._route_leads) > _ROUTE_LEADS_TRACKED:
            self._route_leads.popitem(last=False)
        if why != "chosen":
            self._activity.note("route", f"route to {target.raw.hex()[:16]} "
                                f"now through {via.raw.hex()[:16]} ({why})")
        if self.logs.enabled:
            self.log("route held", source="peers", topic="route",
                     node=self._short_id(target), via=self._short_id(via),
                     why=why, hold_s=round(self._route_hold))
        return via

    async def _probe_path(self, path) -> bool:
        """One ECHO to the target, forced down this path's first hop.

        Forced: `_route_outbound` would pick a hop for itself, and then the
        measurement would be about whatever it picked rather than about this
        path. The reply comes back by whatever route the far end chooses — see
        `routed.py` for why that is the question worth asking.

        Never raises. Returns whether an answer came back in time; a probe that
        did not is left pending and charged as lost by `_charge_lost_probes`,
        which is how a link's window learns the same thing."""
        peer = self._link_to(path.via)
        if peer is None:
            self._paths.drop(path.target, path.via)
            return False
        qid = os.urandom(_QID_LEN)
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        while len(self._pending_echo) >= _PENDING_ECHO_MAX:
            _, (_, old) = self._pending_echo.popitem(last=False)
            if not old.done():
                old.cancel()
        self._pending_echo[qid] = (path.target, future)
        path.sent(qid, time.monotonic())
        try:
            await peer.send(Packet.create(ECHO_REQUEST, self._id.raw,
                                          path.target.raw, qid))
            await asyncio.wait_for(asyncio.shield(future), _PATH_PROBE_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception:
            return False
        finally:
            self._pending_echo.pop(qid, None)
            if not future.done():
                future.cancel()
        path.answered(qid, time.monotonic())
        self._paths.forgive(path.target, path.via)
        return True

    def _charge_lost_probes(self, now: float) -> None:
        """Charge every routed probe nobody answered in time.

        Without it a path that answers nothing never *loses* anything — the
        window only ever grows by answers, so a broken path reads as a quiet
        one, which is precisely the confusion this whole mechanism exists to
        end (the same trap `_link_keepalive_loop` fixed for links)."""
        for target in self._paths.targets():
            for path in self._paths.paths(target):
                path.quality.expire(now, _PATH_PROBE_TIMEOUT)

    def _path_due(self, now: float) -> list:
        """The paths to probe this pass, and the ones to open first.

        Opening comes first deliberately: an id we are routing to with no path
        at all is the case that hurts, and a pass that spent its whole budget
        re-probing three healthy paths would never get to it."""
        due = []
        for target in self._paths.warm(now=now):
            held = [path for path in self._paths.paths(target)]
            # A healthy direct link changes what this identity is owed, not
            # whether it is owed anything: one warm standby, probed on the
            # slower clock, is what makes losing that link instant instead of a
            # reconnect. Everything else — no direct link, or one that is
            # failing — wants as many measured ways there as it can have, as
            # often as they can be had.
            direct = self._link_to(target)
            standby = direct is not None and not self._link_is_failing(direct)
            wanted = 1 if standby else routed.MAX_PER_TARGET
            interval = _PATH_STANDBY_INTERVAL if standby else _PATH_PROBE_INTERVAL
            opened = None
            if len(held) < wanted:
                names = {path.via.raw for path in held}
                for via in self._path_first_hops(target):
                    if via.raw in names or self._link_to(via) is None:
                        continue
                    due.append(self._paths.ensure(target, via))
                    opened = via.raw
                    break       # one new path per identity per pass
            for path in held:
                if path.via.raw == opened:
                    continue    # opened a line above, and queued there
                if now - path.probed_at >= interval:
                    due.append(path)
        return due[:_PATH_PROBES_PER_PASS]

    async def _path_pass(self) -> int:
        """One bounded round: charge the silent, probe what is due, drop what
        gave up. Returns how many probes went out."""
        now = time.monotonic()
        self._charge_lost_probes(now)
        for target in self._paths.targets():
            for path in self._paths.reap(target):
                self._activity.note(
                    "route", "gave up on reaching "
                    + path.target.raw.hex()[:16] + " through "
                    + path.via.raw.hex()[:16])
        due = self._path_due(time.monotonic())
        if not due:
            return 0
        # Concurrently: each probe is bounded by `_PATH_PROBE_TIMEOUT`, and
        # four of them one after another is half a minute of a pass for a node
        # whose paths are all broken — which is exactly when it must be quick.
        await asyncio.gather(*(self._probe_path(path) for path in due),
                             return_exceptions=True)
        return len(due)

    def _ensure_path_probe(self) -> None:
        if self._path_task is None or self._path_task.done():
            self._path_task = asyncio.create_task(self._path_loop())

    async def _stop_path_probe(self) -> None:
        task = self._path_task
        self._path_task = None
        self._path_wakeup.set()
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _path_loop(self) -> None:
        """Keep the routed paths of the ids we are talking to measured.

        Waits on there being any such id and on nothing else: a node whose
        every conversation is a direct link never wakes here.

        Never raises: this loop dying takes failover with it, silently, and
        silently is how this whole class of failure presented in the first
        place."""
        job = self._activity.register(
            "routed-paths",
            "probes the ways through the mesh to the nodes this one is talking"
            " to, so a relay that stops delivering is replaced rather than"
            " trusted",
            "a packet was routed to an id we hold no measured path to")
        while self._running:
            self._path_wakeup.clear()
            job.ran()
            if not self._paths.warm():
                try:
                    async with asyncio.timeout(_PATH_IDLE_MAX):
                        await self._path_wakeup.wait()
                except TimeoutError:
                    pass
                continue
            try:
                await self._path_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            # A pass is driven by what this node is asked to route, so it needs
            # the same floor every other such loop has (gotchas §12).
            await asyncio.sleep(_PATH_FLOOR)

    def _route_candidates(self, target: NodeID,
                          exclude: _Peer | None = None) -> list[_Peer]:
        # nsmallest, not a full sort: this runs per forwarded packet, and the
        # ordering rules below are what matter — a direct link to the target
        # leads, then observed traffic, then XOR proximity (gotchas §11).
        peers = heapq.nsmallest(
            _ROUTE_SEND_FANOUT, self._authenticated_peers(exclude=exclude),
            key=lambda peer: (
                0 if peer.authenticated_id == target else 1,
                target.distance(peer.authenticated_id),
            ))
        # A direct link to the target is the shortest path that exists and keeps
        # the lead. Failing that, a first hop we have **measured** leads over
        # one we guessed: `_route_hints` is where traffic happened to arrive
        # from and XOR distance is a claim about topology, and neither can see
        # a relay that accepts packets and drops them. See `routed.py`.
        if not peers or peers[0].authenticated_id != target:
            measured = self._measured_first_hops(target, exclude=exclude)
            if measured:
                chosen = {p.authenticated_id for p in measured}
                peers = measured + [p for p in peers
                                    if p.authenticated_id not in chosen]
            else:
                hint = self._route_hint_peer(target, exclude=exclude)
                if hint is not None:
                    peers = [hint] + [p for p in peers
                                      if p.authenticated_id != hint.authenticated_id]
        # Whichever link leads, a bundle to that identity takes its turn. This
        # is the one place traffic is spread, so "which link do I send down" has
        # one answer whether the packet is ours or somebody else's — and
        # `_authenticated_peers` above has already reduced each identity to its
        # best link, which is exactly the list a bundle exists to widen again.
        return self._stripe(target, peers[:_ROUTE_SEND_FANOUT], exclude)

    def _check_slept(self) -> None:
        """End every link if this machine just slept past their far ends.

        The monotonic clock every timer here runs on stops while the machine
        sleeps; the boot clock does not, and the gap between the two grows by
        exactly the time spent asleep. Without this, every link looks as fresh
        on waking as when the machine dozed off, and traffic goes down it until
        its own horizon runs out — measured, again, from the wake.

        Past `_SLEEP_ENDS_LINKS` there is nothing to probe: the far ends have
        already let these links go, so they are ended here as the losses they
        are, and the reconnect book dials the nodes again at once. Where the
        boot clock does not exist this does nothing, and the links time out as
        they always did."""
        total = _slept_total()
        if total is None:
            return
        mark, self._slept_mark = self._slept_mark, total
        if mark is None or total - mark < _SLEEP_ENDS_LINKS:
            return
        slept = total - mark
        peers = list(self._peers)
        self.log("the machine slept: its links are gone at the far end",
                 source="node", level=logbook.WARN, topic="link",
                 slept_s=round(slept), links=len(peers))
        for peer in peers:
            self._end_link(peer, f"this machine slept {slept:.0f} s, past the far end's"
                                 " horizon for a silent link")
        self._network_moved("woke from sleep")
        self._poke_net("woke-from-sleep", urgent=True)

    def _drop_failed_peer(self, peer: _Peer, exc: BaseException | None = None) -> None:
        """A send to this peer failed: take it out of routing *now*, tear the
        link down in the background.

        Called from `_send_to_candidates`, which runs in some *other* peer's
        receive loop. `peer.stop()` waits up to `_PEER_STOP_TIMEOUT` and then
        closes the transport, and a forward tries up to `_ROUTE_SEND_FANOUT`
        candidates — so doing it inline let one packet freeze an unrelated link
        for ten seconds (gotchas §10). Removing it from `self._peers`
        synchronously is what matters for correctness: the next
        `_route_candidates` must not pick it again."""
        reason = "a send failed"
        if exc is not None:
            reason += f": {type(exc).__name__} {' '.join(str(exc).split())[:80]}"
        self._end_link(peer, reason.strip())

    def _end_link(self, peer: _Peer, reason: str) -> None:
        """Out of routing now, torn down in the background, chased if it was
        a node's link. Never awaits: callers are receive loops and timers."""
        self._log_link_end(peer, reason)
        if peer in self._peers:
            self._peers.remove(peer)
        self._forget_hints_via(peer.authenticated_id)
        if peer.authenticated_id is not None:
            self._paths.forget_via(peer.authenticated_id)
        self._note_node_lost(peer)
        self._wake_neighbor_maintenance()
        self._spawn_closing(self._safe_stop_peer(peer))

    async def _send_to_candidates(self, packet: Packet, candidates: list[_Peer],
                                  *, decrement: bool = False) -> _Peer | None:
        outgoing = packet.with_decremented_ttl() if decrement else packet
        for peer in candidates:
            try:
                await peer.send(outgoing)
                if packet.type in _CONVERSATION_TYPES:
                    peer.last_used = time.monotonic()
                return peer
            except LinkBusy:
                # Full, not gone: the next candidate gets the packet and this
                # link keeps everything it already carries. Tearing it down
                # here is what turned load into instability — a congested
                # queue became a dropped link, a reconnect, a catch-up burst
                # of every announce we hold, and a queue congested again.
                self._log_throttled(
                    ("busy", self._serial(peer)), "a link was too busy to take a packet",
                    level=logbook.WARN, topic="link",
                    node=self._short_id(peer.authenticated_id), link=self._label(peer),
                    type=MESSAGE_NAMES.get(packet.type, f"0x{packet.type:02x}"))
            except Exception as exc:
                self._drop_failed_peer(peer, exc)
        return None

    def _track_route_task(self, coro) -> bool:
        """Run background route work under a hard cap, tracked so stop() can
        cancel it — an untracked task awaiting a dial outlives teardown."""
        if not self._running or len(self._deferred_routes) >= _MAX_DEFERRED_ROUTES:
            coro.close()
            return False
        task = asyncio.ensure_future(coro)
        self._deferred_routes.add(task)
        task.add_done_callback(self._deferred_routes.discard)
        return True

    def _defer_route(self, packet: Packet, *, decrement: bool = False,
                     exclude: _Peer | None = None) -> None:
        """Acquire a route for ``packet`` in the background, then send it.

        Called from a peer's receive loop, where awaiting ``_ensure_route_to``
        inline stalls the link for the whole on-demand budget — and deadlocks
        outright when the lookup it starts can only be answered over that same
        link. Bounded: past ``_MAX_DEFERRED_ROUTES`` in flight the packet is
        dropped, exactly as an unroutable packet always was."""
        self._track_route_task(
            self._deferred_route_task(packet, decrement, exclude))

    async def _deferred_route_task(self, packet: Packet, decrement: bool,
                                   exclude: _Peer | None) -> None:
        target = NodeID(packet.dst_id)
        try:
            peer = await self._ensure_route_to(target)
        except asyncio.CancelledError:
            raise
        except Exception:
            peer = None
        if not self._running:
            return
        # Acquisition may also have exposed a new relay even when the target
        # itself stayed undiallable, so fall back to the refreshed neighbor set.
        candidates = ([peer] if peer is not None and peer is not exclude
                      else self._route_candidates(target, exclude=exclude))
        await self._send_to_candidates(packet, candidates, decrement=decrement)

    async def _stop_deferred_routes(self) -> None:
        tasks = list(self._deferred_routes)
        self._deferred_routes.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _route_outbound(self, packet: Packet, *,
                              blocking: bool = True) -> _Peer | None:
        """Send a packet toward its dst_id. ``blocking=False`` is mandatory for
        callers running inside a peer's receive loop: it keeps the fast path
        (send to a live candidate) and defers only the slow acquisition."""
        target = NodeID(packet.dst_id)
        peer = await self._send_to_candidates(
            packet, self._route_candidates(target))
        if peer is not None:
            # Relayed path — try to upgrade to a direct link in the
            # background (direct connect, then UDP hole punch)…
            if peer.authenticated_id != target:
                # Not towards a node we know to be gone (`is_silent`): every
                # lookup that still names one would buy a dial on each of its
                # addresses and a punch. Any other routed packet asks — a
                # lookup answered through a relay is how two nodes that only
                # share that relay come to hold a link of their own.
                known = self._routing.get(target)
                if known is None or not self._routing.is_silent(known):
                    self._maybe_upgrade_path(
                        target, conversation=packet.type in _CONVERSATION_TYPES)
                # …and for a conversation, whether or not that ever works,
                # start measuring the ways through the mesh to it. An upgrade
                # is an optimisation and may be impossible; a second *routed*
                # path is what keeps this id reachable when this first hop
                # stops delivering.
                if packet.type in _CONVERSATION_TYPES:
                    self._note_path_interest(target)
            return peer
        if not blocking:
            self._defer_route(packet)
            return None
        peer = await self._ensure_route_to(target)
        if peer is not None:
            return await self._send_to_candidates(packet, [peer])
        # Lookup/direct acquisition may expose a new relay even if the target
        # itself remains undiallable. Try the refreshed neighbor set once.
        return await self._send_to_candidates(
            packet, self._route_candidates(target))

    def _forget_e2e(self, target: NodeID) -> None:
        """Drop everything we hold for one destination, in one place.

        The four tables describe one relationship, so they have to be forgotten
        together: evicting only the queued data left an ML-KEM secret, a nonce
        and an attempt timestamp behind for a target nothing would ever mention
        again, and those three had no bound of their own."""
        self._e2e_sessions.pop(target, None)
        self._e2e_pending_kem.pop(target, None)
        self._e2e_pending_nonce.pop(target, None)
        self._e2e_pending_data.pop(target, None)
        self._e2e_attempt.pop(target, None)
        self._e2e_rekey.pop(target, None)
        self._e2e_drop_attempts(target)

    def _keep_e2e_session(self, src: NodeID, session: SessionKey) -> None:
        """File a live E2E session, evicting the least recently used if needed.

        `src` is proven against the key inside the handshake, not against the
        link it arrived on, so an adversary mints a fresh identity per handshake
        and every one of them wants an entry. A destination with data still
        queued is never the one evicted: dropping it would strand the backlog
        and the retry loop would re-handshake for it immediately."""
        if src in self._e2e_sessions:
            self._e2e_sessions[src] = session
            return
        while len(self._e2e_sessions) >= _MAX_E2E_SESSIONS:
            victim = next((nid for nid in self._e2e_sessions
                           if nid not in self._e2e_pending_data), None)
            if victim is None:
                # Every session is backing a queue. Take the oldest anyway —
                # a bound that can be switched off is not a bound.
                victim = next(iter(self._e2e_sessions))
            self._forget_e2e(victim)
        self._e2e_sessions[src] = session

    def _should_initiate_e2e(self, target: NodeID) -> bool:
        """True if we should (re)send an E2E handshake to ``target``: no session
        yet, and either none in flight or the last attempt is stale enough to
        retry. This is what makes a lost handshake self-heal instead of stranding
        queued data forever."""
        if target in self._e2e_sessions:
            return False
        last = self._e2e_attempt.get(target)
        return last is None or (time.monotonic() - last) >= _E2E_RETRY_INTERVAL

    async def _initiate_e2e_handshake(self, target: NodeID) -> None:
        nonce = os.urandom(32)
        kem_pub, kem_secret = self._identity.generate_kem_keypair()
        dsa_pub = self._identity.dsa_public_key
        cert_chain = self._cert_store.get_chain_to_root(self._id)
        if cert_chain is None:
            return
        signature = self._identity.sign(nonce + kem_pub + dsa_pub)
        payload = _encode_e2e_handshake(nonce, kem_pub, dsa_pub, cert_chain, signature)
        self._e2e_keep_replaced_attempt(target)
        self._e2e_pending_kem[target] = kem_secret
        self._e2e_pending_nonce[target] = nonce
        self._e2e_attempt[target] = time.monotonic()
        self._persist_state()
        packet = Packet.create(E2E_HANDSHAKE, self._id.raw, target.raw, payload)
        first = await self._route_outbound(packet)
        # A first contact crosses relays nobody has measured, and a relay that
        # takes packets and drops them cannot be told from a good one before it
        # has failed. A second neighbour carries the same packet (the far end
        # drops the later copy as a replay), so one such relay costs a copy
        # rather than a retry interval.
        if first is not None and first.authenticated_id != target:
            other = [p for p in self._route_candidates(target)
                     if p.authenticated_id not in (first.authenticated_id, target)]
            if other:
                await self._send_to_candidates(packet, other[:1])

    def _ensure_e2e_retry(self) -> None:
        if self._e2e_retry_task is None or self._e2e_retry_task.done():
            self._e2e_retry_task = asyncio.create_task(self._e2e_retry_loop())

    def _wake_e2e_retry(self) -> None:
        """Something changed that a stalled handshake was waiting for — data
        queued, or a route that did not exist a moment ago. Never awaits: one
        caller is a receive loop.

        Waking does not bypass the cadence. The loop still asks
        `_should_initiate_e2e`, so a link that flaps cannot turn into a
        handshake per flap; what the wake buys is the *stalled* case, where the
        last attempt is already older than the interval and the retry would
        otherwise sit out the rest of a tick that has nothing to do with it."""
        self._e2e_wakeup.set()

    def _e2e_retry_wait(self) -> float | None:
        """Seconds until the earliest queued target is worth retrying, or None
        when nothing is queued at all — which is the normal state, and the one
        the loop should spend asleep rather than scanning two empty dicts."""
        soonest: float | None = None
        now = time.monotonic()
        for target in self._e2e_pending_data:
            if target in self._e2e_sessions:
                continue
            last = self._e2e_attempt.get(target)
            due = 0.0 if last is None else max(
                0.0, last + _E2E_RETRY_INTERVAL - now)
            if soonest is None or due < soonest:
                soonest = due
                if soonest <= 0.0:
                    break
        return soonest

    async def _e2e_retry_loop(self) -> None:
        """Re-drive stalled E2E handshakes: any target with data still queued but
        no session gets its handshake re-sent on a bounded cadence. Re-initiating
        also nudges ``_route_outbound`` to look for a (possibly newly-available)
        path to the peer. Never raises.

        It sleeps on the earliest target's own due time, and on nothing at all
        when the queue is empty. The fixed tick it replaced woke every
        `_E2E_RETRY_INTERVAL` to walk two dicts that are empty whenever the node
        is healthy — and `send_data` already sends the first handshake itself,
        so the tick was never what got a message moving, only what got it moving
        again."""
        job = self._activity.register(
            "e2e-retry",
            "re-drives end-to-end handshakes for peers with data still queued",
            "data was queued, or a route appeared")
        while self._running:
            self._e2e_wakeup.clear()
            job.ran()
            # Prune bookkeeping for targets that are done (session up / no backlog).
            for t in [t for t in self._e2e_attempt
                      if t in self._e2e_sessions or t not in self._e2e_pending_data]:
                self._e2e_attempt.pop(t, None)
            for target in list(self._e2e_pending_data.keys()):
                if self._should_initiate_e2e(target):
                    try:
                        await self._initiate_e2e_handshake(target)
                    except Exception:
                        pass
            wait = self._e2e_retry_wait()
            if wait is not None and wait <= 0:
                # A target was due and the pass could not act on it — a node
                # with no chain to present cannot handshake at all, and
                # `_initiate_e2e_handshake` returns without recording an
                # attempt. Waiting the floor is what separates a retry from a
                # busy loop at one hundred percent of a core.
                wait = _E2E_RETRY_INTERVAL
            try:
                if wait is None:
                    await self._e2e_wakeup.wait()
                else:
                    async with asyncio.timeout(wait):
                        await self._e2e_wakeup.wait()
            except TimeoutError:
                pass

    async def _stop_e2e_retry(self) -> None:
        task = self._e2e_retry_task
        self._e2e_retry_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _on_new_transport(self, transport: BaseTransport) -> None:
        if len(self._peers) >= _MAX_PEERS or len(self._closing) >= _MAX_PEERS:
            await transport.close()
            return
        # Unauthenticated links get their own, smaller ceiling. Without it, 128
        # sockets that never finish a handshake take every slot — and `_dial_uri`
        # refuses to dial at all once `_peers` is full, so the node cannot even
        # re-join the mesh. The transport read timeout is no defence: any packet
        # resets it, including one the gates drop at the first test.
        if not self._make_room_for_stranger(transport):
            await transport.close()
            return
        if self._double_accept_held(transport):
            await transport.close()
            return
        peer = self._new_peer(transport, is_client_side=False)
        self._peers.append(peer)
        self._note_inbound(peer)
        self._poke_net("peer-connected")
        await peer.start(self._handle_packet)
        # Our capabilities ride the same round trip as the challenge, so the
        # negotiation costs no extra exchange and no latency. A peer that does
        # not know this message drops it and carries on, which is exactly the
        # behaviour that lets it reach a node older than itself.
        await self._announce_capabilities(peer)
        challenge = self._invite.generate_challenge()
        peer.pending_challenge = challenge
        packet = Packet.create(CHALLENGE, self._id.raw,
                               NodeID(b"\xff" * 20).raw, challenge)
        try:
            await peer.send(packet)
        except Exception as exc:
            # The far end let go between the accept and the greeting. This runs
            # in the transport's accept callback, which has nobody to hand an
            # exception to.
            self._drop_failed_peer(peer, exc)

    def _end_double_accept(self, peer: _Peer) -> None:
        """Both ends of this link accepted it: each challenged, each waits for
        the other's handshake, and neither will ever send one.

        A UDP far end that kept talking to a socket that had been through a
        restart did this — the closed-link memory that answers it with a FIN is
        in RAM, so the new process took its frames for a new connection, while
        both ends' keepalives held the link up indefinitely. Taking the dialler's
        part here instead would answer a datagram from any source address with
        a ~21 kB handshake, so the link is ended: the FIN tells the far end, and
        the next dial opens one the normal way. Never raises, never awaits.

        Ending it once is not enough when each end takes what is left of the
        last link for a new one: both challenge again, both end it again, at
        the pace of the round trip. So the address is held for a moment, and a
        link accepted from it meanwhile is closed before it says anything —
        with nothing from this end to answer, the far end has nothing to
        accept."""
        address = medium.endpoints(peer.transport)["remote"]
        if address:
            self._double_accepted.pop(address, None)
            while len(self._double_accepted) >= _DOUBLE_ACCEPT_TRACKED:
                self._double_accepted.popitem(last=False)
            self._double_accepted[address] = (time.monotonic()
                                              + _DOUBLE_ACCEPT_HOLD)
        if peer in self._peers:
            self._peers.remove(peer)
            self._note_change("links")
        self._spawn_closing(self._safe_stop_peer(
            peer, "both ends accepted this link; neither would dial"))

    def _double_accept_held(self, transport: BaseTransport) -> bool:
        """Was the last link accepted from this address one both ends
        accepted, a moment ago?"""
        if not self._double_accepted:
            return False
        address = medium.endpoints(transport)["remote"]
        until = self._double_accepted.get(address) if address else None
        if until is None:
            return False
        if time.monotonic() >= until:
            del self._double_accepted[address]
            return False
        return True

    def _unauthenticated_peers(self) -> int:
        """Links that have not proved who they are yet — virtual relay peers
        excluded, because a relayed invitation legitimately sits here for the
        length of a join."""
        return sum(1 for p in self._peers
                   if p.authenticated_id is None
                   and not isinstance(p.transport, RelayedTransport))

    @staticmethod
    def _stranger_source(transport) -> bytes:
        """What an unauthenticated link is counted under: its address, or its
        medium when that medium has none."""
        return (source_key(medium.remote_ip(transport))
                or b"medium:" + type(transport).__name__.encode())

    def _make_room_for_stranger(self, transport: BaseTransport) -> bool:
        """Room for one more link that has proved nothing, at the expense of
        whoever holds the most of them.

        Refusing the newcomer at the ceiling handed the door to the first
        thirty-two sockets that said nothing: one machine kept everybody else
        out for a minute, every minute. The oldest link of the greediest
        address goes instead, silent ones first — a real handshake takes well
        under a second, so the oldest is the least likely to be one."""
        if self._unauthenticated_peers() >= _MAX_UNAUTH_PEERS:
            self._reap_stale_unauthenticated()
        held: dict[bytes, list] = {}
        for peer in self._peers:
            if (peer.authenticated_id is None and not peer.is_client_side
                    and not isinstance(peer.transport, RelayedTransport)):
                held.setdefault(self._stranger_source(peer.transport),
                                []).append(peer)
        source = self._stranger_source(transport)
        if (len(held.get(source, ())) >= _MAX_UNAUTH_PER_SOURCE
                and not source.startswith(b"medium:")):
            crowd = held[source]
        elif self._unauthenticated_peers() >= _MAX_UNAUTH_PEERS:
            crowd = max(held.values(), key=len, default=[])
        else:
            return True
        if not crowd:
            return False            # all of them are dials of our own
        victim = min(crowd, key=lambda p: (p.counters.pkts_in > 0,
                                           p.connected_at))
        self._peers.remove(victim)
        self._note_change("links")
        self._spawn_closing(self._safe_stop_peer(
            victim, "never authenticated, and its address held the most such links"))
        return True

    def _reap_stale_unauthenticated(self) -> None:
        """Cut links that have had long enough to authenticate and have not.

        A sweep rather than a timer per peer: one bounded pass when the pressure
        is felt costs nothing at rest, and there is nothing to cancel."""
        now = time.monotonic()
        for peer in list(self._peers):
            if peer.authenticated_id is not None:
                continue
            if isinstance(peer.transport, RelayedTransport):
                continue
            if now - peer.connected_at < _HANDSHAKE_DEADLINE:
                continue
            if peer in self._peers:
                self._peers.remove(peer)
            self._spawn_closing(self._safe_stop_peer(
                peer, f"never authenticated within {_HANDSHAKE_DEADLINE:.0f} s"))

    def _reap_mute_accepted(self) -> None:
        """End links we accepted that have not sent a single packet.

        A medium's own keepalives can hold a link up indefinitely with nothing
        above them. The double-accept guard needs a challenge to react to, and
        `_reap_stale_unauthenticated` runs only at the unauthenticated ceiling,
        so a far end that never speaks is out of reach of both.

        Narrow on purpose, because some links are unauthenticated by design: a
        relay's joiner link stays so for as long as a relayed join lives — and
        talks from its first second; our own `relay_only` links are ones we
        dialled; a `RelayedTransport` is not a socket. What is left is a link
        accepted `_HANDSHAKE_DEADLINE` ago that has delivered nothing at all."""
        now = time.monotonic()
        for peer in list(self._peers):
            if (peer.authenticated_id is not None or peer.is_client_side
                    or isinstance(peer.transport, RelayedTransport)
                    or peer.counters.pkts_in
                    or now - peer.connected_at < _HANDSHAKE_DEADLINE):
                continue
            if peer in self._peers:
                self._peers.remove(peer)
                self._note_change("links")
            self._spawn_closing(self._safe_stop_peer(
                peer, f"accepted, and not one packet from it in"
                      f" {_HANDSHAKE_DEADLINE:.0f} s"))

    async def _dial_uri(self, node_id: NodeID, uri: str, timeout: float,
                        *, probe: bool = False) -> _Peer | None:
        """Dial one address of one node and require it to prove who it is.

        The single place an outgoing link is opened: the routing walk, the
        console's manual retry, the periodic retry and the latency probe all
        come through here, so they all apply the same timeout, tear a failed
        attempt down the same way, and — the reason it matters to an operator —
        record the same outcome against the same address.

        ``probe`` marks the link as a deliberate second one to a node we already
        reach (address steering): the caller closes the loser itself, so the
        duplicate reaper must not choose for it.

        Returns the authenticated peer, or ``None``. Never raises: a dial that
        fails is the normal case on a real network, not an error."""
        node_hex = node_id.raw.hex() if node_id is not None else ""
        # These three are answers too, and an operator staring at an address
        # that never connects deserves to be told which one it is rather than
        # being left with a blank row.
        result = _validate_uri(uri)
        if result is None:
            self._note_dial(node_hex, uri, "invalid")
            return None
        scheme, _ = result
        if not self._transport_manager.is_supported(scheme):
            self._note_dial(node_hex, uri, "no transport", scheme)
            return None
        if not self._may_dial(node_id, uri):
            # A medium that acts on this machine to be dialled (a spool makes
            # directories) is dialled where we were told to by our operator.
            self._note_dial(node_hex, uri, "local only", scheme)
            return None
        if self._is_own_address(uri):
            # Answered by the identity guard in `_handle_handshake_ack` — but
            # only after both halves of this node have built, sent and read a
            # 21 kB post-quantum handshake, twice, to learn what this comparison
            # knows for nothing. A real trace showed 42 kB spent on one such
            # dial. The address belongs to somebody else's entry (a node that
            # used to answer here, and whose id is still being gossiped), so it
            # is wrong for them rather than merely slow.
            self._note_dial(node_hex, uri, "wrong node",
                            "this address is this node itself")
            if node_id is not None:
                self._routing.note_wrong_address(node_id, uri, self._id)
            return None
        holder = self._address_held_by(uri, node_id)
        if holder is not None:
            # A handshake would refuse it too, but only once the far end has
            # answered and counted the new link as its own — and its reaper
            # then closes the older, healthy link to us as redundant.
            self._note_dial(node_hex, uri, "wrong node",
                            self._wrong_node_detail(uri, holder))
            self._routing.note_wrong_address(node_id, uri, holder)
            return None
        if len(self._peers) >= _MAX_PEERS:
            self._note_dial(node_hex, uri, "peer limit")
            return None
        if probe:
            # A probe is a deliberate second link; it must not be handed the
            # link another caller is opening.
            return await self._open_dial(node_id, node_hex, uri, timeout, probe)
        key = (node_hex, uri)
        shared = self._dials_in_flight.get(key)
        if shared is not None:
            try:
                async with asyncio.timeout(timeout):
                    return await asyncio.shield(shared)
            except TimeoutError:
                return None
        shared = asyncio.get_running_loop().create_future()
        self._dials_in_flight[key] = shared
        peer = None
        try:
            peer = await self._open_dial(node_id, node_hex, uri, timeout, probe)
            return peer
        finally:
            if self._dials_in_flight.get(key) is shared:
                del self._dials_in_flight[key]
            if not shared.done():
                shared.set_result(peer)

    def _may_dial(self, node_id: NodeID | None, uri: str) -> bool:
        """Everything here was named by the network, except an address this
        node was already reached at: that one came from a join of ours."""
        if self._transport_manager.dialable_from_gossip(uri):
            return True
        entry = self._routing.get(node_id) if node_id is not None else None
        return entry is not None and uri in entry.verified

    async def _open_dial(self, node_id: NodeID | None, node_hex: str, uri: str,
                         timeout: float, probe: bool) -> _Peer | None:
        """The dial itself, once `_dial_uri` has decided it is worth one."""
        peer = None
        authenticated = False
        started = time.monotonic()
        try:
            async with asyncio.timeout(timeout):
                transport = await self._transport_manager.connect(uri)
                peer = self._new_peer(transport, is_client_side=True)
                peer.probation = probe   # set before the handshake can complete
                peer.expected_id = node_id
                peer.remote_addr = uri
                self._peers.append(peer)
                await peer.start(self._handle_packet)
                if await self._wait_for_peer_authenticated(peer, node_id, timeout):
                    authenticated = True
                    self._note_dial(node_hex, uri, "connected",
                                    elapsed=time.monotonic() - started)
                    return peer
                # An address that answers as somebody else is a different
                # failure from one that never answers, and an operator reading
                # "no-answer" against an address that connected every single
                # time has been told the opposite of what happened. Name it,
                # and stop dialling it: the entry is wrong, not slow. Left in,
                # it buys a whole post-quantum handshake per pass to learn the
                # same thing — that is the shape a real trace showed.
                found = peer.answered_as
                if found is None and peer.claimed_self:
                    self._note_dial(node_hex, uri, "wrong node",
                                    "answered claiming our own identity",
                                    time.monotonic() - started)
                elif found is not None and node_id is not None and found != node_id:
                    self._note_dial(node_hex, uri, "wrong node",
                                    self._wrong_node_detail(uri, found),
                                    time.monotonic() - started)
                    self._activity.note(
                        "warn", "dropped an address of " + node_hex[:16]
                        + " — " + self._wrong_node_detail(uri, found))
                    self._routing.note_wrong_address(node_id, uri, found)
                else:
                    self._note_dial(node_hex, uri, "no-answer",
                                    "connected but never authenticated",
                                    time.monotonic() - started)
        except asyncio.TimeoutError:
            self._note_dial(node_hex, uri, "timeout", "",
                            time.monotonic() - started)
        except Exception as exc:
            self._note_dial(node_hex, uri, "refused",
                            type(exc).__name__, time.monotonic() - started)
        finally:
            if peer is not None and not authenticated:
                self._log_link_end(peer, "the dial did not reach the node it was for")
                try:
                    await peer.stop()
                except Exception:
                    pass
                if peer in self._peers:
                    self._peers.remove(peer)
        return None

    def _address_held_by(self, uri: str,
                         node_id: NodeID | None) -> NodeID | None:
        """The other node one of our authenticated links runs to at ``uri``,
        or ``None``.

        A link that authenticated there proved, against our own challenge, who
        answers at that address now; that is something we established, not a
        claim, so it is enough to know the address is not ``node_id``'s."""
        if node_id is None:
            return None
        for peer in self._peers:
            held = peer.authenticated_id
            if held is None or held == node_id:
                continue
            if uri in (peer.remote_addr,
                       medium.endpoints(peer.transport)["remote"]):
                return held
        return None

    def _wrong_node_detail(self, uri: str, found: NodeID) -> str:
        """Why this address answered as somebody else, in the words that name
        the cause rather than the symptom.

        "It answers as somebody else" is true and tells an operator nothing,
        and the overwhelmingly common cause has one shape: the address is on
        **our own public IP**, which means the node that advertised it and this
        node are behind the same NAT and only one of them can own that port.
        Saying so turns a recurring mystery into a sentence somebody can act
        on — forward a second port, or give that node a concrete listen URI."""
        if found == self._id:
            return "this address is this node itself"
        result = _validate_uri(uri)
        host = None
        if result is not None:
            hp = split_host_port(result[1])
            host = hp[0] if hp else None
        if host and self._own.knows(host):
            return ("it answers as " + found.raw.hex()[:16]
                    + " — both nodes are behind " + host
                    + ", and one port can only reach one of them")
        return "answered as " + found.raw.hex()

    async def _connect_routing(self, node_id: NodeID,
                               deadline: float) -> _Peer | None:
        """Work down a node's addresses until one of them authenticates.

        `_known_addresses` and not a second sort of `entry.addresses`: "the
        addresses we hold for this node, in the order we would try them" is one
        claim, and two expressions for it are two chances to disagree — the
        console's table, the button and this walk now cannot show one order and
        dial another.

        Each address gets the **smaller** of its fair share of what is left and
        one whole `_RETRY_DIAL_TIMEOUT`. The share is what stops a transport
        that accepts but never authenticates from hiding fresher URIs behind
        it; the cap is what stops a single dead address from eating a whole
        recovery budget (`_RECOVERY_TIMEOUT`) and leaving nothing for the punch.
        On an on-demand dial the share is the smaller of the two and nothing
        changes."""
        uris = self._known_addresses(node_id)
        for index, uri in enumerate(uris):
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return None
            longest = (_NETWORK_SETTLE_DIAL if self._network_settling()
                       else _RETRY_DIAL_TIMEOUT)
            peer = await self._dial_uri(
                node_id, uri,
                min(longest,
                    remaining / max(1, len(uris) - index)))
            if peer is not None:
                return peer
        return None

    async def _inject_peer(self, transport: BaseTransport) -> _Peer:
        """For testing only — injects a fake transport as a client-side peer."""
        peer = self._new_peer(transport, is_client_side=True)
        self._peers.append(peer)
        self._running = True
        await peer.start(self._handle_packet)
        return peer

    def _note_fault(self, where: str, exc: BaseException) -> None:
        """One swallowed failure, as a log line and as an alert. Never raises:
        `faults.note` guards this, and a guard's guard is not a place to be
        clever.

        Keyed on *where*, so a guard failing in a loop is one line saying how
        many times rather than a page of them."""
        self.logs.record("faults", f"{where} failed", level=logbook.ERROR,
                         topic="fault", fields={"error": type(exc).__name__})
        self.alerts.raise_alert(f"fault:{where}", f"{where} failed",
                                level=alerts.ERROR, source="faults",
                                detail=type(exc).__name__)

    def log(self, message: str, *, source: str = "node",
            level: str = logbook.INFO, topic: str = "", **fields) -> None:
        """Say one thing, if anybody is keeping a log. Never raises.

        The one door, for the same reason `report_abuse` is the one door for
        abuse: the node decides whether anything is kept, and a caller that had
        to ask first would be a caller that forgets to."""
        self.logs.record(source, message, level=level, topic=topic,
                         fields=fields or None)

    def _log_throttled(self, key, message: str, *, source: str = "peers",
                       level: str = logbook.INFO, topic: str = "",
                       **fields) -> None:
        """`log`, at most once per `_LOG_THROTTLE` per ``key``.

        For what can happen once per packet — a rate limit, a refused send —
        where one line per occurrence would be a flood that pushes everything
        else out of the ring. The next line for the key says how many were
        folded into the silence before it (``folded``). Free while nothing is
        kept, and bounded in keys like every other table here."""
        if not self.logs.enabled:
            return
        now = time.monotonic()
        book = self._log_folds
        entry = book.get(key)
        if entry is not None and now - entry[0] < _LOG_THROTTLE:
            entry[1] += 1
            return
        if entry is not None and entry[1]:
            fields["folded"] = entry[1]
        book[key] = [now, 0]
        book.move_to_end(key)
        while len(book) > _LOG_THROTTLE_TRACKED:
            book.popitem(last=False)
        self.log(message, source=source, level=level, topic=topic, **fields)

    @staticmethod
    def _label(link) -> str:
        """A link's name in the log (`_Peer.label`), or ``""`` for anything
        that is not one of ours. Read with `getattr`: a diagnostic runs on the
        paths it describes, and must not be the thing that fails on them."""
        return str(getattr(link, "label", "") or "")

    @staticmethod
    def _serial(link) -> int:
        return getattr(link, "serial", None) or id(link)

    @staticmethod
    def _short_id(node_id) -> str:
        raw = getattr(node_id, "raw", None)
        return raw.hex()[:16] if isinstance(raw, (bytes, bytearray)) else ""

    def _link_address(self, peer: '_Peer') -> str:
        """Where a link goes: the address we dialled, or the far end as the
        medium sees it for one we accepted."""
        dialled = getattr(peer, "remote_addr", None)
        if dialled:
            return str(dialled)[:96]
        return str(medium.endpoints(peer.transport).get("remote") or "")[:96]

    def _link_figures(self, peer: '_Peer') -> dict:
        """What a link looked like, in the numbers that say whether it worked:
        how old, how long since it last answered, what the recent window lost,
        and what its medium says about itself."""
        try:
            now = time.monotonic()
            quality = peer.quality
            loss = quality.recent_loss()
            figures = {
                "age_s": round(now - peer.connected_at, 1),
                "quiet_s": round(now - quality.answered_at, 1),
                "loss_pct": None if loss is None else round(loss * 100),
            }
            # One field, because a line carries eight: the medium's own
            # counters, zeros left out — "no retransmits" is the absence of
            # the word, and the line has room for what is not zero.
            stats = medium.stats(peer.transport)
            said = [f"{key}={value}" for key, value in stats.items()
                    if value not in (None, 0, False, "")]
            if said:
                figures["medium"] = " ".join(said)[:128]
            return figures
        except Exception:                       # noqa: BLE001 — never the reason
            return {}

    def _log_link_end(self, peer: '_Peer', why: str) -> None:
        """The one line that says a link ended, and why. Once per link.

        It used to be "link dropped", a node id and an address — and the link
        being reported had died of one of a dozen causes, from "the peer closed
        it" to "we cut it for answering nothing" to "a newer link to the same
        node replaced it", which are a dozen different investigations. The
        reason travels from whichever path ended the link (`why`), or from the
        receive loop and its medium when nobody chose to (`end_reason`)."""
        if not self.logs.enabled or getattr(peer, "end_logged", False):
            return
        try:
            peer.end_logged = True
            reason = why or peer.end_reason or "the link stopped"
            who = peer.authenticated_id
            if who is None:
                # Never authenticated: a dial or a handshake that did not
                # finish, which the dial's own line and the refusal book
                # already describe. Kept, but below the lines about links.
                self.log("unauthenticated link ended", source="peers",
                         level=logbook.DEBUG, topic="link", link=self._label(peer),
                         address=self._link_address(peer), reason=reason)
                return
            ours = bool(why) or reason == "closed by this node"
            self.log("link dropped", source="peers",
                     level=logbook.INFO if ours else logbook.WARN,
                     topic="link", node=self._short_id(who), link=self._label(peer),
                     address=self._link_address(peer), reason=reason,
                     **self._link_figures(peer))
        except Exception:                       # noqa: BLE001 — never the reason
            pass

    def _log_link_up(self, peer: '_Peer', how: str) -> None:
        """A link authenticated: who, over what, which way round."""
        now = time.monotonic()
        peer.last_used = now
        closed = self._idle_closed.pop(peer.authenticated_id, None)
        # We closed this node's link for being idle and it came back: it wants
        # it, and closing it again would only start the same cycle over.
        peer.peer_wants = closed is not None and now - closed < _PEER_WANTS_TTL
        if not self.logs.enabled:
            return
        self.log("link up", source="peers", topic="link",
                 node=self._short_id(peer.authenticated_id), link=self._label(peer),
                 address=self._link_address(peer),
                 direction="dialled" if peer.is_client_side else "accepted",
                 how=how)

    def _on_link_event(self, peer: '_Peer', message, level, fields) -> None:
        """What a link's medium says about it (`BaseTransport.note`).

        A medium is somebody else's code, so it is bounded here and not
        trusted to bound itself: `_LINK_NOTES_PER_MINUTE` lines per link, and
        the fields go through the log's own cleaning like any app's."""
        if not self.logs.enabled:
            return
        now = time.monotonic()
        budget = getattr(peer, "notes_budget", None)
        if budget is None:
            return
        if now - budget[0] >= 60.0:
            budget[0], budget[1] = now, 0
        if budget[1] >= _LINK_NOTES_PER_MINUTE:
            return
        budget[1] += 1
        # Six of the medium's own, beside the two that say which link: a line
        # carries eight (`logbook.MAX_FIELDS`). A name the line already uses is
        # not the medium's to set — it would collide, or pass for ours.
        extra = {}
        for key, value in (fields.items() if isinstance(fields, dict) else ()):
            key = str(key)[:32]
            if key not in _NOTE_RESERVED and len(extra) < 6:
                extra[key] = value
        self.log(str(message)[:160], source="transport", level=str(level),
                 topic="link", node=self._short_id(peer.authenticated_id),
                 link=self._label(peer), **extra)

    def _on_slow_handler(self, peer: '_Peer', kind: int, held: float) -> None:
        """A handler held a receive loop for `_SLOW_HANDLER` or more.

        Everything else on that link waited meanwhile, its probes included, so
        to the far end this is loss — and the one place that can tell it was
        not the network is here."""
        self._log_throttled(
            ("slow", self._serial(peer), kind),
            "a handler held the receive loop", level=logbook.WARN,
            topic="link", node=self._short_id(peer.authenticated_id),
            link=self._label(peer), type=MESSAGE_NAMES.get(kind, f"0x{kind:02x}"),
            held_s=round(held, 2))

    def alert(self, key: str, summary: str, *, level: str = alerts.WARN,
              source: str = "node", node: str = "", detail: str = "") -> None:
        """Put one problem on the board. Never raises, always on.

        Separate from `log` rather than derived from it: a log is off until
        somebody turns it on, and the conditions worth waking an operator for
        are exactly the ones nobody knew to start recording."""
        self.alerts.raise_alert(key, summary, level=level, source=source,
                                node=node, detail=detail)

    def _new_peer(self, transport, *, is_client_side: bool,
                  on_dead=None) -> _Peer:
        """Build a peer this node owns, wired to this node.

        A `_Peer` needs three things from the node it belongs to — where to
        count bytes, where to trace packets, and who to tell when its link
        dies — and every one of the ten places that made one set them by hand,
        three lines at a time. Five of them forgot `trace`, so packets on the
        relay link and on every relayed peer were invisible to the one
        diagnostic an operator turns on to see what is happening. Nobody chose
        that; the shape chose it.

        So the node makes its own peers and a half-wired one cannot exist. The
        differences stay at the call sites, because they are real: a relayed
        peer is reaped through a callback that forgets it by remote id first,
        and an invite link carries the code it was opened with."""
        peer = _Peer(transport, is_client_side=is_client_side)
        peer.on_dead = on_dead if on_dead is not None else self._reap_peer
        peer.on_abuse = self._charge_identity_abuse
        peer.on_overflow = self._tarpit
        peer.on_slow = self._on_slow_handler
        peer.total = self._metrics.total
        peer.trace = self.trace
        peer.local_source = link_source(medium.endpoints(transport))
        try:
            transport.on_event = (lambda message, level, fields, link=peer:
                                  self._on_link_event(link, message, level, fields))
        except Exception:                       # noqa: BLE001 — a medium may refuse
            pass
        return peer

    async def _reap_peer(self, peer: _Peer, why: str = "") -> None:
        """Prune a peer whose link died or which was cut for abuse.

        Called from the peer's own receive task, so it must not cancel that
        task (that is stop()'s job) — it just drops the peer from routing and
        releases the transport. On-demand routing re-establishes any link that
        is needed again, so the mesh self-heals without explicit reconnect.
        """
        # Read with `getattr`, and that is not defensive clutter: this runs on
        # the path a link takes when it dies, including a link that died half
        # built. A diagnostic that raises on the failure it is describing turns
        # a dropped link into a dropped task.
        self._log_link_end(peer, why)
        try:
            self._peers.remove(peer)
        except ValueError:
            pass
        try:
            await peer.transport.close()
        except Exception:
            pass
        self._forget_hints_via(peer.authenticated_id)
        if peer.authenticated_id is not None:
            # A first hop we no longer hold a link to is not a path. Left in,
            # the send path would pick it once per packet and resolve it to
            # nothing.
            self._paths.forget_via(peer.authenticated_id)
        self._note_node_lost(peer)
        self._poke_net("peer-lost")
        self._note_change("links")
        self._wake_neighbor_maintenance()

    # -- telling a console what moved -------------------------------------
    #
    # A console that polls is a console that is either late or wasteful: at two
    # seconds a link that came up is invisible for two seconds, and at a tenth
    # of a second it asks two hundred times for nothing. So the node says when
    # something structural moved and the console reads only then.
    #
    # Deliberately only *that something moved*, never what: this runs on the
    # receive loop, at the moment a link comes up or goes down, so it must cost
    # a set and a notify — never a snapshot. What changed is read afterwards, by
    # whoever cared, off this thread.
    #
    # Structural only. Latency, jitter and throughput move constantly and by
    # tiny amounts; they are read on a cadence instead, because a repaint per
    # measurement is a page that fights the pointer for no new information.

    def set_change_listener(self, callback) -> None:
        """Call ``callback(topic)`` whenever something structural moves.

        Topics: ``links`` (a link came up or went down), ``nodes`` (the routing
        table gained or lost one), ``names`` (a pseudo was learned or changed),
        ``reach`` (this node's own addressing moved). ``None`` unhooks."""
        self._on_change = callback

    def _note_change(self, topic: str) -> None:
        """Never raises, never blocks: a listener's bug is not the node's."""
        callback = self._on_change
        if callback is None:
            return
        try:
            callback(topic)
        except Exception:
            pass

    def _persist_state(self) -> None:
        """Mark the persisted state dirty; a background task does the writing.

        `SessionStore.save` serialises every session, every pending handshake
        and the whole routing export, encrypts it, writes it and calls
        `os.fsync` — synchronously. It is called from `_handle_handshake`,
        both E2E handlers, `_handle_data` and `send_data`, all of which run on
        the event loop, so every handshake stopped the entire node for the
        length of a serialise-and-fsync, and the cost grew with the state.

        Never raises: a disk problem must not take the node down."""
        if self._session_store is None:
            return
        self._state_dirty = True
        self._wake_state_writer()

    def _save_addresses_soon(self) -> None:
        """An address was learnt in flight: write it down before a crash can
        take it. At once the first time, then once per `_ADDRESS_SAVE_INTERVAL`
        however many come."""
        if self._session_store is None:
            return
        self._state_dirty = True        # a clean stop writes it whatever happens
        if self._address_save_timer is not None:
            return
        wait = self._address_save_at - time.monotonic()
        if wait > 0:
            self._address_save_timer = asyncio.get_running_loop().call_later(
                wait, self._save_addresses_now)
            return
        self._save_addresses_now()

    def _save_addresses_now(self) -> None:
        self._address_save_timer = None
        self._address_save_at = time.monotonic() + _ADDRESS_SAVE_INTERVAL
        if self._running:
            self._persist_state()

    def _ensure_state_writer(self) -> None:
        if (self._session_store is None and not self._cert_store_path
                and self._pseudo_store is None):
            return
        if self._state_task is None or self._state_task.done():
            coro = self._state_writer_loop()
            try:
                self._state_task = asyncio.create_task(coro)
            except RuntimeError:
                # No running loop (construction, teardown). Give the coroutine
                # back before anything else — one nobody awaits is a warning at
                # collection time, from a line that has nothing to do with it.
                # Then write inline: this is the one place with nothing to block.
                coro.close()
                self._state_task = None
                self._write_state_now()
                self._write_certs_now()
                self._write_pseudos_now()

    def _state_is_dirty(self) -> bool:
        """Is anything waiting to be written? One expression, asked by the
        writer and by the loop that decides whether to keep it alive."""
        return self._state_dirty or self._certs_dirty or self._pseudo_dirty

    def _wake_state_writer(self) -> None:
        """Something needs persisting. Never awaits: every caller is marking a
        change from wherever it happened, one of them a receive loop."""
        self._state_wakeup.set()
        self._ensure_state_writer()

    async def _state_writer_loop(self) -> None:
        """Write what has changed, once the changes stop coming.

        Off the loop thread (`to_thread`): both writes end in an `fsync`, and
        the medium may be a slow one.

        Driven by the flags, not by a clock. It used to wake every
        `_STATE_WRITE_INTERVAL` and test three booleans — at rest, a tick whose
        whole purpose was to find nothing — and the half that actually cost
        something was the other way round: a change sat unwritten for whatever
        remained of the tick it arrived in. Now the first change wakes the loop
        and the debounce absorbs the burst behind it (one handshake marks three
        things dirty in a row), so a write lands one debounce after the *first*
        change instead of up to a full interval after the last, and a node with
        nothing to persist does not tick at all.

        Shutdown needs no special case here: `_stop_state_writer` cancels this
        and then flushes whatever is still dirty."""
        job = self._activity.register(
            "state-writer",
            "writes the session store, the certificates and the names, off the loop"
            " thread",
            "something was marked dirty")
        wait = _STATE_WRITE_INTERVAL
        while True:
            if not self._state_is_dirty():
                if not self._running:
                    return
                self._state_wakeup.clear()
                if not self._state_is_dirty():   # set between test and clear
                    await self._state_wakeup.wait()
                continue
            await asyncio.sleep(wait)
            job.ran()
            # Copied here, on the loop, and written over there: a table that
            # changes while a thread walks it is a write that never happens.
            if self._state_dirty:
                await asyncio.to_thread(self._write_state_now, self._state_taken())
            if self._certs_dirty:
                await asyncio.to_thread(self._write_certs_now)
            if self._pseudo_dirty:
                await asyncio.to_thread(self._write_pseudos_now,
                                        self._pseudos_taken())
            # Something still dirty that nobody touched since is a disk that
            # refused it. It will not have changed its mind in two seconds.
            wait = (_STATE_RETRY_INTERVAL if self._write_failed
                    else _STATE_WRITE_INTERVAL)
            self._write_failed = False

    def _state_taken(self) -> tuple:
        """What the session store saves, copied. Taking it is what clears the
        flag, so a change that comes during the write is written after it."""
        self._state_dirty = False
        return (dict(self._e2e_sessions), dict(self._e2e_pending_kem),
                dict(self._e2e_pending_nonce),
                {k: list(v) for k, v in self._e2e_pending_data.items()},
                self._routing.export_entries())

    def _pseudos_taken(self) -> list:
        self._pseudo_dirty = False
        return self._pseudo_book.claims()

    def _write_state_now(self, taken: tuple | None = None) -> None:
        if self._session_store is None:
            return
        taken = self._state_taken() if taken is None else taken
        with self._disk_lock:
            try:
                self._session_store.save(*taken)
            except Exception as exc:
                self._state_dirty = self._write_failed = True
                faults.note("writing the session store", exc)

    async def _stop_state_writer(self) -> None:
        if self._address_save_timer is not None:
            self._address_save_timer.cancel()
            self._address_save_timer = None
        task = self._state_task
        self._state_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        # Whatever is still pending goes to disk before we go: a snapshot the
        # node never wrote is a restart that re-handshakes everything, and a
        # certificate never written is a peer that can no longer be verified.
        if self._state_dirty:
            self._write_state_now()
        if self._certs_dirty:
            self._write_certs_now()
        if self._pseudo_dirty:
            self._write_pseudos_now()

    # -- console / management surface -------------------------------------
    # These read or mutate node state and are meant to be driven from the web
    # console. Async ones run on the event loop; the console marshals into it.

    async def console_snapshot(self) -> dict:
        """A JSON-serialisable view of the node. Built on the event loop, so it
        reads live state atomically (no awaits mid-iteration)."""
        # Deliberately does *not* note the node awake. It used to, and it was
        # the wrong place twice over: the chat and fleet pages never ask for
        # this document, so a console open on one of them looked like nobody
        # there, and a peer holding `manage` replays console calls through this
        # very route — which made waking this node something the network could
        # do to it. The console says who is there, once, for every page and
        # only for the ones on this machine (`WebConsole._authed`).
        peers = []
        link_now = time.monotonic()
        for p in self._peers:
            peers.append({
                "authenticated_id": p.authenticated_id.raw.hex() if p.authenticated_id else None,
                "pseudo": self.pseudo_of(p.authenticated_id) if p.authenticated_id else "",
                "is_client_side": p.is_client_side,
                "has_session": p.session is not None,
                "malformed": p._malformed,
                "rtt_ms": (round(p.last_rtt * 1000, 1)
                           if p.last_rtt is not None else None),
                "counters": p.counters.as_dict(),
                "transport": self._peer_scheme(p),
                "link": self._link_view(p, link_now),
            })
        # Known nodes, most recently seen first, so the console can show the
        # latest N. seen_ago is seconds since we last added/refreshed the entry.
        now = time.monotonic()
        entries = sorted(self._routing.all_entries(),
                         key=lambda e: e.last_seen, reverse=True)
        authed = {p.authenticated_id.raw.hex(): p for p in self._peers
                  if p.authenticated_id is not None and p.session is not None}
        routing = []
        for e in entries:
            hexid = e.node_id.raw.hex()
            p = authed.get(hexid)
            routing.append({
                "id": hexid,
                "addresses": list(e.addresses),
                "pseudo": self.pseudo_of(hexid),
                "address_status": self._address_status(hexid, e.addresses, p),
                "seen_ago": max(0.0, now - e.last_seen),
                "connected": p is not None,
                "rtt_ms": (round(p.last_rtt * 1000, 1)
                           if p is not None and p.last_rtt is not None else None),
                "has_key": bool(e.dsa_pub),
                # Never once answered a lookup of ours. The row stays — the id
                # is real and somebody else may reach it — but we have stopped
                # asking after it, and an operator staring at a node that does
                # nothing deserves to be told that rather than left guessing.
                "silent": self._routing.is_silent(e, now),
                "link": self._link_view(p, now) if p is not None else None,
            })
        # Every field below this line that *asks a subsystem a question* goes
        # through `section`, and that is not tidiness. One of them — `mlo`,
        # with a member it called a peer and that was a routed path — raised,
        # and took the whole snapshot with it; `node.state` is what every page
        # of the console reads first, so a console that had been working went
        # entirely dark and stayed dark. **A diagnostic must not be able to end
        # the management surface it is diagnosed through.**
        #
        # Not silent, though, and that is the other half: what broke is named
        # in `broken` and its traceback is written where the machine can read
        # it (`src/faults.py`). A section that returns `null` and says nothing
        # is how a bug lives for months.
        broken: list[str] = []

        def section(name: str, produce, default=None):
            try:
                return produce()
            except Exception as exc:            # noqa: BLE001 — never the whole
                faults.note(f"console snapshot section {name}", exc)
                broken.append(name)
                return default

        return {
            "id": self._id.raw.hex(),
            "pseudo": self._pseudo,
            "addresses": list(self._addresses),
            "listen": list(self._addresses),
            "advertised": self.advertised_uris(),
            "local_ips": list(self._local_ips),
            "transports": self._transport_manager.schemes(),
            "listening": self.listening_uris(),
            "listen_failures": self.listen_failures(),
            "own_addresses": section("own_addresses", self._own.describe, []),
            "running": self._running,
            "uptime": self._metrics.uptime(),
            # Two different quantities, named so they cannot be confused again.
            # A node may hold several links at once (a LAN address and a punched
            # UDP path, say), so these are not the same number — and a console
            # that printed the link count under the word "nodes" is exactly what
            # one ambiguous name costs.
            "link_count": sum(1 for p in self._peers
                              if p.authenticated_id and p.session),
            "node_count": len(self._authenticated_peers()),
            "peers": peers,
            "routing": routing,
            "routing_size": len(routing),
            "e2e_sessions": [nid.raw.hex() for nid in self._e2e_sessions],
            "topology": section("topology", lambda: self._console_topology(now),
                               {}),
            "total": self._metrics.total.as_dict(),
            "load": self._metrics.load(),
            # What is running, by name. Built here from counters the loops kept
            # anyway — a snapshot costs one pass over at most a dozen jobs, and
            # nothing at all when nobody reads it.
            "activity": section("activity", lambda: self._activity.jobs(),
                               []),
            "recent": self._activity.recent(20),
            "detached": len(self._detached),
            "network": section("network", lambda: (self._net_monitor.status()
                        if self._net_monitor is not None else None),
                               None),
            "transport_details": section("transport_details", lambda: self._transport_details(),
                               []),
            "handshake_refusals": section("handshake_refusals", lambda: self.handshake_refusals(),
                               []),
            "trust": section("trust", lambda: self.trust_status(),
                               {}),
            "abuse": section("abuse", lambda: self.abuse_status(),
                               {}),
            # What a person should look at, beside everything a person *may*
            # look at. Always in the snapshot because the board is always on:
            # a node cannot know in advance which problem somebody will want to
            # have been told about (`src/alerts.py`).
            "alerts": section("alerts", lambda: self.alerts.status(),
                               {}),
            "behaviour": section("behaviour", lambda: self.behaviour_status(),
                               {}),
            "reachability": section("reachability", lambda: self.reachability(),
                               {}),
            "relay_capable": self.relay_capable(),
            "pending_seeks": len(self._pending_seeks),
            "lan_discovery": self._lan_discovery is not None,
            "dynamic_address": self._dynamic_address,
            "mlo": section("mlo", lambda: self.mlo_status(),
                               {}),
            "transport_balance": self._transport_balance,
            "transport_preference": section("transport_preference", lambda: self.transport_preference(),
                               None),
            "punch_enabled": self._punch_enabled,
            "punch_keepalive": self._punch_keepalive,
            "join_status": self._join_status and self.join_status(),
            # Empty on a healthy node, which is the only state it should ever
            # be seen in. A name here means a section of this page is missing
            # and the log says why.
            "broken": broken,
        }

    def _link_state(self, peer: '_Peer', now: float) -> dict:
        """What the map says about the way to one node, decided here once.

        Read off the same places the node acts on — the sweep's failing
        verdict, the bundle, the MLO books — so the drawing can never disagree
        with what the node is doing. ``quality`` is the best link's: ``failing``
        (losing more than a link may, `_link_is_failing`), ``lossy`` (losing
        some, or jittering), else ``clean``. ``mlo`` is ``None`` with nothing
        to say, or one of:

        * ``seeking`` — one link, and a second one is being asked for
          (``retry_in`` seconds if the last ask failed);
        * ``forming`` — two links or more, the bundle still measuring them;
        * ``apart`` — two measured links, further apart than the skew a bundle
          allows (``apart_ms`` says by how much);
        * ``active`` — the bundle carries the traffic on every member;
        * ``degraded`` — a member is benched for losing, the rest carry;
        * ``parallel`` — several links, none of them bundleable."""
        node_id = peer.authenticated_id
        recent = peer.quality.recent_loss()
        jitter = peer.quality.as_dict().get("jitter_ms") or 0.0
        if peer.failing or self._link_is_failing(peer):
            quality = "failing"
        elif (recent or 0.0) >= _LINK_LOSSY_SHARE or jitter > _LINK_JITTER_MS:
            quality = "lossy"
        else:
            quality = "clean"
        links = len(self._direct_links_to(node_id))
        bundle = self._bundles.get(node_id)
        mlo_state, retry_in, apart_ms = None, None, None
        if bundle is not None and (bundle.active or bundle.benched()):
            mlo_state = "degraded" if bundle.benched() else "active"
        elif links >= 2:
            if bundle is None:
                mlo_state = "parallel"
            elif bundle.apart_ms is not None:
                mlo_state, apart_ms = "apart", round(bundle.apart_ms, 1)
            else:
                mlo_state = "forming"
        elif node_id in self._mlo_short or node_id in self._mlo_dial_log:
            mlo_state = "seeking"
            until = self._mlo_dial_log.get(node_id, (0, 0.0))[1]
            if until > now:
                retry_in = round(until - now)
        return {"quality": quality,
                "loss": None if recent is None else round(recent, 3),
                "links": links, "mlo": mlo_state, "retry_in": retry_in,
                "apart_ms": apart_ms,
                "carrying": len(bundle.keys) if bundle is not None and bundle.keys else 1,
                "profile": sorted(self._traffic.of(node_id.raw))}

    def _console_topology(self, now: float) -> dict:
        direct = []
        direct_ids: set[NodeID] = set()
        for peer in self._authenticated_peers():
            direct_ids.add(peer.authenticated_id)
            direct.append({
                "id": peer.authenticated_id.raw.hex(),
                "pseudo": self.pseudo_of(peer.authenticated_id),
                "transport": self._peer_scheme(peer),
                "rtt_ms": (round(peer.last_rtt * 1000, 1)
                           if peer.last_rtt is not None else None),
                "quality": peer.quality.as_dict(),
                "counters": peer.counters.as_dict(),
                "since": max(0.0, now - peer.connected_at),
                "remote": (peer.remote_addr
                           or self._link_view(peer, now).get("remote")),
                "state": self._link_state(peer, now),
                "evidence": "authenticated-direct-link",
            })
        routed = []
        for target in self._e2e_sessions:
            if target in direct_ids:
                continue
            hint = self._route_hints.get(target)
            if hint is None:
                continue
            via, seen_at = hint
            if now - seen_at > _ROUTE_HINT_TTL or via not in direct_ids:
                continue
            # The hop we send through when we hold one, not the one the last
            # packet from there arrived by: that is the far end's choice, and
            # drawn as ours it made the map change route with every packet.
            held = self._route_leads.get(target)
            evidence = "locally-observed-first-hop"
            if held is not None and held[0] in direct_ids:
                via, evidence = held[0], "held-first-hop"
            routed.append({
                "id": target.raw.hex(),
                "pseudo": self.pseudo_of(target),
                "via": via.raw.hex(),
                "seen_ago": max(0.0, now - seen_at),
                "held_for": (round(now - held[1]) if held is not None
                             and evidence == "held-first-hop" else None),
                "evidence": evidence,
                "path_visibility": "first-hop-only",
            })
        return {"direct": direct, "routed": routed}

    def links_view(self) -> list[dict]:
        """Who this node is connected to, right now, in four fields.

        Derived from `_console_topology` rather than walking the peers again:
        the map, the console snapshot and this must not be able to disagree
        about what a link is, and two expressions for one quantity is two
        chances to be wrong.

        Deliberately poorer than the snapshot — an identity, a medium, a
        latency, an age. It is read by an app, and what an app is answered is
        the smallest thing that makes the question true."""
        return [{"id": link["id"], "pseudo": link["pseudo"],
                 "transport": link["transport"], "rtt_ms": link["rtt_ms"],
                 "since": round(link["since"], 1)}
                for link in self._console_topology(time.monotonic())["direct"]]

    def console_nodes(self, scope: str) -> list[dict]:
        """A focused console view of direct or routing-table nodes."""
        now = time.monotonic()
        authed = {p.authenticated_id.raw.hex(): p for p in self._peers
                  if p.authenticated_id is not None and p.session is not None}
        if scope == "known":
            known = []
            for e in self._routing.all_entries():
                node_id = e.node_id.raw.hex()
                peer = authed.get(node_id)
                known.append({
                    "id": node_id,
                    "pseudo": self.pseudo_of(node_id),
                    "addresses": sorted(e.addresses),
                    "address_status": self._address_status(
                        node_id, sorted(e.addresses), peer),
                    "seen_ago": max(0.0, now - e.last_seen),
                    "connected": peer is not None,
                    "rtt_ms": (round(peer.last_rtt * 1000, 1)
                               if peer is not None and peer.last_rtt is not None
                               else None),
                    "has_key": bool(e.dsa_pub),
                    "link": self._link_view(peer, now) if peer is not None else None,
                })
            return known
        if scope != "active":
            raise ValueError("invalid node scope")

        out = []
        for p in self._peers:
            if p.authenticated_id is None or p.session is None:
                continue
            node_id = p.authenticated_id.raw.hex()
            route = self._routing.get(p.authenticated_id)
            addresses = list(route.addresses) if route is not None else []
            if p.remote_addr and p.remote_addr not in addresses:
                addresses.append(p.remote_addr)
            out.append({
                "id": node_id,
                "pseudo": self.pseudo_of(node_id),
                "authenticated_id": node_id,
                "addresses": sorted(addresses),
                "seen_ago": (max(0.0, now - route.last_seen)
                             if route is not None else None),
                "connected": True,
                "has_key": bool((route.dsa_pub if route is not None else b"")
                                or p.dsa_pub),
                "is_client_side": p.is_client_side,
                "has_session": True,
                "malformed": p._malformed,
                "rtt_ms": (round(p.last_rtt * 1000, 1)
                           if p.last_rtt is not None else None),
                "counters": p.counters.as_dict(),
                "transport": self._peer_scheme(p),
                "address_status": self._address_status(node_id, sorted(addresses), p),
                "link": self._link_view(p, now),
            })
        return out

    def _off_our_networks(self, peer: '_Peer') -> bool:
        """Is this peer somewhere our LAN addresses could not have reached it?

        A globally-routable source address that is not on our own site: in IPv6
        the laptop beside us has a global address too. Relayed links have no
        source address of their own and are never evidence about a listener —
        nothing was opened to us.

        Never raises: a transport that cannot say where its peer is has not
        proved anything, which is the safe answer."""
        if isinstance(peer.transport, RelayedTransport):
            return False
        ip = plain_ip(medium.remote_ip(peer.transport))
        if not ip or not is_global_ip(ip):
            return False
        # Only the vouched ones: a peer that could name an address of ours
        # could otherwise have us take any stranger for a neighbour.
        ours = [a for a in self._own.external() if self._own.vouched(a)]
        return not own_addresses.on_our_site(ip, self._local_ips, ours)

    @staticmethod
    def _scheme_and_port(uri: str) -> tuple[str, int | None]:
        """``(scheme, port)`` of a listener, the port ``None`` for a medium
        that has none."""
        parsed = _validate_uri(uri)
        if parsed is None:
            return "", None
        pair = split_host_port(parsed[1])
        try:
            port = int(pair[1]) if pair is not None else -1
        except ValueError:
            port = -1
        return parsed[0], port if 0 <= port < 65536 else None

    def _proof_targets(self) -> list[tuple[str, int]]:
        """Every (scheme, port) a stranger could be told to dial.

        Where the operator says the outside sees another port than the one we
        bound, that one is what a stranger dials and what has to be proved."""
        out: list[tuple[str, int]] = []
        for uri in self._addresses:
            scheme, port = self._scheme_and_port(uri)
            if port is None:
                continue
            target = (scheme, self._own.configured_port(scheme) or port)
            if target not in out:
                out.append(target)
        return out

    def _note_public_scheme(self, scheme: str | None, port: int | None = None,
                            family: int = 4, *, ip: str = "",
                            by: bytes = b"") -> None:
        """Somebody out on the open internet dialled us back there.

        The one thing that lets `advertised_uris` announce a discovered address
        with this listener's port, because it is the one thing that says the
        NAT in front of us forwards it. It proves that port, in that address
        family, and nothing else. No port: every one of that scheme."""
        if not scheme:
            return
        new = False
        for name, listening in self._proof_targets():
            if name == scheme and port in (None, listening):
                new = self._own.prove(scheme, listening, family, ip=ip, by=by,
                                      local_ips=self._local_ips) or new
        if not new:
            return
        self._activity.note(
            "reach", "reachable from the internet on " + scheme)
        self._announce_addresses_soon("public-scheme-confirmed")
        self._note_change("reach")

    def _reachability_ctx(self) -> dict:
        """Node-level facts a transport needs to classify its reachability:
        our host addresses, discovered public addresses, and the transports on
        which someone has already reached us (passive confirmation)."""
        return {
            "local_ips": list(self._local_ips),
            "public_addrs": self._own.external(),
            # Two sets, because a `lan` descriptor and a `world` one are claims
            # to two different audiences and are not proved by the same thing
            # (see `ip_utils.ip_reachability`). The strict one is a scheme here
            # because that is what a medium can be told; which *address* of it
            # is proved is settled afterwards, in `reachability`.
            "inbound_schemes": set(self._inbound_schemes),
            "public_schemes": {
                scheme for scheme, port in self._proof_targets()
                if any(self._own.proof_age(scheme, port, family,
                                           self._local_ips) is not None
                       for family in (4, 6))},
        }

    def reachability(self) -> list[dict]:
        """Aggregated reachability descriptors across every active transport.
        Transport-agnostic: each transport classifies its own addresses."""
        ctx = self._reachability_ctx()
        out = list(self._transport_manager.reachability(ctx))
        if self._udp_server is not None and self._udp_listen_uri is not None:
            out.extend(medium.reachability(self._udp_server,
                                           self._udp_listen_uri, ctx))
        return self._name_sources(out)

    def _name_sources(self, rows: list[dict]) -> list[dict]:
        """Say where each address comes from, and hold a public one to a proof
        of its own.

        A medium answers for its scheme, so one proved IPv6 address used to
        confirm an IPv4 one nobody had reached. The operator's addresses are
        added here for the same reason: they are the node's, not a medium's."""
        out: list[dict] = []
        for row in rows:
            row = dict(row)
            address = row.get("address")
            scheme, port = self._scheme_and_port(
                address if isinstance(address, str) else "")
            if port is not None:
                host = split_host_port(_validate_uri(address)[1])[0]
                row["source"] = ("interface" if host in self._local_ips
                                 else "discovered")
                if (row.get("scope") == "world" and row.get("confirmed")
                        and _is_ip_address(host)):
                    row["confirmed"] = self._own.is_proved(
                        scheme, port, host, self._local_ips)
            out.append(row)
        by_address = {row.get("address"): row for row in out}
        for uri in self._addresses:
            scheme, port = self._scheme_and_port(uri)
            if port is None:
                continue
            for address in self._own.configured_uris(scheme, port):
                row = by_address.get(address)
                if row is None:
                    seen_as = self._scheme_and_port(address)[1]
                    host = split_host_port(_validate_uri(address)[1])[0]
                    row = by_address[address] = {
                        "transport": scheme, "anchor": "", "address": address,
                        "scope": ("world" if self._is_world_address(address)
                                  else "lan"),
                        "confirmed": self._own.is_proved(
                            scheme, seen_as, host, self._local_ips)}
                    out.append(row)
                row["source"] = "configured"
        return out

    def public_endpoints(self) -> list[str]:
        """Addresses a stranger on the open internet can actually dial.

        Confirmed world-scope descriptors only: "we think this address is
        public" is not the same as "an inbound connection arrived on it", and a
        join ticket that points at an address nobody can reach is worse than no
        ticket at all — it fails after the operator has already shared it."""
        out: list[str] = []
        for descriptor in self.reachability():
            if descriptor.get("scope") != "world" or not descriptor.get("confirmed"):
                continue
            address = descriptor.get("address")
            # Tickets carry a TCP endpoint: it is the transport a scanner on an
            # arbitrary network can open without hole punching.
            if isinstance(address, str) and address.startswith("tcp://"):
                if address not in out:
                    out.append(address)
        # A ticket names one, for a stranger on an unknown network: IPv4 is the
        # family that stranger surely has.
        return sorted(out, key=lambda a: a.startswith("tcp://["))

    def _untried_endpoints(self) -> tuple[list[str], str]:
        """Public addresses nobody has dialled yet but which are not a guess:
        the operator's word, or an address an interface of this machine holds.

        A server's first node has nobody to be proved by, and an address found
        by asking around is still never offered this way — that one is a claim
        about a router in front of us. ``([], "")`` when there is neither."""
        def tcp(rows):
            return [r["address"] for r in rows
                    if str(r.get("address")).startswith("tcp://")]
        rows = [r for r in self.reachability() if not r.get("confirmed")]
        named = [r for r in rows if r.get("source") == "configured"
                 # A ticket carries a number, never a name.
                 and _is_ip_address(split_host_port(
                     _validate_uri(r["address"])[1])[0])]
        for scope in ("world", "lan"):
            found = tcp(r for r in named if r.get("scope") == scope)
            if found:
                return found, scope
        # An IPv6 one is left out: behind an ordinary router the address is real
        # and the firewall in front of it answers nobody.
        held = [a for a in tcp(r for r in rows if r.get("source") == "interface"
                               and r.get("scope") == "world")
                if not a.startswith("tcp://[")]
        return held, "world" if held else ""

    def local_endpoints(self, *, confirmed: bool = True) -> list[str]:
        """Addresses a node on our own networks can dial.

        Not a weaker version of :meth:`public_endpoints` — a different audience,
        proved by a different thing (`ip_utils.ip_reachability`). A ticket that
        names one works on that network and nowhere else, which is exactly right
        for the case it exists for and is why what comes back says so.

        ``confirmed=False`` also returns the ones no inbound connection has
        arrived on yet. Confirmation is evidence a node collects by being used,
        and a node that has never had a peer has none to show: it is the first
        invitation of a network that has to name an address nobody has tried."""
        out: list[str] = []
        for descriptor in self.reachability():
            if descriptor.get("scope") != "lan":
                continue
            if confirmed and not descriptor.get("confirmed"):
                continue
            address = descriptor.get("address")
            if isinstance(address, str) and address.startswith("tcp://"):
                if address not in out:
                    out.append(address)
        return out

    async def issue_join_ticket(self, ttl: float | None = None) -> dict:
        """Mint one invitation that works whichever way round the two nodes are.

        It carries a direct endpoint when this node has one, **and** a relay
        when a peer can carry for it — so the joiner dials us if it can and
        reaches us *through* somebody if it cannot, with the same single-use
        code either way. That is what removes the second exchange: there used to
        be a ticket for the reachable case and a block of base64 pasted between
        two consoles for the other, and an operator had to know which situation
        they were in before they could invite anybody.

        The heavy part of a relayed invitation — an ML-DSA key and a signature,
        five kilobytes of it — is left **with the relay** rather than put in the
        string, which is the only reason both routes fit in something scannable.

        Raises ``ValueError`` when neither route exists: an invitation nobody
        can act on is worse than none, because it fails after it has been
        shared."""
        from . import join_ticket
        self._require_membership()
        window = join_ticket.clamp_ttl(ttl)
        expires_at = time.time() + window

        direct = None
        # A proved public address if there is one; then one that is public and
        # untried, which the answer says; otherwise one that works on this
        # machine's own networks, which is the whole of what a LAN deployment
        # has and is useless to pretend is nothing.
        endpoints = self.public_endpoints()
        scope, tried = "world", True
        if not endpoints:
            endpoints, scope = self._untried_endpoints()
            tried = False
        if not endpoints:
            endpoints = self.local_endpoints()
            scope, tried = ("lan" if endpoints else ""), True
        if endpoints:
            parsed = _validate_uri(endpoints[0])
            hostport = split_host_port(parsed[1]) if parsed else None
            if hostport is not None:
                direct = (hostport[0].strip("[]"), hostport[1])

        candidates = self._rendezvous_candidates()
        if direct is None and not candidates:
            # Nothing proven and nobody to carry it. An address on one of this
            # machine's own networks is still the right thing to offer on that
            # network — the alternative is no short invitation at all for the
            # first node of a network — and the answer says it is untried. A
            # public address somebody merely told us is a different claim and
            # is never offered this way.
            endpoints, tried = self.local_endpoints(confirmed=False), False
            if endpoints:
                parsed = _validate_uri(endpoints[0])
                hostport = split_host_port(parsed[1]) if parsed else None
                if hostport is not None:
                    direct = (hostport[0].strip("[]"), hostport[1])
                    scope = "lan"
        if direct is None and not candidates:
            raise ValueError(
                "this node has no confirmed public address and no peer that can "
                "carry an invitation for it — nothing could reach it. Use the "
                "manual exchange instead.")

        code, seed = self._invite.generate_seeded_code(window)
        relay, relay_confirmed = await self._leave_rendezvous_with_one(
            candidates, code, int(expires_at))
        if direct is None and relay is None:
            self._invite.spend(code)
            raise ValueError("this node has no confirmed public address, and no "
                             "peer agreed to carry an invitation for it")

        text = join_ticket.encode(
            direct[0] if direct else "", direct[1] if direct else 0,
            seed, expires_at,
            relay=relay, node_id=self._id.raw if relay else b"")
        return {
            "ticket": text,
            "uri": f"tcp://{direct[0]}:{direct[1]}" if direct else "",
            "relay_uri": f"tcp://{relay[0]}:{relay[1]}" if relay else "",
            # False when the relay never said it holds the invitation — every
            # relay older than the answer says nothing either way.
            "relay_confirmed": relay_confirmed,
            # Which audience the direct address is for. A page showing a ticket
            # has to be able to say "this one only works on your own network"
            # rather than let somebody find out after sharing it.
            "scope": scope if direct else "",
            # False for an address no connection has reached yet, so a page can
            # say so rather than let somebody find out after sharing it.
            "confirmed": tried if direct else False,
            "code": code,
            "expires_at": expires_at,
            "ttl": window,
            "endpoints": endpoints,
        }

    async def console_use_ticket(self, text: str,
                                 wait: float = _JOIN_ANSWER_WITHIN) -> dict:
        """Act on a ticket: dial the inviter, or reach it through the relay.

        Direct first, because a direct link is the thing a relayed one exists to
        stand in for — and because trying it costs one connection. The fallback
        is not a second invitation: it is the same code, over the rendezvous the
        inviter left with the node named in the string.

        Both routes together can outlast what whoever asked may wait. The join
        then carries on, and the answer is ``pending`` — neither a success nor a
        failure — with the outcome in `join_status`."""
        from . import join_ticket
        parsed = join_ticket.decode(text)          # TicketError, never anything else
        if not parsed["uri"] and not parsed["relay_uri"]:
            raise ValueError("that ticket points nowhere")
        inviter = None
        if parsed["node"]:
            try:
                inviter = NodeID(bytes.fromhex(parsed["node"]))
            except (ValueError, TypeError):
                raise ValueError("that ticket names no inviter") from None
            if inviter == self._id:
                raise ValueError("that is our own invitation")
        if parsed["relay_uri"] and inviter is None:
            raise ValueError("that ticket names no inviter")
        self._begin_join()
        task = self._join_task = asyncio.create_task(
            self._ticket_join_task(parsed, inviter))
        await asyncio.wait({task}, timeout=wait)
        if not task.done():
            return {"ok": False, "pending": True,
                    "reason": "the join is still running", "detail": ""}
        return task.result()

    async def _ticket_join_task(self, parsed: dict,
                                inviter: NodeID | None) -> dict:
        """Both routes of a ticket, in order. Never raises."""
        code = parsed["code"]
        outcome = {"ok": False, "reason": "the join failed", "detail": ""}
        try:
            if parsed["uri"]:
                self._join_status["current"] = parsed["uri"]
                outcome = dict(await self.console_join(
                    parsed["uri"], code, expected=inviter), through="direct")
                self._note_join_try(parsed["uri"], outcome)
                if outcome["ok"] or not parsed["relay_uri"]:
                    return outcome
            direct = outcome["reason"] if parsed["uri"] else ""
            self._join_status["current"] = parsed["relay_uri"]
            outcome = dict(await self._relay_join_short(
                parsed["relay_uri"], inviter, code), through="relay")
            self._note_join_try(parsed["relay_uri"], outcome)
            if not outcome["ok"] and direct:
                outcome["detail"] = (f"{outcome['detail']}; "
                                     f"directly: {direct}")[:200]
            return outcome
        except Exception:                 # noqa: BLE001 — a join never raises
            outcome = {"ok": False, "reason": "the join failed", "detail": ""}
            return outcome
        finally:
            self._end_join(outcome)

    # -- what a join in progress says about itself --------------------------

    def _begin_join(self) -> None:
        """One join at a time: they share a code, a status and, relayed, the
        inviter's one virtual link."""
        if self._join_task is not None and not self._join_task.done():
            raise ValueError("a join is already in progress")
        self._join_status = {"running": True, "current": None,
                             "tried": [], "connected": None,
                             "node": "", "reason": "", "detail": ""}

    def _note_join_try(self, uri: str, outcome: dict) -> None:
        status = self._join_status
        if outcome["ok"]:
            status["connected"] = uri
            status["node"] = outcome.get("node", "")
            return
        said = outcome["reason"]
        if outcome.get("detail"):
            said += f" ({outcome['detail']})"
        status["tried"].append({"uri": uri, "error": said[:200]})

    def _end_join(self, outcome: dict | None = None) -> None:
        """Close the book on a join. ``running`` goes false last and only here,
        so what is read beside it is the outcome and not a state on the way."""
        status = self._join_status
        if status["connected"] is None:
            outcome = outcome or {}
            status["reason"] = outcome.get("reason") or "no address worked"
            status["detail"] = outcome.get("detail") or ""
        status["current"] = None
        status["running"] = False
        self._note_change("links")

    def join_status(self) -> dict:
        """The last join this node started, finished or not."""
        return dict(self._join_status or {"running": False, "current": None,
                                          "tried": [], "connected": None,
                                          "node": "", "reason": "",
                                          "detail": ""})

    async def _relay_join_short(self, relay_uri: str, inviter: NodeID,
                                code: str) -> dict:
        """The relayed half of a ticket: one short seek, then the tunnel.

        Same machinery as a relay-invite block, with one difference — the seek
        carries the code's hash and nothing else, because the proof the inviter
        signed is already sitting with the relay."""
        # Half of what a relay accepts, not the least of it: the figure is read
        # against the relay's clock, and this leaves the same room either way.
        exp = int(time.time() + _SEEK_MAX_FUTURE / 2)
        return await self._relay_join_through(
            relay_uri, inviter, code,
            Packet.create(INVITE_SEEK, self._id.raw, inviter.raw,
                          struct.pack("!Q", exp) + _h_code(code),
                          ttl=_SEEK_TTL))

    async def _relay_join_through(self, relay_uri: str, inviter: NodeID,
                                  code: str, seek: Packet) -> dict:
        """Open a link to a relay, send ``seek`` over it, and run the join with
        ``inviter`` through the tunnel that opens. Same answer as
        `console_join`; leaves nothing behind when it fails."""
        rlink = None
        vpa = None
        joined = False
        before = {row["reason"]: row["count"] for row in self.handshake_refusals()}
        try:
            try:
                transport = await asyncio.wait_for(
                    self._transport_manager.connect(relay_uri),
                    self._join_try_timeout)
            except Exception as exc:
                return {"ok": False,
                        "reason": "the relay in that invitation did not answer",
                        "detail": self._why_unreachable(exc)}
            rlink = self._new_peer(transport, is_client_side=True)
            rlink.relay_only = True
            rlink.remote_addr = relay_uri
            self._peers.append(rlink)
            self._running = True
            await rlink.start(self._handle_packet)

            vpa = self._new_peer(RelayedTransport(self, inviter, rlink),
                                 is_client_side=True,
                                 on_dead=self._relay_on_dead(inviter.raw))
            vpa.join_code = code
            # The relay carries every byte of this, so it could answer in the
            # inviter's place. The handshake refuses anybody else before a root
            # or a certificate is taken from the answer.
            vpa.expected_id = inviter
            self._relay_peers[inviter.raw] = vpa
            self._peers.append(vpa)
            await vpa.start(self._handle_packet)
            await rlink.send(seek)

            deadline = time.monotonic() + self._relay_join_timeout
            while time.monotonic() < deadline:
                if vpa.session is not None and vpa.authenticated_id == inviter:
                    joined = True
                    return {"ok": True, "node": inviter.raw.hex()}
                if vpa.invite_refused:
                    return {"ok": False, "reason": "the invitation was refused",
                            "detail": vpa.invite_refusal or REFUSED_UNSAID}
                if vpa not in self._peers or rlink not in self._peers:
                    return {"ok": False, "reason": "the relay closed the link",
                            "detail": "before the node that invited you answered"}
                await asyncio.sleep(_AUTH_POLL_INTERVAL)
            if vpa.received_challenge is None:
                return {"ok": False,
                        "reason": "the relay could not reach the node that "
                                  "invited you",
                        "detail": "that node may be off, the invitation may have "
                                  "expired, or the relay no longer holds it"}
            fresh = [row["reason"] for row in self.handshake_refusals()
                     if row["count"] > before.get(row["reason"], 0)]
            if fresh:
                return {"ok": False, "reason": "this node refused the answer",
                        "detail": "; ".join(fresh[:3])}
            return {"ok": False, "reason": "the handshake was never finished",
                    "detail": self._why_unfinished(vpa)}
        except (OSError, ValueError):
            return {"ok": False, "reason": "the relay closed the link",
                    "detail": "before the node that invited you answered"}
        finally:
            if not joined:
                if vpa is not None:
                    if self._relay_peers.get(inviter.raw) is vpa:
                        self._relay_peers.pop(inviter.raw, None)
                    await self._safe_stop_peer(vpa)
                if rlink is not None:
                    await self._safe_stop_peer(rlink)

    def relay_capable(self) -> bool:
        """True if we are confirmed reachable by a broad audience — i.e. we can
        serve as a rendezvous/relay for others. Any transport may qualify."""
        return any(d.get("scope") == "world" and d.get("confirmed")
                   for d in self.reachability())

    def _note_dial(self, node_hex: str, uri: str, outcome: str,
                   detail: str = "", elapsed: float | None = None) -> None:
        """Remember how one address behaved.

        A node advertising four addresses of which one works is the normal case
        on a real network, and "which one, and why not the others" is the first
        question an operator asks. Bounded twice over: a fixed number of nodes,
        a fixed number of addresses each."""
        if not node_hex:
            return
        book = self._dial_log.get(node_hex)
        if book is None:
            while len(self._dial_log) >= _DIAL_LOG_NODES:
                self._dial_log.pop(next(iter(self._dial_log)))
            book = self._dial_log[node_hex] = OrderedDict()
        book.pop(uri, None)
        while len(book) >= _DIAL_LOG_ADDRESSES:
            book.pop(next(iter(book)))
        book[uri] = {"outcome": outcome, "detail": detail[:80],
                     "at": time.monotonic(),
                     "ms": None if elapsed is None else round(elapsed * 1000, 1)}
        # Every dial, whoever asked for it: the routing walk, the reconnect
        # book, the rescue, MLO's second link, a button. Which addresses were
        # tried, in what order and with what result is most of what explains a
        # link that keeps coming back.
        self.log(f"dial {outcome}", source="peers",
                 level=logbook.INFO if outcome == "connected" else logbook.DEBUG,
                 topic="dial", node=node_hex[:16], address=uri[:96],
                 detail=detail[:80],
                 ms=None if elapsed is None else round(elapsed * 1000))

    # -- retrying addresses ------------------------------------------------

    def _known_addresses(self, node_id: NodeID) -> list[str]:
        """Addresses we hold for a node, in the order we would try them."""
        entry = self._routing.get(node_id)
        if entry is None:
            return []
        # One held but answering as somebody else *on this network* is not
        # dialled here (`RoutingTable.note_wrong_address`).
        uris = self._preferred(
            [a for a in entry.addresses
             if self._routing.wrong_address(node_id, a) is None],
            node_id.raw.hex())
        if self._network_settling():
            # Private addresses of the network we left come last.
            uris.sort(key=lambda a: not on_a_network_of(a, self._local_ips))
        return uris[:_DIAL_LOG_ADDRESSES]

    # -- choosing between a node's addresses --------------------------------

    def _transport_priority(self, uri: str) -> int:
        """What the medium behind this address is worth, as its own setting.

        A number the operator sets per transport, not a ranking the core
        invents: only the person running the node knows whether their LoRa link
        is the precious one or the last resort."""
        scheme = uri_scheme(uri)
        if scheme is None:
            return -_PRIORITY_SPAN
        try:
            value = int(self._transport_manager.setting(scheme, "priority") or 0)
        except Exception:
            # A medium that cannot answer is not a reason to stop dialling: it
            # scores neutral, exactly like one that never declared a priority.
            return 0
        return max(-_PRIORITY_SPAN, min(_PRIORITY_SPAN, value))

    def _address_score(self, uri: str, ms: float | None) -> float:
        """One number, 0..1, higher is better — priority and latency weighed.

        Both halves are mapped onto 0..1 *absolutely* rather than against the
        other candidates, so a score means the same thing on every pass: two
        addresses compared today and tomorrow give the same answer, and the
        steering loop can use a fixed margin.

        Latency curves rather than scales: 0 ms scores 1, `_LATENCY_HALF_MS`
        scores .5, and 400 ms still scores something. A linear map would make
        one absurd measurement flatten every real difference. An address never
        measured scores the middle — neither rewarded nor punished for being
        untried."""
        priority = (self._transport_priority(uri) + _PRIORITY_SPAN) / (2 * _PRIORITY_SPAN)
        if ms is None or ms < 0:
            latency = _LATENCY_HALF_MS / (_LATENCY_HALF_MS + _LATENCY_HALF_MS)
        else:
            latency = _LATENCY_HALF_MS / (_LATENCY_HALF_MS + ms)
        weight = max(0.0, min(100, self._transport_balance)) / 100.0
        return weight * priority + (1.0 - weight) * latency

    def _measured_ms(self, node_hex: str, uri: str) -> float | None:
        """What this address measured last time it was dialled, if ever."""
        record = (self._dial_log.get(node_hex) or {}).get(uri)
        return None if record is None else record.get("ms")

    def _preferred(self, uris: list[str], node_hex: str = "") -> list[str]:
        """A node's addresses, best first.

        Score decides; a global-IPv6 endpoint breaks a tie, because it is
        reachable end-to-end and lets two IPv6 nodes skip NAT entirely. Sorting
        is stable, so equal addresses keep the order they were learned in."""
        scored = _order_by_preference(uris)
        return sorted(scored,
                      key=lambda uri: -self._address_score(
                          uri, self._measured_ms(node_hex, uri)))

    def transport_preference(self) -> list[dict]:
        """The order the schemes themselves come in right now, for the console.

        Computed here and not in the page: the balance is a single rule, and a
        second implementation of it in JavaScript would disagree the day the
        rule changes."""
        out = []
        try:
            schemes = self._transport_manager.schemes()
        except Exception:
            return out
        for scheme in schemes:
            uri = scheme + "://placeholder:1"
            out.append({"scheme": scheme,
                        "priority": self._transport_priority(uri),
                        "score": round(self._address_score(uri, None), 3)})
        out.sort(key=lambda entry: (-entry["score"], entry["scheme"]))
        return out

    def set_transport_balance(self, value: int) -> int:
        """0 = decide on latency alone, 100 = on priority alone."""
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError("balance must be a whole number") from None
        if not 0 <= value <= 100:
            raise ValueError("balance must be between 0 and 100")
        self._transport_balance = value
        return value

    @property
    def transport_balance(self) -> int:
        return self._transport_balance

    def _retry_interval(self, uri: str) -> float:
        """What the medium behind this address says about re-dialling it.

        Zero — the default — means "never on a timer". The core has no opinion:
        a link over a radio that costs power per attempt and one over Ethernet
        cannot share a number, so the number belongs to the medium."""
        result = _validate_uri(uri)
        if result is None:
            return 0.0
        try:
            value = self._transport_manager.setting(result[0], "retry_interval")
        except Exception:
            return 0.0
        try:
            return max(0.0, float(value or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _ensure_address_retry(self) -> None:
        if self._retry_task is None or self._retry_task.done():
            self._retry_task = asyncio.create_task(self._address_retry_loop())

    async def _stop_address_retry(self) -> None:
        task = self._retry_task
        self._retry_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def _wake_address_retry(self, _scheme: str | None = None) -> None:
        """A link dropped, or a medium's settings changed. Never awaits: one
        caller is a peer teardown and another is the console's thread."""
        self._retry_wakeup.set()

    def _retry_wait(self) -> float | None:
        """Seconds until an address is next due for a retry, or ``None`` when
        none can ever be due.

        ``None`` is the default configuration and not an edge case: every
        transport ships `retry_interval` at 0, so a stock node has nothing this
        loop may act on, and should be asleep rather than walking the routing
        table to rediscover that twelve times a minute."""
        now = time.monotonic()
        linked = {peer.authenticated_id for peer in self._peers
                  if peer.authenticated_id is not None and peer.session is not None}
        soonest: float | None = None
        for entry in self._routing.all_entries()[:_RETRY_NODES_SCANNED]:
            node_id = entry.node_id
            if (node_id == self._id or node_id in linked
                    or self._routing.is_silent(entry, now)):
                continue
            book = self._dial_log.get(node_id.raw.hex()) or {}
            for uri in self._known_addresses(node_id):
                interval = self._retry_interval(uri)
                if interval <= 0:
                    continue
                record = book.get(uri)
                due = 0.0 if record is None else max(
                    0.0, record["at"] + interval - now)
                if soonest is None or due < soonest:
                    soonest = due
                    if soonest <= 0.0:
                        return 0.0
        return soonest

    async def _address_retry_loop(self) -> None:
        """Re-dial the addresses of nodes we know but are not linked to.

        A node that dropped off because its ISP bounced, its laptop slept, or a
        switch rebooted comes back on its own address; without this, nothing
        tries again until something else needs a route. What each medium
        considers a reasonable cadence is its own setting; what is fixed here is
        that a pass costs at most `_RETRY_MAX_PER_PASS` dials however many nodes
        are waiting, and that a node already linked is never dialled again.

        Never raises: this loop dying would be a silent loss of recovery.

        It waits on the next address actually due, and on nothing at all when no
        medium has asked to be retried — which is every stock node, because
        `retry_interval` ships at 0 on every transport. The fixed tick it
        replaced woke twelve times a minute to walk sixty-four routing entries
        and rediscover, each time, that there was nothing it was allowed to do.
        `_RETRY_TICK` survives as the floor rather than the period: a medium
        that asks for a millisecond does not get one."""
        job = self._activity.register(
            "address-retry",
            "redials the known addresses of unlinked nodes, at the cadence each"
            " medium asks for",
            "a link dropped, or a medium's settings changed")
        while self._running:
            self._retry_wakeup.clear()
            job.ran()
            wait = self._retry_wait()
            if wait is None:
                # Nothing retryable. A dropped link or a changed setting is what
                # makes that untrue, and both wake us; the ceiling is only so
                # that a wake we somehow miss costs a delay and not the feature.
                try:
                    async with asyncio.timeout(_RETRY_IDLE_MAX):
                        await self._retry_wakeup.wait()
                except TimeoutError:
                    pass
                continue
            try:
                async with asyncio.timeout(max(wait, _RETRY_TICK)):
                    await self._retry_wakeup.wait()
                # Woken early. The wake says something is worth looking at, not
                # that the medium's cadence stops applying — `_retry_pass` tests
                # it per address anyway, and the floor keeps a flapping link
                # from buying a table scan per flap.
                await asyncio.sleep(_RETRY_TICK)
            except TimeoutError:
                pass
            try:
                await self._retry_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def _retry_pass(self) -> int:
        """One bounded round of re-dialling. Returns how many dials it made."""
        linked = {peer.authenticated_id for peer in self._peers
                  if peer.authenticated_id is not None and peer.session is not None}
        now = time.monotonic()
        budget = _RETRY_MAX_PER_PASS
        for entry in self._routing.all_entries()[:_RETRY_NODES_SCANNED]:
            if budget <= 0:
                break
            node_id = entry.node_id
            if (node_id == self._id or node_id in linked
                    or self._routing.is_silent(entry, now)):
                continue
            node_hex = node_id.raw.hex()
            book = self._dial_log.get(node_hex) or {}
            for uri in self._known_addresses(node_id):
                if budget <= 0:
                    break
                interval = self._retry_interval(uri)
                if interval <= 0:
                    continue
                record = book.get(uri)
                if record is not None and now - record["at"] < interval:
                    continue
                budget -= 1
                peer = await self._dial_uri(node_id, uri, _RETRY_DIAL_TIMEOUT)
                if peer is not None:
                    self._wake_neighbor_maintenance()
                    break               # linked again; the other addresses can wait
        return _RETRY_MAX_PER_PASS - budget

    async def console_retry_addresses(self, node_id_hex: str,
                                      uri: str = "") -> dict:
        """Console action: dial a node's addresses now — one, or all of them.

        Only addresses this node already knows for that identity are dialled.
        The console is authenticated, but "type a host and the node connects to
        it" is a different feature with a different threat model; adding a peer
        goes through the join and listener paths, which say what they are.

        Reports what every address did, in the same words the address table
        uses, because the point of pressing the button is to find out."""
        try:
            node_id = NodeID(bytes.fromhex(node_id_hex))
        except (ValueError, TypeError):
            return {"ok": False, "error": "bad id"}
        if node_id == self._id:
            return {"ok": False, "error": "self"}
        known = self._known_addresses(node_id)
        if not known:
            return {"ok": False, "error": "no known address for that node"}
        if uri:
            if uri not in known:
                return {"ok": False, "error": "not an address of that node"}
            targets = [uri]
        else:
            targets = known
        peer = self._link_to(node_id)
        in_use = peer.remote_addr if peer is not None else None
        results = []
        for target in targets:
            if target == in_use:
                results.append({"uri": target, "outcome": "in-use", "detail": "",
                                "ms": None})
                continue
            linked = await self._dial_uri(node_id, target, _RETRY_DIAL_TIMEOUT)
            record = (self._dial_log.get(node_id.raw.hex()) or {}).get(target) or {}
            results.append({"uri": target,
                            "outcome": record.get("outcome", "no-answer"),
                            "detail": record.get("detail", ""),
                            "ms": record.get("ms")})
            if linked is not None:
                in_use = target
                self._wake_neighbor_maintenance()
                if not uri:
                    break               # linked; stop working down the list
        return {"ok": True, "connected": in_use is not None, "results": results}

    # -- steering a link onto a better address ------------------------------

    def _ensure_address_steering(self) -> None:
        if self._steer_task is None or self._steer_task.done():
            self._steer_task = asyncio.create_task(self._address_steering_loop())

    async def _stop_address_steering(self) -> None:
        task = self._steer_task
        self._steer_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def set_dynamic_address(self, enabled: bool) -> None:
        """Turn latency-based address steering on or off on a running node."""
        self._dynamic_address = bool(enabled)
        self._steer_wakeup.set()
        if not self._dynamic_address:
            self._steer_seen.clear()

    @property
    def dynamic_address(self) -> bool:
        return self._dynamic_address

    async def _address_steering_loop(self) -> None:
        """Move a link onto a better address of the same node, if there is one.

        A node reachable at several addresses is usually reachable at several
        *qualities* — a LAN address and the same machine's public one, IPv4 and
        IPv6 through different paths. Whichever was dialled first is the one in
        use, and it is chosen by order, not by how it performs.

        One candidate per pass, at most, and only when the operator asked for
        it. The measurement is a real link: the candidate is dialled and pinged,
        because an address that looks fast and cannot complete a handshake is
        not a better address. The loser is closed either way, so the node never
        keeps two links to one peer beyond the measurement."""
        job = self._activity.register(
            "steering",
            "moves a link onto a better-scoring address of the same node, when"
            " asked to",
            "the dynamic-address switch")
        while self._running:
            job.ran()
            if not self._dynamic_address:
                # Off is the default and the normal state. Waiting on the switch
                # costs nothing; waking every minute to read a boolean costs a
                # timer for the life of the process.
                self._steer_wakeup.clear()
                if not self._dynamic_address:   # flipped between test and clear
                    await self._steer_wakeup.wait()
                continue
            await asyncio.sleep(_ADDR_STEER_INTERVAL)
            if not self._dynamic_address:
                continue
            try:
                await self._steer_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    def _steer_candidate(self) -> tuple:
        """The one link worth examining this pass, and the address to try.

        Returns ``(peer, uri)`` or ``(None, "")``. Skips anything we cannot
        judge: a link with no measured latency, an address already in use, and
        one measured recently enough that the answer would be the same."""
        now = time.monotonic()
        for peer in list(self._peers):
            node_id = peer.authenticated_id
            if node_id is None or peer.session is None:
                continue
            if peer.last_rtt is None:
                continue        # never measured: nothing to compare against
            node_hex = node_id.raw.hex()
            seen = self._steer_seen.get(node_hex) or {}
            for uri in self._known_addresses(node_id):
                if uri == peer.remote_addr:
                    continue
                at = seen.get(uri)
                if at is not None and now - at < _ADDR_STEER_COOLDOWN:
                    continue
                return peer, uri
        return None, ""

    def _note_steer(self, node_hex: str, uri: str) -> None:
        """Remember that an address was measured. Bounded on both axes, like
        every other table keyed by something a peer can influence."""
        seen = self._steer_seen.get(node_hex)
        if seen is None:
            while len(self._steer_seen) >= _DIAL_LOG_NODES:
                self._steer_seen.pop(next(iter(self._steer_seen)))
            seen = self._steer_seen[node_hex] = OrderedDict()
        seen.pop(uri, None)
        while len(seen) >= _DIAL_LOG_ADDRESSES:
            seen.pop(next(iter(seen)))
        seen[uri] = time.monotonic()

    async def _measure_peer(self, peer: '_Peer') -> float | None:
        """Average round-trip of a few pings, in milliseconds, or None."""
        samples = []
        for _ in range(_ADDR_STEER_PROBES):
            if peer.session is None:
                break
            try:
                await self.ping(peer)
            except Exception:
                break
            deadline = time.monotonic() + _DIRECT_PING_TIMEOUT
            while peer.ping_sent_at is not None and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            if peer.ping_sent_at is not None or peer.last_rtt is None:
                break
            samples.append(peer.last_rtt * 1000.0)
        if not samples:
            return None
        return round(sum(samples) / len(samples), 1)

    async def _steer_pass(self) -> str:
        """Examine one candidate address. Returns what happened, for the tests
        and the trace — never raises, and never leaves two links standing."""
        peer, uri = self._steer_candidate()
        if peer is None:
            return "nothing to examine"
        node_id = peer.authenticated_id
        node_hex = node_id.raw.hex()
        self._note_steer(node_hex, uri)
        current = await self._measure_peer(peer)
        if current is None:
            return "current link did not answer"
        candidate = await self._dial_uri(node_id, uri, _RETRY_DIAL_TIMEOUT,
                                         probe=True)
        if candidate is None:
            return "candidate did not connect"
        better = False
        try:
            measured = await self._measure_peer(candidate)
            # The same score the dial order uses, cut by what each link is
            # losing — so "prefer this medium", "this address is faster" and
            # "this link works" are settled by one rule rather than three that
            # can disagree. A link losing probes is what steering exists to
            # leave, so it must count here or it never gets left.
            better = (measured is not None
                      and self._address_score(uri, measured)
                      * self._loss_factor(candidate)
                      - self._address_score(peer.remote_addr or uri, current)
                      * self._loss_factor(peer)
                      >= _ADDR_STEER_MIN_GAIN)
        finally:
            loser = peer if better else candidate
            candidate.probation = False   # whichever survives is a link like any other
            self._log_link_end(
                loser,
                f"address steering: {self._label(candidate)} scored better"
                if better else
                f"address steering: the candidate scored no better than {self._label(peer)}")
            try:
                await loser.stop()
            except Exception:
                pass
            if loser in self._peers:
                self._peers.remove(loser)
        if better:
            return "moved to " + uri
        return "kept the current address"


    # -- replacing a link that is losing too much to be one -----------------
    #
    # See `_LOSS_RESCUE_SHARE` for why this exists at all: between "scored out
    # of the traffic" and "cut for answering nothing" sits the link that
    # answers four probes in five, and nothing in this node used to do anything
    # about it. An operator did, by hand, with the button below.

    def _link_is_failing(self, peer: '_Peer') -> bool:
        """Is this link losing more of its probes than a link may lose?

        Judged on the **recent window** and on nothing else. The lifetime share
        of a link that worked all afternoon and broke ten minutes ago is still
        near zero — a thousand good probes outvote the dead ones — so a node
        reading that never notices, which is the whole complaint.

        `None` below `_LOSS_RESCUE_PROBES` outcomes, and `None` is not a
        verdict: a link with three probes behind it has proved nothing, and a
        peer too old to echo a probe token records no outcomes at all (see
        `ping`), so it can never be called failing on evidence we do not have.
        """
        try:
            loss = peer.quality.recent_loss(minimum=_LOSS_RESCUE_PROBES)
        except Exception:
            return False
        return loss is not None and loss > _LOSS_RESCUE_SHARE

    def _note_failing_links(self) -> None:
        """Name the identities whose way there is failing. Runs on the
        keepalive sweep — the one place a link's probe history is judged —
        never raises, never awaits.

        Only an identity **every** one of whose links is failing. A node
        reached over two media still has a working way there and `_link_score`
        already sends the traffic down it; opening a third link to fix that is
        paying a handshake to solve nothing.

        An identity that recovered is dropped rather than left to be re-read by
        the pass: a book that only ever grows entries is a book that dials for
        reasons that stopped being true."""
        live: dict[NodeID, list[_Peer]] = {}
        for peer in self._peers:
            target = peer.authenticated_id
            if target is None or peer.session is None:
                continue
            if peer.relay_only or peer.probation or peer.tarpit_until:
                continue
            live.setdefault(target, []).append(peer)
            failing = self._link_is_failing(peer)
            if failing != getattr(peer, "failing", False):
                peer.failing = failing
                if self.logs.enabled:
                    self.log("link failing: it loses too many probes"
                             if failing else "link recovered", source="peers",
                             level=logbook.WARN if failing else logbook.INFO,
                             topic="link", node=self._short_id(target),
                             link=self._label(peer), **self._link_figures(peer))
        for target, links in live.items():
            if not all(getattr(peer, "failing", False) for peer in links):
                self._rescue.pop(target, None)
                continue
            if target in self._rescue:
                continue
            self.log("every link to a node is failing: a new one will be dialled",
                     source="peers", level=logbook.WARN, topic="rescue",
                     node=self._short_id(target),
                     links=" ".join(self._label(peer) for peer in links))
            self._rescue[target] = None
            while len(self._rescue) > _RESCUE_TRACKED:
                self._rescue.popitem(last=False)

    def _note_rescue(self, target: NodeID, replaced: bool) -> None:
        """How the last rescue went, so an identity whose every address is as
        bad as the link we hold is not re-dialled on every sweep for the life
        of the node."""
        if replaced:
            self._rescue_log.pop(target, None)
            return
        failures = self._rescue_log.get(target, (0, 0.0))[0] + 1
        delay = min(_RESCUE_MAX, _RESCUE_MIN * (2 ** min(failures - 1, 5)))
        self._rescue_log[target] = (failures, time.monotonic() + delay)
        self._rescue_log.move_to_end(target)
        while len(self._rescue_log) > _RESCUE_TRACKED:
            self._rescue_log.popitem(last=False)

    def _ensure_link_rescue(self) -> None:
        if self._rescue_task is None or self._rescue_task.done():
            self._rescue_task = asyncio.create_task(self._rescue_loop())

    async def _stop_link_rescue(self) -> None:
        task = self._rescue_task
        self._rescue_task = None
        self._rescue_wakeup.set()
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _rescue_loop(self) -> None:
        """Replace the failing links the sweep named, one identity at a time.

        Waits on the book being filled and on nothing else: a node whose links
        all work never wakes here. The ceiling is only so that a wake somehow
        missed costs a delay rather than the feature.

        Never raises: this loop dying would be a silent loss of recovery, and
        the state it recovers from is the one an operator notices last."""
        job = self._activity.register(
            "link-rescue",
            "re-dials a node whose link is losing too many probes to be one,"
            " and keeps whichever of the two links is better",
            "a keepalive sweep found every link to a node above the loss share")
        while self._running:
            self._rescue_wakeup.clear()
            job.ran()
            if not self._rescue:
                try:
                    async with asyncio.timeout(_RESCUE_IDLE_MAX):
                        await self._rescue_wakeup.wait()
                except TimeoutError:
                    pass
                continue
            try:
                await self._rescue_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            # A rescue is a dial and a handshake, and what asks for one is how
            # a peer's link behaves: the floor is what stops a link flapping
            # around the threshold from buying one per sweep (gotchas §12).
            await asyncio.sleep(_RESCUE_FLOOR)

    async def _rescue_pass(self) -> int:
        """One identity, at most. Returns how many links it replaced.

        Every condition is re-read here rather than trusted from the sweep that
        filled the book: the link may have recovered, it may have died outright
        (the reconnect book has it then, and two loops dialling one node is one
        too many), and the backoff may still be running."""
        while self._rescue:
            target, _ = self._rescue.popitem(last=False)
            peer = self._link_to(target)
            if peer is None or not self._link_is_failing(peer):
                continue
            if time.monotonic() < self._rescue_log.get(target, (0, 0.0))[1]:
                continue
            return 1 if await self._rescue_link(target, peer) else 0
        return 0

    async def _rescue_link(self, target: NodeID, peer: '_Peer') -> bool:
        """Dial that identity's addresses, and keep the better of the two links.

        This is what the console's "retry every address" does, decided by the
        node instead of by a person — working down the addresses in preference
        order and stopping at the first that authenticates.

        **The address already in use is a candidate like any other**, and often
        the only one there is. A half-open TCP connection and a NAT mapping
        that expired are both repaired by a *new* connection to the same place,
        not by a different address; the dial is marked `probe=True`, so the
        duplicate reaper leaves the pair alone and this pass closes the loser
        itself (see `_redundant_links`).

        The comparison is `_link_score` on both sides — the same rule that
        chooses which link carries traffic and which address gets dialled —
        because "this medium is preferred", "this address is faster" and "this
        link works" are one question, and a second rule here would contradict
        the first the day either changes. One verdict differs from steering's:
        an incumbent that answers **nothing** loses outright, since that
        silence is the entire reason we dialled."""
        candidate = None
        for uri in self._known_addresses(target)[:_RESCUE_DIALS_PER_PASS]:
            candidate = await self._dial_uri(target, uri, _RETRY_DIAL_TIMEOUT,
                                             probe=True)
            if candidate is not None:
                break
        if candidate is None:
            self._note_rescue(target, False)
            self.log("rescue: no address answered", source="peers",
                     level=logbook.WARN, topic="rescue",
                     node=self._short_id(target), link=self._label(peer))
            return False
        if peer.session is None or peer not in self._peers:
            # It died under us while we were dialling. Nothing left to compare
            # against and nothing to close: the candidate is simply the link.
            candidate.probation = False
            self._note_rescue(target, True)
            self._stop_chasing(target)
            self._note_change("links")
            return True
        current = await self._measure_peer(peer)
        measured = await self._measure_peer(candidate)
        better = measured is not None and (
            current is None
            or self._link_score(candidate) - self._link_score(peer)
            >= _ADDR_STEER_MIN_GAIN)
        loser = peer if better else candidate
        candidate.probation = False   # whichever survives is a link like any other
        self._log_link_end(
            loser,
            f"rescue: replaced by {self._label(candidate)}, which measured better"
            if better else
            f"rescue: the new link measured no better than {self._label(peer)}")
        try:
            await loser.stop()
        except Exception:
            pass
        if loser in self._peers:
            self._peers.remove(loser)
        self._note_rescue(target, better)
        if better:
            self._activity.note(
                "link", "replaced a failing link to " + target.raw.hex()[:16])
            self._note_change("links")
        return better

    def _address_status(self, node_hex: str, addresses, peer) -> list[dict]:
        """Every address we know for a node, and what happened at each.

        The live link wins over the log: an address carrying traffic right now
        is "in use" whatever it did last week."""
        now = time.monotonic()
        in_use = None
        if peer is not None:
            in_use = peer.remote_addr
            if in_use is None:
                in_use = medium.endpoints(peer.transport).get("remote")
        book = self._dial_log.get(node_hex) or {}
        rows = []
        for uri in list(addresses)[:_DIAL_LOG_ADDRESSES]:
            record = book.get(uri)
            if uri == in_use:
                outcome, detail, ago, took = "in-use", "", None, None
            elif record is None:
                outcome, detail, ago, took = "untried", "", None, None
            else:
                outcome = record["outcome"]
                detail = record["detail"]
                ago = max(0.0, now - record["at"])
                took = record["ms"]
            rows.append({"uri": uri, "outcome": outcome, "detail": detail,
                         "ago": ago, "ms": took})
        # An address we are connected to but never advertised (an accepted link)
        # still belongs in the list — it is the one actually carrying traffic.
        if in_use and all(row["uri"] != in_use for row in rows):
            rows.insert(0, {"uri": in_use, "outcome": "in-use", "detail": "",
                            "ago": None, "ms": None})
        return rows

    def _link_view(self, peer: '_Peer', now: float) -> dict:
        """One link, as an operator needs to see it.

        The endpoints and the extra counters come from the transport itself
        (``BaseTransport.endpoints`` / ``stats``), so a medium this file has
        never heard of describes itself and shows up in the console with no
        change here."""
        transport = peer.transport
        # Both through the one reader, which guards the call *and* the answer.
        # This used to guard only the call, and bound `stats` here rather than
        # where every other medium answer is bounded — two spellings of one
        # rule, and the one a new call site copies is whichever it happens to
        # be sitting next to (`src/transports/medium.py`).
        endpoints = medium.endpoints(transport)
        stats = medium.stats(transport)
        return {
            "scheme": self._peer_scheme(peer),
            "dialled": peer.remote_addr,
            "local": endpoints.get("local"),
            "remote": endpoints.get("remote"),
            "direction": "outbound" if peer.is_client_side else "inbound",
            "since": max(0.0, now - peer.connected_at),
            "quality": peer.quality.as_dict(),
            "counters": peer.counters.as_dict(),
            "malformed": peer._malformed,
            "stats": dict(list(stats.items())[:16]),
        }

    def _peer_scheme(self, peer: '_Peer') -> str | None:
        """Best-effort transport scheme of a peer's link, for the console."""
        addr = peer.remote_addr
        if addr and "://" in addr:
            return addr.split("://", 1)[0]
        scheme_of = getattr(self._transport_manager, "scheme_of", None)
        scheme = scheme_of(peer.transport) if scheme_of is not None else None
        if scheme is not None:
            return scheme
        # A listener the node started itself need not be in the registry, so
        # ask the link what medium it runs over. This is the medium-agnostic
        # form of the `isinstance(..., UDPTransport)` it replaces, and unlike
        # asking a server which links it owns, it holds for a dialled link too
        # — a dialled transport has no server behind it at all.
        ask = getattr(peer.transport, "scheme", None)
        return ask() if ask is not None else None

    def _transport_details(self) -> list[dict]:
        """Per-scheme view of the transport layer for the console: listeners,
        ports, open links — plus hole-punching state for udp://.

        `links` counts links and not nodes on purpose: a transport carries
        links, and one node reached over both tcp and udp is one link on each.
        The console labels it "Links" for the same reason."""
        listening = self.listening_uris()
        by_scheme: dict[str, list[str]] = {}
        for uri in listening:
            parsed = _validate_uri(uri)
            if parsed is not None:
                by_scheme.setdefault(parsed[0], []).append(uri)

        links_by_scheme: dict[str, int] = {}
        for p in self._peers:
            scheme = self._peer_scheme(p)
            if scheme is not None:
                links_by_scheme[scheme] = links_by_scheme.get(scheme, 0) + 1

        self._prune_punch_pending()
        details: list[dict] = []
        schemes = set(self._transport_manager.schemes()) | set(by_scheme)
        if self._udp_server is not None:
            schemes.add("udp")
        for scheme in sorted(schemes):
            uris = by_scheme.get(scheme, [])
            ports: list[int] = []
            for uri in uris:
                hp = split_host_port(_validate_uri(uri)[1])
                if hp is not None:
                    try:
                        ports.append(int(hp[1]))
                    except ValueError:
                        pass
            entry: dict = {
                "scheme": scheme,
                "listening": uris,
                "ports": sorted(set(ports)),
                "links": links_by_scheme.get(scheme, 0),
            }
            if scheme == "udp":
                now = time.monotonic()
                ready, reason = self._punch_readiness()
                entry["hole_punch"] = {
                    "udp_port": self.udp_port(),
                    "keepalive": self._punch_keepalive,
                    "public_udp": (f"{self._observed_udp_addr[0]}:"
                                   f"{self._observed_udp_addr[1]}"
                                   if self._observed_udp_addr else None),
                    "ready": ready,
                    "reason": reason,
                    "relay_nodes": self._relay_node_count(),
                    "manual_holes": [{
                        "addr": f"{h}:{p}",
                        "sent": e["sent"],
                        "active": not e["task"].done(),
                        "age": now - e["started"],
                    } for (h, p), e in self._manual_holes.items()],
                    "stats": dict(self._punch_stats),
                    "pending": [{
                        "target": s.target.raw.hex(),
                        "remote_addr": s.remote_udp_addr,
                        "probes_sent": s.probes_sent,
                        "probes_received": s.probes_received,
                        "ack_received": s.ack_received,
                        "expires_in": max(0.0, s.deadline - now),
                    } for s in self._punch_pending.values()],
                }
            details.append(entry)
        return details

    def _relay_node_count(self) -> int:
        """How many *nodes* could coordinate a punch (or be relayed between).
        Hole punching is impossible without at least one.

        Nodes, not links: two links to the same node are still one coordinator,
        and counting links here would have told the operator they had two ways
        through when they had one."""
        return len(self._authenticated_peers())

    def _punch_readiness(self) -> tuple[bool, str]:
        """Explain, for the console, whether a punch can happen right now.

        Punching is on-demand: it only fires when this node tries to reach a
        peer it can't connect to directly AND shares a relay with. This tells
        the operator why nothing is punching — the top question behind NAT."""
        if not self._punch_enabled:
            return False, "hole punching is off"
        if self._udp_server is None:
            return False, "no UDP listener — start UDP first"
        relays = self._relay_node_count()
        if relays == 0:
            return False, ("no connected node to coordinate through — join a "
                           "reachable node (a public rendezvous) first")
        return True, (f"ready — {relays} node(s) can coordinate a punch; it "
                      "fires on demand when you reach an unreachable node")

    def console_set_punch_enabled(self, enabled: bool) -> bool:
        """Enable/disable UDP hole punching at runtime (default: enabled).
        Disabling also drops in-flight punch attempts."""
        self._punch_enabled = bool(enabled)
        if not self._punch_enabled:
            self._punch_pending.clear()
        return self._punch_enabled

    async def console_start_udp(self, port: int) -> None:
        if not isinstance(port, int) or not (0 < port < 65536):
            raise ValueError("invalid port")
        try:
            await self.start_udp(port)
        except OSError as exc:
            raise ValueError(f"cannot listen on UDP port {port}: "
                             f"{exc.strerror or exc}") from None

    async def console_stop_udp(self) -> None:
        await self.stop_udp()

    def console_recheck_net(self) -> bool:
        """Force an immediate network re-check (rate-limited by the monitor)."""
        if self._net_monitor is None:
            return False
        self._net_monitor.poke("manual")
        return True

    async def console_add_listen(self, uri: str) -> None:
        if not isinstance(uri, str) or not (0 < len(uri) <= _MAX_URI_LEN):
            raise ValueError("invalid URI")
        parsed = _validate_uri(uri)
        if parsed is None:
            raise ValueError("invalid URI")
        if not self._transport_manager.is_supported(parsed[0]):
            raise ValueError(f"unsupported scheme: {parsed[0]}")
        try:
            await self.add_listen(uri)
        except OSError as exc:
            raise ValueError(f"cannot listen on {uri}: "
                             f"{exc.strerror or exc}") from None

    async def console_remove_listen(self, uri: str) -> bool:
        return await self.remove_listen(uri)

    # -- two-step connect exchange ----------------------------------------
    # The simple way to link two nodes with no shared relay: B (joiner) makes
    # a request block → paste into A (host) → A returns an invite block →
    # paste into B → B connects. Each side opens a NAT hole toward the other's
    # UDP endpoints during the exchange, so the join traverses both NATs.

    def console_connect_request(self) -> str:
        """Step 1 (joiner): a base64 block listing the endpoints we can be
        reached at. Hand it to the node you want to join."""
        return _encode_conn_block("req",
                                  uris=self.announced_uris(_JOIN_BLOCK_MAX_URIS))

    def console_connect_accept(self, block: str) -> str:
        """Step 2 (host): ingest the joiner's request, open NAT holes toward
        its UDP endpoints, mint a one-time code, and return an invite block to
        send back. The block is hostile input — fully validated."""
        data = _decode_conn_block(block, "req")
        peer_uris = self._valid_candidate_uris(data.get("uris"))
        code = self.generate_invite()
        self._open_holes_from_uris(peer_uris, _CONN_HOLE_SUSTAIN)
        return _encode_conn_block("inv", code=code,
                                  uris=self.announced_uris(_JOIN_BLOCK_MAX_URIS))

    def console_connect_complete(self, block: str) -> dict:
        """Step 3 (joiner): ingest the host's invite, open NAT holes toward its
        UDP endpoints, and join it over every advertised address."""
        data = _decode_conn_block(block, "inv")
        code = data.get("code")
        if not isinstance(code, str) or not (0 < len(code) <= 64):
            raise ValueError("invalid code in block")
        candidates = self._valid_candidate_uris(data.get("uris"))
        self._open_holes_from_uris(candidates, _CONN_HOLE_SUSTAIN)
        return self._start_join(candidates, code)

    def _valid_candidate_uris(self, uris) -> list[str]:
        """Validate a pasted URI list (hostile input): bounded, well-formed,
        and only schemes this node actually has a transport for. Ordered to try
        a global IPv6 address first — no NAT there, so a direct link often
        works where IPv4 would need punching or a relay."""
        if not isinstance(uris, list) or not uris:
            raise ValueError("no addresses in block")
        out: list[str] = []
        for uri in uris[:_JOIN_BLOCK_MAX_URIS]:
            if not isinstance(uri, str) or len(uri) > _MAX_URI_LEN:
                continue
            parsed = _validate_uri(uri)
            if parsed is None or not self._transport_manager.is_supported(parsed[0]):
                continue
            if uri not in out:
                out.append(uri)
        if not out:
            raise ValueError("no address uses a transport this node supports")
        return self._preferred(out)

    def _open_holes_from_uris(self, uris: list[str], duration: float) -> int:
        """Open a NAT hole toward every udp:// endpoint in *uris*. No-op without
        a UDP listener. Bounded by the manual-hole table."""
        if self._udp_server is None:
            return 0
        opened = 0
        for uri in uris:
            parsed = _validate_uri(uri)
            if parsed is None or parsed[0] != "udp":
                continue
            hp = split_host_port(parsed[1])
            if hp is None:
                continue
            try:
                self.console_open_hole(hp[0], int(hp[1]), duration)
                opened += 1
            except ValueError:
                continue
        return opened

    def _start_join(self, candidates: list[str], code: str) -> dict:
        self._begin_join()
        self._join_task = asyncio.create_task(
            self._join_block_task(candidates, code))
        return {"candidates": len(candidates)}

    # -- relayed invitation (single block, no direct link needed) -----------

    def _is_world_address(self, uri: str) -> bool:
        """Could somebody on the open internet dial this?

        A globally-routable IP, or a name — a hostname is *meant* to resolve to
        somewhere reachable, and refusing to believe one would rule out every
        node behind a DNS entry. A private or link-local address is reachable
        only from the network it belongs to, and that is the whole distinction
        this answers."""
        result = _validate_uri(uri)
        if result is None:
            return False
        hp = split_host_port(result[1])
        if hp is None:
            return False
        host = hp[0]
        if _is_ip_address(host):
            return is_global_ip(host)
        return bool(host)

    def _select_relays(self, limit: int = 5) -> list[str]:
        """Addresses at which a joiner can reach a node that will bridge to us.

        Three things were wrong with the old rule — the `remote_addr` of the
        links *we* dialled, "we reached them so a joiner likely can too".

        - **It is the address we used.** For a peer on our own LAN that is
          `192.168.x.y`, and this block is being handed to somebody who is not
          on our LAN. The joiner then works down a list of addresses that
          cannot possibly connect, reports "no relay found", and the operator
          goes and finds a node with a public IP to join against directly —
          which is exactly what happened.
        - **"We reached them" is not "a stranger can".** That is testable and
          was not tested: a globally-routable address says it, a private one
          says the opposite.
        - **It skipped every peer that dialled us**, which is the half of the
          mesh most likely to be publicly reachable in the first place.

        So: every authenticated peer, by the addresses **it advertises** —
        which is what it says a stranger can reach it at, and which (since
        `advertised_uris` requires proof) is a claim it has had to earn.
        World-reachable first, then the rest, because a LAN joiner still wants
        the LAN ones and a list that is merely *ordered* costs nothing."""
        world: list[str] = []
        local: list[str] = []
        seen: set[str] = set()
        for peer in self._authenticated_peers():
            node_id = peer.authenticated_id
            if node_id is None:
                continue
            uris = list(self._known_addresses(node_id))
            if peer.remote_addr and peer.remote_addr not in uris:
                # An address we reached it at that it does not advertise. Last
                # in its own group: it works for us, which is evidence, and it
                # is not what the node says about itself, which is better.
                uris.append(peer.remote_addr)
            for uri in uris:
                if uri in seen or _validate_uri(uri) is None:
                    continue
                seen.add(uri)
                if self._is_world_address(uri):
                    world.append(uri)
                else:
                    local.append(uri)
        return (world + local)[:limit]

    def console_relay_invite(self) -> str:
        """Generate a single invite block for a node we want to bring in, even
        with no direct link: it carries a signed rendezvous token plus a list
        of relays the joiner can reach us through."""
        code = self.generate_invite()
        exp = int(time.time()) + _RELAY_INVITE_TTL
        token = self._identity.sign(_seek_signed_blob(_h_code(code), exp))
        payload = {
            "v": 3, "kind": "relay-inv", "code": code, "exp": exp,
            "pub": self._identity.dsa_public_key.hex(),
            "token": token.hex(), "relays": self._select_relays(),
        }
        return base64.b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")

    def console_relay_join(self, block: str) -> dict:
        """Ingest a relay-invite block and join in the background: route a
        signed seek toward the inviter through each relay until the tunnelled
        handshake yields a session. Hostile input — fully validated."""
        # relay-inv is v3 (not the v2 connect exchange) — parse explicitly
        if not isinstance(block, str) or not (0 < len(block) <= _RELAY_BLOCK_MAX_LEN):
            raise ValueError("invalid block")
        try:
            data = json.loads(base64.b64decode("".join(block.split()), validate=True))
        except Exception:
            raise ValueError("invalid or corrupt block") from None
        if not isinstance(data, dict) or data.get("v") != 3 or data.get("kind") != "relay-inv":
            raise ValueError("not a relay-invite block")
        code = data.get("code")
        if not isinstance(code, str) or not (0 < len(code) <= 64):
            raise ValueError("invalid code in block")
        exp = data.get("exp")
        if not isinstance(exp, int) or exp < time.time():
            raise ValueError("invite block expired")
        try:
            inviter_pub = bytes.fromhex(data.get("pub", ""))
            token = bytes.fromhex(data.get("token", ""))
        except (ValueError, TypeError):
            raise ValueError("malformed block fields") from None
        if not inviter_pub or not token:
            raise ValueError("malformed block fields")
        try:
            inviter_id = NodeID.from_public_key(inviter_pub)
        except Exception:
            raise ValueError("bad inviter key") from None
        if inviter_id == self._id:
            raise ValueError("that is our own invite")
        relays = data.get("relays")
        candidates: list[str] = []
        if isinstance(relays, list):
            for uri in relays[:_JOIN_BLOCK_MAX_URIS]:
                if (isinstance(uri, str) and len(uri) <= _MAX_URI_LEN
                        and _validate_uri(uri) is not None
                        and uri not in candidates):
                    parsed = _validate_uri(uri)
                    if self._transport_manager.is_supported(parsed[0]):
                        candidates.append(uri)
        candidates = self._preferred(candidates)
        # No relay in the block is not fatal if we can look for one on the LAN
        # (a broadcast-capable transport is up).
        can_discover = self._udp_server is not None
        if not candidates and not can_discover:
            raise ValueError("no reachable relay in block")
        self._begin_join()
        self._join_task = asyncio.create_task(
            self._relay_join_task(inviter_id, inviter_pub, code, exp, token,
                                  candidates, discover=can_discover))
        return {"relays": len(candidates)}

    # -- LAN relay discovery (broadcast) ------------------------------------

    def _lan_relay_addrs(self) -> list[str]:
        """Addresses a LAN peer can reach us at to relay through — our own
        reachable addresses. Answered to discovery beacons."""
        out: list[str] = []
        seen: set[str] = set()
        for d in self.reachability():
            a = d.get("address")
            if a and a not in seen:
                seen.add(a)
                out.append(a)
        return out[:8]

    async def start_lan_discovery(self) -> None:
        """Answer LAN discovery beacons so joiners on our medium can find us as
        a relay. Opt-in — it exposes our addresses to the local broadcast domain."""
        if self._lan_discovery is not None:
            return
        from .lan_discovery import LanDiscovery
        disc = LanDiscovery(self._id.raw, self._lan_relay_addrs)
        await disc.start()      # a port that will not open is the caller's to say
        self._lan_discovery = disc

    async def stop_lan_discovery(self) -> None:
        if self._lan_discovery is not None:
            await self._lan_discovery.stop()
            self._lan_discovery = None

    async def discover_lan_relays(self, timeout: float = 1.5,
                                  targets: tuple = ("255.255.255.255",)) -> list[str]:
        """Broadcast a beacon and collect relay addresses from LAN members.
        Only URIs whose scheme we support are returned. Bounded."""
        from .lan_discovery import LanDiscovery
        try:
            found = await LanDiscovery(self._id.raw, lambda: []).discover(
                timeout=timeout, targets=targets)
        except Exception:
            return []
        out: list[str] = []
        for uri in found[:_JOIN_BLOCK_MAX_URIS]:
            parsed = _validate_uri(uri)
            if (parsed is not None and len(uri) <= _MAX_URI_LEN
                    and self._transport_manager.is_supported(parsed[0])
                    and uri not in out):
                out.append(uri)
        return out

    def _seek_from_block(self, inviter_id: NodeID, inviter_pub: bytes,
                         code: str, exp: int, token: bytes) -> Packet:
        payload = _encode_seek(exp, _h_code(code), inviter_pub, token)
        return Packet.create(INVITE_SEEK, self._id.raw, inviter_id.raw,
                             payload, ttl=_SEEK_TTL)

    async def _relay_join_task(self, inviter_id, inviter_pub, code, exp, token,
                               relays: list[str], discover: bool = False) -> None:
        status = self._join_status
        outcome = {"reason": "no relay was found", "detail": ""}
        try:
            candidates = list(relays)
            # Opportunistic: ask the LAN if a member can relay us, and append
            # any answers we don't already have.
            if discover:
                status["current"] = "discovering relays on LAN…"
                for uri in await self.discover_lan_relays():
                    if uri not in candidates:
                        candidates.append(uri)
            if not candidates:
                status["tried"].append({"uri": "-", "error": "no relay found"})
                return
            for uri in candidates:
                status["current"] = uri
                outcome = await self._relay_join_through(
                    uri, inviter_id, code,
                    self._seek_from_block(inviter_id, inviter_pub, code, exp,
                                          token))
                self._note_join_try(uri, outcome)
                if outcome["ok"]:
                    return
        finally:
            self._end_join(outcome)

    async def _safe_stop_peer(self, peer: '_Peer', why: str = "") -> None:
        self._log_link_end(peer, why or "closed by this node")
        try:
            await peer.stop()
        except Exception:
            pass
        self._forget_bundle(peer)
        if peer in self._peers:
            self._peers.remove(peer)
            self._note_change("links")

    def console_invite_block(self) -> str:
        """A shareable join bundle: base64 JSON with a fresh invite code and
        every URI we advertise. The receiving node tries them all."""
        code = self.generate_invite()
        payload = {"v": 1, "code": code,
                   "uris": self.announced_uris(_JOIN_BLOCK_MAX_URIS)}
        return base64.b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")

    def console_join_block(self, block: str) -> dict:
        """Validate a one-shot invite block and start joining in the background.

        The block is attacker-supplied input (pasted by the operator, but
        crafted by whoever produced it): every field is type- and size-checked,
        addresses are capped and URI-validated, and only schemes with a
        registered transport are kept.
        """
        if not isinstance(block, str) or not (0 < len(block) <= _JOIN_BLOCK_MAX_LEN):
            raise ValueError("invalid block")
        try:
            data = json.loads(base64.b64decode("".join(block.split()), validate=True))
        except Exception:
            raise ValueError("invalid block") from None
        if not isinstance(data, dict) or data.get("v") != 1:
            raise ValueError("unsupported block version")
        code = data.get("code")
        if not isinstance(code, str) or not (0 < len(code) <= 64):
            raise ValueError("invalid code in block")
        candidates = self._valid_candidate_uris(data.get("uris"))
        return self._start_join(candidates, code)

    async def _join_block_task(self, uris: list[str], code: str) -> None:
        """Try each candidate URI until one yields an authenticated session."""
        outcome = None
        try:
            for uri in uris:
                self._join_status["current"] = uri
                outcome = await self.console_join(uri, code)
                self._note_join_try(uri, outcome)
                if outcome["ok"]:
                    return
        finally:
            self._end_join(outcome)

    def console_root_cert_hex(self) -> str:
        """Our self-signed root cert, hex-encoded — paste it into another node's
        console to have that node trust ours."""
        return self._identity.self_signed_cert().serialize().hex()

    def console_add_root(self, cert_hex: str) -> bool:
        """Trust another node's self-signed root cert (hex). Returns success."""
        try:
            cert = Certificate.deserialize(bytes.fromhex(cert_hex))
        except Exception:
            return False
        if not cert.is_self_signed:
            return False
        self._cert_store.add(cert)
        self._trust_root(cert.subject_id)
        return True

    def _cert_add(self, cert: Certificate) -> bool:
        """Take one certificate and mark the store for writing."""
        self._note_cert_arrival(cert)
        ok = self._cert_store.add(cert)
        if ok:
            self._note_cert_change()
        return ok

    def _note_cert_arrival(self, cert: Certificate) -> None:
        """Rule A1: one issuer admitted one subject we had never heard of.

        Asked before the store is touched, because "new" means new *to us* and
        a subject is only new once. One dict lookup and one set add — this sits
        on the path that absorbs a routing answer, and the whole point of the
        behavioural layer is that it costs the hot path integers.

        A pair rather than a counter, and that is the bound: a peer that could
        make us count the same subject twice — by handing it back after the
        store's own limits evicted it — could manufacture a burst under any
        issuer it liked. It can still cost the issuer a *notice*, which is all
        A1 ever produces, and never a sanction."""
        if cert.subject_id == cert.issuer_id or cert.issuer_id == self._id:
            return          # a root vouching for itself admits nobody, and we
                            # already know what we issued ourselves
        if len(self._cert_arrivals) >= _CERT_ARRIVALS_MAX:
            return
        if self._cert_store.knows(cert.subject_id):
            return
        self._cert_arrivals.add((cert.issuer_id.raw, cert.subject_id.raw))

    def _trust_root(self, node_id: NodeID) -> None:
        """Pin a trust root and mark the store for writing.

        Never call `CertStore.add_root` directly. The root set is persisted
        state exactly like the certificates are, but only `add` used to be
        paired with a mark, by convention — and `console_add_root` marked
        *before* pinning, so on the path that writes inline the file went out
        with the root still missing and the dirty flag already cleared. A
        mutation nobody marks is a root that is gone at the next restart, and
        the symptom is a peer that stops authenticating for no visible reason."""
        self._cert_store.add_root(node_id)
        self._note_cert_change()

    def _note_cert_change(self) -> None:
        """The cert store changed — get it to disk, eventually.

        `CertStore.save` serialises the *whole* store to hex JSON and writes it,
        synchronously. Doing that per certificate meant absorbing one chain of
        six re-wrote a multi-megabyte file six times, inside a receive loop.
        Same shape as `_persist_state`: mark dirty, let one task write."""
        if not self._cert_store_path:
            return
        self._certs_dirty = True
        self._wake_state_writer()
        if self._state_task is None:
            self._write_certs_now()   # no loop to write on

    def _write_certs_now(self) -> None:
        if not self._cert_store_path:
            return
        with self._disk_lock:
            self._certs_dirty = False
            try:
                self._cert_store.save(self._cert_store_path)
            except Exception as exc:
                # A disk problem must not take the node down, and must not
                # lose the certificate either: the writer tries again.
                self._certs_dirty = self._write_failed = True
                faults.note("writing the certificate store", exc)

    async def _keep_membership(self) -> None:
        """Put the membership just received on disk now, not after a debounce.

        The other end counts the code as used the moment we speak on this link,
        so a machine switched off before the write is out of the network with a
        code that no longer opens it. Off the loop, like every other write."""
        self._note_cert_change()
        self._persist_state()
        await asyncio.to_thread(self._write_certs_now)
        await asyncio.to_thread(self._write_state_now, self._state_taken())

    def _is_seen(self, key: int) -> bool:
        """Have we handled this exact packet already? Records it if not.

        ``key`` is `Packet.replay_key` — the BLAKE2b id, whichever hash the
        header arrived under, so one packet is one entry however it came.

        One pass over a flat table rather than a lookup and an insert into an
        `OrderedDict` — the ids are already 64 bits, and boxing each one cost
        about a hundred bytes to store eight (`seen.py`). Still exact: this is
        not a place to spend a false positive."""
        return self._seen_msgs.add(key)

    def _note_forwarded(self, key: int | None, arrived: _Peer, sent_to: _Peer) -> None:
        """Remember which way a routed packet went, bounded, so a copy that
        comes back can be sent another way (`_reroute_looped`)."""
        if key is None or arrived.authenticated_id is None \
                or sent_to.authenticated_id is None:
            return
        entry = self._fwd_book.get(key)
        if entry is None:
            while len(self._fwd_book) >= _FWD_BOOK_MAX:
                self._fwd_book.popitem(last=False)
            entry = ([], [])
            self._fwd_book[key] = entry
        for held, peer in ((entry[0], arrived), (entry[1], sent_to)):
            raw = peer.authenticated_id.raw
            if raw not in held and len(held) <= _ROUTE_SEND_FANOUT:
                held.append(raw)

    async def _reroute_looped(self, peer: _Peer, packet: Packet, key: int) -> None:
        """A routed packet we already passed on has come back to us, over a link
        it had not crossed here before: it went round a cycle. Send this copy
        down a neighbour the first one did not take, rather than dropping the only
        copy that is still alive.

        Bounded three ways: a copy over a link it already used here is a replay
        and is dropped as always; a packet leaves by at most
        `_ROUTE_SEND_FANOUT` distinct neighbours from this node; and a copy is
        forwarded once per duplicate received, so a replay buys no more than the
        same packet sent fresh would."""
        entry = self._fwd_book.get(key)
        if entry is None or packet.ttl <= 1 or peer.authenticated_id is None:
            return
        arrived, tried = entry
        via = peer.authenticated_id.raw
        if via in arrived or len(tried) >= _ROUTE_SEND_FANOUT \
                or len(arrived) > _ROUTE_SEND_FANOUT:
            return
        arrived.append(via)
        skip = set(arrived) | set(tried)
        target = NodeID(packet.dst_id)
        pool = [p for p in self._authenticated_peers(exclude=peer)
                if p.authenticated_id.raw not in skip]
        pool.sort(key=lambda p: target.distance(p.authenticated_id))
        sent = await self._send_to_candidates(
            packet, pool[:_ROUTE_SEND_FANOUT], decrement=True)
        if sent is not None and sent.authenticated_id is not None:
            tried.append(sent.authenticated_id.raw)
            self._metrics.total.on_relay(_HEADER_BYTES + len(packet.payload))

    async def _forward_packet(self, from_peer: _Peer, packet: Packet,
                              key: int | None = None) -> None:
        if packet.ttl <= 1:
            return
        target = NodeID(packet.dst_id)
        # Each hop repeats the ordered neighbor fallback. If the closest link
        # fails during send, the packet still gets every other bounded candidate
        # before it is dropped; TTL and msg_id dedup stop loops and flooding.
        peer = await self._send_to_candidates(
            packet, self._route_candidates(target, exclude=from_peer),
            decrement=True)
        if peer is not None:
            # Carried for somebody else. `peer.send` has already counted these
            # bytes as ours going out; this is the one place that knows they
            # were not ours, and it is one integer pair on a path that has just
            # done a routing decision and a write.
            self._metrics.total.on_relay(_HEADER_BYTES + len(packet.payload))
            self._note_forwarded(key, from_peer, peer)
            return
        # No live relay. Acquiring one takes seconds and must not happen here:
        # this runs in from_peer's receive loop, so an inline lookup/dial froze
        # that link — and the FOUND_NODE it waits for often has to arrive over
        # that very link, which made the wait unwinnable. Defer it.
        self._defer_route(packet, decrement=True, exclude=from_peer)

    async def _handle_packet(self, peer: _Peer, packet: Packet) -> None:
        # Before anything else, and before any work is spent: a peer this node
        # holds as suspect gets its traffic dropped, silently. No error, no
        # close, nothing it can measure — a node told it has been detected
        # changes identity and starts again, so the one thing worth protecting
        # here is how long it takes to notice. See `_tarpit`.
        if peer.tarpit_until:
            return
        if peer.invite_code is not None and peer.session is not None:
            # It answers on the link its certificate went down: the join it was
            # invited for is complete, and only now is the code used up.
            self._invite.spend(peer.invite_code)
            peer.invite_code = None
        if packet.type == INVITE_SEEK:
            # Pre-auth, token-gated, bounded — handled entirely on its own.
            await self._handle_invite_seek(peer, packet)
            return
        if packet.type == INVITE_OFFER:
            self._handle_invite_offer(peer, packet)
            return
        if packet.type == RELAY_CARRY:
            await self._handle_relay_carry(peer, packet)
            return
        if packet.type in _DIRECT_TYPES:
            if peer.authenticated_id is None:
                return
            if packet.src_id != peer.authenticated_id.raw:
                return
        if packet.type in _CONVERSATION_TYPES:
            peer.last_used = time.monotonic()
        if packet.type in _ROUTABLE_TYPES:
            if peer.authenticated_id is None:
                return
            # Refused as early as the header allows: before the replay key is
            # hashed, before anything is forwarded or decrypted.
            if self._refuse_routed(peer, packet):
                return
            # msg_id must commit to the packet's content. This stops a relay from
            # minting fresh msg_ids for the same payload to slip past dedup and
            # amplify a flood — any tampering to change the id also breaks it.
            key = packet.replay_key()
            if key is None:
                return
            if self._is_seen(key):
                if packet.dst_id != self._id.raw and packet.dst_id != _BROADCAST_ID:
                    await self._reroute_looped(peer, packet, key)
                return
            # Past the gates the packet is well-formed, fresh, and came off an
            # authenticated link: record that link as a path back to its source
            # so the reply follows the way the request came.
            self._learn_reverse_path(peer, packet)
            if packet.dst_id != self._id.raw and packet.dst_id != _BROADCAST_ID:
                await self._forward_packet(peer, packet, key)
                return
        # One dict lookup and a set test, and only for a peer that has actually
        # announced something — this is the whole hot-path cost of rule C1. A
        # peer that announced nothing is counted at zero, because "I have never
        # heard what you speak" is not evidence about you (see `features.py`).
        if peer.agreed is not None:
            plane = _MESSAGE_PLANE.get(packet.type)
            if plane is not None and plane not in peer.agreed:
                peer.undeclared += 1
        handler = _HANDLERS.get(packet.type)
        if handler:
            await handler(self, peer, packet)

    # -----------------------------------------------------------------------
    # Relayed invitation (INVITE_SEEK)
    # -----------------------------------------------------------------------

    @staticmethod
    def _rate_key(peer: '_Peer') -> bytes:
        """What a rate-limit table counts against.

        The authenticated identity where there is one, the remote address
        otherwise (the pre-auth planes have nothing better). Never ``id(peer)``:
        that is the object's address, CPython reuses it as soon as the object is
        collected, and the tables are pruned by window expiry rather than by
        peer lifetime — so an entry outlived the peer it described and a fresh
        `_Peer` landing on a freed address inherited its count. Both directions
        were wrong: an honest peer born already throttled, and an adversary
        shedding an exhausted budget by reconnecting, which made every one of
        these a per-connection limit rather than a per-peer one."""
        if peer.authenticated_id is not None:
            return peer.authenticated_id.raw
        remote = medium.remote_ip(peer.transport)
        return (b"ip:" + remote.encode("utf-8", "replace")) if remote \
            else b"anon:%d" % id(peer)

    def _seek_allowed(self, peer: '_Peer') -> bool:
        """Per-ingress-link rate limit: bound how many seeks one link can make
        us process (and verify) in a window. Table is bounded and pruned."""
        now = time.monotonic()
        for k in [k for k, (_, ws) in self._seek_rate.items()
                  if now - ws > _SEEK_RATE_WINDOW]:
            del self._seek_rate[k]
        while len(self._seek_rate) > _RDV_MAX:
            self._seek_rate.popitem(last=False)
        key = self._rate_key(peer)
        cnt, ws = self._seek_rate.get(key, (0, now))
        if now - ws > _SEEK_RATE_WINDOW:
            cnt, ws = 0, now
        if cnt >= _SEEK_RATE_MAX:
            self._seek_rate[key] = (cnt, ws)
            return False
        self._seek_rate[key] = (cnt + 1, ws)
        return True

    def _rdv_record(self, seeker_raw: bytes, peer: '_Peer') -> None:
        """Remember the reverse path for a seeker (bounded, short-lived) so the
        inviter's reply can be routed back on the link the seek arrived on."""
        self._rdv.pop(seeker_raw, None)
        while len(self._rdv) >= _RDV_MAX:
            self._rdv.popitem(last=False)
        self._rdv[seeker_raw] = (peer, time.monotonic() + _RDV_TTL)

    def _rdv_lookup(self, seeker_raw: bytes) -> '_Peer | None':
        entry = self._rdv.get(seeker_raw)
        if entry is None:
            return None
        peer, exp = entry
        if time.monotonic() > exp or peer not in self._peers:
            self._rdv.pop(seeker_raw, None)
            return None
        return peer

    def _recognize_seek(self, h_code: bytes) -> str | None:
        """The live invite code whose hash matches, if any (constant-time).

        *Live*: an expired code is not one. Matching on the hash alone meant an
        expired code still looked recognised and still started a relayed invite,
        allocating a virtual peer against `_MAX_RELAY_PEERS` and `_MAX_PEERS`
        for something that could never be redeemed."""
        for code in self._invite.live_codes():
            if hmac.compare_digest(_h_code(code), h_code):
                return code
        return None

    async def _handle_invite_seek(self, peer: '_Peer', packet: Packet) -> None:
        """Process a relayed invitation seek. Cheap, bounded checks run before
        the expensive signature verification; nothing here can crash the loop."""
        # 1. cheap structural / bound checks first
        if packet.ttl <= 0:
            return
        # The rate limit comes BEFORE the dedup table, because `_is_seen` is not
        # a query — it inserts. This handler runs pre-auth, so any socket that
        # connects reached it; with the order the other way round an
        # unauthenticated peer flushed the whole node-wide replay window
        # (`_MSG_DEDUP_MAX` entries, FIFO) at line rate, and dedup is what stops
        # a routed packet looping and a relay re-injecting the same payload.
        if not self._seek_allowed(peer):
            return
        key = packet.replay_key()
        if key is None:
            return  # msg_id must commit to content (anti-amplification)
        if self._is_seen(key):
            return
        # A *short* seek: the joiner holds a ticket, not five kilobytes of key
        # and signature. It only means anything to a node the inviter left a
        # rendezvous with — which is the node the ticket named.
        if len(packet.payload) == _SHORT_SEEK_LEN:
            await self._handle_short_seek(peer, packet)
            return
        decoded = _decode_seek(packet.payload)
        if decoded is None:
            return
        exp, h_code, inviter_pub, token = decoded
        now = time.time()
        if exp < now or exp > now + _SEEK_MAX_FUTURE + _SEEK_CLOCK_SKEW:
            return  # expired or absurdly far ahead
        inviter = NodeID(packet.dst_id)
        seeker = NodeID(packet.src_id)
        if seeker == self._id:
            return  # our own seek looped back
        # 2. expensive verification last: key↔id binding + token signature
        try:
            if NodeID.from_public_key(inviter_pub) != inviter:
                return  # a NodeID not derivable from the presented key is a lie
            if not self._identity.verify(_seek_signed_blob(h_code, exp), token,
                                         inviter_pub):
                return  # not authorised by the inviter's key — drop
        except Exception:
            return
        # 3. legit seek: remember the reverse path (bounded)
        self._rdv_record(packet.src_id, peer)
        if inviter == self._id:
            self._on_seek_for_self(seeker, h_code, inviter_pub, peer)
            return
        # 4. relay toward the inviter over authenticated member links only
        await self._forward_seek(peer, packet)

    async def _handle_short_seek(self, peer: '_Peer', packet: Packet) -> None:
        """A seek carrying only an expiry and a code hash.

        There is no signature in it to verify, and it needs none: it is honoured
        **only** where the inviter itself left a rendezvous under that code hash,
        over an authenticated link, naming the very identity this packet is
        addressed to. The offer is the authorisation; this packet is a pointer
        at one. Anywhere else — a stranger's node, a relay the inviter never
        spoke to, a code nobody offered — it is dropped in silence, which is
        also what stops it being a way to ask whether a code exists.

        What it buys is the whole point: an invitation that reaches a node with
        no address of its own, out of a string short enough to put in a QR code.
        """
        try:
            exp = struct.unpack_from("!Q", packet.payload, 0)[0]
        except struct.error:
            return
        h_code = packet.payload[8:_SHORT_SEEK_LEN]
        now = time.time()
        if exp < now or exp > now + _SEEK_MAX_FUTURE + _SEEK_CLOCK_SKEW:
            return
        # The ticket names the inviter and the offer is filed under whoever left
        # it, so a rendezvous cannot be aimed at a third node, nor somebody
        # else's offer for the same code answer in its place.
        key = (packet.dst_id, h_code)
        offer = self._offers.get(key)
        if offer is None:
            return
        if offer["exp"] < now:
            self._offers.pop(key, None)
            return
        if packet.src_id == offer["inviter"]:
            return                      # a node seeking itself is not a joiner
        # One forward per rendezvous per gap. Forty bytes in becomes five
        # kilobytes out — the key and signature the offer holds — so without
        # this, somebody holding a ticket could vary the expiry, mint a fresh
        # msg_id past dedup, and spend the inviter's link at the seek rate
        # limit's full width. A joiner retrying is well inside it.
        now_mono = time.monotonic()
        if now_mono - offer.get("last", 0.0) < _SHORT_SEEK_GAP:
            return
        offer["last"] = now_mono
        self._rdv_record(packet.src_id, peer)
        full = Packet.create(
            INVITE_SEEK, packet.src_id, offer["inviter"],
            _encode_seek(offer["exp"], h_code, offer["pub"], offer["token"]),
            ttl=_SEEK_TTL_PREAUTH)
        await self._forward_seek(peer, full)

    def _offer_allowed(self, peer: '_Peer') -> bool:
        """Per-peer ceiling on rendezvous offers, on the same window as seeks."""
        now = time.monotonic()
        for key in [k for k, (_, started) in self._offer_rate.items()
                    if now - started > _SEEK_RATE_WINDOW]:
            del self._offer_rate[key]
        while len(self._offer_rate) > _RDV_MAX:
            self._offer_rate.popitem(last=False)
        key = self._rate_key(peer)
        count, started = self._offer_rate.get(key, (0, now))
        if now - started > _SEEK_RATE_WINDOW:
            count, started = 0, now
        if count >= _OFFER_RATE_MAX:
            self._offer_rate[key] = (count, started)
            return False
        self._offer_rate[key] = (count + 1, started)
        return True

    def _handle_invite_offer(self, peer: '_Peer', packet: Packet) -> None:
        """An authenticated peer says: expect a seek for this code, from me.

        Only ever about *itself*: the key in the payload has to hash to the
        sender's own id and to have signed the token, which is the same pair of
        checks a full seek goes through. So holding one of these is holding a
        statement the sender could have made to anybody — never an authority
        over a third node."""
        if peer.authenticated_id is None or packet.ttl <= 0:
            return
        if packet.src_id != peer.authenticated_id.raw:
            return
        if len(packet.payload) == _OFFER_ANSWER_LEN:
            self._note_offer_answer(peer, packet)
            return
        if not self._offer_allowed(peer):
            return
        if packet.replay_key() is None:
            return
        decoded = _decode_seek(packet.payload)
        if decoded is None:
            return
        exp, h_code, inviter_pub, token = decoded
        answers = self.peer_announces(peer, features.RENDEZVOUS_ANSWER)
        now = time.time()
        if exp < now or exp > now + _SEEK_MAX_FUTURE + _SEEK_CLOCK_SKEW:
            if answers:
                self._spawn_bounded(self._answer_offer(peer, h_code, held=False))
            return
        try:
            if NodeID.from_public_key(inviter_pub) != peer.authenticated_id:
                return
            if not self._identity.verify(_seek_signed_blob(h_code, exp), token,
                                         inviter_pub):
                return
        except Exception:
            return
        self._prune_offers(now)
        key = (packet.src_id, h_code)
        self._offers.pop(key, None)
        self._make_room_for_offer(packet.src_id)
        self._offers[key] = {"inviter": packet.src_id, "exp": exp,
                             "pub": inviter_pub, "token": token}
        if answers:
            self._spawn_bounded(self._answer_offer(peer, h_code, held=True))

    def _make_room_for_offer(self, issuer: bytes) -> None:
        """Whoever holds the most gives way, its own oldest first. Evicting the
        oldest of everybody's would let one inviter flush the table."""
        held: dict[bytes, int] = {}
        for owner, _ in self._offers:
            held[owner] = held.get(owner, 0) + 1
        victim = None
        if held.get(issuer, 0) >= _OFFER_PER_ISSUER:
            victim = issuer
        elif len(self._offers) >= _OFFER_MAX:
            victim = max(held, key=held.get)
        if victim is not None:
            del self._offers[next(k for k in self._offers if k[0] == victim)]

    async def _answer_offer(self, peer: '_Peer', h_code: bytes, *,
                            held: bool) -> None:
        """Tell the inviter whether its invitation is held here. 33 bytes, only to the
        peer that sent the offer, and only one that announced it listens."""
        try:
            await peer.send(Packet.create(
                INVITE_OFFER, self._id.raw, peer.authenticated_id.raw,
                (b"\x00" if held else b"\x01") + h_code))
        except Exception:
            pass          # unanswered reads as "not confirmed", which is true

    def _note_offer_answer(self, peer: '_Peer', packet: Packet) -> None:
        """A relay answers an offer of ours. Worth nothing unless we are waiting
        for exactly this answer from exactly this peer."""
        waiting = self._offer_answers.get(
            (peer.authenticated_id.raw, packet.payload[1:]))
        if (waiting is not None and not waiting.done()
                and packet.replay_key() is not None):
            waiting.set_result(packet.payload[0] == 0)

    def _prune_offers(self, now: float) -> None:
        for key in [k for k, entry in self._offers.items() if entry["exp"] < now]:
            del self._offers[key]

    async def leave_rendezvous(self, peer: '_Peer', code: str,
                               exp: int) -> str:
        """Tell one relay to expect a seek for ``code``, and say what is known.

        ``"held"``: it answered that it holds it. ``"unconfirmed"``: it was sent
        and nothing came back, which is all a relay older than the answer can
        ever give. ``""``: it was not sent, or was turned down."""
        if peer.session is None or peer.authenticated_id is None:
            return ""
        if not self.peer_announces(peer, features.RENDEZVOUS):
            return ""
        h_code = _h_code(code)
        # The relay reads this figure against its own clock. Padded, so one that
        # runs ahead does not drop it early, and kept inside the hour that one
        # running behind would refuse without a word. Only we decide whether the
        # code still works, so the padding admits nobody.
        exp = int(min(exp + _SEEK_CLOCK_SKEW,
                      time.time() + _SEEK_MAX_FUTURE - _SEEK_CLOCK_SKEW))
        token = self._identity.sign(_seek_signed_blob(h_code, exp))
        payload = _encode_seek(exp, h_code, self._identity.dsa_public_key, token)
        answers = self.peer_announces(peer, features.RENDEZVOUS_ANSWER)
        key = (peer.authenticated_id.raw, h_code)
        waiting = asyncio.get_running_loop().create_future()
        if answers:
            self._offer_answers[key] = waiting
        try:
            await peer.send(Packet.create(INVITE_OFFER, self._id.raw,
                                          peer.authenticated_id.raw, payload))
            if not answers:
                return "unconfirmed"
            return "held" if await asyncio.wait_for(
                waiting, _OFFER_ANSWER_WAIT) else ""
        except (asyncio.TimeoutError, TimeoutError):
            return "unconfirmed"
        except Exception:
            return ""
        finally:
            self._offer_answers.pop(key, None)

    async def _leave_rendezvous_with_one(self, candidates: list, code: str,
                                         exp: int) -> tuple:
        """``((host, port), confirmed)`` of the relay a ticket should name, or
        ``(None, False)``. One that says it holds the invitation beats one that
        came first and said nothing."""
        silent = None
        for peer, host, port in candidates[:_RELAY_TRIES]:
            left = await self.leave_rendezvous(peer, code, exp)
            if left == "held":
                return (host, port), True
            if left and silent is None:
                silent = (host, port)
        return silent, False

    def _rendezvous_candidates(self) -> list[tuple]:
        """Peers that could carry an invitation for us, best first.

        Three things have to hold at once, and each one of them has failed on
        its own: the peer must be **reachable by a stranger**, it must **speak
        this plane**, and there has to be a live session to leave the
        rendezvous over.

        Every address of a peer is looked at, not the first: the first is the
        one *we* would dial, and for a relay in a container beside us that is
        its bridge. A relay with no public address is only offered when no peer
        has one."""
        world: list[tuple] = []
        near: list[tuple] = []
        for peer in self._authenticated_peers():
            node_id = peer.authenticated_id
            if node_id is None or peer.session is None:
                continue
            if not self.peer_announces(peer, features.RENDEZVOUS):
                continue
            # The ones a link of ours was dialled on: an address that works.
            dialled = {p.remote_addr for p in self._peers
                       if p.authenticated_id == node_id and p.session is not None
                       and p.is_client_side and p.remote_addr}
            known = self._known_addresses(node_id)
            ranked = []
            for uri in known + [u for u in sorted(dialled) if u not in known]:
                scheme, port = self._scheme_and_port(uri)
                if scheme != "tcp" or not port:
                    continue
                host = split_host_port(_validate_uri(uri)[1])[0]
                if not _is_ip_address(host):
                    continue            # a ticket carries a number, not a name
                ranked.append((not is_global_ip(host), uri not in dialled,
                               ":" in host, len(ranked), host, str(port)))
            if ranked:
                private, untried, *_rank, host, port = min(ranked)
                (near if private else world).append((untried, peer, host, port))
        chosen = sorted(world or near, key=lambda row: row[0])
        return [(peer, host, port) for _untried, peer, host, port in chosen]

    def _on_seek_for_self(self, seeker: NodeID, h_code: bytes,
                          inviter_pub: bytes, peer: '_Peer') -> None:
        """A valid seek addressed to us. If it names a live invite code we
        answer it: open a relayed virtual peer for the seeker and drive the
        invite handshake through the relay it arrived on."""
        recognized = self._recognize_seek(h_code) is not None
        while len(self._pending_seeks) >= _MAX_PENDING_SEEKS:
            self._pending_seeks.popitem(last=False)
        self._pending_seeks[seeker.raw] = {
            "h_code": h_code, "recognized": recognized,
            "peer": peer, "at": time.monotonic(),
        }
        if recognized:
            self._spawn_bounded(self._start_relay_invite(seeker, peer))

    async def _start_relay_invite(self, seeker: NodeID, via: '_Peer') -> None:
        """Inviter side: challenge the seeker over a relayed virtual peer,
        mirroring _on_new_transport but tunnelled through *via*."""
        if seeker == self._id:
            return
        old = self._relay_peers.get(seeker.raw)
        if old is not None:
            # A joiner that seeks again has given up on its last attempt. Only
            # one that went all the way — authenticated, and heard from since —
            # is a link, and a claim on a seek does not take that down.
            if old.session is not None and old.invite_code is None:
                return
            await self._drop_relay_invite(old, seeker.raw,
                                          "the joiner started over")
            if seeker.raw in self._relay_peers:
                return          # another seek got here while that one closed
        if len(self._relay_peers) >= _MAX_RELAY_PEERS or len(self._peers) >= _MAX_PEERS:
            return
        vp = self._new_peer(RelayedTransport(self, seeker, via),
                            is_client_side=False,
                            on_dead=self._relay_on_dead(seeker.raw))
        self._relay_peers[seeker.raw] = vp
        self._peers.append(vp)
        await vp.start(self._handle_packet)
        # Nothing else ends this link: its medium never times out, and the
        # sweeps leave relayed links alone because a join is allowed to take a
        # while. This is that while.
        asyncio.get_running_loop().call_later(
            _RELAY_INVITE_DEADLINE, self._expire_relay_invite, vp, seeker.raw)
        challenge = self._invite.generate_challenge()
        vp.pending_challenge = challenge
        pkt = Packet.create(CHALLENGE, self._id.raw, _BROADCAST_ID, challenge)
        try:
            await vp.send(pkt)
        except Exception:
            await self._drop_relay_invite(vp, seeker.raw,
                                          "the relay would not carry it")

    def _expire_relay_invite(self, vp: '_Peer', seeker_raw: bytes) -> None:
        if vp.session is None and self._relay_peers.get(seeker_raw) is vp:
            self._spawn_bounded(self._drop_relay_invite(
                vp, seeker_raw, "the relayed join was never finished"))

    async def _drop_relay_invite(self, vp: '_Peer', seeker_raw: bytes,
                                 why: str) -> None:
        if self._relay_peers.get(seeker_raw) is vp:
            del self._relay_peers[seeker_raw]
        await self._safe_stop_peer(vp, why)

    def _relay_on_dead(self, remote_raw: bytes):
        async def _cb(peer: '_Peer') -> None:
            if self._relay_peers.get(remote_raw) is peer:
                self._relay_peers.pop(remote_raw, None)
            await self._reap_peer(peer)
        return _cb

    def _carry_allowed(self, peer: '_Peer') -> bool:
        """Per-ingress-link rate limit for relay-carry packets (bounded table)."""
        now = time.monotonic()
        for k in [k for k, (_, ws) in self._carry_rate.items()
                  if now - ws > _SEEK_RATE_WINDOW]:
            del self._carry_rate[k]
        while len(self._carry_rate) > _RDV_MAX:
            self._carry_rate.popitem(last=False)
        key = self._rate_key(peer)
        cnt, ws = self._carry_rate.get(key, (0, now))
        if now - ws > _SEEK_RATE_WINDOW:
            cnt, ws = 0, now
        if cnt >= _CARRY_RATE_MAX:
            self._carry_rate[key] = (cnt, ws)
            return False
        self._carry_rate[key] = (cnt + 1, ws)
        return True

    async def _handle_relay_carry(self, peer: '_Peer', packet: Packet) -> None:
        """Route a RELAY_CARRY toward its destination, or — if it is for us —
        unwrap the inner handshake packet and feed the matching virtual peer.
        Bounded: TTL, dedup, per-link rate limit."""
        if packet.ttl <= 0:
            return
        # Same order as the seek handler, and for the same reason: this is
        # pre-auth, and `_is_seen` mutates a node-wide table.
        if not self._carry_allowed(peer):
            return
        key = packet.replay_key()
        if key is None:
            return
        if self._is_seen(key):
            return
        if packet.dst_id == self._id.raw:
            vp = self._relay_peers.get(packet.src_id)
            if vp is None:
                return  # no active rendezvous with this endpoint
            try:
                inner = Packet.unpack(packet.payload)
            except Exception:
                return
            vp.transport.feed(inner)
            return
        # route onward: reverse path (a seeker we bridged) first, else forward
        rp = self._rdv_lookup(packet.dst_id)
        if rp is not None and rp is not peer:
            if packet.ttl > 1:
                await rp.send(packet.with_decremented_ttl())
            return
        await self._forward_seek(peer, packet)

    async def _forward_seek(self, from_peer: '_Peer', packet: Packet) -> None:
        """Greedy XOR routing of a seek toward its inviter id, over authenticated
        peers only. TTL-bounded; no on-demand connects (stays cheap pre-auth).

        A seek from a link that has **not** authenticated gets a shorter budget.
        This plane exists so a joiner with no link yet can be heard, which is
        exactly why any socket that connects reaches it — and each packet it
        hands us is then carried by up to `_SEEK_TTL` authenticated links. The
        joiner needs enough hops to reach an inviter, not the full diameter."""
        if packet.ttl <= 1:
            return
        if (from_peer.authenticated_id is None
                and packet.ttl > _SEEK_TTL_PREAUTH):
            packet = packet.with_ttl(_SEEK_TTL_PREAUTH)
        target = NodeID(packet.dst_id)
        direct = self._link_to(target, exclude=from_peer)
        if direct is not None:
            await direct.send(packet.with_decremented_ttl())
            return
        candidates = [
            p for p in self._peers
            if p is not from_peer and p.authenticated_id is not None
            and p.session is not None
        ]
        # More than one, and that is not greed. Greedy XOR to a single
        # neighbour is the routing that fails exactly when that neighbour has
        # no path to the inviter — and a seek has no reply, no retry and no
        # second attempt: it either arrives or the join does not happen, and
        # the person holding the block is told "no session" with nothing to
        # act on.
        #
        # It does not become a flood. A node forwards any given seek at most
        # once (`_is_seen` above this call), so the width costs a factor and
        # never an exponent; the TTL is already cut for a pre-auth ingress, and
        # `_seek_allowed` bounds how many seeks one link may inject at all.
        outgoing = packet.with_decremented_ttl()
        for peer in sorted(candidates,
                           key=lambda p: target.distance(p.authenticated_id)
                           )[:_SEEK_FANOUT]:
            try:
                await peer.send(outgoing)
            except Exception:
                # One neighbour with a full buffer must not decide the join.
                continue

    # -----------------------------------------------------------------------
    # AutoNAT — active reachability confirmation
    # -----------------------------------------------------------------------

    # -- asking whether we are reachable, instead of assuming it --------------
    #
    # `probe_reachability` was written, documented and tested, and the only
    # thing that ever called it was a button in the console. So a node with a
    # correctly forwarded port could run for a week without one confirmation,
    # and — before `advertised_uris` started requiring one — it did not matter,
    # because the node announced its public address regardless. It matters now:
    # the proof is what the announcement rests on, so something has to produce
    # it. (gotchas: "a feature whose precondition nothing produces".)

    def _autonat_peer(self) -> '_Peer | None':
        """Somebody off our own networks who could answer something we do not
        know, and the one we asked longest ago: always asking the same node is
        believing the same node. ``None`` when there is nobody — which is the
        normal state of a LAN-only mesh, and is why this loop waits rather than
        polls."""
        waiting = [p for p in self._off_net_peers() if self._autonat_targets(p)]
        return min(waiting, default=None, key=lambda p: self._autonat_asked.get(
            p.authenticated_id.raw, float("-inf")))

    def _off_net_peers(self) -> list['_Peer']:
        return [peer for peer in self._peers
                if peer.authenticated_id is not None and peer.session is not None
                and not (peer.relay_only or peer.probation or peer.tarpit_until)
                and self._off_our_networks(peer)]

    def _listening_targets(self) -> list[tuple[str, int, tuple]]:
        """``(scheme, port, address families)`` of every listener with a port."""
        out = []
        for uri in self.listening_uris():
            scheme, port = self._scheme_and_port(uri)
            if port is None:
                continue
            host = split_host_port(_validate_uri(uri)[1])[0]
            outside = self._own.configured_port(scheme)
            out.append((scheme, outside or port,
                        (4, 6) if outside else listen_families(host)))
        return out

    def _needs_proof(self, scheme: str, port: int, family: int) -> bool:
        age = self._own.proof_age(scheme, port, family, self._local_ips)
        return age is None or age >= _AUTONAT_REFRESH

    def _autonat_targets(self, peer: '_Peer') -> list[tuple[str, int]]:
        """What this peer could prove: it dials the address it sees us at, so
        only listeners of that address family. One port per scheme, since an
        older node's answer does not say which port it is about."""
        remote = plain_ip(medium.remote_ip(peer.transport))
        out: dict[str, int] = {}
        for scheme, port, families in self._listening_targets():
            if family_of(remote) not in families or scheme in out:
                continue
            if scheme == "udp" and self._udp_open_towards(remote):
                continue
            if self._needs_proof(scheme, port, family_of(remote)):
                out[scheme] = port
        return list(out.items())

    def _udp_open_towards(self, ip: str) -> bool:
        """Have we been sending datagrams there ourselves? Then our NAT lets
        that address in whatever the router forwards, and its dial-back would
        prove a hole rather than a public port."""
        if any(host == ip for host, _port in self._manual_holes):
            return True
        return any(plain_ip(medium.remote_ip(p.transport)) == ip
                   and self._peer_scheme(p) == "udp" for p in self._peers)

    def _autonat_due(self) -> bool:
        """Is there a question left worth asking?

        A listener nobody has proved, or a proof old enough to be worth
        re-establishing — an address moves, a router forgets a forwarding rule,
        and a confirmation nobody ever re-checks is how a node goes on
        announcing an address that stopped working months ago."""
        try:
            return any(self._needs_proof(scheme, port, family)
                       for scheme, port, families in self._listening_targets()
                       for family in families)
        except Exception:
            return False

    def _ask_autonat_soon(self) -> None:
        """Something happened that may change the answer: ask at the next turn
        rather than when the backoff ends. A peer can cause this, so a floor
        stays under it."""
        soon = max(time.monotonic(), self._autonat_at + _AUTONAT_RETRY_MIN)
        self._autonat_next = min(self._autonat_next, soon)
        self._autonat_rounds = 0
        self._wake_autonat()

    def _ensure_autonat(self) -> None:
        if self._autonat_task is None or self._autonat_task.done():
            self._autonat_task = asyncio.create_task(self._autonat_loop())

    async def _stop_autonat(self) -> None:
        task = self._autonat_task
        self._autonat_task = None
        self._autonat_wakeup.set()
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def _wake_autonat(self) -> None:
        """A peer arrived, or our addressing moved: the answer may have
        changed. Never awaits — one caller is a handshake handler."""
        self._autonat_wakeup.set()

    async def _autonat_loop(self) -> None:
        """Ask, back off, and stop asking once there is nothing to learn.

        Never raises: this loop dying takes the node's public address with it,
        quietly, which is the worst shape a failure can have here.

        A probe costs the peer a dial back, so the backoff is not politeness —
        it is the bound that stops a node with no forwarding from asking every
        peer it has, for ever, on a timer."""
        job = self._activity.register(
            "autonat",
            "asks a peer off our own networks to dial us back, so a public"
            " address is proved rather than assumed",
            "a peer arrived, our addressing moved, or the backoff ran out")
        self._autonat_next = time.monotonic() + _AUTONAT_FIRST
        while self._running:
            self._autonat_wakeup.clear()
            job.ran()
            wait = self._autonat_wait()
            try:
                async with asyncio.timeout(wait):
                    await self._autonat_wakeup.wait()
                # Woken early. A wake says the answer may have changed, never
                # that the backoff stops applying: what wakes us is reachable
                # from a peer connecting, and no loop a peer can drive may run
                # flat out (gotchas).
                if time.monotonic() < self._autonat_next:
                    continue
            except TimeoutError:
                pass
            try:
                await self._autonat_round()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    def _autonat_wait(self) -> float:
        """How long until the next round could be worth running.

        `_AUTONAT_IDLE_MAX` when there is nothing to ask or nobody to ask —
        a wake is what ends that, and the ceiling only means a wake we somehow
        miss costs a delay rather than the feature."""
        if not self._autonat_due() or self._autonat_peer() is None:
            return _AUTONAT_IDLE_MAX
        return max(0.5, min(_AUTONAT_IDLE_MAX,
                            self._autonat_next - time.monotonic()))

    async def _autonat_round(self) -> int:
        """One round of probes. Returns how many went out.

        The backoff is charged on a round that *proved nothing new*, not on one
        that failed: an ACK saying "no, I could not reach you" is a complete,
        useful answer, and asking again in thirty seconds would not change it.
        """
        if not self._autonat_due() or self._autonat_peer() is None:
            return 0
        before = self._own.revision
        self._autonat_at = time.monotonic()
        # Counted before the wait, so that an answer arriving during it (which
        # starts the count over) is not then counted as one more failure.
        self._autonat_rounds += 1
        sent = await self.probe_reachability()
        if before != self._own.revision:
            self._autonat_rounds = 0
        delay = min(_AUTONAT_RETRY_MAX,
                    _AUTONAT_RETRY_MIN
                    * (2 ** min(max(0, self._autonat_rounds - 1), 5)))
        self._autonat_next = time.monotonic() + delay
        return sent

    async def probe_reachability(self) -> int:
        """Ask an authenticated peer to dial each scheme we listen on and tell
        us whether it worked — proactive confirmation (beyond the passive
        'someone reached us' signal). Returns how many probes were sent."""
        # Preferably somebody off our own networks: a peer on the LAN dials
        # back the LAN address it observed us at, which proves the listener and
        # nothing about the NAT in front of it (see `_note_public_scheme`). Any
        # authenticated peer will still do when there is no such peer — the
        # answer is worth having, it just cannot widen what we advertise.
        peer = self._autonat_peer()
        if peer is not None:
            targets = self._autonat_targets(peer)
        else:
            peer = next(iter(self._off_net_peers()), None) or next(
                (p for p in self._peers
                 if p.authenticated_id is not None and p.session is not None
                 and not isinstance(p.transport, RelayedTransport)), None)
            targets = list({scheme: port for scheme, port, _families
                            in reversed(self._listening_targets())}.items())
        if peer is None:
            return 0
        asked = peer.authenticated_id.raw
        self._autonat_asked.pop(asked, None)
        while len(self._autonat_asked) >= _AUTONAT_ASKED_MAX:
            self._autonat_asked.popitem(last=False)
        self._autonat_asked[asked] = time.monotonic()
        sent = 0
        for scheme, port in targets:
            name = scheme.encode("utf-8")[:16]
            payload = struct.pack("!BH", len(name), port) + name
            try:
                self._note_reach_probe(peer.authenticated_id, scheme, port)
                await peer.send(Packet.create(REACH_PROBE, self._id.raw,
                                              asked, payload))
                sent += 1
            except Exception:
                pass
        return sent

    def _note_reach_probe(self, asked: NodeID, scheme: str,
                          port: int | None = None) -> None:
        """Remember that we asked *this* peer about *this* scheme and port.

        Without it the ACK is an unsolicited claim any authenticated peer can
        make at any time — and what is proved here decides what we advertise and
        whether we offer ourselves as a relay, so one peer could make a NATted
        node announce itself as reachable and become a black hole for everyone
        routing through it."""
        now = time.monotonic()
        for key in [k for k, row in self._reach_pending.items() if row[0] <= now]:
            del self._reach_pending[key]
        while len(self._reach_pending) >= _REACH_PENDING_MAX:
            self._reach_pending.popitem(last=False)
        self._reach_pending[(asked.raw, scheme)] = (
            now + _REACH_PENDING_TTL, port, now)

    def _note_inbound(self, peer: '_Peer') -> None:
        """A listener of ours accepted a connection, whoever it turns out to be."""
        scheme = self._peer_scheme(peer)
        if not scheme:
            return
        now = time.monotonic()
        off = (now if self._off_our_networks(peer)
               else self._inbound_at.get(scheme, (0.0, float("-inf")))[1])
        self._inbound_at[scheme] = (now, off)

    def _reach_witnessed(self, scheme: str, since: float, checked: bool) -> bool:
        """Did our own listener see anything of the dial-back a peer says went
        through?

        An older node answers yes when *any* NMesh node picks up, and behind one
        router that is the neighbour the port is forwarded to. ``checked`` is an
        answer from a node that verified who picked up; from any other, what we
        accepted has to have come from off our networks."""
        any_at, off_at = self._inbound_at.get(scheme, (float("-inf"),) * 2)
        return (any_at if checked else off_at) >= since

    def _reach_probe_allowed(self, peer: '_Peer') -> bool:
        now = time.monotonic()
        for k in [k for k, (_, ws) in self._reach_probe_rate.items()
                  if now - ws > _SEEK_RATE_WINDOW]:
            del self._reach_probe_rate[k]
        while len(self._reach_probe_rate) > _RDV_MAX:
            self._reach_probe_rate.popitem(last=False)
        key = self._rate_key(peer)
        cnt, ws = self._reach_probe_rate.get(key, (0, now))
        if now - ws > _SEEK_RATE_WINDOW:
            cnt, ws = 0, now
        if cnt >= _REACH_PROBE_RATE_MAX:
            self._reach_probe_rate[key] = (cnt, ws)
            return False
        self._reach_probe_rate[key] = (cnt + 1, ws)
        return True

    async def _handle_reach_probe(self, peer: _Peer, packet: Packet) -> None:
        """A peer asks us to confirm it is reachable. We dial back the address
        we OBSERVED it come from (never an arbitrary one → no amplification)
        and report whether an NMesh node answered."""
        try:
            slen, port = struct.unpack_from("!BH", packet.payload, 0)
            scheme = packet.payload[3:3 + slen].decode("ascii")
        except Exception:
            return
        if not scheme or port <= 0 or port >= 65536:
            return
        if not self._transport_manager.is_supported(scheme):
            return
        if not self._reach_probe_allowed(peer):
            return
        if self._reach_dials_active >= _REACH_DIALS_MAX:
            return
        # Dial ONLY the address we observed this peer at — never a value it
        # supplied — so it can never make us dial an arbitrary victim.
        observed = medium.remote_ip(peer.transport)
        if observed is None:
            return
        # …and never inline. A dial-back is two bounded waits of
        # _REACH_DIAL_TIMEOUT, and the rate limit allows five per window: awaited
        # here they hold this peer's receive loop for longer than the window
        # lasts, so it never catches up (gotchas §10).
        self._spawn_bounded(self._reach_probe_answer(peer, packet.src_id,
                                                     scheme, observed, port))

    async def _reach_probe_answer(self, peer: '_Peer', dst: bytes, scheme: str,
                                  observed: str, port: int) -> None:
        """Dial the peer back and tell it what happened. Off the receive loop."""
        self._reach_dials_active += 1
        try:
            answered = await self._dial_back(scheme, observed, port)
        finally:
            self._reach_dials_active -= 1
        # Two nodes behind one router share an address: somebody answering is
        # not the node that asked answering.
        expected = peer.authenticated_id
        ok = bool(answered) and expected is not None and answered == expected.raw
        reply = own_addresses.encode_reach_answer(scheme, ok, port,
                                                  plain_ip(observed))
        try:
            await peer.send(Packet.create(REACH_PROBE_ACK, self._id.raw,
                                          dst, reply))
        except Exception:
            pass

    async def _dial_back(self, scheme: str, ip: str, port: int) -> bytes | None:
        """Open a connection to ip:port and return the id of the NMesh node that
        answers, ``None`` if none does. Bounded by a timeout; always cleaned up.

        The id is the one its challenge carries, which every version has always
        put there. It is a claim, and enough for this question: the case it
        settles is a neighbour answering in good faith, and the node that asked
        holds the answer against what its own listener saw.

        It looks for the challenge **among** the opening packets rather than
        insisting it is the first one. It used to read exactly one and compare,
        which made "nothing may ever precede the challenge on the wire" an
        unwritten protocol invariant — and the first thing to precede it, the
        capability announcement, silently turned every reachability probe into a
        failure. A node then believed itself unreachable, stopped advertising
        itself as a relay, and nothing anywhere named the cause. Bounded in
        packets *and* by one deadline for the whole exchange, so a peer that
        answers with an endless dribble cannot hold the dial open."""
        from .ip_utils import _fmt_host
        addr = f"{scheme}://{_fmt_host(ip)}:{port}"
        transport = None
        try:
            transport = await asyncio.wait_for(
                self._transport_manager.connect(addr), _REACH_DIAL_TIMEOUT)
            deadline = time.monotonic() + _REACH_DIAL_TIMEOUT
            for _ in range(_REACH_DIAL_PACKETS):
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                pkt = await asyncio.wait_for(transport.receive(), left)
                if pkt.type == CHALLENGE:
                    return pkt.src_id
            return None
        except Exception:
            return None
        finally:
            if transport is not None:
                try:
                    await transport.close()
                except Exception:
                    pass

    async def _handle_reach_probe_ack(self, peer: _Peer, packet: Packet) -> None:
        answer = own_addresses.decode_reach_answer(packet.payload)
        if answer is None or peer.authenticated_id is None:
            return
        scheme, ok, port, dialled = answer
        # Only from the peer we asked, only about the scheme we asked about, and
        # only inside the window. An answer nobody asked for says nothing.
        asked = self._reach_pending.pop((peer.authenticated_id.raw, scheme), None)
        if asked is None or asked[0] <= time.monotonic():
            return
        _expiry, asked_port, asked_at = asked
        if port and asked_port and port != asked_port:
            return
        if not self._transport_manager.is_supported(scheme):
            return
        remote = plain_ip(medium.remote_ip(peer.transport))
        family = family_of(dialled) or family_of(remote)
        outside = self._off_our_networks(peer)
        if not ok:
            # It says nothing about any other listener, and one node's word does
            # not withdraw a proof another one earned.
            if outside and asked_port and self._own.deny(
                    scheme, asked_port, family, ip=dialled,
                    network=network_of(remote)):
                self._activity.note(
                    "reach", "no longer reachable from the internet on " + scheme)
                self._announce_addresses_soon("public-scheme-withdrawn")
                self._note_change("reach")
            return
        if scheme not in self._inbound_schemes:
            self._inbound_schemes.add(scheme)   # confirmed reachable → relay-capable
            self._poke_net("autonat-confirmed")
        # The responder dials back the address it observed *us* at. Asked of
        # a peer on our own LAN that is our LAN address, and the answer says
        # nothing about the NAT — so only a peer off our networks can prove
        # a public listener, and only that proof may widen what we advertise.
        if not outside or not self._reach_witnessed(scheme, asked_at, bool(dialled)):
            return
        by = peer.authenticated_id.raw
        if dialled:
            self._own.learn(dialled, own_addresses.PEER, by=by,
                            network=network_of(remote))
        seen_at = dialled or self._own.seen_by(by)
        self._note_public_scheme(
            scheme, asked_port, family,
            ip=seen_at if family_of(seen_at) == family else "", by=by)
        self._autonat_rounds = 0

    async def _handle_data(self, peer: _Peer, packet: Packet) -> None:
        src = NodeID(packet.src_id)
        session = self._e2e_sessions.get(src)
        if session is None:
            return
        try:
            plaintext = packet.decrypt_payload(session)
        except Exception:
            # The live key rejected it. If a re-key candidate is parked for this
            # peer (they re-handshaked from scratch), this packet is the proof
            # they completed it: a successful candidate decrypt promotes the
            # candidate to the live session, healing the link. Anything else is
            # hostile or corrupt and stays dropped, revealing nothing.
            candidate = self._e2e_rekey_get(src)
            if candidate is None:
                return
            try:
                plaintext = packet.decrypt_payload(candidate)
            except Exception:
                return
            self._keep_e2e_session(src, candidate)
            del self._e2e_rekey[src]
            self._persist_state()
        try:
            self._data_queue.put_nowait((src, plaintext))
        except asyncio.QueueFull:
            # Dropped on purpose. We are inside this peer's receive loop, so
            # awaiting a full queue would freeze the link — and a node with no
            # app attached never drains it at all. The E2E plane promises no
            # delivery; the app layer already tolerates loss.
            self._metrics.total.on_drop()

    async def _handle_ping(self, peer: _Peer, packet: Packet) -> None:
        if not packet.payload:
            return
        src = NodeID(packet.src_id)
        if peer.authenticated_id != src:
            return
        try:
            raw_addrs, end = _decode_addresses_at(packet.payload)
        except (ValueError, UnicodeDecodeError):
            return
        # An authenticated PING proves recency even when the peer currently has
        # no announceable address. Existing addresses remain as reconnect hints.
        #
        # Most probes now carry no addresses at all (see `ping`), and `add` is
        # the wrong tool for those: it merges and re-filters everything already
        # held, which is 4 µs of work to learn nothing. `touch` refreshes the
        # recency and stops — and falls back to `add` for an id we have never
        # heard of, because recency about an unknown node is not an entry and
        # this is the one path that may create one.
        if raw_addrs:
            valid_uris = [a for a in raw_addrs if _validate_uri(a) is not None]
            known = self._routing.address_version
            self._routing.add(src, valid_uris, peer.dsa_pub)
            if self._routing.address_version != known:
                self._save_addresses_soon()
        elif not self._routing.touch(src):
            self._routing.add(src, [], peer.dsa_pub)
        tail = _decode_ping_tail(packet.payload, end)
        token = None
        if tail is not None:
            next_ms, token = tail
            self._note_announced_cadence(peer, next_ms)
        # The PONG is unconditional: a node with nothing to advertise (a pure
        # client, or a NATted node whose addresses are all unreachable) still
        # deserves its liveness reply — withholding it leaves the sender's RTT
        # bookkeeping stuck forever and makes a healthy link look dead.
        #
        # The token is echoed and nothing else: it is the peer's own number
        # coming back, so answering says nothing we did not just receive.
        body = b"" if token is None else _KA_TOKEN.pack(token)
        pong = Packet.create(PONG, self._id.raw, packet.src_id, body)
        await peer.send(pong)

    async def _handle_pong(self, peer: _Peer, packet: Packet) -> None:
        # Timing needs the ping this answers. A tokened answer names its own
        # probe, which is the only way to measure anything at a cadence faster
        # than the round trip; an untokened one can only be matched against the
        # latest probe, which is what this always did.
        #
        # Liveness needs neither: an answer that arrived after the next probe
        # went out has no round trip to measure and is still proof the link
        # carries traffic both ways. Dropping it entirely — which is what used
        # to happen — makes a link slower than the keepalive interval look
        # exactly like a dead one.
        now = time.monotonic()
        if len(packet.payload) >= _KA_TOKEN.size:
            # At least a token: read one and ignore whatever follows. **Too
            # short is malformed; longer than we understand is a newer build.**
            # Charging the second is precisely what the capability negotiation
            # exists to stop — it would report every node running tomorrow's
            # code — and it is the same rule the PING trailer already follows.
            rtt = peer.quality.answered(
                _KA_TOKEN.unpack_from(packet.payload, 0)[0], now)
            if rtt is not None:
                peer.last_rtt = rtt
                peer.ping_sent_at = None
            return
        if packet.payload:
            # Something, but not enough to be a token. The message is not there.
            return self._charge_abuse(peer)
        if peer.ping_sent_at is not None:
            peer.last_rtt = max(0.0, now - peer.ping_sent_at)
            peer.quality.on_pong(peer.last_rtt)
            peer.ping_sent_at = None
        else:
            peer.quality.on_answer()

    def _query_allowed(self, peer: '_Peer') -> bool:
        """Per-ingress-link rate limit for the expensive query replies
        (FIND_NODE, FIND_VALUE): each buys a chain-building sweep or a DHT value
        many times the size of the question, sent to an unverified src_id."""
        now = time.monotonic()
        for k in [k for k, (_, ws) in self._query_rate.items()
                  if now - ws > _QUERY_RATE_WINDOW]:
            del self._query_rate[k]
        while len(self._query_rate) > _MAX_PEERS:
            self._query_rate.popitem(last=False)
        key = self._rate_key(peer)
        cnt, ws = self._query_rate.get(key, (0, now))
        if now - ws > _QUERY_RATE_WINDOW:
            cnt, ws = 0, now
        if cnt >= _QUERY_RATE_MAX:
            self._query_rate[key] = (cnt, ws)
            self._note_rate_limited(peer, "query", _QUERY_RATE_MAX,
                                    _QUERY_RATE_WINDOW)
            return False
        self._query_rate[key] = (cnt + 1, ws)
        return True

    async def _handle_find_node(self, peer: _Peer, packet: Packet) -> None:
        if len(packet.payload) < 20 + _QID_LEN:
            return          # the question itself is not there
        known = _decode_cert_hints(packet.payload[20 + _QID_LEN:])
        if known is None:
            return          # a tail that is not a list of fingerprints
        if not self._query_allowed(peer):
            return
        target = NodeID(packet.payload[:20])
        query_id = packet.payload[20:20 + _QID_LEN]
        # Closest-first under a hard byte budget: one PQ chain is ~15 KB, so a
        # full k=20 answer would exceed the packet cap and never be sent at all
        # (see _FOUND_NODE_MAX_BYTES). Chains are built lazily so the budget
        # also caps the work one query can ask of us.
        packer = _EntryPacker(_FOUND_NODE_MAX_BYTES, known)
        # Kademlia's answer classically excludes the responder — but here a
        # querier can only reach us *through* a relay, so leaving ourselves out
        # means it never learns our entry. A lookup routed to the very id it is
        # looking for then comes back with that node's neighbours, the shortlist
        # stops improving, and the lookup ends one hop short of an id it had
        # actually reached. So rank ourselves among the candidates like any other
        # entry: the receiver still verifies the chain and that its first cert
        # subject *is* the entry's node id, so a relay cannot forge this.
        candidates = [(e.node_id, e.addresses, e.dsa_pub)
                      for e in self._routing.get_closest(target, _FIND_NODE_SCAN)]
        candidates.append((self._id, self.announced_uris(),
                           self._identity.dsa_public_key))
        candidates.sort(key=lambda c: target.distance(c[0]))
        for node_id, addresses, dsa_pub in candidates:
            if not dsa_pub:
                continue
            chain = self._cert_store.get_chain_to_root(node_id)
            if not chain:
                continue   # the receiver drops chain-less entries — don't spend budget
            if not packer.add(NodeEntry(node_id, addresses, dsa_pub, chain)):
                break
        response = Packet.create(FOUND_NODE, self._id.raw, packet.src_id,
                                 query_id + packer.encode() + _HINTS_OK)
        # routes back to the querier — never inline, we are in a receive loop
        await self._route_outbound(response, blocking=False)

    async def _handle_found_node(self, peer: _Peer, packet: Packet) -> None:
        if len(packet.payload) < _QID_LEN:
            return
        query_id = packet.payload[:_QID_LEN]
        future = self._pending_finds.get(query_id)
        if future is None:
            return  # unsolicited routing data never mutates local state
        try:
            body = packet.payload[_QID_LEN:]
            entries, used = _decode_entries(body, self._cert_store.by_fingerprint)
        except Exception:
            entries, body, used = [], b"", 0
        if body[used:used + len(_HINTS_OK)] == _HINTS_OK:
            self._note_cert_hints(packet.src_id)
        if len(entries) > 20:
            return
        valid_entries: list[NodeEntry] = []
        learned_new = False
        known = self._routing.address_version
        # Who is speaking: the link it came in on, the one name here nobody can
        # forge. An answer relayed by it counts as its word.
        teller = peer.authenticated_id
        # Two integers for rule E1. Counted over every entry offered, valid or
        # not: what the rule asks is what this peer's answers are *made of*, and
        # dropping the ones that failed verification would let a peer improve
        # the ratio by padding it with rubbish.
        peer.found_entries += len(entries)
        if peer.authenticated_id is not None:
            peer.found_self += sum(1 for e in entries
                                   if e.node_id == peer.authenticated_id)
        for entry in entries:
            if not entry.cert_chain:
                continue
            anchor = self._cert_store.verify_chain(entry.cert_chain)
            if anchor is None:
                continue
            first = entry.cert_chain[0]
            if first.subject_id != entry.node_id:
                continue
            dsa_pub = first.subject_pub
            for cert in entry.cert_chain:
                self._cert_add(cert)
            # Whether this is news has to be asked *before* adding it, and it
            # decides whether maintenance is worth waking: a reply that only
            # restates identities we already hold is not a reason to go looking
            # again — that is a question answered by its own answer.
            #
            # Our own id is excluded, and not as a detail: the table refuses to
            # store it, so `contains` is false for it forever and every reply
            # that mentions us back would look like a discovery. That alone kept
            # the loop running.
            if (entry.node_id != self._id
                    and not self._routing.contains(entry.node_id)):
                learned_new = True
            self._routing.add(
                entry.node_id, entry.addresses, dsa_pub,
                source=(None if entry.node_id == teller
                        else teller.raw if teller is not None else b""))
            valid_entries.append(entry)
        self._pending_finds.pop(query_id, None)
        if not future.done():
            future.set_result(valid_entries)
        if self._routing.address_version != known:
            self._save_addresses_soon()
        if learned_new:
            self._wake_neighbor_maintenance()

    # -- DHT (content-addressed value store) ------------------------------

    async def _handle_store(self, peer: _Peer, packet: Packet) -> None:
        # payload: key(20) || value ; stored only if key == hash(value)
        if len(packet.payload) < 20:
            return
        # Content addressing stops a peer *choosing* a key, which is what closes
        # the poisoning vector — but it does not stop them filling the store:
        # random bytes hash to random keys and every one is accepted. Eviction
        # is a single global LRU over the app chunks and release content that
        # actually matter, so an unmetered STORE is an eviction lever.
        if not self._store_allowed(peer):
            return
        key = packet.payload[:20]
        value = packet.payload[20:]
        self._dht_store.put(key, value)  # put() rejects non-content-addressed data

    def _store_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._store_rate, peer,
                                    _STORE_RATE_WINDOW, _STORE_RATE_MAX,
                                    plane="store")

    async def _handle_observed_addr(self, peer: _Peer, packet: Packet) -> None:
        # A peer that accepted our connection tells us the source IP it saw —
        # that's our public address as seen from there. Record it (validated,
        # bounded) so we can advertise it alongside our local ones.
        try:
            ip = packet.payload.decode("ascii")
        except UnicodeDecodeError:
            return
        ip = plain_ip(ip)
        if not ip or ip in self._local_ips or peer.authenticated_id is None:
            return
        # One slot for this peer, whatever it says and however often. It is its
        # word only: `own_addresses` wants a second opinion before anything is
        # announced on it.
        news = self._own.learn(
            ip, own_addresses.PEER, by=peer.authenticated_id.raw,
            network=network_of(medium.remote_ip(peer.transport)))
        if news:
            # A peer sees us at an address we didn't know — our public IP may
            # have just changed. Re-verify.
            self._poke_net("observed-addr")
            self._announce_addresses_soon("observed-addr")

    async def _handle_find_value(self, peer: _Peer, packet: Packet) -> None:
        # payload: key(20) || query_id(8) ; reply carries the value or empty
        if len(packet.payload) != 20 + _QID_LEN:
            return
        if not self._query_allowed(peer):
            return
        key = packet.payload[:20]
        query_id = packet.payload[20:]
        value = self._dht_store.get(key) or b""
        reply = Packet.create(FOUND_VALUE, self._id.raw, packet.src_id,
                              query_id + value)
        # routes back to the querier — never inline, we are in a receive loop
        await self._route_outbound(reply, blocking=False)

    async def _handle_found_value(self, peer: _Peer, packet: Packet) -> None:
        if len(packet.payload) < _QID_LEN:
            return
        query_id = packet.payload[:_QID_LEN]
        value = packet.payload[_QID_LEN:]
        future = self._pending_values.pop(query_id, None)
        if future is not None and not future.done():
            future.set_result(value if value else None)

    async def _dht_store_at(self, node_id: NodeID, key: bytes, value: bytes) -> None:
        # Addressed to node_id and routed (direct if adjacent, multi-hop if not).
        try:
            await self._route_outbound(
                Packet.create(STORE, self._id.raw, node_id.raw, key + value))
        except Exception:
            pass

    async def _dht_find_value_at(self, node_id: NodeID, key: bytes) -> bytes | None:
        query_id = os.urandom(_QID_LEN)
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_values[query_id] = future
        try:
            await self._route_outbound(
                Packet.create(FIND_VALUE, self._id.raw, node_id.raw, key + query_id))
            return await asyncio.wait_for(asyncio.shield(future), _DHT_QUERY_TIMEOUT)
        except Exception:
            self._forget_route_hint(node_id)   # unanswered — re-pick next time
            return None
        finally:
            self._pending_values.pop(query_id, None)
            if not future.done():
                future.cancel()

    async def dht_put(self, value: bytes) -> bytes:
        """Store a value in the DHT, addressed by its own hash. Returns the key."""
        key = _content_key(value)
        self._dht_store.put(key, value)  # keep a local copy (and re-share)
        targets = await self.kad_lookup(NodeID(key))
        await asyncio.gather(
            *(self._dht_store_at(nid, key, value)
              for nid in targets[:_DHT_K] if nid != self._id),
            return_exceptions=True,
        )
        return key

    async def dht_put_many(self, values: list[bytes]) -> list[bytes]:
        """Store many values, a bounded number of lookups at a time.

        A release is ~120 values, and :meth:`dht_put` is a full Kademlia lookup
        each: one after another, that is a hundred round trips with an operator
        watching a spinner. Bounded rather than all at once, because "publish
        everything simultaneously" is how a publish becomes a flood.

        Replication is **best effort**: every value is in our own store before
        its lookup even starts, so a peer we cannot reach costs reach, never the
        publish. Whoever fetches the release finds the chunks here."""
        keys: list[bytes] = []
        for start in range(0, len(values), _PUBLISH_CONCURRENCY):
            batch = values[start:start + _PUBLISH_CONCURRENCY]
            await asyncio.gather(*(self.dht_put(value) for value in batch),
                                 return_exceptions=True)
            keys.extend(_content_key(value) for value in batch)
        return keys

    async def dht_get(self, key: bytes) -> bytes | None:
        """Fetch a value by key, verifying it hashes to the key. Caches locally."""
        local = self._dht_store.get(key)
        if local is not None:
            return local
        for nid in (await self.kad_lookup(NodeID(key)))[:_DHT_K]:
            if nid == self._id:
                continue
            value = await self._dht_find_value_at(nid, key)
            if value is not None and _content_key(value) == key:
                self._dht_store.put(key, value)  # cache → this node now re-shares it
                return value
        return None

    # -- per-app DHT (namespaced overlay on the content-addressed store) ---
    #
    # The caller passes the app_id bound to the authenticated session; the app
    # never declares it. Public entries are stored in the clear, private ones
    # encrypted by the node under an app-supplied key. See :mod:`src.app_dht`.

    async def app_dht_put(self, app_id: bytes, content: bytes,
                          enc_key: bytes | None = None) -> bytes:
        """Publish an app entry on the DHT; returns its content key. ``enc_key``
        present → private (node-encrypted). Raises ``AppDHTError`` on bad input."""
        value = _app_dht_frame(app_id, content, enc_key)
        return await self.dht_put(value)

    async def app_dht_get(self, app_id: bytes, key: bytes,
                          dec_key: bytes | None = None) -> bytes | None:
        """Fetch an app entry by content key. Returns its content, or None if
        absent, from another app's namespace, or private without the right key."""
        value = await self.dht_get(key)
        if value is None:
            return None
        return _app_dht_read(value, app_id, dec_key)

    # -- app store: shared catalog (gossiped) + installed set -------------

    def _gossip_allowed(self, table: 'OrderedDict[bytes, tuple]', peer: '_Peer',
                        window: float, maximum: int, *, plane: str = "") -> bool:
        """Per-ingress-link rate limit for a gossip plane (bounded, pruned) — a
        peer cannot make us verify signatures without end. One implementation:
        a second one would be a second place to get a bound wrong."""
        now = time.monotonic()
        for k in [k for k, (_, ws) in table.items() if now - ws > window]:
            del table[k]
        while len(table) > _MAX_PEERS:
            table.popitem(last=False)
        key = self._rate_key(peer)
        cnt, ws = table.get(key, (0, now))
        if now - ws > window:
            cnt, ws = 0, now
        if cnt >= maximum:
            table[key] = (cnt, ws)
            self._note_rate_limited(peer, plane, maximum, window)
            return False
        table[key] = (cnt + 1, ws)
        return True

    def _note_rate_limited(self, peer: '_Peer', plane: str, maximum: int,
                           window: float) -> None:
        """A peer went over a plane's allowance, and what it sent past it was
        dropped. Dropped silently on the wire — that is the design — and so,
        until now, silently everywhere: a peer's announces vanishing at the
        gate looked, from both ends, exactly like a lossy link."""
        if not self.logs.enabled:
            return
        self._log_throttled(("rate", plane, self._serial(peer)),
                            "a peer went over a rate limit: dropped",
                            level=logbook.INFO, topic="rate",
                            node=self._short_id(peer.authenticated_id),
                            link=self._label(peer), plane=plane or "?",
                            allowance=f"{maximum} per {window:g} s")

    def _catalog_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._catalog_rate, peer,
                                    _CATALOG_RATE_WINDOW, _CATALOG_RATE_MAX,
                                    plane="catalog")

    async def _handle_catalog_announce(self, peer: '_Peer', packet: Packet) -> None:
        from .dht import MAX_VALUE
        if not self._catalog_allowed(peer):
            return
        release_bytes = packet.payload
        if not release_bytes or len(release_bytes) > MAX_VALUE:
            return
        # offer() verifies the signature and rejects stale/duplicate entries;
        # it returns a truthy outcome only when our view actually changed, which
        # is exactly when we re-gossip — so the epidemic terminates on its own.
        outcome = self._catalog.offer(release_bytes, self._identity.verify)
        if outcome:
            # Off the receive loop: the fan-out awaits a send to every peer, so
            # one peer whose send buffer is full stalls *this* peer's link.
            self._spawn_bounded(self._gossip_catalog(release_bytes, exclude=peer))

    async def _gossip_catalog(self, release_bytes: bytes,
                              exclude: '_Peer | None' = None) -> None:
        # Re-stamp src_id to us at each hop so the next node's direct-type gate
        # (src_id must equal the immediate sender) accepts it.
        pkt = Packet.create(CATALOG_ANNOUNCE, self._id.raw, _BROADCAST_ID, release_bytes)
        for p in self._gossip_targets(exclude, _GOSSIP_FANOUT, features.CATALOG):
            try:
                await p.send(pkt)
            except Exception:
                pass

    async def _sync_catalog_to(self, peer: '_Peer') -> None:
        """Push our whole catalog view to a freshly authenticated peer so a
        joining node catches up on apps published before it arrived."""
        for release_bytes in self._catalog.releases():
            if peer.authenticated_id is None or peer.session is None:
                return
            try:
                await peer.send(Packet.create(CATALOG_ANNOUNCE, self._id.raw,
                                              _BROADCAST_ID, release_bytes))
            except Exception:
                return

    def _schedule_catalog_sync(self, peer: '_Peer') -> None:
        if not self._catalog.releases():
            return
        if not self.peer_speaks(peer, features.CATALOG):
            return      # it does not run the app store — this is noise to it
        try:
            self._spawn_bounded(self._sync_catalog_to(peer))
        except RuntimeError:
            pass  # no running loop (e.g. teardown) — nothing to sync

    async def publish_store_app(self, name: str, version: str,
                                files: dict[str, bytes],
                                ts: int | None = None,
                                notes: str = "") -> dict:
        """Publish a signed app and file it in the package directory.

        Returns ``{"release_id", "app_id"}``. ``notes`` is the few lines shown
        beside the package before anybody fetches it — the only description a
        reader has to go on, so it travels signed with the record.

        Two things happen and they are not the same. The **directory** is how
        somebody finds this: they type part of the name, or ask this node's id
        what it offers, and nothing has to have been listed anywhere. The
        **catalogue** is the older gossiped set, kept because a node that
        already holds it should not lose what it knows — but nothing is
        published *to* be listed any more, which is what took the spam problem
        off the table: an unlisted directory has nothing to flood."""
        info = await self.publish_signed_app(name, version, files, ts)
        release_bytes = await self.dht_get(bytes.fromhex(info["release_id"]))
        if release_bytes is not None:
            if self._catalog.offer(release_bytes, self._identity.verify):
                await self._gossip_catalog(release_bytes)
        try:
            # `signer` is this node's identity because that is what signed the
            # app's release descriptor (`publish_signed_app`) — so the record
            # carries the proof, and a reader can pin the key that signed the
            # app rather than the machine that happens to be serving it.
            self.sign_package_record(
                _PKG_APP, name, version, bytes.fromhex(info["release_id"]),
                _pkg_source_digest(files), notes=notes,
                signer=self._identity)
        except Exception:
            self._activity.note("warn", "could not file " + str(name)[:50]
                                + " in the package directory")
        return info

    def catalog_list(self) -> list[dict]:
        return self._catalog.list()

    def installed_list(self) -> list[dict]:
        return self._installed.list()

    def installed_app_dir(self, app_id_hex: str) -> str | None:
        """Where an installed app's files are, or ``None`` — what the Apps page
        reads an app's manifest from before the app ever runs."""
        return self._installed.app_dir(app_id_hex)

    def store_overview(self) -> dict:
        """The full store view for a UI, with all decisions made here (Python):
        each catalog app is annotated with its ``state`` (``install`` /
        ``update`` / ``installed``) and the ``action`` verb to POST (or None when
        it is already up to date). The front-end only renders this."""
        installed = {m["app_id"]: m for m in self._installed.list()}
        catalog = []
        for e in self._catalog.list():
            cur = installed.get(e["app_id"])
            if cur is None:
                state, action = "install", "install"
            elif e["ts"] > cur.get("ts", 0):
                state, action = "update", "update"
            else:
                state, action = "installed", None
            catalog.append({**e, "state": state, "action": action})
        return {"catalog": catalog, "installed": self._installed.list()}

    async def install_app(self, app_id_hex: str) -> dict | None:
        """Fetch and install an app known in the catalog. Content is verified
        against the signed release's root before anything touches disk. Returns
        the installed record, or None if unknown/unfetchable/at the cap."""
        try:
            app_id = bytes.fromhex(app_id_hex)
        except (ValueError, TypeError):
            return None
        entry = self._catalog.get(app_id)
        if entry is None:
            return None
        result = await self.fetch_app(entry["root_key"])  # content-verified
        if result is None:
            return None
        _, files = result
        self._installed.write_files(app_id_hex, files)
        meta = {
            "app_id": app_id_hex,
            "name": entry["name"],
            "version": entry["version"],
            "author": entry["author"].hex(),
            "release_id": entry["release_id"].hex(),
            "ts": entry["ts"],
            "installed_ts": int(time.time()),
        }
        if not self._installed.record(meta):
            return None
        return meta

    def uninstall_app(self, app_id_hex: str) -> bool:
        return self._installed.remove(app_id_hex)

    async def update_app(self, app_id_hex: str) -> dict | None:
        """Re-install an app if the catalog holds a newer signed release
        (strictly higher ``ts``). Returns the new record, or None if nothing
        newer / not installed."""
        inst = self._installed.get(app_id_hex)
        if inst is None:
            return None
        try:
            entry = self._catalog.get(bytes.fromhex(app_id_hex))
        except (ValueError, TypeError):
            return None
        if entry is None or entry["ts"] <= inst.get("ts", 0):
            return None
        return await self.install_app(app_id_hex)

    # -- mesh-native releases: the node's own code, published and signed ---
    #
    # Same shape as the app catalog above, and deliberately so: a signed
    # descriptor gossiped between direct peers, kept only when it changes our
    # view, so the epidemic terminates. What differs is what it authorises — an
    # app is installed into its own directory, a release *replaces this node's
    # code* — so nothing here acts on a signature its operator has not pinned.

    def _release_allowed(self, peer: '_Peer') -> bool:
        """Per-ingress-link rate limit on release announces. Verifying an
        ML-DSA signature is work; a peer does not get to ask for it without
        end."""
        return self._gossip_allowed(self._release_rate, peer,
                                    _RELEASE_RATE_WINDOW, _RELEASE_RATE_MAX,
                                    plane="release")

    def _trusts_publisher(self, public_key: bytes) -> bool:
        """May this key replace the program this node runs?

        The narrow question, and the only one the release path asks. Being in
        the pin list at all is :meth:`_chose_publisher` — a key pinned from an
        app's record is a party to that app and nothing more."""
        return self._publishers.may_install_code(public_key)

    def _chose_publisher(self, public_key: bytes) -> bool:
        """Did this operator pin this key, for anything at all?

        What a quorum counts, because what it counts is parties a human picked
        one at a time — not what any of them is allowed to install."""
        return self._publishers.pinned(public_key)

    async def _handle_release_announce(self, peer: '_Peer', packet: Packet) -> None:
        from .dht import MAX_VALUE
        if not self._release_allowed(peer):
            return
        payload = packet.payload
        # `have(1) ‖ descriptor`: the sender says whether it holds the package
        # too, so the next node to want it has somewhere nearer to ask than the
        # publisher. A hint only — the hash is what decides.
        if not payload:
            return
        holder, release_bytes = payload[0] == 1, payload[1:]
        if not release_bytes or len(release_bytes) > MAX_VALUE:
            return
        # Parsed once. Verifying an ML-DSA signature is the cost here, and the
        # same bytes used to be parsed three times per announce: for the holder
        # hint, inside `offer`, and again in `_release_have_byte` on the way
        # out.
        try:
            doc = _core_parse_release(release_bytes, self._identity.verify)
        except Exception:
            return
        if holder and peer.authenticated_id is not None:
            self._note_release_source(
                bytes.fromhex(doc["sha256"])[:_RELEASE_ID_LEN].hex(),
                peer.authenticated_id)
        # An untrusted publisher's release is still carried and re-gossiped:
        # refusing to relay what we would not install ourselves would break
        # discovery for every other operator. It is flagged, never acted on.
        outcome = self._releases.offer(release_bytes, self._identity.verify,
                                       self._trusts_publisher)
        self._note_equivocation("publisher", doc["publisher_id"],
                                self._releases.equivocated(doc["publisher_id"]))
        if outcome:
            held = self._packages.has(
                bytes.fromhex(doc["sha256"])[:_RELEASE_ID_LEN].hex())
            self._spawn_bounded(self._gossip_release(
                release_bytes, exclude=peer, have=held))
            # Only for a publisher this operator marked for automatic
            # installation: a stranger's release must not be able to make us do
            # work on arrival, and this is the difference between an update
            # landing in seconds and landing at the end of the next sweep.
            if self._publishers.auto_for(doc["publisher"]):
                self._wake_release_pass()

    def _release_have_byte(self, release_bytes: bytes) -> bytes:
        """Do we hold this release's package? Re-answered at every hop, because
        the answer is about the node doing the sending, not about the release."""
        try:
            doc = _core_parse_release(release_bytes, self._identity.verify)
        except Exception:
            return b"\x00"
        held = self._packages.has(
            bytes.fromhex(doc["sha256"])[:_RELEASE_ID_LEN].hex())
        return b"\x01" if held else b"\x00"

    async def _gossip_release(self, release_bytes: bytes,
                              exclude: '_Peer | None' = None,
                              have: bool | None = None) -> None:
        # `have` lets a caller that has already parsed the descriptor say so,
        # rather than making `_release_have_byte` verify the signature again.
        flag = (b"\x01" if have else b"\x00") if have is not None \
            else self._release_have_byte(release_bytes)
        pkt = Packet.create(RELEASE_ANNOUNCE, self._id.raw, _BROADCAST_ID,
                            flag + release_bytes)
        for p in self._gossip_targets(exclude, _GOSSIP_FANOUT, features.RELEASE):
            try:
                await p.send(pkt)
            except Exception:
                pass

    async def _sync_releases_to(self, peer: '_Peer') -> None:
        """Catch a freshly authenticated peer up on the releases we know."""
        for release_bytes in self._releases.releases():
            if peer.authenticated_id is None or peer.session is None:
                return
            try:
                await peer.send(Packet.create(
                    RELEASE_ANNOUNCE, self._id.raw, _BROADCAST_ID,
                    self._release_have_byte(release_bytes) + release_bytes))
            except Exception:
                return

    def _schedule_release_sync(self, peer: '_Peer') -> None:
        if not self._releases.releases():
            return
        if not self.peer_speaks(peer, features.RELEASE):
            return
        try:
            self._spawn_bounded(self._sync_releases_to(peer))
        except RuntimeError:
            pass  # no running loop (e.g. teardown) — nothing to sync

    def _release_signer(self, key_path: str | None, passphrase: str | None):
        """The identity that will sign a release: ours, or an unlocked
        publisher key. The caller closes it when it is not ours."""
        if not key_path:
            return self._identity
        from . import publisher_key
        from .crypto import CryptoIdentity
        try:
            public, secret = publisher_key.load(key_path, passphrase or "")
        except publisher_key.PublisherKeyError as exc:
            raise ReleaseError(str(exc)) from None
        return CryptoIdentity.from_pair(public, secret)

    async def publish_release(self, root: str | None = None, notes: str = "",
                              ts: int | None = None, *,
                              key_path: str | None = None,
                              passphrase: str | None = None) -> dict:
        """Publish this node's own code as a signed release, and announce it.

        The tree is read, content-addressed onto the DHT, and a signed
        descriptor binds that content to a publisher. Whoever has pinned that
        key can then fetch and install it. Raises :class:`ReleaseError` if the
        tree is not something we can publish.

        By default the signer is **this node's identity**, which is the simple
        case and the weaker one: that key is loaded the whole time the node
        runs, because it has to be. ``key_path`` + ``passphrase`` sign with a
        separate publisher key instead, unlocked here and dropped when this
        call returns — see :mod:`src.publisher_key`. Of everything a key in
        this project signs, a release is the only thing that replaces somebody
        else's code, and it is the one signed least often; it has no business
        sharing the key that has to stay unlocked."""
        from .dht import MAX_VALUE
        from . import updater
        files = _core_read_tree(root or updater.install_root())
        version = _core_version_of(files)
        _core_check_tree(files, version)          # what we sign is what we carry
        package = _core_build_package(files)
        signer = self._release_signer(key_path, passphrase)
        try:
            release_bytes = _core_build_release(
                package, version, signer.dsa_public_key, signer.sign, ts, notes)
            publisher_key = signer.dsa_public_key
            if len(release_bytes) > MAX_VALUE:
                raise ReleaseError("release descriptor too large")
            # Filed here, while the signer is still open: the record is signed
            # by **this node** (it says "I hold this and I serve it") and
            # co-signed by the release's key, which is the proof that turns
            # holding into publishing. That second signature is only possible
            # while the key is unlocked, which is now.
            #
            # Kept locally rather than replicated: publishing is signing and
            # announcing, and a Kademlia lookup on this path is what made
            # publishing take minutes on a real mesh. The directory sweep
            # replicates it, which is where work that needs the network belongs.
            try:
                release = _core_descriptor_key(release_bytes)
                self._dht_store.put(release, release_bytes)
                self.sign_package_record(
                    _PKG_CORE, _CORE_NAME, version, release,
                    _pkg_source_digest(files), notes=notes, signer=signer)
            except Exception:
                # A tree that is signed and announced is published: failing to
                # file it costs discoverability, never the release.
                self._activity.note("warn", "could not file " + version
                                    + " in the package directory")
        finally:
            if signer is not self._identity:
                signer.close()
        release_id = _core_release_id(package)
        if not self._packages.put(release_id.hex(), package,
                                  hashlib.sha256(package).hexdigest()):
            raise ReleaseError("could not keep the package to serve it")
        # Publishing is signing and announcing. Nothing is pushed anywhere: the
        # bytes move when somebody actually wants them, from us or from anyone
        # who kept a copy. A publisher with no peers still publishes.
        if self._releases.offer(release_bytes, self._identity.verify,
                                self._trusts_publisher):
            await self._gossip_release(release_bytes)
        return {
            "version": version,
            # What names this release everywhere: its descriptor's content key.
            # `release_id` names the *package* (what RELEASE_FETCH asks for);
            # `publisher_id` names the key that signed it, and neither of those
            # names the release.
            "release": _core_descriptor_key(release_bytes).hex(),
            "release_id": release_id.hex(),
            "publisher_id": _core_publisher_id(publisher_key).hex(),
            "publisher_key": publisher_key.hex(),
            "files": len(files),
            "bytes": sum(len(value) for value in files.values()),
            "package_bytes": len(package),
        }

    # -- moving the package: ask whoever has it, then be one of them -------

    def _release_serve_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._release_serve_rate, peer,
                                    _RELEASE_SERVE_WINDOW, _RELEASE_SERVE_MAX,
                                    plane="release_serve")

    def _note_release_source(self, release_id_hex: str, node_id: NodeID) -> None:
        """Remember that this node said it holds that release.

        Bounded on both axes, and it is only ever a hint: a node that claims to
        have a package and does not simply wastes one request, because what
        decides the bytes are good is the hash the publisher signed."""
        if not _HEX_RELEASE.fullmatch(release_id_hex or ""):
            return
        sources = self._release_sources.setdefault(release_id_hex, [])
        if node_id in sources:
            sources.remove(node_id)
        sources.append(node_id)
        del sources[:-_RELEASE_SOURCES_MAX]
        while len(self._release_sources) > _RELEASE_SOURCES_TRACKED:
            self._release_sources.popitem(last=False)

    async def _handle_release_fetch(self, peer: '_Peer', packet: Packet) -> None:
        """Hand a slice of a package to whoever asked, if we have it.

        A release is public code, signed: there is nothing here to authorise
        beyond not letting one peer pull without end, which the rate limit
        does. If we do not hold it, we say nothing — an empty answer would be
        one more thing to forge."""
        if not self._release_serve_allowed(peer):
            return
        payload = packet.payload
        if len(payload) != _RELEASE_ID_LEN + 4:
            return
        release_id_hex = payload[:_RELEASE_ID_LEN].hex()
        offset = int.from_bytes(payload[_RELEASE_ID_LEN:], "big")
        package = self._packages.get(release_id_hex)
        if package is None or offset >= len(package):
            return
        slice_ = package[offset:offset + _RELEASE_SLICE]
        # blocking=False, like every other handler: we are in a receive loop,
        # and `_route_outbound` with no live candidate awaits `_ensure_route_to`
        # — a lookup, a dial and a hole punch, seconds of it — while this link
        # processes nothing else (gotchas §10). `src_id` is not authenticated,
        # so a stranger's unroutable id is exactly the packet that costs most.
        await self._route_outbound(Packet.create(
            RELEASE_DATA, self._id.raw, packet.src_id,
            payload[:_RELEASE_ID_LEN] + offset.to_bytes(4, "big") + slice_),
            blocking=False)

    async def _handle_release_data(self, peer: '_Peer', packet: Packet) -> None:
        payload = packet.payload
        if len(payload) <= _RELEASE_ID_LEN + 4:
            return
        # Keyed on the source too. The release id is public gossip and the
        # offsets are 0, _RELEASE_SLICE, 2×… — so without this any authenticated
        # peer could race the real answer with rubbish. The final SHA-256 still
        # catches it, which is why this was denial rather than corruption: every
        # download of a given release could be made to fail, for ever, at one
        # packet per slice. Updates are a security mechanism.
        source = NodeID(packet.src_id)
        key = (source, payload[:_RELEASE_ID_LEN].hex(),
               int.from_bytes(payload[_RELEASE_ID_LEN:_RELEASE_ID_LEN + 4], "big"))
        future = self._pending_slices.get(key)
        if future is None:
            # Never charged, whoever sent it. Most often it is a slice that
            # arrived after `_pull_slice` stopped waiting, which a slow path
            # does a hundred times in one download. And the sender of a
            # RELEASE_FETCH is only claimed: anybody can write our id on one,
            # have an honest node send us a package we never asked for, and
            # leave us punishing that node for it.
            return
        if not future.done():
            future.set_result(payload[_RELEASE_ID_LEN + 4:])

    async def _pull_slice(self, source: NodeID, release_id: bytes,
                          offset: int) -> bytes | None:
        key = (source, release_id.hex(), offset)
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_slices[key] = future
        try:
            await self._route_outbound(Packet.create(
                RELEASE_FETCH, self._id.raw, source.raw,
                release_id + offset.to_bytes(4, "big")))
            return await asyncio.wait_for(asyncio.shield(future),
                                          _RELEASE_SLICE_TIMEOUT)
        except Exception:
            return None
        finally:
            self._pending_slices.pop(key, None)
            if not future.done():
                future.cancel()

    async def _pull_package(self, source: NodeID, entry: dict) -> bytes | None:
        """Pull a whole package from one node, slice by slice."""
        release_id = entry["release_id"]
        size = entry["size"]
        parts, offset = bytearray(), 0
        while offset < size:
            slice_ = await self._pull_slice(source, release_id, offset)
            # Exactly what was asked for, or this source is done with: one that
            # answers a byte at a time answers in time, for months.
            if slice_ is None or len(slice_) != min(_RELEASE_SLICE, size - offset):
                return None
            parts.extend(slice_)
            offset += len(slice_)
        return bytes(parts)

    async def _release_sources_for(self, entry: dict) -> list[NodeID]:
        """Who to ask for these bytes: whoever said they hold them, then the
        peers we have. **Never the publisher.**

        A release is bytes and a signature. `entry["sha256"]` is what decides
        the bytes are good, and it was signed before any of this started — so
        who serves them cannot matter, and nothing here is allowed to name one
        machine as *the* source.

        This used to end at ``NodeID(publisher_id(key))``, which is wrong twice
        over. A publisher key is not a machine: it can be detached from every
        node, and since `key_share.py` it can be held by several at once — so
        that id names nobody, and the fetch spent a full routed lookup finding
        out. And on the ordinary path, where the signer did use its node
        identity, it made that one machine the last resort for the whole
        network: publish once, serve for ever, and go offline and your release
        is gone. Both are the same mistake — looking at the publisher instead of
        at the signature.

Hints come first (the ``have`` byte on an announce, from an
        authenticated link), then the nodes whose signed records say they hold
        it, then the peers we happen to have: a node that does not have it costs
        one round trip and says nothing, which is cheaper than assuming."""
        sources = list(reversed(
            self._release_sources.get(entry["release_id"].hex(), [])))
        # Then the nodes that filed a record saying they hold it. This is what
        # makes a fetch work **through routing** with nobody to fall back on:
        # a recommendation is the offer to serve, so the directory answers "who
        # has this?" from several hops away, and a release stays reachable as
        # long as anybody at all kept a copy.
        try:
            for node_id in await self.package_holders(entry["key"]):
                if node_id not in sources:
                    sources.append(node_id)
        except Exception:
            pass          # the hints and the peers are still worth asking
        for peer in self._gossip_targets(None, _RELEASE_ASK_MAX,
                                         features.RELEASE):
            if peer.authenticated_id not in sources:
                sources.append(peer.authenticated_id)
        return [node_id for node_id in sources
                if node_id is not None and node_id != self._id][:_RELEASE_ASK_MAX]

    async def fetch_release(self, release_key_hex: str):
        """Get one release by name — its descriptor's content key."""
        entry = self._releases.get(release_key_hex)
        if entry is None:
            return None
        return await self.fetch_release_entry(entry)

    async def fetch_release_entry(self, entry: dict):
        """Get **this** release's package and open it, verified end to end.

        Takes the descriptor's own view of a release (`core_release.
        catalogue_entry`) rather than a signing key, because a key answers a
        different question: it means "whatever that key has signed most
        recently", which is not what an operator clicked on. What is
        installed is what was signed, and the signature is in hand.

        Returns ``(entry, files)`` or None. The bytes are checked against the
        SHA-256 the publisher signed before anything is unpacked, and the
        version the descriptor announces against the one the tree carries — so
        what comes back is what was signed, or nothing at all.

        Whatever we end up holding, we keep: the next node to want this release
        can ask us, which is the whole of how it stays reachable once nobody in
        particular is serving it."""
        release_id_hex = entry["release_id"].hex()
        package = self._packages.get(release_id_hex)
        if package is None:
            deadline = time.monotonic() + _RELEASE_FETCH_TIMEOUT
            for source in await self._release_sources_for(entry):
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                try:
                    package = await asyncio.wait_for(
                        self._pull_package(source, entry), left)
                except asyncio.TimeoutError:
                    break
                if package is None:
                    continue
                if not self._packages.put(release_id_hex, package,
                                          entry["sha256"]):
                    package = None     # not what was signed — try someone else
                    continue
                break
        if package is None:
            return None
        files = _core_open_package(package)
        _core_check_tree(files, entry["version"])
        return entry, files

    def _release_state(self, entry: dict) -> tuple[str, str | None]:
        """What this node can do with a release, decided here rather than in a
        page: unpinned publisher → nothing, older or equal version → nothing.

        Takes a **catalogue entry** (`publisher` as bytes), never the hex-ified
        row `ReleaseCatalog.list()` renders for a UI.

        Trust is read from the pins **now**, not from the flag cached on the
        entry when it arrived: that flag exists to be displayed, and a stale one
        must never be what authorises an install.

        **Already running wins over unpinned**, and the order matters only for
        what an operator is told: there is nothing to install and no trust to
        decide about a version this node is executing, so answering "publisher
        not pinned" describes the wrong thing. It is what a node that had just
        published its own code saw about it. Neither state offers an action, so
        the reordering hands out nothing."""
        if entry["version"] == _running_version():
            return "running", None
        if not self._trusts_publisher(entry["publisher"]):
            return "untrusted", None
        if not _is_newer(entry["version"], _running_version()):
            return "older", None
        return "available", "install"

    def release_overview(self) -> dict:
        """Everything a UI needs, with every decision already made here."""
        releases = []
        for listed in self._releases.list():
            entry = self._releases.get(listed["key"])
            if entry is None:
                continue
            state, action = self._release_state(entry)
            allowed, why = self.may_auto_install(entry)
            # Who else has put their key behind these exact bytes, and whether
            # anybody claims this version with different ones. Both are what an
            # operator needs to judge a key they have not pinned.
            attesters = self._releases.attesters(entry["version"],
                                                 entry["sha256"])
            releases.append({**listed, "state": state, "action": action,
                             # Asked of the pins, never inferred from `state`.
                             # Deriving it from the word meant that any state
                             # other than "untrusted" painted a green *pinned*
                             # badge — so a release simply because we run it
                             # would have claimed a key we never pinned.
                             "trusted": self._trusts_publisher(entry["publisher"]),
                             "mine": entry["publisher"] == self._identity.dsa_public_key,
                             "attesters": len(attesters),
                             "endorsed_attesters": len(
                                 self._publishers.endorsed_among(attesters)),
                             "disputed": self._releases.contradicts(
                                 entry["version"], entry["sha256"]),
                             "equivocated": self._releases.equivocated(
                                 entry["publisher"]) is not None,
                             "unattended": allowed,
                             "unattended_why": why})
        from . import updater
        ok, reason = updater.updatable()
        can_restart, restart_why = updater.restart_possible()
        return {
            "current": _running_version(),
            "publisher_id": _core_publisher_id(
                self._identity.dsa_public_key).hex(),
            "publisher_key": self._identity.dsa_public_key.hex(),
            "publishers": self._publishers.list(),
            "quorum": self._release_quorum,
            "releases": releases,
            "subscriptions": self.subscriptions(),
            "check_minutes": self._update_check_seconds // 60,
            "when_active": self._update_when_active,
            "recommending": self._recommend_version,
            "log": list(self._release_log),
            "updatable": ok,
            "reason": reason,
            "can_restart": can_restart,
            "restart_blocked": restart_why,
        }

    def trust_publisher(self, key_hex: str, name: str = "",
                        auto: bool = False, endorsed: bool = False,
                        code: bool = True) -> dict:
        """Pin a signing key. The only way a key enters this list is here — an
        operator acting locally, never a packet.

        ``code``, ``auto`` and ``endorsed`` are different statements and none
        implies another: the first accepts this key's signature over the node's
        own program, the second hands that one key a scheduled restart, the
        third only lets its word count towards a quorum."""
        try:
            public_key = bytes.fromhex(key_hex)
        except (ValueError, TypeError) as exc:
            raise ReleaseError("that is not a public key") from exc
        entry = self._publishers.add(public_key, name, auto, endorsed, code)
        self._releases.retrust(self._trusts_publisher)
        return entry

    def untrust_publisher(self, publisher_id_hex: str) -> bool:
        removed = self._publishers.remove(publisher_id_hex)
        if removed:
            self._releases.retrust(self._trusts_publisher)
        return removed

    def set_publisher_auto(self, publisher_id_hex: str, auto: bool) -> bool:
        return self._publishers.set_auto(publisher_id_hex, auto)

    def set_publisher_endorsed(self, publisher_id_hex: str,
                               endorsed: bool) -> bool:
        """Whether this key's signature counts towards the quorum.

        Manual, one key at a time, and that is the whole defence: a quorum made
        of keys a human chose cannot be reached by minting identities, only by
        compromising chosen ones."""
        return self._publishers.set_endorse(publisher_id_hex, endorsed)

    def _note_equivocation(self, what: str, subject: bytes, proof) -> None:
        """Say once that an identity signed two things that cannot both hold.

        Called on every arrival rather than only on the first, because the feed
        coalesces a repeat onto one row with a count — so the cheap call here is
        what keeps a "have we already said this?" set off the node. The proof
        itself is not shown and does not yet travel: what a reader needs here is
        the name of the key, and gossiping a 20 kB record on the say-so of one
        arrival is an amplifier that wants designing before it is built."""
        if proof is None:
            return
        self._activity.note(
            "warn", f"{what} {bytes(subject).hex()[:16]} signed two "
                    "contradictory records")

    def _note_release(self, version: str, outcome: str, detail: str = "") -> None:
        self._release_log.append({"ts": int(time.time()), "version": version,
                                  "outcome": outcome, "detail": detail[:200]})
        del self._release_log[:-16]

    async def install_release(self, release_key_hex: str, *,
                              unattended: bool = False) -> dict:
        """Install one release by name — its descriptor's content key.

        Three gates, in this order: the publisher is pinned, the version is
        strictly newer than the one running, and every byte verifies against the
        signed root. Only then does anything touch disk — and even then the
        previous tree is kept and restored if the swap fails.

        ``unattended`` marks the automatic path: the attempt is written to the
        journal before the node restarts onto it, so a release that installs
        and never becomes the running version can be given up on. An operator
        pressing Install is the other case, and it clears that record — a
        deliberate act is a fresh start, and the console restarts on its own
        once it has answered them."""
        entry = self._releases.get(release_key_hex)
        if entry is None:
            raise ReleaseError("no such release")
        return await self.install_release_entry(entry, unattended=unattended)

    async def install_release_entry(self, entry: dict, *,
                                    unattended: bool = False) -> dict:
        """Install **this** signed release, whoever hands it over.

        The gates are about the descriptor in hand and nothing else: the key
        that signed it is pinned here, the version is strictly newer than the
        one running, and every byte verifies against the signed root. Where the
        bytes came from is not a gate and cannot be one — the hash was signed
        before anybody relayed it.

        This used to resolve a publisher id through the catalogue first, which
        quietly installed *that key's newest signature* rather than the release
        the operator was looking at, and refused outright for a release the
        catalogue had never been gossiped (found by name in the directory, say).
        Both came from indexing a release by its publisher. It is indexed by
        what it is."""
        from . import updater
        state, _action = self._release_state(entry)
        if state == "untrusted":
            raise ReleaseError("that publisher is not trusted here")
        if state != "available":
            raise ReleaseError(f"version {entry['version']} is not newer than "
                               f"{_running_version()}")
        agreed, source = True, None
        if unattended:
            if updater.pending_version():
                raise ReleaseError("the last update has not proved itself yet")
            agreed, source = self._subscribers_agreement(entry)
        if not agreed:
            raise ReleaseError("not enough chosen publishers signed this code")
        fetched = await self.fetch_release_entry(entry)
        if fetched is None:
            raise ReleaseError("the release content could not be fetched")
        _entry, files = fetched
        if source is not None and _pkg_source_digest(files) != source:
            raise ReleaseError("this is not the code the publishers agreed on")
        publisher_id_hex = entry["publisher_id"].hex()
        try:
            result = await updater.apply_files(
                files, entry["version"],
                needs_link=unattended and self.linked())
        except updater.PreflightError:
            # The tree went in, would not import, and came straight out again:
            # the node never left the version it runs. Counted all the same —
            # a release that cannot start here will not start because it was
            # offered again — so the journal ends it after its attempts.
            if unattended:
                self._auto_journal.record(entry["release_id"].hex(),
                                          entry["version"], refused=True)
            raise
        if unattended:
            # Written before we leave: an attempt recorded after the exit is an
            # attempt nobody ever counts, and counting them is the whole guard.
            self._auto_journal.record(entry["release_id"].hex(),
                                      entry["version"])
            self._restart_after_install(entry["version"])
        else:
            self._auto_journal.forget(entry["release_id"].hex(),
                                      entry["version"])
            self._note_release(entry["version"], "installed",
                               f"from {publisher_id_hex[:12]}")
        return {**result, "version": entry["version"],
                "publisher_id": publisher_id_hex}

    def set_update_policy(self, *, check_minutes=None, when_active=None,
                          quorum=None, auto_publish=None,
                          recommend=None) -> dict:
        """Change how this node goes looking for updates, on a running node.

        Every one of these is read by the release loop on each pass, so setting
        it is the whole change. The loop is woken because it may be asleep for
        the *old* interval: a node moved from daily to every five minutes would
        otherwise keep its promise to the old setting for up to a day."""
        if check_minutes is not None:
            self._update_check_seconds = max(0, int(check_minutes)) * 60
        if when_active is not None:
            self._update_when_active = bool(when_active)
        if quorum is not None:
            self._release_quorum = max(0, int(quorum))
        if auto_publish is not None:
            self._release_auto_publish = bool(auto_publish)
        if recommend is not None:
            self._recommend_version = bool(recommend)
            self._recommended = ""
        self._wake_release_pass()
        return {"check_minutes": self._update_check_seconds // 60,
                "when_active": self._update_when_active,
                "quorum": self._release_quorum,
                "auto_publish": self._release_auto_publish,
                "recommend": self._recommend_version}

    def set_abuse_gossip(self, enabled: bool) -> bool:
        """Whether this node sends, and acts on, other nodes' abuse reports."""
        self._gossip_abuse = bool(enabled)
        return self._gossip_abuse

    def _ensure_release_watch(self) -> None:
        if self._release_task is None or self._release_task.done():
            self._release_task = asyncio.create_task(self._release_loop())

    async def _stop_release_watch(self) -> None:
        task = self._release_task
        self._release_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _release_loop(self) -> None:
        """Install what pinned publishers marked for automatic installation.

        Two things wake it: a release arriving (:meth:`_wake_release_pass`, so
        an update an operator published lands in seconds rather than at the end
        of a sweep) and the sweep itself, which is what covers a release we
        already held when we started, a subscription whose publisher never
        announced at us, and anything a missed wake-up would have dropped.

        How often the sweep comes round is ``update_check_minutes``, and
        ``update_when_active`` decides whether it comes round at all while
        nobody is using this node — a phone in a pocket should not spend a
        battery going to look.

        Never raises: this loop dying would silently stop the updates an
        operator asked for."""
        job = self._activity.register(
            "releases",
            "settles announced releases and installs one when a pinned publisher"
            " or a subscription is allowed to",
            "a release was announced")
        delay = _RELEASE_FIRST_TICK
        looked = False
        while self._running:
            job.ran()
            woken = True
            try:
                await asyncio.wait_for(self._release_wake.wait(), delay)
                # A peer catching us up sends every release it holds; waiting a
                # moment turns that burst into one pass instead of one per
                # announce.
                await asyncio.sleep(_RELEASE_SETTLE)
            except asyncio.TimeoutError:
                woken = False
            except asyncio.CancelledError:
                raise
            delay = self._release_sweep_delay()
            self._release_wake.clear()
            # "Only while somebody is here" applies to the *sweep*, never to an
            # announcement: an operator who published an update and is watching
            # for it to land is exactly the case that must not wait for the
            # node to be woken by something else. So a wake always works, and
            # what this holds back is the node going to look on its own — which
            # on a phone is the whole cost.
            if not woken and self._update_when_active and not self.awake():
                continue
            await self._release_step(self._auto_publish_pass())
            await self._release_step(self._recommend_pass())
            # Going to *look* — a directory lookup per watched package — is the
            # sweep's job; an announce has already put what it carried in the
            # book. The first pass looks too: a node that has just started knows
            # nothing yet, and the sweep is minutes away. `update_check_minutes
            # = 0` means never going to look, first pass included.
            if self._update_check_seconds > 0 and (not woken or not looked):
                looked = True
                await self._release_step(self._subscription_pass())
            installed = await self._release_step(self._release_pass())
            if installed is None:
                await self._release_step(self._subscribed_install_pass())
            # A failed install is due again before the sweep comes round; the
            # loop wakes for it rather than leaving it to the next sweep.
            retry = self._release_retry_delay()
            if retry is not None:
                delay = min(delay, retry)

    async def _release_step(self, coro):
        """One pass of the release loop, whatever it raises.

        Separately for each pass: the loop dying would silently stop the
        updates an operator asked for, and one pass failing must not cost the
        others their turn."""
        try:
            return await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            return None

    def _release_retry_delay(self) -> float | None:
        """Seconds until a failed install may be tried again, or None."""
        now = time.monotonic()
        wanted = None
        due = []
        for release_id, (_failures, at) in list(self._release_tried.items()):
            if at == float("inf"):
                continue
            if at <= now:
                # The pass that just ran left it alone. Either it is waiting
                # its turn, or nothing here would install it any more — a key
                # unpinned, a newer version running — and there is nothing to
                # wake up for.
                if wanted is None:
                    wanted = self._unattended_candidates()
                if release_id not in wanted:
                    del self._release_tried[release_id]
                    continue
                at = now + _RELEASE_RETRY_MIN
            due.append(at)
        if not due:
            return None
        return max(1.0, min(due) - now)

    def _unattended_candidates(self) -> set[bytes]:
        """The packages something here would install on its own."""
        return {entry["release_id"]
                for entry in map(self._releases.get, (
                    listed["key"] for listed in self._releases.list()))
                if entry is not None
                and self._release_state(entry)[0] == "available"
                and self.may_auto_install(entry)[0]}

    def _subscribers_agreement(self, entry: dict) -> tuple[bool, bytes | None]:
        """Does this release have the agreement the operator asked for on this
        node's own software? ``(agreed, source digest it rests on)``.

        A subscription asking for several keys holds whichever way the release
        arrived: gossip used to walk around it. Keys that signed these exact
        bytes settle it alone. Otherwise the agreement is over the *source*, and
        then the digest comes back, because a record only **says** what its
        package holds: it is worth something once the bytes have been read."""
        subscription = self._subscriptions.for_package(_PKG_CORE, _CORE_NAME)
        needed = subscription["quorum"] if subscription else 1
        if needed <= 1:
            return True, None
        signers = self._releases.attesters(entry["version"], entry["sha256"])
        chosen = set(self._publishers.endorsed_among(signers))
        if self._chose_publisher(entry["publisher"]):
            chosen.add(entry["publisher_id"].hex())
        if len(chosen) >= needed:
            return True, None
        for row in self._package_book.holders(entry["key"]):
            if (row["kind"] == _PKG_CORE and row["published"]
                    and row["signer"] == entry["publisher"]
                    and self._package_agreement(row)[0] >= needed):
                return True, row["src"]
        return False, None

    def _release_sweep_delay(self) -> float:
        """How long until the next sweep for an installable update.

        ``update_check_minutes = 0`` is "never go looking": the loop still runs,
        because an announcement still has to be able to wake it, but it wakes on
        nothing else. Expressed as a very long sleep rather than as a second
        code path — one loop, one place a delay comes from."""
        if self._update_check_seconds <= 0:
            return _RELEASE_NEVER_TICK
        return float(self._update_check_seconds)

    def _wake_release_pass(self) -> None:
        """A release worth acting on just arrived — do not wait out the sweep."""
        try:
            self._release_wake.set()
        except Exception:                     # noqa: BLE001 — never crash a handler
            pass

    def may_auto_install(self, entry: dict) -> tuple[bool, str]:
        """May this release replace our code with nobody watching?

        Two independent routes in, and they answer different questions.

        **A pinned publisher marked ``auto``.** One key an operator decided to
        hand a scheduled restart to. Fast, and it is exactly as strong as that
        one key: whoever holds it can replace this node's code.

        **A quorum of endorsed publishers over the same content.** This is the
        route for code from parties none of whom we would hand the machine to
        alone. It counts **signatures over the same `(version, sha256)`**, never
        nodes serving the package — mirroring bytes is free, the content hash
        already makes them safe to fetch from anyone, and a thousand mirrors say
        nothing one does not. A second signature means a second party put their
        key behind the same code.

        Endorsement is manual, one key at a time, which is what stops the
        obvious attack: a quorum of keys a human chose cannot be reached by
        minting two hundred identities, only by compromising chosen ones.

        Two refusals apply to **both** routes, because they say the code itself
        is in question rather than the messenger:

          - somebody claims this version with different content — a fork, or a
            build of somebody's own wearing a version everyone recognises;
          - the publisher we would install from contradicts itself, having
            signed two different programs under one version number.

        The first accuses nobody: two honest publishers can disagree by
        accident, and the answer to that is the same as to an attack — stop, and
        let a human look. The second does accuse, and is the one place in this
        file entitled to: no accident makes one key sign one version twice with
        different bytes, and the pair is checkable without trusting whoever
        showed it. Refusing an update is recoverable; installing a hostile one
        is not."""
        publisher = entry.get("publisher")
        version, digest = entry.get("version", ""), entry.get("sha256", "")
        # The self-contradiction is asked **first**: a key that signed one
        # version twice also makes `contradicts` true, and answering "somebody
        # else disagrees" about a key disagreeing with itself names the wrong
        # party. It became reachable when the book started holding several
        # releases per key — before, the second descriptor replaced the first
        # and only another publisher could produce the disagreement.
        if publisher is not None and self._releases.equivocated(publisher) is not None:
            # The one refusal here that rests on nothing but the accused's own
            # signature: two descriptors signed by this key, one version, two
            # different programs. Forging the pair needs the key it accuses, so
            # unlike everything else a node hears about another node, no
            # messenger's honesty is in it — see `src/equivocation.py`.
            return False, "this publisher has signed two different programs as one version"
        if self._releases.contradicts(version, digest,
                                      among=self._chose_publisher):
            return False, "another publisher signed different content for this version"
        if not self._subscribers_agreement(entry)[0]:
            return False, "not enough chosen publishers have signed this code"
        attesters = self._releases.attesters(version, digest)
        if self._publishers.auto_for(publisher):
            return True, "signed by a publisher pinned for automatic install"
        if self._release_quorum <= 0:
            return False, "no publisher pinned for automatic install"
        endorsed = self._publishers.endorsed_among(attesters)
        if len(endorsed) < self._release_quorum:
            return False, (f"{len(endorsed)} of {self._release_quorum} endorsed "
                           f"publishers have signed this exact content")
        family, count = self._publisher_family(endorsed)
        if family is not None:
            # A quorum is a count of *independent* parties. Keys that all trace
            # back to one issuer are one party wearing several hats, however
            # many of them an operator ticked — and a subtree grown in order to
            # have somewhere to publish from is exactly what that looks like.
            # Not an accusation: a family is not a conspiracy, and the answer is
            # to stop counting them as several, not to hold anything against
            # them.
            return False, (f"{count} of {len(endorsed)} endorsed signers trace "
                           f"back to one issuer ({family[:8]}…), so they are "
                           f"not {len(endorsed)} independent parties")
        return True, (f"{len(endorsed)} endorsed publishers independently "
                      f"signed this exact content")

    def _publisher_family(self, publisher_ids) -> tuple[str | None, int]:
        """Do these signers trace back to one issuer? ``(id_hex, count)``.

        Only the ones we can place in our own certificate graph are looked at: a
        publisher id is built like a node id, so a key that publishes from its
        node resolves and one that does not simply cannot be judged here. Saying
        so is better than guessing — an unplaceable signer is counted as
        independent, which is the answer that errs towards installing rather
        than towards refusing on a suspicion we cannot support."""
        placed = []
        for key_id in publisher_ids:
            try:
                placed.append(NodeID.from_hex(key_id))
            except ValueError:
                continue
        if len(placed) < 2:
            return None, 0
        family, count = self._cert_store.shared_ancestor(placed)
        if family is None or count < 2:
            return None, 0
        if count <= len(placed) * _FAMILY_SHARE:
            return None, 0
        return family.hex(), count

    def _we_published(self, version: str) -> bool:
        """Is this exact version already offered by *our* key?"""
        mine = self._identity.dsa_public_key
        for listed in self._releases.list():
            entry = self._releases.get(listed["key"])
            if (entry is not None and entry["publisher"] == mine
                    and entry["version"] == version):
                return True
        return False

    async def _auto_publish_pass(self) -> str | None:
        """Offer the running version to the mesh, once, if asked to.

        What makes this safe to leave on is that it adds nothing: the code is
        already on this machine, the key already signs handshakes with it, and
        nobody installs the result who has not separately pinned this key. What
        it removes is the step where a node updates itself and then sits on the
        new version because nobody pressed a button.

        Idempotent by construction — it asks whether *our* key already offers
        this exact version — so a restart, a re-announce or a second pass do
        nothing. Returns the version published, or None."""
        if not self._release_auto_publish:
            return None
        version = _running_version()
        if self._we_published(version):
            return None
        last = self._auto_published
        now = time.monotonic()
        if last is not None and last[0] == version and now - last[1] < _AUTO_PUBLISH_RETRY:
            return None
        self._auto_published = (version, now)
        try:
            await self.publish_release()
        except Exception:
            self._activity.note(
                "warn", "could not publish this node's code as " + version)
            return None      # a tree we cannot publish is not a reason to stop
        self._activity.note("release", "published this node's code as " + version)
        return version

    async def _release_pass(self) -> str | None:
        """One pass: install at most one release, and never the same failing
        one twice. Returns the version installed, or None.

        An install that succeeds ends in a restart, because a tree that is
        written and never started is an update that did not happen. What keeps
        that from becoming a loop is the journal: an attempt is written down
        before the node leaves, and a release that has been installed
        :data:`MAX_AUTO_ATTEMPTS` times without ever becoming the running
        version is abandoned instead of tried again.

        **The newest first.** Several releases may be installable at once — a
        node back after a week away has heard of every one published since —
        and installing them oldest first is one restart per version to arrive
        where the newest would have taken it in one.

        **A failure is tried again, later and later.** It used to be tried once
        per process: a holder unreachable for the minute the download ran, or a
        link being rebuilt underneath it, and the update the operator asked for
        sat uninstalled until somebody restarted the node by hand. The release
        bytes are kept once they arrive, so a retry after a failure past the
        download costs no network at all."""
        from . import updater
        if updater.pending_version():
            return None     # one at a time: the last one has to prove itself
        candidates = []
        for listed in self._releases.list():
            entry = self._releases.get(listed["key"])
            if entry is None:
                continue
            state, _action = self._release_state(entry)
            if state != "available":
                continue
            allowed, _why = self.may_auto_install(entry)
            if allowed:
                candidates.append(entry)
        candidates.sort(key=functools.cmp_to_key(_newest_release_first))
        for entry in candidates:
            release_id = entry["release_id"]
            if not self._may_try(release_id):
                continue        # waiting out its back-off, or done with
            if self._auto_journal.exhausted(release_id.hex(), entry["version"]):
                # Installed before, and this node is still not running it.
                # Trying again would only cost another restart. Said once, and
                # in the log the operator already reads: an automatic update
                # that has quietly given up looks exactly like one that never
                # started.
                self._note_tried(release_id, 0, float("inf"))
                self._note_release(
                    entry["version"], "abandoned",
                    f"installed {MAX_AUTO_ATTEMPTS} times and never became the "
                    f"running version — install it by hand to try again")
                continue
            return entry["version"] if await self._install_unattended(entry) else None
        return None

    def _may_try(self, release_id: bytes) -> bool:
        """Is this release past its back-off, and not done with?"""
        tried = self._release_tried.get(release_id)
        return tried is None or time.monotonic() >= tried[1]

    async def _install_unattended(self, entry: dict) -> bool:
        """One unattended install, with its outcome written down either way.

        A failure is tried again after a back-off that doubles each time; a
        success is not tried again in this process — either it restarts onto
        the new tree, or there is nothing to restart it and the operator has
        been told so, and installing the same tree every pass would not help."""
        release_id = entry["release_id"]
        tried = self._release_tried.get(release_id)
        try:
            await self.install_release_entry(entry, unattended=True)
        except Exception as exc:
            failures = (tried[0] if tried is not None else 0) + 1
            wait = min(_RELEASE_RETRY_MAX,
                       _RELEASE_RETRY_MIN * 2 ** min(failures - 1, 16))
            self._note_tried(release_id, failures, time.monotonic() + wait)
            self._note_release(entry["version"], "failed",
                               f"{exc} — trying again in {max(1, int(wait // 60))} min")
            return False
        self._note_tried(release_id, 0, float("inf"))
        return True

    def _note_tried(self, release_id: bytes, failures: int, until: float) -> None:
        self._release_tried[release_id] = (failures, until)
        self._release_tried.move_to_end(release_id)
        while len(self._release_tried) > _RELEASE_TRIED_MAX:
            self._release_tried.popitem(last=False)

    def note_rollback(self, note: dict) -> None:
        """An update undid itself before this process started — say so.

        The boot guard (`src/boot_guard.py`) runs before there is a node to
        tell, so it leaves a note and the launcher hands it here once. Said in
        the release log and on the board, because an update that quietly put
        the old version back looks exactly like one that never arrived; and the
        version is given up on, because it has just used its chances in one
        go."""
        version = str(note.get("version") or "?")[:64]
        if note.get("restored"):
            detail = (f"{note.get('reason') or 'it did not stay up'} — back on "
                      f"{note.get('previous') or _running_version()}")
            if note.get("interrupted"):
                # Cut short, not found bad: it may be tried again, not for ever.
                self._auto_journal.interrupted(version)
            else:
                self._auto_journal.abandon(version)
            self._note_release(version, "rolled back", detail)
            self.alert(f"update:rollback:{version}",
                       f"the update to {version} was rolled back",
                       level=alerts.ERROR, source="updates", detail=detail)
        else:
            detail = (f"{note.get('reason') or 'it did not stay up'} — "
                      f"{note.get('detail') or 'nothing to go back to'}")
            self._note_release(version, "not rolled back", detail)
            self.alert(f"update:rollback:{version}",
                       f"the update to {version} is failing and could not be "
                       "undone", level=alerts.ERROR, source="updates",
                       detail=detail)

    def note_trial_passed(self) -> None:
        """The tree an update put in place has stayed up: it is the tree now."""
        self._note_release(_running_version(), "confirmed",
                           "stayed up after the update")
        self._auto_journal.settle(_running_version())
        self._wake_release_pass()       # whatever waited for this may go on

    def linked(self) -> bool:
        """Is this node on the mesh: at least one authenticated link?"""
        return bool(self._authenticated_peers())

    def leave_for_the_previous_version(self) -> None:
        """The guard gave up on the tree in place: restart, and the start puts
        the previous one back (`src/boot_guard.py`)."""
        self._restart_after_install("the previous version")

    def set_restart_hook(self, hook) -> None:
        """Who can make this process leave so something starts it again.

        A process cannot restart itself; only whatever supervises it can. The
        console owns that route (it stops the node properly, then exits, and
        the service manager brings it back), and an automatic install is
        pointless without it — the new tree would sit on disk while the old
        code kept running. ``hook()`` returns whether a restart was actually
        scheduled; ``None`` unhooks."""
        self._restart_hook = hook

    def _restart_after_install(self, version: str) -> None:
        """Leave, so we come back on the code just installed.

        Nothing here decides whether that is safe: the hook refuses when no
        service manager would bring the node back, and says so, because exiting
        with nothing to catch us is worse than running yesterday's code."""
        hook = self._restart_hook
        if hook is None:
            self._note_release(version, "installed",
                               "restart this node to run it")
            return
        try:
            scheduled = hook()
        except Exception as exc:              # noqa: BLE001 — never crash the loop
            self._note_release(version, "installed",
                               f"restart failed ({type(exc).__name__})")
            return
        self._note_release(
            version, "installed",
            "restarting onto it" if scheduled
            else "restart this node to run it (no service manager)")

    # -- pseudos (the changeable name beside the unchangeable id) ---------
    #
    # Two planes, one book. Gossip (PSEUDO_ANNOUNCE) spreads a node's signed
    # claim to everyone it can reach, which is what makes a *partial* search
    # possible at all: you cannot hash half a name into a DHT key, but you can
    # rank the names you already hold. The keyed directory (DIR_*) covers the
    # rest — an exact pseudo whose owner sits beyond our gossip horizon.
    #
    # Claims are self-authenticating (see :mod:`src.pseudo_dir`), so accepting
    # them from strangers and re-serving them is safe; and a peer that sends one
    # we cannot verify, or a name in a form the protocol forbids, is not making
    # a mistake we should absorb — it is counted and eventually cut.

    @property
    def pseudo(self) -> str:
        """This node's own pseudo, or "" if it has none."""
        return self._pseudo

    def _restore_pseudos(self, claims) -> None:
        """Refill the book from disk, re-verifying every claim on the way in.

        A claim off our own disk gets exactly the gate a claim off the network
        gets — the file is not a trusted input, and the signature is the only
        thing that makes a name mean anything. Our own claim, if it is in there,
        also restores what this node is *called*: the name was published under a
        signature we made, and re-adopting it is how a restart stops being a
        rename to nothing on every screen that had learned it."""
        for raw in claims:
            claim = _dir_parse_claim(raw, self._identity.verify)
            if claim is None:
                continue
            self._pseudo_book.offer(claim, bytes(raw))
            if claim["node_id"] == self._id.raw:
                self._pseudo, self._pseudo_claim = claim["pseudo"], bytes(raw)

    def _persist_pseudos(self) -> None:
        """Mark the name cache dirty; the state writer does the writing."""
        if self._pseudo_store is None:
            return
        self._pseudo_dirty = True
        self._wake_state_writer()

    def _write_pseudos_now(self, taken: list | None = None) -> None:
        if self._pseudo_store is None:
            return
        taken = self._pseudos_taken() if taken is None else taken
        with self._disk_lock:
            try:
                self._pseudo_store.save(taken)
            except Exception as exc:
                self._pseudo_dirty = self._write_failed = True
                faults.note("writing the names this node learned", exc)

    def set_pseudo(self, pseudo: str) -> str:
        """Adopt ``pseudo`` as this node's name and sign a fresh claim for it.

        Returns the canonical form actually adopted; raises
        :class:`~src.pseudo.PseudoError` if it cannot be one. An empty string
        drops the pseudo — the node keeps its id and simply stops offering a
        name. The new claim is announced to the mesh if the node is running."""
        if isinstance(pseudo, str) and not pseudo.strip():
            # Local only. A claim says "this node is called X"; there is no
            # signed way to say "called nothing", so peers keep the last name
            # they were told until they forget it. Renaming propagates, clearing
            # does not — see Docs/Pseudos/guide.
            self._pseudo, self._pseudo_claim = "", None
            self._pseudo_book.forget(self._id.raw)
            self._persist_pseudos()
            return ""
        wanted = _pseudo_canonical(pseudo)
        # Strictly forward, even when two renames land in the same second:
        # peers keep the newest claim per node and drop the rest, so a
        # timestamp that failed to move would leave them on the old name.
        previous = self._pseudo_book.ts_of(self._id.raw)
        ts = int(time.time())
        if previous is not None and ts <= previous:
            ts = previous + 1
        claim = _dir_build_claim(wanted, self._identity.dsa_public_key,
                                 self._identity.sign, ts)
        parsed = _dir_parse_claim(claim, self._identity.verify)
        if parsed is None:                       # never seen; a signed claim we
            raise PseudoDirError("could not verify our own claim")   # cannot read
        self._pseudo, self._pseudo_claim = wanted, claim
        self._pseudo_book.offer(parsed, claim)
        self._persist_pseudos()
        self._note_change("names")
        self._announce_own_pseudo()
        return wanted

    def _announce_own_pseudo(self) -> None:
        """Gossip our claim, if there is one and a loop to do it on."""
        if self._pseudo_claim is None or not self._running:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._spawn_bounded(self._gossip_pseudo(self._pseudo_claim))
        # …and file it in the directory, which is the half that makes a node
        # findable by name from somebody who has never met it.
        self._wake_directory_publish()

    def pseudo_of(self, node_id) -> str:
        """What a node is called, or "" when we have never seen a claim for it.
        Display only — never a substitute for the id."""
        raw = node_id.raw if isinstance(node_id, NodeID) else node_id
        if isinstance(raw, str):
            try:
                raw = bytes.fromhex(raw)
            except ValueError:
                return ""
        if not isinstance(raw, (bytes, bytearray)):
            return ""
        return self._pseudo_book.pseudo_of(bytes(raw)) or ""

    def _pseudo_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._pseudo_rate, peer,
                                    _PSEUDO_RATE_WINDOW, _PSEUDO_RATE_MAX,
                                    plane="pseudo")

    def _revoke_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._revoke_rate, peer,
                                    _REVOKE_RATE_WINDOW, _REVOKE_RATE_MAX,
                                    plane="revoke")

    def _charge_author(self, peer: '_Peer', packet: Packet) -> None:
        """Charge a bad record to the link it came down, when that link's owner
        answers for it.

        It does for a plane it re-sends in its own name: an honest node verifies
        before passing one on. It does not for a routed packet, which a relay
        carries without reading and whose sender is only claimed — nine of
        those from a third party had an honest relay cut off."""
        if packet.type in _DIRECT_TYPES:
            self._charge_abuse(peer)

    def _absorb_claim(self, peer: '_Peer', packet: Packet):
        """Verify a claim that arrived from ``peer`` and file it.

        Returns the claim if our view changed (so gossip should continue), None
        otherwise. One that does not verify is charged by `_charge_author`."""
        raw = packet.payload
        if not raw or len(raw) > _MAX_CLAIM:
            self._charge_author(peer, packet)
            return None
        claim = _dir_parse_claim(raw, self._identity.verify)
        if claim is None:
            self._charge_author(peer, packet)
            return None
        changed = self._pseudo_book.offer(claim, bytes(raw))
        self._note_equivocation("node", claim["node_id"],
                                self._pseudo_book.equivocated(claim["node_id"]))
        if not changed:
            return None
        self._persist_pseudos()   # a name learned once is a name kept
        self._note_change("names")
        return claim

    # -----------------------------------------------------------------------
    # Stop-relay: moving the drop to where the traffic enters
    # -----------------------------------------------------------------------

    def _refuse_routed(self, peer: '_Peer', packet: Packet) -> bool:
        """Drop a routed packet on its header alone. True when dropped.

        Two cases, and only these two. A packet **to us** from a node we no
        longer serve (suspect or worse, the line `_tarpit` draws for a direct
        link) — through a relay, since such a direct link is already
        tarpitted — is dropped, and the relay is asked to stop delivering it
        (`_ask_stop_relay`). A packet **through us** that a destination signed a
        stop-relay rule against is dropped, and the request goes back to
        whoever fed it (`_pass_stop_upstream`). What *we* think of a node never
        decides what we relay to somebody else: only its destination may."""
        src, dst = packet.src_id, packet.dst_id
        if dst == self._id.raw:
            if src == peer.authenticated_id.raw:
                return False
            if not self._reputation.is_suspect(NodeID(src)):
                return False
            self._ask_stop_relay(peer, src)
            return True
        if not self._stop_rules:
            return False
        rule = self._stop_rules.get((src, dst))
        if rule is None:
            return False
        if time.monotonic() >= rule["until"]:
            del self._stop_rules[(src, dst)]
            return False
        if src != peer.authenticated_id.raw:
            self._pass_stop_upstream(peer, rule)
        return True

    def _ask_stop_relay(self, peer: '_Peer', src: bytes) -> None:
        """Ask the link that delivered a refused node's packet to stop. Once
        per (node, link) per request lifetime; a link that announced the plane
        and is still delivering after `_STOP_RELAY_GRACE` is charged, once — a
        refusal we asked for and watched ourselves."""
        via = peer.authenticated_id
        if not self.peer_announces(peer, features.STOP_RELAY):
            return
        now = time.monotonic()
        key = (src, via.raw)
        asked = self._stops_asked.get(key)
        if asked is not None and now < asked["until"]:
            if now - asked["at"] > _STOP_RELAY_GRACE and not asked["charged"]:
                asked["charged"] = True
                self.report_abuse(via, _STOP_RELAY_REFUSAL_WEIGHT,
                                  "kept relaying a node it was asked to stop relaying")
            return
        try:
            record = stop_relay.build(NodeID(src), self._identity.dsa_public_key,
                                      self._identity.sign, ttl=_STOP_RELAY_TTL)
        except (ValueError, TypeError):
            return
        # Asked again before the relay's copy runs out, so a rule that is still
        # wanted never lapses between the two.
        self._stops_asked[key] = {"at": now, "until": now + _STOP_RELAY_TTL * 0.8,
                                  "charged": False}
        self._stops_asked.move_to_end(key)
        while len(self._stops_asked) > _STOP_RULES_MAX:
            self._stops_asked.popitem(last=False)
        self._spawn_bounded(self._send_stop_relay(peer, record))

    async def _send_stop_relay(self, peer: '_Peer', record: bytes) -> None:
        try:
            await peer.send(Packet.create(STOP_RELAY, self._id.raw,
                                          peer.authenticated_id.raw, record))
        except Exception:
            pass

    def _pass_stop_upstream(self, peer: '_Peer', rule: dict) -> None:
        """A link is still feeding us what a destination asked us not to
        relay: hand it the destination's own request, once, and charge it once
        if it goes on after `_STOP_RELAY_GRACE`."""
        via = peer.authenticated_id.raw
        now = time.monotonic()
        told = rule["told"].get(via)
        if told is None:
            if self.peer_announces(peer, features.STOP_RELAY) and len(rule["told"]) < 16:
                rule["told"][via] = now
                self._spawn_bounded(self._send_stop_relay(peer, rule["record"]))
            return
        if now - told > _STOP_RELAY_GRACE and via not in rule["charged"]:
            rule["charged"].add(via)
            self.report_abuse(peer.authenticated_id, _STOP_RELAY_REFUSAL_WEIGHT,
                              "kept relaying a node it was asked to stop relaying")

    async def _handle_stop_relay(self, peer: '_Peer', packet: Packet) -> None:
        """A destination's signed "stop relaying that node to me", from the
        link it reached us on.

        Honoured only for the destination that signed it, whoever handed it
        over — which is why a relay can pass it on and why nobody can use it
        against a third party. Bounded per link, per destination and in all;
        a full table forgets the oldest rule rather than refusing a new one,
        since a refusal would get an honest relay charged by the requester."""
        if not self._gossip_allowed(self._stop_rate, peer, _STOP_RELAY_RATE_WINDOW,
                                    _STOP_RELAY_RATE_MAX, plane="stop-relay"):
            return
        raw = packet.payload
        if not raw or len(raw) > _STOP_RELAY_MAX:
            return
        parsed = stop_relay.parse(raw, self._identity.verify)
        if parsed is None:
            return          # forged, or expired on the way — nothing to honour
        requester, blocked = parsed["requester"], parsed["blocked"]
        if requester == self._id:
            return          # about our own inbox, which `_refuse_routed` keeps
        key = (blocked.raw, requester.raw)
        until = time.monotonic() + max(0.0, parsed["expires_at"] - time.time())
        now = time.monotonic()
        for stale in [k for k, r in self._stop_rules.items() if r["until"] <= now]:
            del self._stop_rules[stale]
        rule = self._stop_rules.get(key)
        if rule is None:
            if sum(1 for _, dst in self._stop_rules
                   if dst == requester.raw) >= _STOP_RULES_PER_DST:
                return
            while len(self._stop_rules) >= _STOP_RULES_MAX:
                self._stop_rules.popitem(last=False)
            self._stop_rules[key] = {"until": until, "record": raw, "told": {},
                                     "charged": set()}
        elif until > rule["until"]:
            # A renewal: the links we passed the old one to get the new one the
            # next time they feed us, so their copy does not lapse either.
            rule["until"], rule["record"] = until, raw
            rule["told"].clear()

    def _spawn_bounded(self, coro) -> None:
        """Run a coroutine detached from the caller.

        Two things a bare ``create_task`` does not give: a reference, without
        which the loop may collect the task mid-flight, and a ceiling, without
        which fire-and-forget work piles up under pressure exactly when the node
        can least afford it."""
        if len(self._detached) - len(self._closing) >= _MAX_DETACHED:
            coro.close()
            return
        self._detach(coro)

    def _spawn_closing(self, coro) -> None:
        """Run the closing of a link detached from the caller, always.

        A link taken out of `_peers` whose close was refused is a ghost: nothing
        here reads or ends it, and the far end goes on believing in it. See
        `_LINK_CLOSE_TIMEOUT` for what bounds this instead."""
        async def _bounded() -> None:
            try:
                await asyncio.wait_for(coro, _LINK_CLOSE_TIMEOUT)
            except asyncio.TimeoutError:
                pass
        task = self._detach(_bounded(), coro)
        if task is not None:
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    def _detach(self, coro, inner=None) -> asyncio.Task | None:
        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()       # no running loop (teardown) — nothing to run on
            if inner is not None:
                inner.close()
            return None
        self._detached.add(task)
        task.add_done_callback(self._detached.discard)
        return task

    def _charge_identity_abuse(self, peer: '_Peer') -> None:
        """Charge a protocol violation against the *node*, not the link.

        The half of `_charge_abuse` that outlives the socket, on its own,
        because the receive loop already keeps the link's half and must not
        keep it twice."""
        if peer.authenticated_id is not None:
            # Tested before the line is built, and only here: this runs once
            # per violation, which under a flood is as often as an attacker
            # likes. `record` would drop it anyway, but the hex conversion
            # would already have been paid for.
            if self.logs.enabled:
                self.log("protocol violation charged to a peer", source="peers",
                         level=logbook.WARN, topic="abuse",
                         node=peer.authenticated_id.raw.hex()[:16])
            self.report_abuse(peer.authenticated_id, 1.0,
                              "protocol violations",
                              kind=accusation.KIND_MALFORMED)

    def _charge_abuse(self, peer: '_Peer') -> None:
        """Count a protocol violation, against the link and against the node.

        Two counters, because they answer different questions. The link's is
        what cuts *this connection* when it turns to noise, and it is all we
        have for a peer that has not authenticated. The node's outlives the
        socket: a peer that reconnects to shed an exhausted count is exactly the
        behaviour the per-link counter cannot see, and one node holding four
        links used to get four separate allowances.

        Never inline: we are inside that peer's own receive task, which must not
        be cancelled from here (see :meth:`_reap_peer`)."""
        self._charge_identity_abuse(peer)
        if not peer.note_abuse():
            return
        if peer.authenticated_id is not None:
            self._tarpit(peer)          # silent: see `_Peer._muted_instead`
        else:
            self._spawn_closing(self._reap_peer(
                peer, "cut: too many protocol violations on this link"))

    async def _handle_pseudo_announce(self, peer: '_Peer', packet: Packet) -> None:
        if not self._pseudo_allowed(peer):
            return
        # Re-gossip only when our view actually changed, so the epidemic dies
        # out instead of circulating forever (same shape as the catalog).
        if self._absorb_claim(peer, packet) is not None:
            self._spawn_bounded(self._gossip_pseudo(packet.payload, exclude=peer))

    def _gossip_targets(self, exclude: '_Peer | None', fanout: int,
                        feature: str | None = None) -> list['_Peer']:
        """Which peers an epidemic goes to next — a bounded sample, not all.

        Sending to every peer turns one accepted claim into (peers − 1)
        transmissions, and a claim is ~5.3 kB. The terminating rule ("only
        re-gossip when our view changed") stops it circulating for ever, but it
        does not stop the *width*: an adversary mints identities offline, so
        every one of its claims is genuinely new. A bounded fan-out keeps the
        epidemic reaching everyone — that is what an epidemic does — while
        costing a fixed amount per hop."""
        # Which predicate decides is the feature's own business: a plane older
        # than the negotiation reads silence as yes (`peer_speaks`), one added
        # since reads it as "never heard of it" (`peer_announces`). Asking the
        # wrong one either cuts off every peer from before the name or sends a
        # message the far side drops. See `features.SINCE_NEGOTIATION`.
        speaks = (self.peer_announces if feature in features.SINCE_NEGOTIATION
                  else self.peer_speaks)
        live = [p for p in self._peers
                if p is not exclude and p.authenticated_id is not None
                and p.session is not None
                and (feature is None or speaks(p, feature))]
        if len(live) <= fanout:
            return live
        return random.sample(live, fanout)

    async def _gossip_pseudo(self, raw: bytes,
                             exclude: '_Peer | None' = None) -> None:
        # Re-stamp src_id to us at each hop so the next node's direct-type gate
        # (src_id must equal the immediate sender) accepts it.
        pkt = Packet.create(PSEUDO_ANNOUNCE, self._id.raw, _BROADCAST_ID, raw)
        for p in self._gossip_targets(exclude, _GOSSIP_FANOUT, features.PSEUDO):
            try:
                await p.send(pkt)
            except Exception:
                pass

    async def _sync_pseudos_to(self, peer: '_Peer') -> None:
        """Catch a freshly authenticated peer up on the names we know.

        Ours first — it is the one thing this peer certainly wants — then the
        most recently learned, bounded: the book holds far more than belongs in
        a burst at connection time, and the rest arrives by gossip anyway."""
        claims = self._pseudo_book.recent(_PSEUDO_SYNC_MAX)
        if self._pseudo_claim is not None:
            claims = [self._pseudo_claim] + [c for c in claims
                                             if c != self._pseudo_claim]
        for raw in claims:
            if peer.authenticated_id is None or peer.session is None:
                return
            try:
                await peer.send(Packet.create(PSEUDO_ANNOUNCE, self._id.raw,
                                              _BROADCAST_ID, raw))
            except Exception:
                return

    def _schedule_pseudo_sync(self, peer: '_Peer') -> None:
        # A link is what a directory publish needs, so a peer coming up is the
        # moment to file — a node that started alone had nobody to file with.
        self._wake_directory_publish()
        if not len(self._pseudo_book):
            return
        if not self.peer_speaks(peer, features.PSEUDO):
            return
        try:
            self._spawn_bounded(self._sync_pseudos_to(peer))
        except RuntimeError:
            pass  # no running loop (e.g. teardown) — nothing to sync

    def _dir_allowed(self, peer: '_Peer') -> bool:
        now = time.monotonic()
        for k in [k for k, (_, ws) in self._dir_rate.items()
                  if now - ws > _DIR_RATE_WINDOW]:
            del self._dir_rate[k]
        while len(self._dir_rate) > _MAX_PEERS:
            self._dir_rate.popitem(last=False)
        key = self._rate_key(peer)
        cnt, ws = self._dir_rate.get(key, (0, now))
        if now - ws > _DIR_RATE_WINDOW:
            cnt, ws = 0, now
        if cnt >= _DIR_RATE_MAX:
            self._dir_rate[key] = (cnt, ws)
            return False
        self._dir_rate[key] = (cnt + 1, ws)
        return True

    async def _handle_dir_store(self, peer: '_Peer', packet: Packet) -> None:
        if not self._dir_allowed(peer):
            return
        # Same gate as the gossip plane: only a self-consistent, canonically
        # named claim is stored, and a bad one is charged to its sender.
        self._absorb_claim(peer, packet)

    async def _handle_dir_find(self, peer: '_Peer', packet: Packet) -> None:
        if len(packet.payload) != 20 + _QID_LEN:
            return
        # Same valve as FIND_NODE / FIND_VALUE, and for the same reason: 28
        # bytes of question buy up to `_FOUND_BUDGET` of signed claims, routed
        # to a src_id nothing has verified. `_dir_allowed` covered DIR_STORE
        # only, so this plane had no ceiling at all.
        if not self._query_allowed(peer):
            return
        key = packet.payload[:20]
        query_id = packet.payload[20:]
        body = query_id + _dir_encode(self._pseudo_book.get(key))
        # routes back to the querier — never inline, we are in a receive loop
        await self._route_outbound(
            Packet.create(DIR_FOUND, self._id.raw, packet.src_id, body),
            blocking=False)

    async def _handle_dir_found(self, peer: '_Peer', packet: Packet) -> None:
        if len(packet.payload) < _QID_LEN:
            return
        query_id = packet.payload[:_QID_LEN]
        future = self._pending_dir.pop(query_id, None)
        if future is not None and not future.done():
            future.set_result(packet.payload[_QID_LEN:])

    async def _dir_store_at(self, node_id: NodeID, claim: bytes) -> None:
        # Addressed to node_id and routed (direct if adjacent, multi-hop if not).
        try:
            await self._route_outbound(
                Packet.create(DIR_STORE, self._id.raw, node_id.raw, claim))
        except Exception:
            pass

    async def _dir_find_at(self, node_id: NodeID, key: bytes) -> bytes | None:
        query_id = os.urandom(_QID_LEN)
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_dir[query_id] = future
        try:
            await self._route_outbound(
                Packet.create(DIR_FIND, self._id.raw, node_id.raw, key + query_id))
            return await asyncio.wait_for(asyncio.shield(future), _DHT_QUERY_TIMEOUT)
        except Exception:
            self._forget_route_hint(node_id)   # unanswered — re-pick next time
            return None
        finally:
            self._pending_dir.pop(query_id, None)
            if not future.done():
                future.cancel()

    def _direct_peer_ids(self) -> list[NodeID]:
        """Node ids of our directly-connected authenticated peers. The directory
        (like the DHT) can only exchange FIND/STORE with peers we have a live link
        to, so in a hub/NAT topology these — not the abstract K-closest — are who
        actually holds and answers. Including them makes lookup work when the
        closest-to-key nodes aren't directly reachable."""
        out, seen = [], set()
        for p in self._peers:
            nid = p.authenticated_id
            if nid is not None and p.session is not None and nid.raw not in seen:
                seen.add(nid.raw)
                out.append(nid)
        return out

    async def _dir_targets(self, key: bytes,
                           rounds: int = _DIR_LOOKUP_ROUNDS) -> list[NodeID]:
        """Union of the K nodes closest to ``key`` and our direct peers — bounded,
        deduplicated, self excluded.

        ``rounds`` bounds the Kademlia lookup. The default is far below
        ``kad_lookup``'s own ceiling on purpose: a directory question is asked
        while somebody watches a search field, and ten rounds of five seconds is
        a lookup nobody is still waiting for."""
        targets, seen = [], set()
        closest = await self.kad_lookup(NodeID(key), max_rounds=rounds)
        for nid in closest[:_DIR_K] + self._direct_peer_ids():
            if nid != self._id and nid.raw not in seen:
                seen.add(nid.raw)
                targets.append(nid)
        return targets

    async def _dir_publish_targets(self, keys: list[bytes]) -> list[NodeID]:
        """Who to file a claim with, across every key it is filed under.

        Deduplicated and capped: a name has up to ``MAX_INDEX_TERMS`` keys, and
        one STORE per key per K nodes would turn a rename into a burst. A node
        that receives the claim indexes it under *all* of its keys anyway — it
        re-derives them — so reaching a node once is reaching it for every
        term."""
        targets, seen = [], set()
        for key in keys:
            for nid in await self._dir_targets(key):
                if nid.raw in seen:
                    continue
                seen.add(nid.raw)
                targets.append(nid)
                if len(targets) >= _DIR_PUBLISH_MAX:
                    return targets
        return targets

    async def publish_pseudo(self) -> str:
        """Replicate our claim into the keyed directory and gossip it.

        Gossip alone reaches everyone we can talk to; the directory copy is what
        makes us findable **by name** from a node that has never heard of us —
        and, since a claim is filed under its prefixes too, findable by a
        partial one. Returns the exact directory key, or "" when this node has
        no pseudo."""
        if self._pseudo_claim is None:
            return ""
        claim = self._pseudo_claim
        keys = _dir_keys(self._pseudo)
        await self._gossip_pseudo(claim)
        await asyncio.gather(
            *(self._dir_store_at(nid, claim)
              for nid in await self._dir_publish_targets(keys)),
            return_exceptions=True,
        )
        return (keys[0] if keys else _dir_key(self._pseudo)).hex()

    def _ensure_directory_publish(self) -> None:
        if self._directory_task is None or self._directory_task.done():
            self._directory_task = asyncio.create_task(self._directory_loop())

    async def _stop_directory_publish(self) -> None:
        task = self._directory_task
        self._directory_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _directory_loop(self) -> None:
        """Keep what this node publishes filed in the keyed directory.

        Gossip is what spreads a claim to the nodes we can reach; the directory
        is what makes it findable from a node that has never heard of us, and
        the directory needs *filing*. Nothing did it: ``publish_pseudo`` existed
        and only the test suite ever called it, so "ask the network" asked
        nodes that had been told nothing — a search that could only ever answer
        from gossip, which is exactly the complaint.

        Filed again on a slow cadence rather than once, because the answer
        changes underneath us: the K nodes closest to a key move as the mesh
        does, a holder restarts, and a node that published before it had a
        single peer published to nobody.

        Never raises: this loop dying would silently take the directory with
        it."""
        job = self._activity.register(
            "directory",
            "files this node's name and packages in the keyed directory so"
            " other nodes can look them up by name",
            "a name or a package changes, and a slow sweep")
        delay = _DIR_FIRST_PUBLISH
        while self._running:
            try:
                await asyncio.wait_for(self._directory_wake.wait(), delay)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
            self._directory_wake.clear()
            job.ran()
            if not self._authenticated_peers():
                # Nobody to file with. Keep the short delay rather than sliding
                # to the slow one: a node that started before its first link
                # would otherwise be unfindable for the whole sweep.
                delay = _DIR_FIRST_PUBLISH
                continue
            delay = _DIR_REPUBLISH
            try:
                await self.publish_pseudo()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                await self._publish_package_records()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    def _wake_directory_publish(self) -> None:
        """Something we publish just changed — do not wait out the sweep."""
        try:
            self._directory_wake.set()
        except Exception:                     # noqa: BLE001 — never crash a caller
            pass

    async def lookup_pseudo(self, pseudo: str) -> list[dict]:
        """Every node filed under ``pseudo``, network-wide, whole or partial.

        Pseudos are not unique, so this returns a list; the node id in each row
        is the real identity. Queries the nodes closest to the key and our
        direct peers **in parallel**, so one slow or unreachable peer cannot
        stall the whole lookup — and the whole round is bounded, so a caller
        gets a partial answer instead of a timeout."""
        key = _dir_key(pseudo)
        found: dict[str, dict] = {}

        def absorb(raw: bytes) -> None:
            claim = _dir_parse_claim(raw, self._identity.verify)
            # Filed under any of the claim's own keys, not only its exact one:
            # that is what a prefix lookup answers with. The keys are derived
            # from the pseudo inside the signed claim, so this still refuses
            # anything filed under a name its author never claimed.
            if claim is None or key not in claim["keys"]:
                return
            if self._pseudo_book.offer(claim, raw):  # cache → this node re-serves it
                self._persist_pseudos()
            found[claim["node_id"].hex()] = {"id": claim["node_id"].hex(),
                                             "pseudo": claim["pseudo"],
                                             "ts": claim["ts"], "match": 0}

        for raw in self._pseudo_book.get(key):
            absorb(raw)
        try:
            async with asyncio.timeout(_DIR_LOOKUP_BUDGET):
                targets = await self._dir_targets(key)
                blobs = await asyncio.gather(
                    *(self._dir_find_at(nid, key) for nid in targets),
                    return_exceptions=True,
                )
        except (asyncio.TimeoutError, TimeoutError):
            return list(found.values())   # what we have beats nothing at all
        for blob in blobs:
            if isinstance(blob, (bytes, bytearray)):
                for raw in _dir_decode(blob):
                    absorb(raw)
        return list(found.values())

    def find_pseudo(self, query: str, limit: int = 20) -> list[dict]:
        """Nodes whose pseudo matches ``query``, whole or partial, best first.

        Answered entirely from what this node already holds, so it costs nothing
        and returns instantly — which is what lets a console field search as
        somebody types."""
        return self._pseudo_book.search(query, min(int(limit), _PSEUDO_SEARCH_MAX))

    async def search_pseudo(self, query: str, limit: int = 20) -> list[dict]:
        """:meth:`find_pseudo`, widened by one directory lookup.

        The local book only knows names that reached us by gossip. Asking the
        directory for the query *as typed* is what finds somebody whose node we
        have never met — whole name or prefix, because that is how claims are
        filed. It costs one bounded round of parallel queries, so it stays a
        deliberate act rather than something a keystroke triggers."""
        limit = min(int(limit), _PSEUDO_SEARCH_MAX)
        try:
            await self.lookup_pseudo(query)
        except Exception:
            pass          # the local answer is still worth returning
        return self.find_pseudo(query, limit)

    # -- handing a publisher key to somebody else -------------------------
    #
    # Three messages, and the middle one is the design: there is no long-term
    # encryption key to seal a secret to, so the recipient makes one — and only
    # after a human accepted. Consent is structural rather than checked. See
    # :mod:`src.key_share` for the formats and for what each signature is for.
    #
    # Every table here is bounded and short-lived. The outgoing one is the
    # expensive one: it holds an unlocked secret until the offer is answered,
    # which is unavoidable (you cannot send what you have not unlocked) and is
    # why the window is minutes rather than open-ended.

    def _key_share_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._key_share_rate, peer,
                                    _KEY_SHARE_WINDOW, _KEY_SHARE_MAX,
                                    plane="key_share")

    def _sweep_key_shares(self) -> None:
        """Forget what has run out of time, in all three directions.

        On every touch rather than on a timer: these tables are read by a
        handler or by an operator, and a sweep that only runs on a schedule
        would leave an unlocked secret in memory between ticks."""
        now = time.monotonic()
        for table in (self._key_offers_in, self._key_offers_out,
                      self._key_accepts):
            for offer_id in [k for k, row in table.items()
                             if now >= row["deadline"]]:
                table.pop(offer_id, None)

    def _remember_key_share(self, table: 'OrderedDict', offer_id: bytes,
                            row: dict) -> None:
        row["deadline"] = time.monotonic() + _key_share.OFFER_TTL
        table[offer_id] = row
        while len(table) > _MAX_KEY_OFFERS:
            table.popitem(last=False)

    async def _handle_key_offer(self, peer: '_Peer', packet: Packet) -> None:
        if not self._key_share_allowed(peer):
            return
        self._sweep_key_shares()
        # `src_id` is not authenticated on a routed packet — but it is inside
        # the offer's signature, made by the key being offered. So an offer that
        # verifies has told us who to answer, and one whose src_id a relay
        # rewrote simply fails to verify and is dropped.
        offer = _key_share.parse_offer(packet.payload, packet.src_id,
                                       self._id.raw, self._identity.verify)
        if offer is None:
            self._charge_author(peer, packet)
            return
        if offer["offer_id"] in self._key_offers_in:
            return                    # already waiting for a human
        self._remember_key_share(self._key_offers_in, offer["offer_id"], {
            "from_id": bytes(packet.src_id),
            "publisher": offer["publisher"],
            "label": offer["label"],
            "at": int(time.time()),
        })
        self._note_change("packages")
        self._activity.note(
            "warn", "a node offers this one its publisher key "
                    + _key_id(offer["publisher"]).hex()[:12]
                    + " — accept it in Settings, Updates")

    async def _handle_key_accept(self, peer: '_Peer', packet: Packet) -> None:
        if not self._key_share_allowed(peer):
            return
        self._sweep_key_shares()
        offer_id = _key_share.accept_offer_id(packet.payload)
        if offer_id is None:
            self._charge_author(peer, packet)
            return
        pending = self._key_offers_out.get(offer_id)
        if pending is None:
            return       # an answer to a question we did not ask; say nothing
        accept = _key_share.parse_accept(
            packet.payload, pending["to_id"], self._id.raw,
            self._identity.verify,
            lambda public: NodeID.from_public_key(public).raw)
        if accept is None:
            self._charge_author(peer, packet)
            return
        try:
            grant = _key_share.seal_grant(
                offer_id, self._id.raw, pending["to_id"], pending["publisher"],
                pending["secret"], accept["kem_public"],
                self._identity.kem_encapsulate)
        except Exception:
            return
        # The secret goes as soon as the grant is built, whether or not it
        # arrives: this table is the only thing holding it, and a delivery that
        # failed is a re-offer rather than a reason to keep a key unlocked.
        self._key_offers_out.pop(offer_id, None)
        await self._route_outbound(
            Packet.create(KEY_GRANT, self._id.raw, pending["to_id"], grant),
            blocking=False)
        self._note_change("packages")
        self._activity.note(
            "release", "handed publisher key "
                       + _key_id(pending["publisher"]).hex()[:12] + " to "
                       + pending["to_id"].hex()[:12])

    async def _handle_key_grant(self, peer: '_Peer', packet: Packet) -> None:
        if not self._key_share_allowed(peer):
            return
        self._sweep_key_shares()
        offer_id = _key_share.grant_offer_id(packet.payload)
        if offer_id is None:
            self._charge_author(peer, packet)
            return
        pending = self._key_accepts.get(offer_id)
        if pending is None:
            return       # nothing we are waiting for; not worth an accusation
        secret = _key_share.open_grant(
            packet.payload, pending["from_id"], self._id.raw,
            pending["publisher"], pending["kem_secret"],
            self._identity.kem_decapsulate)
        if secret is None:
            self._charge_author(peer, packet)
            return
        self._key_accepts.pop(offer_id, None)
        try:
            # The pair is checked against itself before anything is written: a
            # secret that does not produce the public half we were offered is
            # not that key, however well it was sealed, and no signature would
            # have caught it.
            probe = CryptoIdentity.from_pair(pending["publisher"], secret)
            probe.close()
            row = self._publisher_keys.put(
                pending["publisher"], secret, pending["passphrase"],
                label=pending["label"],
                received_from=pending["from_id"].hex())
        except Exception as exc:
            self._activity.note(
                "warn", "a publisher key arrived but could not be kept: "
                        + str(exc)[:80])
            return
        finally:
            pending["passphrase"] = ""
        self._note_change("packages")
        self._activity.note(
            "release", "accepted publisher key " + row["id"][:12] + " from "
                       + pending["from_id"].hex()[:12])

    # -- what an operator does ---------------------------------------------

    def create_publisher_key(self, passphrase: str, label: str = "") -> dict:
        """Make a publisher key and keep it, encrypted under ``passphrase``.

        A key generated here is **not** the node's identity, which is the whole
        point: the identity is unlocked for as long as the node runs because
        handshakes need it, and this one is unlocked for as long as it takes to
        sign a release. The secret exists in this process only for the moment it
        takes to write it down."""
        if not isinstance(passphrase, str) or not passphrase:
            raise PublisherKeyError("a passphrase is required")
        identity = CryptoIdentity()
        try:
            return self._publisher_keys.put(
                identity.dsa_public_key, identity._signer.export_secret_key(),
                passphrase, label=label)
        finally:
            identity.close()

    def import_publisher_key(self, path: str, passphrase: str,
                             label: str = "") -> dict:
        """Take a publisher key file this operator already has into the store.

        Without this a key made before there was a store is a file nothing can
        name — and naming it by id is what lets a release be signed with it, and
        what lets it be offered to somebody else."""
        public, secret = _publisher_key_load(path, passphrase)
        return self._publisher_keys.put(public, secret, passphrase, label=label)

    async def offer_publisher_key(self, node_id, key_path: str,
                                  passphrase: str, *, label: str = "") -> dict:
        """Offer a publisher key to one node. Returns the offer.

        The key is unlocked here — the offer is signed with it, which is what
        proves we hold it — and the secret is held until the offer is answered
        or expires. That window is the cost of sharing a key at all, and it is
        why an offer is made to one named node rather than announced."""
        target = node_id if isinstance(node_id, NodeID) else NodeID.from_hex(
            node_id if isinstance(node_id, str) else bytes(node_id).hex())
        if target == self._id:
            raise KeyShareError("that is this node")
        public, secret = _publisher_key_load(key_path, passphrase)
        offer_id = _key_share.new_offer_id()
        signer = CryptoIdentity.from_pair(public, secret)
        try:
            offer = _key_share.build_offer(
                offer_id, self._id.raw, target.raw, public, signer.sign,
                label=label)
        finally:
            signer.close()
        self._sweep_key_shares()
        self._remember_key_share(self._key_offers_out, offer_id, {
            "to_id": target.raw,
            "publisher": public,
            "secret": secret,
            "label": label,
            "at": int(time.time()),
        })
        await self._route_outbound(
            Packet.create(KEY_OFFER, self._id.raw, target.raw, offer))
        self._note_change("packages")
        return {"offer_id": offer_id.hex(), "to": target.raw.hex(),
                "key_id": _key_id(public).hex(), "label": label}

    async def accept_publisher_key(self, offer_id_hex: str,
                                   passphrase: str) -> dict:
        """Accept an offered key, to be kept under **our own** passphrase.

        This is what produces the key material the sender can seal to, so it is
        also the consent: refuse, and there is nothing for the secret to travel
        inside."""
        if not isinstance(passphrase, str) or not passphrase:
            raise KeyShareError("choose a passphrase to keep the key under")
        self._sweep_key_shares()
        try:
            offer_id = bytes.fromhex(offer_id_hex)
        except (ValueError, TypeError):
            raise KeyShareError("no such offer") from None
        offer = self._key_offers_in.pop(offer_id, None)
        if offer is None:
            raise KeyShareError("no such offer — it may have expired")
        kem_public, kem_secret = self._identity.generate_kem_keypair()
        accept = _key_share.build_accept(
            offer_id, self._id.raw, offer["from_id"], kem_public,
            self._identity.dsa_public_key, self._identity.sign)
        self._remember_key_share(self._key_accepts, offer_id, {
            "from_id": offer["from_id"],
            "publisher": offer["publisher"],
            "label": offer["label"],
            "kem_secret": kem_secret,
            "passphrase": passphrase,
        })
        await self._route_outbound(
            Packet.create(KEY_ACCEPT, self._id.raw, offer["from_id"], accept))
        self._note_change("packages")
        return {"offer_id": offer_id.hex(),
                "key_id": _key_id(offer["publisher"]).hex()}

    def refuse_publisher_key(self, offer_id_hex: str) -> bool:
        """Drop an offer. Nothing is sent: an answer would tell whoever asked
        that this node is here and listening, and a refusal owes them that no
        more than any other unanswered offer does. The sender's own copy
        expires."""
        try:
            offer_id = bytes.fromhex(offer_id_hex)
        except (ValueError, TypeError):
            return False
        dropped = self._key_offers_in.pop(offer_id, None) is not None
        if dropped:
            self._note_change("packages")
        return dropped

    def key_share_overview(self) -> dict:
        """The keys this node can sign with, and the offers in flight."""
        self._sweep_key_shares()
        now = time.monotonic()
        return {
            "keys": self._publisher_keys.list(),
            "incoming": [{
                "offer_id": offer_id.hex(),
                "from": row["from_id"].hex(),
                "key_id": _key_id(row["publisher"]).hex(),
                "label": row["label"],
                "expires_in": max(0, int(row["deadline"] - now)),
            } for offer_id, row in self._key_offers_in.items()],
            "outgoing": [{
                "offer_id": offer_id.hex(),
                "to": row["to_id"].hex(),
                "key_id": _key_id(row["publisher"]).hex(),
                "label": row["label"],
                "expires_in": max(0, int(row["deadline"] - now)),
            } for offer_id, row in self._key_offers_out.items()],
        }

    def publisher_key_path(self, key_id_hex: str) -> str | None:
        """Where a held key lives, so a publish can name it by id."""
        return self._publisher_keys.path_for(key_id_hex) \
            if self._publisher_keys.get(key_id_hex) else None

    def forget_publisher_key(self, key_id_hex: str) -> bool:
        forgotten = self._publisher_keys.forget(key_id_hex)
        if forgotten:
            self._note_change("packages")
        return forgotten

    # -- the package directory (who publishes what, findable by name) ------
    #
    # Two planes over one book, exactly like pseudos. Gossip (PKG_ANNOUNCE)
    # spreads a record to everyone we can reach; the keyed directory
    # (PKG_STORE / PKG_FIND / PKG_FOUND) covers the rest — a package whose
    # publisher sits beyond our gossip horizon, found by typing part of its
    # name, or by asking a node id what it offers.
    #
    # A record is signed by the key it names and carries nothing but a pointer:
    # what the bytes are is settled by hashes, and whether they may replace this
    # node's code is settled by the pins its operator holds. So a record from a
    # stranger is safe to accept, cache and re-serve, and worth no authority at
    # all. See :mod:`src.pkg_dir`.

    def _pkg_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._pkg_rate, peer,
                                    _PKG_RATE_WINDOW, _PKG_RATE_MAX,
                                    plane="pkg")

    def _absorb_package(self, peer: '_Peer', packet: Packet):
        """Verify a record that arrived from ``peer`` and file it.

        Returns the record if our view changed (so gossip should continue), None
        otherwise. One that does not verify is charged by `_charge_author`."""
        raw = packet.payload
        if not raw or len(raw) > _MAX_PKG_RECORD:
            self._charge_author(peer, packet)
            return None
        record = _pkg_parse(raw, self._identity.verify)
        if record is None:
            self._charge_author(peer, packet)
            return None
        changed = self._package_book.offer(record, bytes(raw))
        self._note_equivocation(
            "node", record["node_id"],
            self._package_book.equivocated(record["node_id"]))
        if not changed:
            return None
        self._note_change("packages")
        return record

    async def _handle_pkg_announce(self, peer: '_Peer', packet: Packet) -> None:
        if not self._pkg_allowed(peer):
            return
        # Re-gossip only when our view actually changed, so the epidemic dies
        # out instead of circulating for ever.
        if self._absorb_package(peer, packet) is not None:
            self._spawn_bounded(self._gossip_package(packet.payload, exclude=peer))

    async def _handle_pkg_store(self, peer: '_Peer', packet: Packet) -> None:
        if not self._pkg_allowed(peer):
            return
        self._absorb_package(peer, packet)

    async def _handle_pkg_find(self, peer: '_Peer', packet: Packet) -> None:
        if len(packet.payload) != 20 + _QID_LEN:
            return
        # The same valve as FIND_VALUE and DIR_FIND, for the same reason: 28
        # bytes of question buy up to a packet of signed records, routed to a
        # src_id nothing has verified.
        if not self._query_allowed(peer):
            return
        key = packet.payload[:20]
        query_id = packet.payload[20:]
        body = query_id + _pkg_encode(self._package_book.get(key))
        # routes back to the querier — never inline, we are in a receive loop
        await self._route_outbound(
            Packet.create(PKG_FOUND, self._id.raw, packet.src_id, body),
            blocking=False)

    async def _handle_pkg_found(self, peer: '_Peer', packet: Packet) -> None:
        if len(packet.payload) < _QID_LEN:
            return
        query_id = packet.payload[:_QID_LEN]
        future = self._pending_pkg.pop(query_id, None)
        if future is not None and not future.done():
            future.set_result(packet.payload[_QID_LEN:])

    async def _gossip_package(self, raw: bytes,
                              exclude: '_Peer | None' = None) -> None:
        # Re-stamp src_id to us at each hop so the next node's direct-type gate
        # (src_id must equal the immediate sender) accepts it.
        pkt = Packet.create(PKG_ANNOUNCE, self._id.raw, _BROADCAST_ID, raw)
        for p in self._gossip_targets(exclude, _GOSSIP_FANOUT, features.PACKAGES):
            try:
                await p.send(pkt)
            except Exception:
                pass

    async def _sync_packages_to(self, peer: '_Peer') -> None:
        """Catch a freshly authenticated peer up on the packages we know.

        Ours first — the one thing this peer certainly cannot have heard from
        anybody else — then the most recently learned, bounded."""
        records = self._package_book.recent(_PKG_SYNC_MAX)
        mine = list(self._package_records.values())
        records = mine + [raw for raw in records if raw not in mine]
        for raw in records[:_PKG_SYNC_MAX]:
            if peer.authenticated_id is None or peer.session is None:
                return
            try:
                await peer.send(Packet.create(PKG_ANNOUNCE, self._id.raw,
                                              _BROADCAST_ID, raw))
            except Exception:
                return

    def _schedule_package_sync(self, peer: '_Peer') -> None:
        if not len(self._package_book):
            return
        if not self.peer_announces(peer, features.PACKAGES):
            return
        try:
            self._spawn_bounded(self._sync_packages_to(peer))
        except RuntimeError:
            pass  # no running loop (e.g. teardown) — nothing to sync

    async def _pkg_store_at(self, node_id: NodeID, raw: bytes) -> None:
        try:
            await self._route_outbound(
                Packet.create(PKG_STORE, self._id.raw, node_id.raw, raw))
        except Exception:
            pass

    async def _pkg_find_at(self, node_id: NodeID, key: bytes) -> bytes | None:
        query_id = os.urandom(_QID_LEN)
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_pkg[query_id] = future
        try:
            await self._route_outbound(
                Packet.create(PKG_FIND, self._id.raw, node_id.raw, key + query_id))
            return await asyncio.wait_for(asyncio.shield(future), _DHT_QUERY_TIMEOUT)
        except Exception:
            self._forget_route_hint(node_id)   # unanswered — re-pick next time
            return None
        finally:
            self._pending_pkg.pop(query_id, None)
            if not future.done():
                future.cancel()

    # -- publishing a record ----------------------------------------------

    def sign_package_record(self, kind: int, name: str, version: str,
                            release: bytes, src: bytes, *, notes: str = "",
                            signer=None, ts: int | None = None) -> bytes:
        """Sign a record saying **this node holds a release and serves it**.

        Always signed by the node identity, because that is what the sentence is
        about: this machine, these bytes, on offer. There is no separate record
        for "I published it" — pass ``signer``, the key that signed the
        descriptor, and the record carries the extra signature proving this node
        holds that key too (``FLAG_PUBLISHED``). That proof names this node, so
        it cannot be lifted onto anybody else's record.

        The caller is making a promise: a record filed for bytes this node does
        not have is a source that wastes one round trip for whoever believes it.
        Sign one only for a release :attr:`_packages` (or the app store) can
        actually serve.

        Kept and re-filed by the directory loop, so a record signed once stays
        findable as the mesh moves underneath it. Bounded: a node that could
        sign records without end would be filing without end too."""
        name = _pkg_canonical_name(name)
        raw = _pkg_build(kind, name, version, release, src,
                         self._identity.dsa_public_key, self._identity.sign,
                         notes=notes, ts=ts,
                         signer_pub=signer.dsa_public_key if signer else None,
                         signer_sign=signer.sign if signer else None)
        record = _pkg_parse(raw, self._identity.verify)
        if record is None:                    # never seen; a record we signed
            raise PackageDirError("could not verify our own record")  # and cannot read
        ident = _pkg_entry_key(record)
        self._package_records[ident] = raw
        while len(self._package_records) > _PKG_OWN_MAX:
            self._package_records.pop(next(iter(self._package_records)))
        self._package_book.offer(record, raw)
        self._note_change("packages")
        self._wake_directory_publish()
        return raw

    async def _publish_package_records(self) -> None:
        """File everything this node signs into the directory, and gossip it.

        One pass over our own records: the directory holders for a key change as
        the mesh does, so this is a sweep rather than a one-off."""
        for raw in list(self._package_records.values()):
            record = _pkg_parse(raw, self._identity.verify)
            if record is None:
                continue
            # The descriptor the record points at, replicated here rather than
            # when it was signed: whoever finds the record has to be able to
            # resolve the pointer, and this is the sweep that may spend a
            # lookup on it.
            pointed = self._dht_store.get(record["release"])
            if pointed is not None:
                try:
                    await self.dht_put(pointed)
                except Exception:
                    pass
            await self._gossip_package(raw)
            targets = await self._dir_publish_targets(record["keys"])
            await asyncio.gather(*(self._pkg_store_at(nid, raw)
                                   for nid in targets),
                                 return_exceptions=True)

    # -- asking the directory ---------------------------------------------

    async def _lookup_package_key(self, key: bytes) -> list[dict]:
        """Every record filed under one directory key, network-wide.

        Bounded like the pseudo lookup and for the same reason: this is asked
        while somebody watches a search field, and a partial answer beats a
        timeout."""
        found: dict[bytes, dict] = {}

        def absorb(raw: bytes) -> None:
            record = _pkg_parse(raw, self._identity.verify)
            # Filed under one of the record's own keys, derived from what it
            # signed — never from what the sender said it was answering.
            if record is None or key not in record["keys"]:
                return
            self._package_book.offer(record, raw)   # cache → we re-serve it
            found[_pkg_entry_key(record)] = record

        for raw in self._package_book.get(key):
            absorb(raw)
        try:
            async with asyncio.timeout(_DIR_LOOKUP_BUDGET):
                targets = await self._dir_targets(key)
                blobs = await asyncio.gather(
                    *(self._pkg_find_at(nid, key) for nid in targets),
                    return_exceptions=True,
                )
        except (asyncio.TimeoutError, TimeoutError):
            return list(found.values())
        for blob in blobs:
            if isinstance(blob, (bytes, bytearray)):
                for raw in _pkg_decode(blob):
                    absorb(raw)
        if found:
            self._note_change("packages")
        return list(found.values())

    def find_packages(self, query: str, limit: int = 20) -> list[dict]:
        """Packages whose name matches ``query``, from what this node holds.

        Instant and free, so a field can search as somebody types — the same
        bargain :meth:`find_pseudo` makes."""
        return [self._package_view(entry) for entry in
                self._package_book.search(query, min(int(limit), _PKG_SEARCH_MAX))]

    async def search_packages(self, query: str, limit: int = 20) -> list[dict]:
        """:meth:`find_packages`, widened by one directory lookup.

        This is what replaced a gossiped store: there is no catalogue to fill
        and nothing to keep spam out of, because nothing is listed. You ask for
        a name and the directory answers with what was filed under it."""
        try:
            await self._lookup_package_key(_pkg_name_key(query))
        except Exception:
            pass          # the local answer is still worth returning
        return self.find_packages(query, limit)

    async def packages_of(self, node_id, *, wide: bool = True) -> list[dict]:
        """What the node behind ``node_id`` holds and serves.

        One lookup on one key, because a node signs its own records: the join
        between a package and a machine is a sentence the machine said about
        itself, and it is the only join there is. It used to take a pairing —
        a second artefact, in two halves, existing only because records were
        filed under a *publisher key* that names a machine by coincidence and
        names nothing at all once it is detached or shared.

        Each row says which of the two sentences it is (``published``: the node
        also proved it holds the key that signed the release). Neither is
        authority: what may be installed is decided by the pins."""
        raw = node_id.raw if isinstance(node_id, NodeID) else node_id
        if isinstance(raw, str):
            try:
                raw = bytes.fromhex(raw)
            except ValueError:
                return []
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != 20:
            return []
        raw = bytes(raw)
        if wide:
            try:
                await self._lookup_package_key(_pkg_node_key(raw))
            except Exception:
                pass          # the local answer is still worth returning
        return [self._package_view(entry)
                for entry in self._package_book.of_node(raw)]

    async def package_holders(self, release: bytes, *,
                              wide: bool = True) -> list[NodeID]:
        """Which nodes say they hold this release and will serve it.

        The swarm, asked through routing. A recommendation *is* the offer to
        serve, so there is no second mechanism for "who has this" and no
        publisher to fall back on when nobody answers. A node that lies costs
        one round trip: the hash decides what the bytes are."""
        release = bytes(release)
        if len(release) != 20:
            return []
        if wide:
            try:
                await self._lookup_package_key(_pkg_release_key(release))
            except Exception:
                pass
        found: list[NodeID] = []
        for entry in self._package_book.holders(release):
            node_id = NodeID(entry["node_id"])
            if node_id != self._id and node_id not in found:
                found.append(node_id)
        return found

    def _package_view(self, entry: dict) -> dict:
        """One record as a page reads it — every decision already made here.

        Two numbers about the same code, and they are not the same number.
        ``attesters`` is how many *distinct publishers* have signed this package
        (documentation excluded, another name excluded) — the one an attacker
        cannot get for free, since mirroring bytes is cheap and a second
        signature over the same source is a second party. ``agreeing`` is how
        many of those this operator chose, out of the ``needed`` their quorum
        asks for, and it is the only one that decides anything. One word over
        both is how a card reading "2" came to sit above a row reading
        "0 of 1"."""
        parties = self._package_parties(entry)
        agreeing, needed = self._package_agreement(entry)
        signer = entry["signer"]
        return {
            "id": entry["id"].hex(),
            "node_id": entry["node_id"].hex(),
            "kind": "core" if entry["kind"] == _PKG_CORE else "app",
            "published": entry["published"],
            # The key the *release* is signed by, when this node proved it holds
            # it. That key — not the node, not a publisher id — is what a reader
            # pins and what an install is checked against.
            "signer_id": entry["signer_id"].hex() if entry["signer_id"] else None,
            "signer": signer.hex() if signer else None,
            "name": entry["name"],
            "version": entry["version"],
            "notes": entry["notes"],
            "release": entry["release"].hex(),
            "src": entry["src"].hex(),
            "ts": entry["ts"],
            # "Pinned" against the record in front of the reader: for node
            # software that means the key may replace this program, for an app
            # it means the operator chose that key. Answering the wider question
            # for a core release would paint a pinned badge over an install that
            # then refuses — the refusal naming a key they had just pinned.
            "trusted": self._publisher_trusted(entry),
            "mine": entry["node_id"] == self._id.raw,
            "attesters": len(parties),
            # What this operator watches, and how far the code they watch
            # agrees with itself. `attesters` counts every publisher of this
            # code; `agreeing` counts only the keys this operator chose, which
            # is the number a quorum is allowed to rest on.
            #
            # Asked of the **package**, which is what a subscription names —
            # never of `entry["id"]`, which names one node's record of it. Under
            # the record id the answer was always "not watched": the box never
            # stayed ticked, and the two settings beside it — install without
            # asking, and how many keys must agree — stayed disabled with no way
            # to reach them.
            "subscription": self._subscriptions.for_package(entry["kind"],
                                                            entry["name"]),
            "agreeing": agreeing,
            "needed": needed,
            "equivocated": self._package_book.equivocated(
                entry["node_id"]) is not None,
        }

    def _publisher_trusted(self, entry: dict) -> bool:
        """Is this record's signing key pinned for what this record is?"""
        signer = entry["signer"]
        if signer is None:
            return False
        return (self._trusts_publisher(signer) if entry["kind"] == _PKG_CORE
                else self._chose_publisher(signer))

    def package_entry(self, record_id_hex: str) -> dict | None:
        """One record by its directory id, as a page reads it."""
        try:
            ident = bytes.fromhex(record_id_hex)
        except (ValueError, TypeError):
            return None
        entry = self._package_book.entry(ident)
        return self._package_view(entry) if entry is not None else None

    # -- acting on a package record ---------------------------------------
    #
    # A record is a signed pointer. Everything below turns one into bytes, and
    # the order is always the same: fetch the descriptor the record points at,
    # verify it, then let the machinery that already exists move and check the
    # content. Nothing here decides trust — the pins do that, and an install
    # from an unpinned publisher is refused exactly where it always was.

    async def _resolve_record(self, record_id_hex: str):
        """Pull and verify the signed descriptor a record points at.

        Returns ``(described, release)``: what a page may read, and — for a core
        release — the entry an install runs on. ``(None, None)`` for anything
        that does not resolve.

        Two return values because they are two different things, and the
        difference is not cosmetic. ``described`` is text and numbers, bound for
        a JSON response; ``release`` is the descriptor's own view, full of raw
        bytes, and belongs only to code in this process. Handing one object to
        both readers put bytes in an HTTP body, and `json.dumps` raising inside
        a handler does not answer 500 — it closes the socket, and the page that
        asked spins for ever.

        For a core release this is also what puts the release in the book the
        installer reads, so a package found by name becomes installable without
        anybody having gossiped it at us."""
        entry = self._package_book.entry(bytes.fromhex(record_id_hex)) \
            if _HEX_PKG.fullmatch(record_id_hex or "") else None
        if entry is None or entry["release"] == b"\x00" * 20:
            return None, None
        raw = await self._descriptor_for(entry)
        if raw is None:
            return None, None
        if entry["kind"] == _PKG_CORE:
            try:
                doc = _core_parse_release(raw, self._identity.verify)
            except Exception:
                return None, None
            self._releases.offer(raw, self._identity.verify,
                                 self._trusts_publisher)
            # Carried out of here rather than looked up again by signing key:
            # a key is not a name for a release, so re-resolving through one
            # would hand back whatever it signed most recently instead of the
            # release this record names.
            return ({"kind": "core", "version": doc["version"],
                     "publisher_id": doc["publisher_id"].hex(),
                     "publisher": doc["publisher"].hex(),
                     "size": doc["size"], "sha256": doc["sha256"],
                     "notes": doc["notes"]},
                    _core_catalogue_entry(
                        doc, raw, self._trusts_publisher(doc["publisher"])))
        try:
            doc = _app_parse_release(raw, self._identity.verify)
        except Exception:
            return None, None
        if self._catalog.offer(raw, self._identity.verify):
            await self._gossip_catalog(raw)
        return {"kind": "app", "version": doc["version"],
                "name": doc["name"], "app_id": doc["app_id"].hex(),
                "publisher_id": _pkg_identity_id(doc["author"]).hex(),
                "publisher": doc["author"].hex()}, None

    async def _descriptor_for(self, entry: dict) -> bytes | None:
        """The signed descriptor a record points at, asked of **whoever said
        they hold it** before anybody else.

        A record is a node signing "I hold this release and I serve it", and
        every node that files one keeps the descriptor in its own store first
        (publishing keeps it *only* there until the directory sweep replicates
        it, which is up to `_DIR_REPUBLISH` later). `dht_get` asks the nodes
        closest to the key and nobody else — so a package listed on a node's
        page pointed at a descriptor that node had and nobody was asking it
        for, and the package could be seen and not fetched for a quarter of an
        hour after every publication. The holders are asked first, a bounded
        few; the DHT is what is left.

        Nothing here is believed on who said it: a value is kept only if it
        hashes to the key the record signed."""
        key = entry["release"]
        local = self._dht_store.get(key)
        if local is not None:
            return local
        holders = [NodeID(entry["node_id"])]
        for other in self._package_book.holders(key):
            node_id = NodeID(other["node_id"])
            if node_id not in holders:
                holders.append(node_id)
        for node_id in holders[:_DESCRIPTOR_HOLDERS_ASKED]:
            if node_id == self._id:
                continue
            value = await self._dht_find_value_at(node_id, key)
            if value is not None and _content_key(value) == key:
                self._dht_store.put(key, value)
                return value
        return await self.dht_get(key)

    async def package_descriptor(self, record_id_hex: str):
        """What a page may read about the release a record points at.

        Text and numbers only — every value here goes into a JSON body. The
        entry an install runs on is :meth:`package_release`, and the two are
        deliberately not one call."""
        described, _release = await self._resolve_record(record_id_hex)
        return described

    async def package_release(self, record_id_hex: str):
        """The signed core release a record points at, as the installer reads
        it. ``None`` for an app, or for anything that does not resolve.

        Raw bytes: for code in this process, never for a response."""
        _described, release = await self._resolve_record(record_id_hex)
        return release

    async def fetch_package(self, record_id_hex: str):
        """Get a package's bytes, verified end to end. ``(entry, blob, name)``.

        The blob is what an operator downloads to open by hand: for a core
        release the ``tar.gz`` the publisher signed, for an app a ``tar.gz``
        this node builds from the verified files. Either way every byte has
        been checked against a hash the author signed before it is handed
        over."""
        entry = self.package_entry(record_id_hex)
        if entry is None:
            return None
        described, release = await self._resolve_record(record_id_hex)
        if described is None:
            return None
        if entry["kind"] == "core":
            fetched = await self.fetch_release_entry(release)
            if fetched is None:
                return None
            catalogued, _files = fetched
            package = self._packages.get(catalogued["release_id"].hex())
            if package is None:
                return None
            return entry, package, f"nmesh-{catalogued['version']}.tar.gz"
        record = self._package_book.entry(bytes.fromhex(record_id_hex))
        result = await self.fetch_signed_app(record["release"])
        if result is None:
            return None
        meta, files = result
        blob = _core_build_package(files)
        safe = re.sub(r"[^A-Za-z0-9._-]", "-", meta["name"])[:40] or "app"
        return entry, blob, f"{safe}-{meta['version']}.tar.gz"

    async def install_package(self, record_id_hex: str) -> dict:
        """Install what a record points at. Raises with the reason if it cannot.

        The two kinds part company here and nowhere else: a core release
        replaces this node's program (and needs the key that signed it pinned),
        an app is written into its own directory.

        Installing is also holding: whatever ends up on this machine is filed as
        a record saying so, which is how a node that installed something becomes
        somewhere the next node can get it."""
        entry = self.package_entry(record_id_hex)
        if entry is None:
            raise ReleaseError("no such package")
        described, release = await self._resolve_record(record_id_hex)
        if described is None:
            raise ReleaseError("the package could not be fetched")
        if entry["kind"] == "core":
            result = await self.install_release_entry(release)
            self._note_package_version(entry)
            return result
        installed = await self.install_app(described["app_id"])
        if installed is None:
            raise ReleaseError("the app could not be installed")
        self._note_package_version(entry)
        self._offer_to_serve(entry)
        return installed

    def _note_package_version(self, entry: dict) -> None:
        """Remember that a watched package has been dealt with at this version.

        Written under the **package**, like the subscription itself. Under the
        record id it wrote nothing at all, so a version installed here went on
        announcing itself as newly offered on every sweep."""
        self._subscriptions.note_package_version(
            _PKG_CORE if entry["kind"] == "core" else _PKG_APP,
            entry["name"], entry["version"])

    def _offer_to_serve(self, entry: dict) -> None:
        """Say we hold what we just installed, so the next node can ask us.

        This is the whole of how a release stays reachable once its publisher
        stops being special: everyone who installed it is a source, and saying
        so is one signed record. Never fatal — a node that cannot file the
        record still runs the code."""
        try:
            self.sign_package_record(
                _PKG_CORE if entry["kind"] == "core" else _PKG_APP,
                entry["name"], entry["version"],
                bytes.fromhex(entry["release"]), bytes.fromhex(entry["src"]),
                notes=entry["notes"])
        except Exception:
            self._activity.note("warn", "could not offer to serve "
                                + entry["name"])

    def trust_package_signer(self, record_id_hex: str, *,
                             auto: bool = False,
                             endorsed: bool = False) -> dict:
        """Pin **the key that signed this release**, in one act.

        The record carries that key in full when its holder proved it also
        signed the descriptor — that is what the second signature is — so there
        is nothing for an operator to copy across from anywhere. What was a hex
        string pasted from a channel nobody could vouch for becomes a key that
        arrived with the thing it signed. It is still a decision, and still
        theirs: the console asks before calling this, and shows the id.

        A record from a node that only *holds* the release carries no such key,
        and there is nothing here to pin. That is the point rather than a gap:
        serving bytes is not a claim about them, and pinning whoever handed you
        a copy would hand the machine to a mirror.

        **What the key is pinned for follows the record it came from.** From an
        app, this pins a party to that app; only a record of the node's own
        software pins somebody who may replace the node's own software. The two
        are one button and one list, and without that distinction the button on
        an app's page would have been a way to hand over the machine — an app
        author is not somebody an operator decided to take a program from."""
        entry = self._package_book.entry(bytes.fromhex(record_id_hex)) \
            if _HEX_PKG.fullmatch(record_id_hex or "") else None
        if entry is None:
            raise ReleaseError("no such package")
        if not entry["published"]:
            raise ReleaseError("this node holds that release, it did not sign "
                               "it — open the release to see who did")
        return self.trust_publisher(entry["signer"].hex(), entry["name"],
                                    auto, endorsed,
                                    code=entry["kind"] == _PKG_CORE)

    # -- subscriptions -----------------------------------------------------

    def subscribe_package(self, record_id_hex: str, *, auto: bool = False,
                          quorum: int = 1) -> dict:
        """Watch **this package** for new versions, whoever signs or serves it.

        The record is where an operator pressed the toggle; what is stored is
        the package it names. Subscribing from one node's copy and from
        another's is the same subscription."""
        entry = self._package_book.entry(bytes.fromhex(record_id_hex)) \
            if _HEX_PKG.fullmatch(record_id_hex or "") else None
        if entry is None:
            raise SubscriptionError("no such package")
        subscription = self._subscriptions.add(
            entry["kind"], entry["name"], auto=auto, quorum=quorum)
        self._wake_release_pass()
        self._note_change("packages")
        return subscription

    def unsubscribe_package(self, ident_hex: str) -> bool:
        """Stop watching a package, named either way.

        Two ids reach this, and nothing about twenty bytes of hex says which one
        it is: the card holds the **record** the toggle sits on, the watching
        table holds the **subscription** — which is all it has when this node
        holds no record for it any more. Both name one package, so both are
        accepted here rather than left for each caller to guess at."""
        entry = self._package_book.entry(bytes.fromhex(ident_hex)) \
            if _HEX_PKG.fullmatch(ident_hex or "") else None
        ident = _subscription_id(entry["kind"], entry["name"]) \
            if entry is not None else ident_hex
        removed = self._subscriptions.remove(ident)
        if removed:
            self._note_change("packages")
        return removed

    def subscriptions(self) -> list[dict]:
        """Every subscription, with the record this node would act on for it
        (:meth:`_best_for_subscription`) — filed by any node, and preferring a
        key this operator pinned over one they have never seen."""
        rows = []
        for subscription in self._subscriptions.list():
            entry = self._best_for_subscription(subscription)
            view = self._package_view(entry) if entry is not None else None
            rows.append({**subscription, "package": view,
                         "agreeing": view["agreeing"] if view else 0})
        return rows

    def _best_for_subscription(self, subscription: dict) -> dict | None:
        """The record this node acts on and shows for a watched package.

        A subscription names a package, so this searches by kind and name rather
        than by an id that carries whoever filed the record. Ranked by what this
        operator chose first — a key they pinned, then a published record over a
        merely held one, then the newest.

        The pin is first because a name is not owned: anybody may file a record
        under any name, and *newest* alone hands the choice to whoever signs
        last. A stranger publishing "NMesh" a second later would be the only
        candidate an unattended install ever looked at (and the key the watching
        row named), which costs nothing to do and stops a real update from
        landing. Picking is still not authority: what may be installed is
        decided by the pins and by :meth:`_package_agreement`, whichever record
        comes back."""
        folded = _pseudo_fold(subscription["name"])

        def rank(entry):
            signer = entry["signer"]
            return (signer is not None and self._chose_publisher(signer),
                    entry["published"], entry["ts"])

        best = None
        for entry in self._package_book.named(subscription["kind"], folded):
            if best is None or rank(entry) > rank(best):
                best = entry
        return best

    def _package_parties(self, entry: dict) -> list[bytes]:
        """The signing keys behind this exact code, one per key.

        Counted over the source digest, so two publishers whose release notes
        differ still agree; in **signing keys**, never in nodes, because a node
        serving a copy is a mirror and mirrors are free while a second signature
        over the same source is a second party; and only over records carrying a
        proof of publication, since holding somebody else's bytes says nothing
        about them.

        Same kind and same name, not merely the same bytes: a fork published
        under another name is a different package, and the operator who wants it
        counted subscribes to it. Loosening this would let one publisher's
        second offering vouch for its first.

        One list, because the number a page prints and the number a quorum
        counts are one quantity read twice — and two expressions for it is two
        chances to disagree, which they took: the card printed every publisher
        of the code, forks included, under the same word the row beside it used
        for the keys this operator had chosen."""
        parties: dict[bytes, bytes] = {}
        for row in self._package_book.by_source(entry["src"]):
            if not row["published"] or row["signer"] is None:
                continue
            if row["kind"] != entry["kind"] or row["folded"] != entry["folded"]:
                continue
            parties.setdefault(row["signer_id"], row["signer"])
        return list(parties.values())

    def _package_agreement(self, entry: dict) -> tuple[int, int]:
        """How many keys this operator counts have signed this exact code, and
        how many they asked to agree.

        Counted over :meth:`_package_parties`, and only over keys this operator
        chose one at a time: a key they endorsed, or — for the release in front
        of them — the key they pinned it under. A signature from somebody nobody
        chose is a party an attacker can mint, which is the whole reason the
        number means anything.

        The pin is what makes a quorum of **one** mean what the page and the
        guide both say it means, "install what it finds". Counting endorsements
        alone left the default asking for a decision nobody is prompted to make:
        the row read ``0 of 1`` for ever, and an install marked *without asking*
        never happened. It widens nothing — a quorum only ever withholds, and a
        core release still has to be signed by a key pinned for automatic
        install before anything runs unattended (:meth:`may_auto_install`)."""
        subscription = self._subscriptions.for_package(entry["kind"],
                                                       entry["name"])
        needed = subscription["quorum"] if subscription else 1
        parties = self._package_parties(entry)
        counted = set(self._publishers.endorsed_among(parties))
        # Counted among the parties, never beside them: a record carrying no
        # source digest attests to nothing, whoever signed it and however
        # firmly this operator pinned them.
        signer = entry["signer"]
        if signer in parties and self._chose_publisher(signer):
            counted.add(_core_publisher_id(signer).hex())
        return len(counted), needed

    async def _subscription_pass(self) -> None:
        """Ask the directory what each watched package is offered at now.

        This is the half an announcement cannot cover: a release whose announce
        never reached us, or a node we met long after it filed its record.
        Asked **by name**, because that is what a subscription names — so a new
        signer of a watched package is found without anybody having subscribed
        to them. Bounded by the subscription count, which an operator sets.

        A key pinned for automatic install is a subscription to this node's own
        software in all but name, and it is looked for the same way
        (:meth:`_seek_pinned_releases`): an update an operator asked to take on
        its own must not depend on an announce happening to reach this node."""
        try:
            await self._seek_pinned_releases()
        except Exception:
            pass          # the watched packages are still worth asking after
        for subscription in self._subscriptions.list():
            try:
                await self._lookup_package_key(
                    _pkg_name_key(subscription["name"]))
            except Exception:
                pass          # one unreachable name is not the whole sweep
        for subscription in self._subscriptions.list():
            entry = self._best_for_subscription(subscription)
            if entry is None or entry["version"] == subscription["version_seen"]:
                continue
            if entry["kind"] == _PKG_CORE and not _is_newer(
                    entry["version"], _running_version()):
                continue
            self._subscriptions.note_version(subscription["id"],
                                             entry["version"])
            self._activity.note(
                "release", f"{entry['name']} {entry['version']} is offered")
            self._note_change("packages")

    async def _seek_pinned_releases(self) -> int:
        """Go and look for node software signed by a key pinned ``auto``.

        Announces are gossip: a node that was offline, or reached through a
        peer that does not relay releases, never hears one, and the sweep used
        to cover only what had already been gossiped into the book. So it asks
        the directory, by this software's name, and follows the records whose
        publication proof is a key this operator pinned for automatic install
        to their descriptor — which puts the release in the book, where the
        install pass and every one of its gates take over. A record from any
        other key is not followed: a name anybody may file under must not buy
        a lookup per record. Returns how many descriptors it fetched."""
        if not any(entry["auto"] and entry["code"]
                   for entry in self._publishers.list()):
            return 0
        records = await self._lookup_package_key(_pkg_name_key(_CORE_NAME))
        fetched = 0
        for record in records:
            if fetched >= _SEEK_RESOLVE_MAX:
                break
            if (record["kind"] != _PKG_CORE or not record["published"]
                    or record["signer"] is None
                    or not self._publishers.auto_for(record["signer"])
                    or not _is_newer(record["version"], _running_version())
                    or self._releases.get(record["release"]) is not None):
                continue
            fetched += 1
            described, _release = await self._resolve_record(
                _pkg_entry_key(record).hex())
            if described is not None:
                self._wake_release_pass()
        return fetched

    async def _subscribed_install_pass(self) -> None:
        """Install what a subscription is allowed to install on its own.

        One package per pass, like the release sweep beside it: an install ends
        in a restart, and a loop that could start two has one too many."""
        from . import updater
        if updater.pending_version():
            return
        for subscription in self._subscriptions.list():
            if not subscription["auto"]:
                continue
            entry = self._best_for_subscription(subscription)
            if entry is None or not entry["published"]:
                continue          # nothing to check a signature against
            agreeing, needed = self._package_agreement(entry)
            if agreeing < needed:
                continue
            if entry["kind"] == _PKG_APP:
                # The app id follows from the author key and the name, exactly
                # as the release descriptor derives it — so "do we already have
                # this?" is answered here rather than by a DHT round trip per
                # subscription per sweep.
                app_id = _app_deployed_id(entry["signer"], entry["name"]).hex()
                installed = self._installed.get(app_id)
                if installed is not None and installed.get("version") == entry["version"]:
                    continue
                try:
                    if needed > 1:
                        # What was agreed on is a digest the record *says* its
                        # package has. Read the package before believing it.
                        fetched = await self.fetch_signed_app(entry["release"])
                        if (fetched is None or
                                _pkg_source_digest(fetched[1]) != entry["src"]):
                            continue
                    await self.install_package(entry["id"].hex())
                except Exception:
                    continue
                return
            # A core release goes through the same three gates as any other:
            # the key that signed it is pinned, the version is strictly newer,
            # and every byte verifies. `install_release_entry` refuses
            # otherwise, and a subscription does not widen any of them.
            if not _is_newer(entry["version"], _running_version()):
                continue
            try:
                release = await self.package_release(entry["id"].hex())
            except Exception:
                continue
            if release is None:
                continue
            allowed, _why = self.may_auto_install(release)
            if not allowed or not self._may_try(release["release_id"]):
                continue
            if self._auto_journal.exhausted(release["release_id"].hex(),
                                            release["version"]):
                continue      # the release pass says so, once
            await self._install_unattended(release)
            return

    async def _recommend_pass(self) -> None:
        """Serve the release this node runs, and say so — on by default.

        A recommendation is a **package**, not a publisher, and saying it is a
        promise: whoever finds this record can ask this node for those bytes.
        So the bytes come first. A node holds its release when it fetched it
        from the mesh; one that updated any other way — from GitHub, by hand —
        packs the tree it runs, and if that packs to exactly what a signed
        descriptor names (the archive is deterministic, so the same tree is the
        same bytes on any machine) it holds that release too, and serves it.
        This is what makes every node running a version somewhere the next
        node can get it, instead of only the ones that happened to download it.

        What makes the record worth anything on top is the **source digest of
        the tree actually running here** — a second party saying "this code is
        what I am executing", which is the one thing in a supply chain an
        attacker cannot obtain by minting identities.

        A release nobody signed is not recommended at all, and neither is one
        whose bytes this node cannot produce: a record whose pointer resolves to
        nothing, or to bytes this node does not have, is a source that wastes
        everybody's round trip.

        Once per version: reading and packing the tree is not free, and the
        answer cannot change while the version does not. Both run off the event
        loop."""
        if not self._recommend_version:
            return
        version = _running_version()
        if self._recommended == version:
            return
        candidates = []
        for listed in self._releases.list():
            if listed["version"] != version:
                continue
            held = self._releases.get(listed["key"])
            if held is not None:
                candidates.append(held)
        if not candidates:
            return          # nobody signed what we run, or we have not heard yet
        from . import updater
        try:
            digest, packed_sha = await self._own_tree_facts(version)
        except Exception:
            return          # a tree we cannot read is not a tree we can vouch for
        chosen = next((entry for entry in candidates
                       if self._packages.has(entry["release_id"].hex())), None)
        if chosen is None:
            chosen = next((entry for entry in candidates
                           if entry["sha256"] == packed_sha), None)
            if chosen is None:
                return      # signed releases of this version, none of them ours
            try:
                package = await updater._bounded(
                    lambda: _core_build_package(
                        _core_read_tree(updater.install_root())),
                    _OWN_TREE_TIMEOUT, what="packing this node's own tree")
            except Exception:
                return
            if not self._packages.put(chosen["release_id"].hex(), package,
                                      chosen["sha256"]):
                return      # the tree moved under us; next pass reads it again
        # The descriptor's own content key, not the package's: a record points
        # at something `dht_get` can resolve, and the package moves on the
        # release transfer instead. Keeping it locally is what makes the pointer
        # good — the directory sweep replicates it a moment later.
        release = chosen["key"]
        self._dht_store.put(release, chosen["release"])
        try:
            self.sign_package_record(_PKG_CORE, _CORE_NAME, version, release,
                                     digest, notes=chosen.get("notes") or "")
        except Exception:
            return
        self._recommended = version
        self._activity.note("release", "serving the version this node runs ("
                            + version + ")")

    async def _own_tree_facts(self, version: str) -> tuple[bytes, str]:
        """``(source digest, sha256 of its package)`` for the tree running here,
        read once per version, off the event loop."""
        cached = self._own_tree
        if cached is not None and cached[0] == version:
            return cached[1], cached[2]
        from . import updater

        def read():
            files = _core_read_tree(updater.install_root())
            return (_pkg_source_digest(files),
                    hashlib.sha256(_core_build_package(files)).hexdigest())

        digest, packed_sha = await updater._bounded(
            read, _OWN_TREE_TIMEOUT, what="reading this node's own tree")
        self._own_tree = (version, digest, packed_sha)
        return digest, packed_sha

    # -- application packages ---------------------------------------------

    async def publish_app(self, name: str, version: str,
                          files: dict[str, bytes]) -> bytes:
        """Publish an app on the DHT. Returns the app id (= hash of the root).

        Content chunks, the manifest (itself chunked), and a small root that
        lists the manifest chunks are all stored content-addressed — so an app
        can have arbitrarily many files."""
        _, manifest, chunks = _app_build(name, version, files)
        from .dht import MAX_VALUE
        await self.dht_put_many(list(chunks.values()))
        root_bytes, manifest_chunks = _app_pack_root(manifest)
        if len(root_bytes) > MAX_VALUE:
            raise AppPackageError("app has too many files even after chunking")
        await self.dht_put_many(list(manifest_chunks.values()))
        return await self.dht_put(root_bytes)

    async def publish_signed_app(self, name: str, version: str,
                                 files: dict[str, bytes],
                                 ts: int | None = None) -> dict:
        """Publish a signed, deployable app. Returns ``{"release_id", "app_id"}``.

        The content (chunks + manifest + root) is published as with
        :meth:`publish_app`; on top, a release descriptor signed by this node's
        identity binds the content root to us as author, and is published too.
        ``ts`` (defaults to now) is the signed publish time that orders versions.
        Installers fetch it by ``release_id`` and verify the signature."""
        _, manifest, chunks = _app_build(name, version, files)
        from .dht import MAX_VALUE
        for value in chunks.values():
            await self.dht_put(value)
        root_bytes, manifest_chunks = _app_pack_root(manifest)
        if len(root_bytes) > MAX_VALUE:
            raise AppPackageError("app has too many files even after chunking")
        for value in manifest_chunks.values():
            await self.dht_put(value)
        root_key = await self.dht_put(root_bytes)
        release_bytes, app_id = _app_build_release(
            root_key, hashlib.sha256(root_bytes).hexdigest(), name, version,
            self._identity.dsa_public_key, self._identity.sign, ts)
        if len(release_bytes) > MAX_VALUE:
            raise AppPackageError("release descriptor too large")
        release_id = await self.dht_put(release_bytes)
        return {"release_id": release_id.hex(), "app_id": app_id.hex()}

    async def fetch_signed_app(self, release_id: bytes):
        """Fetch a signed app by its release id, verifying the author signature
        before any content. Returns ``(meta, files)`` where ``meta`` has
        ``app_id`` / ``name`` / ``version`` / ``author`` (hex), or None if the
        release is absent. Raises ``AppPackageError`` on any verification
        failure — a bad signature yields nothing (reject by default)."""
        release_bytes = await self.dht_get(release_id)
        if release_bytes is None:
            return None
        doc = _app_parse_release(release_bytes, self._identity.verify)
        result = await self.fetch_app(doc["root_key"])  # content-verified
        if result is None:
            return None
        manifest, files = result
        meta = {"app_id": doc["app_id"].hex(), "name": doc["name"],
                "version": doc["version"], "author": doc["author"].hex()}
        return meta, files

    async def fetch_app(self, app_id: bytes) -> tuple[dict, dict[str, bytes]] | None:
        """Fetch and verify an app by id. Returns (manifest, files) or None."""
        root_bytes = await self.dht_get(app_id)
        if root_bytes is None:
            return None
        root = _app_parse_root(root_bytes)
        mchunks: dict[bytes, bytes] = {}
        for h in root["chunks"]:
            value = await self.dht_get(bytes.fromhex(h))
            if value is not None:
                mchunks[bytes.fromhex(h)] = value
        manifest_bytes = _app_reassemble_bytes(
            root["size"], root["sha256"], root["chunks"], mchunks.get)
        manifest = _app_parse_manifest(manifest_bytes)
        fetched: dict[bytes, bytes] = {}
        for ck in _app_chunk_keys(manifest):
            value = await self.dht_get(ck)
            if value is not None:
                fetched[ck] = value
        files = _app_reassemble(manifest, fetched.get)  # verifies every hash
        return manifest, files

    # -- per-app local secure store ("drawers") ---------------------------
    #
    # The node holds the app id; callers pass the id bound to the authenticated
    # session, never one an app chose for itself. See :mod:`src.app_storage`.

    @property
    def app_storage(self):
        return self._app_storage

    def app_auth(self, app_id: bytes) -> AppAuth:
        """Hand an app an authentication service scoped to its section.

        This is how an app uses the node's mesh identity as a login (see
        ``Docs/AppAuth/guide``): it can mint assertions naming *this* node and
        verify a peer's, but it never touches the signing key, and every
        signature it can cause is confined to the app-auth domain and to its own
        ``app_id``. An app therefore cannot mint an assertion for another app's
        section, nor steer the signer at a certificate or a handshake."""
        return AppAuth(self._identity, app_id, self._id)

    def app_store_put(self, app_id: bytes, key: str, value: bytes) -> bool:
        return self._app_storage.put(app_id, key, value)

    def app_store_get(self, app_id: bytes, key: str) -> bytes | None:
        return self._app_storage.get(app_id, key)

    def app_store_delete(self, app_id: bytes, key: str) -> bool:
        return self._app_storage.delete(app_id, key)

    def app_store_list(self, app_id: bytes) -> list[str]:
        return self._app_storage.list_keys(app_id)

    async def _handle_challenge(self, peer: _Peer, packet: Packet) -> None:
        if len(packet.payload) != 32:
            return
        peer.received_challenge = packet.payload
        if peer.relay_only:
            return  # we only use this link to relay — don't authenticate to it
        if not peer.is_client_side:
            if (peer.authenticated_id is None and peer.pending_challenge is not None
                    and not isinstance(peer.transport, RelayedTransport)):
                self._end_double_accept(peer)
            return  # Unsolicited challenge — ignore
        if packet.src_id == self._id.raw:
            # Either the far end of this link is this node, or it is a peer
            # claiming to be us. Both end at the same refusal one message later
            # — so end it here instead, before a 21 kB handshake is built for
            # it. This is the net that catches a self-dial whose address we did
            # not recognise as ours; the address is *not* held against the node
            # we were dialling, because nothing here is proved: an id in a
            # challenge is a claim on a link that has authenticated nothing, and
            # a claim must never be what strikes an address off. What does that
            # is `_is_own_address` (our own list) and `answered_as` (a signature
            # over our own challenge). A ghost id that keeps landing here stops
            # being asked about by `note_unanswered`, which needs no claim.
            peer.claimed_self = True
            self._refuse_handshake(packet, "the challenge presents our own identity")
            return
        # Our half of the negotiation, on the round trip that was happening
        # anyway. The server announced with its challenge; this is the answer.
        await self._announce_capabilities(peer)
        if peer.join_code is None:
            # Reconnecting routing peer — present our chain directly
            await self.initiate_handshake(peer)
            return
        response    = compute_response(peer.join_code, packet.payload)
        invite_pkt  = Packet.create(INVITE, self._id.raw, packet.src_id, response)
        peer.invite_sent = True
        await peer.send(invite_pkt)

    def _invite_source(self, peer: _Peer) -> bytes:
        """What wrong codes on this link are counted against, besides the link.

        A relayed join has no address of its own, so it is counted against the
        node that carries it. A medium with no addresses gets one count per
        link, which is what it had."""
        if isinstance(peer.transport, RelayedTransport):
            return b"relay:" + self._rate_key(peer.transport.via)
        return (source_key(medium.remote_ip(peer.transport))
                or b"link:%d" % peer.serial)

    async def _handle_invite(self, peer: _Peer, packet: Packet) -> None:
        """Somebody presents a code.

        Every limit is on whoever is presenting: this link, then the address
        (or relay) behind it. There is no node-wide refusal — one existed, and
        three wrong codes a minute from anybody kept every invitation shut. A
        wrong code is worth very little here: ten characters out of 62 is 59.5
        bits, a ticket's seed is 64."""
        if peer.pending_challenge is None:
            return
        if peer._invite_failures >= _INVITE_LINK_FAILURES:
            if (time.monotonic() - peer._invite_lockout_ts
                    < _INVITE_SOURCE_WINDOW):
                return
            peer._invite_failures = 0
        delay = self._invite.work_delay()
        if delay:
            # In this link's own receive loop: it is the only one that waits.
            await asyncio.sleep(delay)
            if peer.pending_challenge is None or peer not in self._peers:
                return
        source = self._invite_source(peer)
        code, why = None, 0
        if self._invite.is_locked_out(source):
            why = WHY_BUSY          # not counted: that would extend it
        else:
            code = self._invite.match(peer.pending_challenge, packet.payload)
            if code is None:
                why = WHY_UNKNOWN
                self._invite.record_failure(source)
            elif self._invite.held_by_another(code, packet.src_id):
                why = WHY_TAKEN
            elif self._membership_expired():
                why = WHY_MEMBERSHIP
                self._refuse_handshake(
                    packet, "an invitation was presented, but this node's own "
                            "membership has expired")
        if why:
            # Any refusal counts on the link: a joiner opens one per attempt, so
            # only somebody hammering a single link reaches the silence.
            peer._invite_failures += 1
            if peer._invite_failures >= _INVITE_LINK_FAILURES:
                peer._invite_lockout_ts = time.monotonic()
            await peer.send(Packet.create(INVITE_ACK, self._id.raw,
                                          packet.src_id,
                                          bytes([_ACK_REJECTED, why])))
            return
        # Not consumed, nor even reserved: nothing here has proved a key yet.
        # `_handle_handshake` reserves it for the identity that does.
        peer.invite_accepted = True
        peer.invite_code = code
        ack = Packet.create(INVITE_ACK, self._id.raw, packet.src_id,
                            bytes([_ACK_ACCEPTED]))
        await peer.send(ack)

    async def _handle_invite_ack(self, peer: _Peer, packet: Packet) -> None:
        if len(packet.payload) < 1:
            return
        if not peer.invite_sent:
            return
        peer.invite_sent = False
        if packet.payload[0] == _ACK_ACCEPTED:
            # The code is spent, but the fact that we presented one is not: it
            # is the only reason this link may hand us a trust root.
            peer.join_code = None
            peer.joined_by_invite = True
            await self.initiate_handshake(peer)
        else:
            peer.invite_refusal = refusal_text(packet.payload)
            peer.invite_refused = True

    async def _handle_e2e_handshake(self, peer: _Peer, packet: Packet) -> None:
        # Cheapest test first: the fields, one hash, our own state, the
        # allowance, one signature — and only then the chain, whose parsing
        # verifies a post-quantum signature per certificate.
        try:
            nonce, kem_pub, dsa_pub, chain_bytes, signature = _split_e2e(packet.payload)
        except Exception:
            return
        src = NodeID(packet.src_id)
        if NodeID.from_public_key(dsa_pub) != src:
            return
        # Simultaneous-open (glare) resolution: if we also have a handshake
        # in flight to this peer, only one may win or the two ends settle on
        # different keys and deadlock. The lower NodeID is the canonical
        # initiator; if that's us, ignore their handshake and let ours win.
        if src in self._e2e_pending_nonce and self._id.raw < src.raw:
            return
        if not self._e2e_handshake_allowed(peer, src):
            return
        if not self._identity.verify(nonce + kem_pub + dsa_pub, signature, dsa_pub):
            return
        try:
            cert_chain = _decode_chain(chain_bytes)
        except Exception:
            return
        if self._cert_store.verify_chain_of(src, cert_chain) is None:
            return
        self._e2e_pending_nonce.pop(src, None)
        self._e2e_pending_kem.pop(src, None)
        my_cert_chain = self._cert_store.get_chain_to_root(self._id)
        if my_cert_chain is None:
            return
        ciphertext, shared_secret = self._identity.kem_encapsulate(kem_pub)
        if src in self._e2e_sessions:
            # We already hold a live session with this peer, so this handshake
            # is either a stale/late duplicate (our retry loop, a slow relay)
            # or the peer re-keying from scratch (it lost its session, e.g. a
            # restart without persistence). Overwriting the live session right
            # now would poison the link in the stale case: the initiator has no
            # pending state for a duplicate, ignores our ACK, and keeps the OLD
            # key while we would hold the NEW one — every DATA packet then
            # fails GCM on both sides, silently, forever. Instead park the new
            # key as a *candidate* and still ACK: a peer that truly re-keyed
            # completes the handshake and its next DATA packet decrypts under
            # the candidate, which promotes it; a stale duplicate never
            # produces such a packet, so the candidate just expires.
            self._e2e_rekey_store(src, SessionKey(shared_secret))
        else:
            self._keep_e2e_session(src, SessionKey(shared_secret))
            if src not in self._e2e_sessions:
                return          # evicted on the way in — nothing to ACK under
        ack_sig = self._identity.sign(nonce + ciphertext + self._identity.dsa_public_key)
        ack_payload = _encode_e2e_handshake_ack(
            nonce, ciphertext, self._identity.dsa_public_key, my_cert_chain, ack_sig
        )
        ack = Packet.create(E2E_HANDSHAKE_ACK, self._id.raw, packet.src_id, ack_payload)
        await self._route_outbound(ack, blocking=False)   # in a receive loop
        # We became the responder — flush anything we had queued for this peer,
        # otherwise data sent before the session existed is stranded forever.
        # Always under the LIVE session (with a candidate pending, the old key
        # is still the only one the peer provably holds).
        for payload in self._e2e_pending_data.pop(src, []):
            pkt = Packet.create_encrypted(DATA, self._id.raw, src.raw, payload,
                                          self._e2e_sessions[src])
            await self._route_outbound(pkt, blocking=False)
        self._persist_state()

    def _e2e_handshake_allowed(self, peer: '_Peer', src: NodeID) -> bool:
        """May this link have one more end-to-end handshake verified?

        Per claimed sender first, so that one sender over its share does not
        spend what the others behind the same relay are owed. The sender is a
        claim at this point and costs nothing to vary; the link's own ceiling
        is what bounds that. Whoever is refused asks again: the initiator
        retries until it is answered."""
        now = time.monotonic()
        table = self._e2e_sender_rate
        while table and now - next(iter(table.values()))[1] > _E2E_RATE_WINDOW:
            table.popitem(last=False)
        while len(table) >= _MSG_DEDUP_MAX:
            table.popitem(last=False)
        key = (self._rate_key(peer), src.raw)
        count, since = table.get(key, (0, now))
        if count >= _E2E_RATE_PER_SENDER:
            return False
        if not self._gossip_allowed(self._e2e_rate, peer, _E2E_RATE_WINDOW,
                                    _E2E_RATE_MAX, plane="e2e handshake"):
            return False
        table[key] = (count + 1, since)
        return True

    def _e2e_keep_replaced_attempt(self, target: NodeID) -> None:
        """Keep the attempt this new one replaces answerable a little longer.

        Called by every retry, before it overwrites the pending state. What it
        buys is the slow answer: the far end acted on the handshake it received,
        so its reply is the only thing that can decrypt what it has already sent
        us."""
        nonce = self._e2e_pending_nonce.get(target)
        secret = self._e2e_pending_kem.get(target)
        if nonce is None or secret is None:
            return
        now = time.monotonic()
        for key in [k for k, (_, exp) in self._e2e_replaced_kem.items()
                    if exp <= now]:
            del self._e2e_replaced_kem[key]
        while len(self._e2e_replaced_kem) >= _E2E_ATTEMPT_MAX:
            self._e2e_replaced_kem.popitem(last=False)
        self._e2e_replaced_kem[(target.raw, nonce)] = (secret,
                                                       now + _E2E_ATTEMPT_TTL)

    def _e2e_attempt_secret(self, src: NodeID, nonce: bytes) -> bytes | None:
        """The ML-KEM secret waiting for this answer, without consuming it.

        The attempt in flight, or one a retry has since replaced: a peer answers
        whichever handshake reached it, and a slow answer is still the answer to
        something we sent.

        A replaced attempt only ever *fills a gap*. With a session already live,
        taking an older key would be reinstalling a session with no proof the
        peer holds it — the poisoning this file refuses on the responder side
        too (gotchas §5)."""
        if self._e2e_pending_nonce.get(src) == nonce:
            return self._e2e_pending_kem.get(src)
        entry = self._e2e_replaced_kem.get((src.raw, nonce))
        if entry is None or src in self._e2e_sessions:
            return None
        secret, expires = entry
        if expires <= time.monotonic():
            del self._e2e_replaced_kem[(src.raw, nonce)]
            return None
        return secret

    def _e2e_drop_attempts(self, src: NodeID) -> None:
        """Forget every handshake attempt still waiting on this peer's answer."""
        self._e2e_pending_nonce.pop(src, None)
        self._e2e_pending_kem.pop(src, None)
        for key in [k for k in self._e2e_replaced_kem if k[0] == src.raw]:
            del self._e2e_replaced_kem[key]

    def _e2e_rekey_store(self, src: NodeID, candidate: SessionKey) -> None:
        """Park a responder-side re-key candidate, bounded and TTL'd."""
        now = time.monotonic()
        for nid in [n for n, (_, exp) in self._e2e_rekey.items() if exp <= now]:
            del self._e2e_rekey[nid]
        if src in self._e2e_rekey:
            self._e2e_rekey[src] = (candidate, now + _E2E_REKEY_TTL)
            return
        if len(self._e2e_rekey) >= _E2E_REKEY_MAX:
            oldest = min(self._e2e_rekey, key=lambda n: self._e2e_rekey[n][1])
            del self._e2e_rekey[oldest]
        self._e2e_rekey[src] = (candidate, now + _E2E_REKEY_TTL)

    def _e2e_rekey_get(self, src: NodeID) -> SessionKey | None:
        """Fetch a live (unexpired) re-key candidate for ``src``, if any."""
        entry = self._e2e_rekey.get(src)
        if entry is None:
            return None
        session, exp = entry
        if exp <= time.monotonic():
            del self._e2e_rekey[src]
            return None
        return session

    async def _handle_e2e_handshake_ack(self, peer: _Peer, packet: Packet) -> None:
        try:
            nonce, ciphertext, dsa_pub, chain_bytes, signature = _split_e2e(packet.payload)
        except Exception:
            return
        src = NodeID(packet.src_id)
        # Cheap gate before the signature work, as before: an answer to a nonce
        # we are not waiting on is not ours. Looked up, not consumed — a bogus
        # ACK must not be able to spend the attempt it names.
        kem_secret = self._e2e_attempt_secret(src, nonce)
        if kem_secret is None:
            return
        if NodeID.from_public_key(dsa_pub) != src:
            return
        if not self._identity.verify(nonce + ciphertext + dsa_pub, signature, dsa_pub):
            return
        try:
            cert_chain = _decode_chain(chain_bytes)
        except Exception:
            return
        if self._cert_store.verify_chain_of(src, cert_chain) is None:
            return
        self._e2e_drop_attempts(src)
        shared_secret = self._identity.kem_decapsulate(ciphertext, kem_secret)
        self._keep_e2e_session(src, SessionKey(shared_secret))
        pending = self._e2e_pending_data.pop(src, [])
        for payload in pending:
            pkt = Packet.create_encrypted(DATA, self._id.raw, src.raw, payload,
                                          self._e2e_sessions[src])
            await self._route_outbound(pkt, blocking=False)   # in a receive loop
        self._persist_state()

    def _refuse_handshake(self, packet: Packet, reason: str) -> None:
        """Record why a handshake was refused.

        Refusing costs nothing and says nothing, and that combination is what
        makes a mesh that will not connect impossible to read: the far end
        retries, every attempt is dropped at one of a dozen tests, and no test
        leaves a trace. The packet is still dropped with no side effect — what
        changes is that an operator can ask which test, and be told.

        Counted per reason, never per peer: the reasons are this file's own
        words, so nothing a peer sends can make this grow."""
        record = self._handshake_refusals.get(reason)
        if record is None:
            while len(self._handshake_refusals) >= _REFUSALS_KEPT:
                self._handshake_refusals.popitem(last=False)
            record = self._handshake_refusals[reason] = {"count": 0}
        record["count"] += 1
        # Throttled per reason, for the reason the book is counted per reason:
        # the words are ours, the rate is whoever is dialling.
        self._log_throttled(("refused", reason), "handshake refused",
                            level=logbook.WARN, topic="handshake",
                            reason=reason[:120],
                            src=bytes(packet.src_id).hex()[:16])
        record["at"] = time.time()
        self._activity.note("refused", "handshake refused: " + reason)
        try:
            record["peer"] = packet.src_id.hex()
        except Exception:
            record["peer"] = ""
        self._handshake_refusals.move_to_end(reason)
        # Reachability, not links: nothing about a link changed — something
        # failed to *become* one. The stream's own throttle bounds what a peer
        # hammering the door can cost the console.
        self._note_change("reach")

    def handshake_refusals(self) -> list[dict]:
        """What this node has refused, most recent first — for the console."""
        rows = [{"reason": reason, **record}
                for reason, record in self._handshake_refusals.items()]
        rows.reverse()
        return rows

    async def _handle_handshake(self, peer: _Peer, packet: Packet) -> None:
        if peer.authenticated_id is not None:
            return          # not a refusal: this link is already up
        if peer.pending_challenge is None:
            return self._refuse_handshake(packet, "no challenge was pending")
        # This handler is reachable on an *unauthenticated* link, and a failed
        # attempt clears neither guard above, so the same connection may try
        # again. Order the work accordingly: slice the payload, rule it out
        # with two SHA-256s, verify the one signature that binds it to our
        # challenge, and only then parse the chain — which verifies a
        # post-quantum signature per certificate in it.
        try:
            kem_pub, bob_dsa_pub, chain_bytes, signature = _split_handshake(
                packet.payload)
        except Exception:
            return self._refuse_handshake(packet, "handshake was malformed")
        claimed_id = NodeID.from_public_key(bob_dsa_pub)
        if claimed_id != NodeID(packet.src_id):
            return self._refuse_handshake(
                packet, "the id claimed is not the hash of the key presented")
        if claimed_id == self._id:
            # An address of ours answered: we dialled ourselves. Nothing here is
            # hostile — our own store holds our own id as a root, so without this
            # the handshake *succeeds*, and the node counts itself among the
            # nodes it is connected to. It cost two ML-DSA verifications, an
            # ML-KEM encapsulation and ~27 kB per attempt in a real trace.
            return self._refuse_handshake(packet, "the identity presented is our own")
        # A node we hold as hostile does not get a fresh link. Placed here on
        # purpose: after the two SHA-256s that prove which identity is asking,
        # and before the post-quantum verification, so the refusal costs us
        # almost nothing and reconnecting is not a way to reset an allowance.
        if self._reputation.is_hostile(claimed_id):
            # Said to whoever runs this node and never to the peer.
            return self._refuse_handshake(
                packet, "this node is held as hostile here"
                if not peer.invite_accepted else
                "an invited node is held as hostile here; its invitation was "
                "not used up")
        if not peer.note_handshake_attempt():
            return self._refuse_handshake(packet, "this link had used its tries")
        if not self._identity.verify(peer.pending_challenge + kem_pub + bob_dsa_pub,
                                     signature, bob_dsa_pub):
            return self._refuse_handshake(
                packet, "the signature did not match our challenge")
        try:
            chain = _decode_chain(chain_bytes)
        except Exception:
            return self._refuse_handshake(packet, "the certificate chain was malformed")

        issued_cert: Certificate | None = None
        if peer.invite_accepted:
            code = peer.invite_code
            # The one place a code is bound to somebody: the key has just been
            # proved, and nothing between here and the certificate awaits.
            if code is not None and not self._invite.reserve(code, claimed_id.raw):
                return self._refuse_handshake(
                    packet, "its invitation was already used by another node")
            issued_cert = self._invite.certificate(code)
            if issued_cert is None:
                issued_cert = self._identity.issue_cert(claimed_id, bob_dsa_pub)
                self._invite.keep_certificate(code, issued_cert)
            self._cert_add(issued_cert)
        else:
            if not chain:
                return self._refuse_handshake(packet, "no certificate chain was presented")
            anchor = self._cert_store.verify_chain_of(claimed_id, chain)
            if anchor is None:
                return self._refuse_handshake(
                    packet, "the certificate chain reaches no root we trust"
                    if chain[0].subject_id == claimed_id else
                    "the certificate chain belongs to another node")
            for cert in chain:
                self._cert_add(cert)

        peer.authenticated_id = claimed_id
        peer.admitted_by = tuple(chain if issued_cert is None else [issued_cert])
        peer.dsa_pub = bob_dsa_pub
        ciphertext, shared_secret = self._identity.kem_encapsulate(kem_pub)
        peer.session = SessionKey(shared_secret)

        # Answer before anything else. A peer that has just proved who it is is
        # owed its half of the handshake, and every line below this send is
        # bookkeeping that can fail, reorder, or — as the duplicate-link
        # collapse once did — close the very link the answer goes down. When
        # that happened the far end saw a CHALLENGE, sent a HANDSHAKE, and
        # waited forever for an ACK nobody was going to send.
        dsa_pub      = self._identity.dsa_public_key
        server_chain = self._cert_store.get_chain_to_root(self._id) or []
        signature    = self._identity.sign(peer.pending_challenge + ciphertext + dsa_pub)
        payload      = _encode_handshake_ack(ciphertext, dsa_pub, server_chain,
                                             issued_cert, signature)
        peer.pending_challenge = None
        ack = Packet.create(HANDSHAKE_ACK, self._id.raw, packet.src_id, payload)
        await peer.send(ack)

        self._note_punch_link_up(peer)
        self._activity.note("link", "link up with " + claimed_id.raw.hex()[:16])
        self._log_link_up(peer, "answered its handshake")
        self._routing.add(claimed_id, [], bob_dsa_pub)
        kept = self._collapse_redundant_links(peer)
        if self._traffic:
            self._apply_traffic_profiles()
        self._stop_chasing(peer.authenticated_id)
        self._note_change("links")
        self._note_change("nodes")
        self._wake_neighbor_maintenance()
        self._wake_e2e_retry()
        if kept:
            # Say what we speak again, now that the link is authenticated. The
            # pre-auth announcement was unsigned — a machine in the middle could
            # have stripped names from it — and this one is the record that counts.
            # Stripping can only ever take away an optional plane, never a check,
            # which is why nothing security-critical is negotiable.
            self._spawn_bounded(self._announce_capabilities(peer))
            # …and what cadences we can probe this link on. It goes out here,
            # once, because the window is a property of this node and not of
            # its mood: the only thing that re-proposes is an operator moving
            # it (`set_keepalive_bounds`), and that re-proposal leaves before
            # anything probes at the new rate.
            self._spawn_bounded(self._announce_keepalive(peer))
            self._schedule_catalog_sync(peer)  # catch this peer up on known apps
            self._schedule_release_sync(peer)  # …and on known releases
            self._schedule_pseudo_sync(peer)   # …and on who is called what
            self._schedule_package_sync(peer)  # …and on who publishes what
            self._schedule_revocation_sync(peer)  # …and on who is no longer vouched for
        # This peer connected to us (server side) and authenticated → positive,
        # zero-cost evidence that we are reachable on this transport. Never let
        # this observability bookkeeping break the handshake (zero crash).
        if not peer.is_client_side:
            try:
                scheme = self._peer_scheme(peer)
                if scheme is not None:
                    self._inbound_schemes.add(scheme)
                    # From off our networks it says more, but not which address
                    # or port was dialled: a router may forward another one. It
                    # is a reason to ask, and here is somebody to ask.
                    if self._off_our_networks(peer) and self._autonat_due():
                        self._ask_autonat_soon()
            except Exception:
                pass
        # Either way there may now be somebody worth asking, which is the one
        # thing `_autonat_loop` cannot find out for itself without polling.
        self._wake_autonat()
        self._persist_state()  # persist the newly-known peer for restart recovery
        # Tell the peer the source IP we saw — that's their public address.
        observed = medium.remote_ip(peer.transport)
        if observed and _is_ip_address(observed):
            try:
                await peer.send(Packet.create(OBSERVED_ADDR, self._id.raw,
                                              packet.src_id, observed.encode("ascii")))
            except Exception:
                pass

    @staticmethod
    def _chain_holds(chain: list[Certificate], subject: NodeID) -> bool:
        """Does ``chain`` run unbroken from ``subject`` to a self-signed root?

        `CertStore.verify_chain` with the anchor left out: a joiner is about to
        adopt that anchor, so it cannot ask whether it already trusts it. Every
        signature was checked when the chain was parsed."""
        if chain[0].subject_id != subject or not chain[-1].is_self_signed:
            return False
        return (not any(cert.is_expired() for cert in chain)
                and all(low.issuer_id == high.subject_id
                        and low.issuer_pub == high.subject_pub
                        for low, high in zip(chain, chain[1:])))

    async def _handle_handshake_ack(self, peer: _Peer, packet: Packet) -> None:
        if peer.pending_kem_secret is None:
            return          # not a refusal: nothing was in flight on this link
        if peer.received_challenge is None:
            return self._refuse_handshake(packet, "no challenge of ours was answered")
        try:
            ciphertext, alice_dsa_pub, server_chain, issued_cert, signature = (
                _decode_handshake_ack(packet.payload)
            )
        except Exception:
            return self._refuse_handshake(packet, "the answer was malformed")
        if not self._identity.verify(peer.received_challenge + ciphertext + alice_dsa_pub,
                                     signature, alice_dsa_pub):
            return self._refuse_handshake(
                packet, "the answer's signature did not match our challenge")
        if NodeID.from_public_key(alice_dsa_pub) != NodeID(packet.src_id):
            return self._refuse_handshake(
                packet, "the answering id is not the hash of the key presented")
        server_id = NodeID(packet.src_id)
        # Proved, from here on: the signature above is over our own challenge
        # and the id derives from the key that made it. Recorded before the
        # refusals below so the dialler can name what it reached.
        peer.answered_as = server_id
        if server_id == self._id:
            # The address we dialled is one of ours. Both ends of that link are
            # this node, so both handlers must refuse it — the server half alone
            # would still leave this half holding a link whose authenticated id
            # is our own, which every count of "nodes connected" would believe.
            return self._refuse_handshake(packet, "the identity presented is our own")
        if peer.expected_id is not None and server_id != peer.expected_id:
            # We dialled one node and another answered — two nodes behind one
            # public IP, most often. The dialler drops this link either way, and
            # past this point it would first come up as a link to whoever
            # answered, catch-up burst and redundant close included. Ending it
            # here costs the handshake and nothing else.
            return self._refuse_handshake(
                packet, "the address answered as another node than the one dialled")

        # Before anything is adopted: an answer whose key cannot be opened is a
        # join that failed, and a failed join must leave nothing behind.
        try:
            shared_secret = self._identity.kem_decapsulate(
                ciphertext, peer.pending_kem_secret)
        except Exception:
            return self._refuse_handshake(
                packet, "the session key in the answer could not be opened")

        # Adopting a root is the one irreversible thing a handshake can do to
        # this node: from then on every chain anchored there authenticates. So
        # the branch is chosen by OUR record of having presented a code, never
        # by the answer carrying a certificate — the peer writes that field, and
        # it knows our public key (we just sent it), so it can always forge one.
        # Without this test, every address we dial — and we dial addresses
        # learned from gossip — could plant a trust anchor.
        if issued_cert is not None and peer.joined_by_invite:
            if issued_cert.issuer_id != server_id:
                return self._refuse_handshake(
                    packet, "the certificate we were issued names another issuer")
            if issued_cert.subject_id != self._id:
                return self._refuse_handshake(
                    packet, "the certificate we were issued names another subject")
            if (issued_cert.is_expired()
                    or self._cert_store.is_revoked(issued_cert)):
                return self._refuse_handshake(
                    packet, "the certificate we were issued is not valid here; "
                            "check this machine's clock")
            if server_chain and not self._chain_holds(server_chain, server_id):
                return self._refuse_handshake(
                    packet, "the inviter's own certificate chain does not hold")
            for cert in server_chain:
                self._cert_add(cert)
            if server_chain:
                last = server_chain[-1]
                if last.is_self_signed:
                    self._trust_root(last.subject_id)
            self._cert_add(issued_cert)
            # On disk, with the address that let us in, before the link counts
            # as up and before a byte leaves on it.
            self._routing.add(server_id,
                              [peer.remote_addr] if peer.remote_addr
                              and _validate_uri(peer.remote_addr) else [],
                              alice_dsa_pub, verified=True)
            await self._keep_membership()
        else:
            if not server_chain:
                return self._refuse_handshake(
                    packet, "the answer presented no certificate chain")
            anchor = self._cert_store.verify_chain_of(server_id, server_chain)
            if anchor is None:
                return self._refuse_handshake(
                    packet, "the answer's chain reaches no root we trust"
                    if server_chain[0].subject_id == server_id else
                    "the answer's chain belongs to another node")
            for cert in server_chain:
                self._cert_add(cert)

        peer.authenticated_id = server_id
        peer.admitted_by = tuple(server_chain)
        peer.dsa_pub = alice_dsa_pub
        self._activity.note("link", "link up with " + server_id.raw.hex()[:16])
        self._log_link_up(peer, "our handshake was answered")
        self._note_punch_link_up(peer)
        # Record the address we dialled so this peer is reconnectable after a
        # restart (validated before advertising it to anyone else).
        addrs = ([peer.remote_addr]
                 if peer.remote_addr and _validate_uri(peer.remote_addr) else [])
        # Proof of the address too, when it is one we dialled: a punched link
        # runs to a mapping in a NAT, which is nobody's address tomorrow.
        self._routing.add(server_id, addrs, alice_dsa_pub,
                          verified=(peer.expected_id is not None
                                    or peer.joined_by_invite))
        peer.session          = SessionKey(shared_secret)
        peer.pending_kem_secret = None
        kept = self._collapse_redundant_links(peer)
        if self._traffic:
            self._apply_traffic_profiles()
        self._stop_chasing(peer.authenticated_id)
        self._note_change("links")
        self._note_change("nodes")
        self._wake_neighbor_maintenance()
        self._wake_e2e_retry()
        if kept:
            # Say what we speak again, now that the link is authenticated. The
            # pre-auth announcement was unsigned — a machine in the middle could
            # have stripped names from it — and this one is the record that counts.
            # Stripping can only ever take away an optional plane, never a check,
            # which is why nothing security-critical is negotiable.
            self._spawn_bounded(self._announce_capabilities(peer))
            # …and what cadences we can probe this link on. It goes out here,
            # once, because the window is a property of this node and not of
            # its mood: the only thing that re-proposes is an operator moving
            # it (`set_keepalive_bounds`), and that re-proposal leaves before
            # anything probes at the new rate.
            self._spawn_bounded(self._announce_keepalive(peer))
            self._schedule_catalog_sync(peer)  # catch this peer up on known apps
            self._schedule_release_sync(peer)  # …and on known releases
            self._schedule_pseudo_sync(peer)   # …and on who is called what
            self._schedule_package_sync(peer)  # …and on who publishes what
            self._schedule_revocation_sync(peer)  # …and on who is no longer vouched for
        self._persist_state()  # persist the newly-known peer for restart recovery

    # -----------------------------------------------------------------------
    # Capability negotiation
    # -----------------------------------------------------------------------

    async def _announce_capabilities(self, peer: '_Peer') -> None:
        """Tell one link what this build can speak. Never fatal: a link that
        cannot carry the announcement is a link, not an error."""
        try:
            await peer.send(Packet.create(CAPABILITIES, self._id.raw,
                                          _BROADCAST_ID,
                                          features.encode(features.SPOKEN)))
        except Exception:
            pass

    async def _handle_capabilities(self, peer: '_Peer', packet: Packet) -> None:
        """A peer says what it speaks.

        Reachable **before** authentication, on purpose: the point of the
        negotiation is to know what to send during the join itself, and there is
        nothing here worth protecting — the record names planes of the protocol,
        contains no secret, and grants nothing. It is still parsed like any
        hostile input, and it is bounded before it is parsed.

        A second announcement arrives once the link is authenticated, and that
        one is the record that counts: until then the claim is unsigned, so a
        machine in the middle could strip names from it. That can only ever take
        *away* optional planes — never a check, never a verification, never an
        authorisation — which is the whole reason nothing security-critical is
        allowed to be negotiable."""
        if len(packet.payload) > _FEATURES_MAX:
            return self._charge_abuse(peer)
        theirs = features.decode(packet.payload)
        if theirs is None:
            return self._charge_abuse(peer)
        changed = peer.agreed
        peer.features = theirs
        peer.agreed = features.agree(theirs)
        # This is the moment a link can first be known to be bundleable: the
        # handshake proved who is there, and only this record says what it can
        # speak. Re-forming here rather than waiting for the sweep is what makes
        # a second link start being measured within a probe instead of within
        # twenty seconds.
        #
        # Only for a link that has authenticated, and only when the record
        # actually said something new. This handler is reachable pre-auth by
        # design, so an unauthenticated peer re-announcing in a loop would
        # otherwise buy a walk of every link and a keepalive wake per packet.
        if peer.authenticated_id is not None and peer.agreed != changed:
            self._update_bundles()
            self._wake_keepalive()

    def peer_speaks(self, peer: '_Peer', feature: str) -> bool:
        """May we use ``feature`` with this peer?

        **Silence means yes.** A peer that has announced nothing is not a peer
        with no features, it is one from before this existed, and it must keep
        receiving exactly what it received before. Reading absence as refusal
        would have made the negotiation an upgrade that cuts off everyone who
        has not taken it — which is the failure it is meant to prevent."""
        return peer.agreed is None or feature in peer.agreed

    def negotiation_status(self) -> list[dict]:
        """What each live link agreed to, for the console."""
        rows = []
        for peer in self._peers:
            if peer.authenticated_id is None:
                continue
            rows.append({
                "node": peer.authenticated_id.raw.hex(),
                "announced": peer.features is not None,
                "shared": sorted(peer.agreed) if peer.agreed else [],
                # What they have and we do not: the honest reading of a node
                # that is ahead of us, or one that is simply not us.
                "theirs_only": (sorted(peer.features - features.SPOKEN)
                                if peer.features else []),
                "ours_only": (sorted(features.SPOKEN - peer.features)
                              if peer.features else []),
            })
        return rows

    # -----------------------------------------------------------------------
    # Certificate renewal
    # -----------------------------------------------------------------------

    def _ensure_cert_renewal(self) -> None:
        if self._cert_task is None or self._cert_task.done():
            self._cert_task = asyncio.create_task(self._cert_renewal_loop())

    async def _stop_cert_renewal(self) -> None:
        task = self._cert_task
        self._cert_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _cert_renewal_loop(self) -> None:
        """Keep our own membership alive, and forget the certificates that are
        not.

        Never raises: this loop dying is the outage it exists to prevent, and it
        would be invisible until the day the chain expired."""
        job = self._activity.register(
            "cert-renewal",
            "asks our issuer for a fresh membership well before ours runs out",
            "a 6 h timer")
        await asyncio.sleep(_CERT_RENEW_FIRST)
        while self._running:
            try:
                await self._renew_own_membership()
                await self._compact_own_chain()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass          # a sweep that fails is retried at the next tick
            job.ran()
            # A chain still waiting to be shortened is asked about again when
            # its next ask is due, never later than the renewal tick.
            wait = _CERT_RENEW_TICK
            if self._compact_pending():
                wait = min(wait, max(60.0, self._compact_not_before
                                     - time.monotonic()))
            await asyncio.sleep(wait)

    async def _renew_own_membership(self) -> bool:
        """Ask our issuer for a fresh certificate when ours is running out.

        The asking has to happen **while the chain still verifies**: a node whose
        membership has expired cannot authenticate to anybody, so it has no link
        left to ask on and no relay willing to carry for it. That is why the
        window is a month and the sweep is six-hourly — by the time it matters,
        the node has had sixty chances. Past expiry the only way back in is a
        fresh invitation, which is the same thing as saying an expired
        membership really is one.

        **Every** membership we hold is renewed, not only the one our shortest
        chain runs through. A member a root signed directly also keeps the
        certificate its inviter signed: if the root is gone, the chain through
        the inviter is still alive and `get_chain_to_root` falls back to it. Kept
        alive by the inviter alone, it makes the root something a member uses
        rather than something it depends on.

        Returns whether a request went out."""
        if self._cert_store.prune_expired():
            self._note_cert_change()
        now = int(time.time())
        newest: dict[bytes, Certificate] = {}
        for cert in self._cert_store.certs_for(self._id):
            # A self-signed one means we are our own root: nobody issued it, so
            # there is nothing to renew and nobody to ask.
            if (cert.is_self_signed or not cert.expires_at or cert.is_expired(now)
                    or self._cert_store.is_revoked(cert)):
                continue
            held = newest.get(cert.issuer_id.raw)
            if held is None or cert.expires_at > held.expires_at:
                newest[cert.issuer_id.raw] = cert
        asked = False
        for cert in newest.values():
            if cert.expires_at - now > _CERT_RENEW_WINDOW:
                continue
            await self._route_outbound(
                Packet.create(CERT_RENEW, self._id.raw, cert.issuer_id.raw,
                              cert.serialize()))
            asked = True
        return asked

    def _compact_pending(self) -> bool:
        chain = self._cert_store.get_chain_to_root(self._id)
        return bool(chain) and len(chain) > 2 and not chain[0].is_self_signed

    async def _compact_own_chain(self) -> bool:
        """Ask an ancestor to sign us directly when our chain is longer than two.

        Our certificate is signed by whoever invited us, theirs by whoever
        invited them, and so on up to the root: one post-quantum certificate,
        ~7 kB, per generation of invitations. Past a few generations a chain no
        longer fits a routing answer, and past `_ENTRY_CHAIN_MAX` nobody accepts
        it at all. The root re-signs a member whose chain verifies to it, so the
        chain stays two long however the mesh grew (`lineage.py`).

        The root first, because it gives the shortest chain; but nothing here
        depends on it. A root that does not answer is followed by the next
        ancestor down, which shortens the chain less but still stops it
        growing, and after a whole round of silence the asking backs off to
        `_COMPACT_RETRY_MAX`. Whoever signs keeps the lineage and passes
        revocations on, so no single node holds the mesh's memberships up.

        Sent as a `CERT_RENEW` so a relay too old to know of it still carries
        it; an ancestor too old to serve it reads a certificate that is not its
        own and drops it. Returns whether a request went out."""
        chain = self._cert_store.get_chain_to_root(self._id)
        if not chain or len(chain) <= 2 or chain[0].is_self_signed:
            self._compact_misses, self._compact_not_before = 0, 0.0
            return False
        now = time.monotonic()
        if now < self._compact_not_before:
            return False
        payload = _COMPACT_MAGIC + _encode_chain(chain)
        if len(payload) > _COMPACT_MAX:
            return False
        # chain = [us, our inviter, its inviter, ..., root]: the ones that can
        # shorten it are the inviter's inviter and everyone above, root first.
        candidates = [cert.subject_id for cert in reversed(chain[2:])]
        target = candidates[self._compact_misses % len(candidates)]
        rounds = self._compact_misses // len(candidates)
        self._compact_misses += 1
        self._compact_not_before = now + min(_COMPACT_RETRY * (2 ** min(rounds, 16)),
                                             _COMPACT_RETRY_MAX)
        self._compact_asked_at, self._compact_asked_to = now, target
        await self._route_outbound(
            Packet.create(CERT_RENEW, self._id.raw, target.raw, payload))
        return True

    async def _serve_chain_compaction(self, packet: Packet) -> None:
        """A member below us asks to be signed by us directly.

        The root, or any ancestor above the member's own inviter whose chain is
        shorter than what it would replace. Hands out nothing the chain did not
        already prove: it verifies to a root we trust, through issuers none of
        which is revoked, and we are one of them, so we vouched — transitively —
        for the member already. The certificate we sign binds
        the member's id to its own key, which only the key's holder can use — a
        request sent under somebody else's id buys them nothing.

        What it does change is revocation: a chain signed by us runs through
        nobody, so we remember who it ran through before (`lineage`) and pass
        their revocations on (`_cascade_revocation`). A full book refuses: the
        member keeps its long chain rather than becoming unrevocable."""
        raw = packet.payload
        if len(raw) > _COMPACT_MAX:
            return
        try:
            chain = _decode_chain(raw[len(_COMPACT_MAGIC):])
        except Exception:
            return
        if len(chain) <= 2:
            return          # already signed by its root: nothing to shorten
        member = chain[0]
        if member.is_self_signed or member.subject_id != NodeID(packet.src_id):
            return          # only the subject may ask for its own
        if self._cert_store.verify_chain(chain) is None:
            return          # a chain that does not hold, or not to a root we trust
        if self._cert_store.took_back(self._id, member):
            # Its chain through somebody else still holds. That is theirs to
            # say; signing it ourselves would undo what we said.
            return
        # We must be on it — above the member's own inviter, or there is
        # nothing to shorten — and our own chain must make it shorter.
        position = next((index for index, cert in enumerate(chain[1:], 1)
                         if cert.subject_id == self._id), None)
        if position is None or position < 2:
            return
        ours = self._cert_store.get_chain_to_root(self._id)
        if not ours or len(ours) + 1 >= len(chain):
            return
        ancestors = [chain[index].subject_id.raw for index in range(1, position)]
        if not self._claim_renewal(member.subject_id):
            return
        if not self._cert_store.lineage.record(member.subject_id.raw, ancestors):
            return
        fresh = self._identity.issue_cert(member.subject_id, member.subject_pub)
        self._cert_add(fresh)
        self._note_cert_change()
        await self._route_outbound(
            Packet.create(CERT_RENEWED, self._id.raw, packet.src_id,
                          fresh.serialize()),
            blocking=False)   # we are inside a receive loop

    def _compaction_answer(self, cert: Certificate) -> bool:
        """Is ``cert`` the answer to the compaction we asked for, from the
        ancestor we asked?"""
        asked = self._compact_asked_at
        if asked is None or time.monotonic() - asked > _COMPACT_ANSWER:
            return False
        return cert.issuer_id == self._compact_asked_to

    def _cascade_revocation(self, subject: NodeID, issuer: NodeID) -> int:
        """Pass a revocation on to the members we signed directly below it.

        A member whose original chain ran through ``subject`` would have lost
        its membership with it; one we compacted would not, so we revoke ours.
        And ``subject`` itself, when the revocation comes from one of the
        issuers its chain ran through: that issuer could already take it out by
        revoking its own invitee, which is the authority this keeps, not a new
        one. Returns how many we revoked."""
        book = self._cert_store.lineage
        if not len(book):
            return 0
        revoked = 0
        if issuer != self._id and issuer.raw in book.ancestors(subject.raw):
            revoked += self._take_back(subject)
        if self._cert_store.get_chain_to_root(subject) is not None:
            return revoked  # a member by another hand, and so is who it invited
        below = book.descendants(subject.raw)
        book.forget(subject.raw)
        for raw in below:
            revoked += self._take_back(NodeID(raw))
        self._note_cert_change()
        return revoked

    def _take_back(self, member: NodeID) -> bool:
        """Revoke the membership we signed for ``member``, and say so."""
        self._cert_store.lineage.forget(member.raw)
        if member == self._id:
            return False
        try:
            record = revocation.build(member, self._identity.dsa_public_key,
                                      self._identity.sign)
        except (ValueError, TypeError):
            return False
        parsed = self._cert_store.revoke(record, self._identity.verify)
        if parsed is None:
            return False
        self._note_cert_change()
        self._announce_revocation(record)
        self._act_on_revocation(parsed)
        return True

    def _claim_renewal(self, subject: NodeID) -> bool:
        """One renewal served per subject per `_CERT_RENEW_MIN_GAP`.

        Per subject and not per link: the work is an ML-DSA signature spent on
        an identity, and a peer that drops the connection and dials again must
        not buy itself a fresh allowance — which is exactly the hole the invite
        lockout had before it was counted node-wide."""
        now = time.monotonic()
        last = self._renewals_served.get(subject.raw)
        if last is not None and now - last < _CERT_RENEW_MIN_GAP:
            return False
        self._renewals_served[subject.raw] = now
        while len(self._renewals_served) > _CERT_RENEW_TRACKED:
            self._renewals_served.pop(next(iter(self._renewals_served)), None)
        return True

    async def _handle_cert_renew(self, peer: '_Peer', packet: Packet) -> None:
        """A node we certified asks us to sign the same binding again.

        This hands out no authority we have not already handed out. Everything
        the new certificate says is fixed by the old one: the subject, its key,
        and us as the issuer — and `Certificate.deserialize` refuses one whose
        ids do not derive from its keys or whose signature does not check, so
        `issuer_id == our id` is proof we signed it ourselves.

        What it does cost is one post-quantum signature and a routed reply, so
        the request is bounded before it is parsed and rate limited per subject
        afterwards. Anything refused is dropped in silence — the sender is
        typically several hops away, and the peer that handed us the packet only
        relayed it, so there is nobody here to charge for it."""
        if packet.payload.startswith(_COMPACT_MAGIC):
            return await self._serve_chain_compaction(packet)
        if len(packet.payload) > _CERT_RENEW_MAX:
            return
        try:
            cert = Certificate.deserialize(packet.payload)
        except Exception:
            return
        if cert.issuer_id != self._id or cert.is_self_signed:
            return          # not a binding of ours to re-make
        if cert.subject_id != NodeID(packet.src_id):
            return          # only the subject may ask for its own
        if self._cert_store.is_revoked(cert):
            return          # we took it back: a new date would give it again
        # An expired membership is not renewed. It is how a node that left stops
        # being a member, and re-signing one would be a readmission with no
        # human anywhere in it — the way back in is an invitation.
        remaining = cert.expires_at - int(time.time())
        if not cert.expires_at or remaining <= 0 or remaining > _CERT_RENEW_ACCEPT:
            return
        if not self._claim_renewal(cert.subject_id):
            return
        fresh = self._identity.issue_cert(cert.subject_id, cert.subject_pub)
        self._cert_add(fresh)
        await self._route_outbound(
            Packet.create(CERT_RENEWED, self._id.raw, packet.src_id,
                          fresh.serialize()),
            blocking=False)   # we are inside a receive loop

    async def _handle_cert_renewed(self, peer: '_Peer', packet: Packet) -> None:
        """Our issuer answered.

        Taken only if it renews the binding we already had: us as the subject,
        our own key, and an issuer that has certified us before. An unsolicited
        certificate from a stranger authenticates nothing anyway — it anchors on
        a root we do not trust — but absorbing one would let any node fill our
        own bounded slot list with certificates we can never present."""
        if len(packet.payload) > _CERT_RENEW_MAX:
            return
        try:
            cert = Certificate.deserialize(packet.payload)
        except Exception:
            return
        if cert.subject_id != self._id or cert.is_self_signed:
            return
        if cert.subject_pub != self._identity.dsa_public_key:
            return
        if cert.issuer_id != NodeID(packet.src_id):
            return
        if (not any(held.issuer_id == cert.issuer_id
                    for held in self._cert_store.certs_for(self._id))
                and not self._compaction_answer(cert)):
            return          # an issuer that never certified us is not renewing
        if self._cert_add(cert):
            self._note_change("nodes")

    # -----------------------------------------------------------------------
    # Revocation
    # -----------------------------------------------------------------------

    async def _handle_cert_revoke(self, peer: '_Peer', packet: Packet) -> None:
        """A signed "I no longer vouch for this node", from its issuer.

        Absorbed and passed on only when it tells us something new, so the
        epidemic dies out instead of circulating for ever — the same shape as a
        pseudo claim, and charged the same way: an honest relay verifies before
        re-sending, so whoever hands us an unverifiable one either forged it or
        forwarded without looking."""
        if not self._revoke_allowed(peer):
            return
        raw = packet.payload
        if not raw or len(raw) > _REVOCATION_MAX:
            return self._charge_abuse(peer)
        parsed = self._cert_store.revoke(raw, self._identity.verify)
        if parsed is None:
            # Either it does not verify — the peer's fault — or we already knew,
            # which is the ordinary end of an epidemic and nobody's fault.
            if revocation.parse(raw, self._identity.verify) is None:
                self._charge_abuse(peer)
            return
        self._note_cert_change()
        # A stranger's is kept — its certificate may reach us later — and goes
        # no further: nobody we could pass it to is better placed to use it.
        if parsed["known"]:
            self._announce_revocation(raw, exclude=peer)
        self._act_on_revocation(parsed)

    def _announce_revocation(self, raw: bytes,
                             exclude: '_Peer | None' = None) -> None:
        """Choose who to pass it on to **now**, send in the background.

        The order matters and the choosing does too. Enforcing a revocation
        tears down every link to the node it names, so a fan-out list computed
        when the background task finally ran could be empty — on a node whose
        only link *was* that node, the revocation died where it was issued and
        nobody else ever heard. Picking the peers synchronously, before
        enforcement, is what makes "revoke and disconnect" survive being the
        same act."""
        targets = self._gossip_targets(exclude, _GOSSIP_FANOUT, features.REVOKE)
        if not targets:
            return          # nobody to tell yet; the next peer to authenticate
                            # gets it from `_schedule_revocation_sync`
        self._spawn_bounded(self._gossip_revocation(raw, targets))

    async def _gossip_revocation(self, raw: bytes, targets) -> None:
        # Re-stamped to us at each hop, so the next node's direct-type gate
        # (src_id must be the immediate sender) accepts it.
        pkt = Packet.create(CERT_REVOKE, self._id.raw, _BROADCAST_ID, raw)
        for p in targets:
            try:
                await p.send(pkt)
            except Exception:
                pass

    def _act_on_revocation(self, parsed: dict) -> None:
        """Do what a revocation just accepted takes back, and nothing more.

        Its signature proves who speaks. Whether they had a say about this node
        is ours to check: anybody can sign "I no longer vouch for X", and
        cutting X off on that word let one member isolate any node it named,
        over and over. So the node goes when the statement reaches a
        certificate or a lineage we know **and** leaves it no other chain, and
        a link goes when it was opened on what has just been voided."""
        subject = parsed["subject_id"]
        store = self._cert_store
        stale = [p for p in self._peers if p.authenticated_id == subject
                 and any(store.is_revoked(cert) for cert in p.admitted_by)]
        reaches = parsed["reaches"] or bool(stale)
        if not reaches:
            return
        if store.get_chain_to_root(subject) is None:
            self._enforce_revocation(subject)
        else:
            for peer in stale:
                self._spawn_closing(self._reap_peer(
                    peer, "the membership it was opened on was revoked"))
        self._cascade_revocation(subject, parsed["issuer_id"])

    def _enforce_revocation(self, subject: NodeID) -> None:
        """This node is a member no more: end what it still holds here.

        A revocation that only changes what future handshakes decide has revoked
        nothing an attacker is currently using: the compromised node already
        holds live links, a live E2E session, and a place in our routing table.
        Same judgement as the Fleet app tearing down the shells a withdrawn
        capability had opened."""
        if subject == self._id:
            return          # nobody can revoke us out of our own store
        self._forget_e2e(subject)
        self._routing.remove(subject)
        self._invite.forget_holder(subject.raw)
        # Before the links go: reaping one enrols the node for reconnection, and
        # a node whose membership was taken back is the last one to chase.
        self._stop_chasing(subject)
        for peer in [p for p in self._peers if p.authenticated_id == subject]:
            self._spawn_closing(self._reap_peer(
                peer, "its membership was revoked"))
        self._note_change("links")
        self._note_change("nodes")

    def _schedule_revocation_sync(self, peer: '_Peer') -> None:
        """Catch a freshly authenticated peer up on what we know is revoked.

        A node that was offline for the compromise learns of it from whoever it
        reconnects to, rather than from the next handshake it wrongly accepts."""
        if not self._cert_store.revocations():
            return
        if not self.peer_speaks(peer, features.REVOKE):
            return
        try:
            self._spawn_bounded(self._sync_revocations_to(peer))
        except RuntimeError:
            pass          # no running loop (teardown) — nothing to sync

    async def _sync_revocations_to(self, peer: '_Peer') -> None:
        for raw in self._cert_store.revocations_to_share(_REVOKE_SYNC_MAX):
            try:
                await peer.send(Packet.create(CERT_REVOKE, self._id.raw,
                                              _BROADCAST_ID, raw))
            except Exception:
                return          # link gone — the next one to authenticate gets it

    def console_revoke_member(self, node_hex: str,
                              reason: int = revocation.REASON_UNSPECIFIED) -> bool:
        """Take back a membership *we* issued, and tell the network.

        Only ours to take back: the signature is what carries the statement, so
        this can never reach a node somebody else admitted. For an anchor gone
        bad the tool is `console_remove_root` — a root's certificate is
        self-signed, so there is nobody but itself entitled to revoke it."""
        try:
            subject = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if subject == self._id:
            return False
        held = self._cert_store.certs_for(subject)
        if held and not any(cert.issuer_id == self._id for cert in held):
            return False    # admitted by somebody else, and only by them
        try:
            raw = revocation.build(subject, self._identity.dsa_public_key,
                                   self._identity.sign, reason=int(reason))
        except (ValueError, TypeError):
            return False
        parsed = self._cert_store.revoke(raw, self._identity.verify)
        if parsed is None:
            return False
        self._note_cert_change()
        self._announce_revocation(raw)
        self._act_on_revocation(parsed)
        return True

    # -----------------------------------------------------------------------
    # Zero trust: what this node thinks of the nodes it talks to
    # -----------------------------------------------------------------------

    def report_abuse(self, node_id: NodeID, weight: float = 1.0,
                     reason: str = "", *,
                     kind: int = accusation.KIND_UNSPECIFIED) -> str:
        """Record that a node did something a correct one does not. Returns its
        standing afterwards (``ok`` / ``suspect`` / ``hostile``).

        The one door for the whole product: the core calls it for protocol
        violations it sees itself, and every application calls it through the
        connector when its *own* thresholds are exceeded — only chat knows what
        too many messages is, only fleet knows what too many commands is. What
        an app does not get to decide is what happens next, because weighing one
        app's complaint against another's is a node-wide judgement.

        Never for ourselves: a bug in an app must not be able to make a node
        stop serving its own operator."""
        if node_id == self._id:
            return OK
        before = self._reputation.standing(node_id)
        was_ours = self._reputation.direct_standing(node_id)
        after = self._reputation.note(node_id, weight, reason)
        if after != before:
            self._on_standing_changed(node_id, after, reason, kind)
        # Speaking is decided on its own evidence and its own crossing. It has
        # to be separate: the combined standing may have crossed on hearsay
        # long before we had seen anything, and a node whose own eyes caught up
        # afterwards would then never say so.
        self._maybe_announce(node_id, was_ours, kind)
        return after

    def _on_standing_changed(self, node_id: NodeID, standing: str,
                             reason: str, kind: int) -> None:
        """A node has just crossed a threshold. Act, quietly — and locally.

        Nothing here talks to the network, and that is the point: this is
        reached from the accusation handler too, so anything it broadcast would
        be somebody else's opinion going out under our signature. See
        `_maybe_announce`, which only `report_abuse` calls."""
        if standing == OK:
            return
        # On the board as well as in the reputation book: a peer this node has
        # decided to stop enduring is a sentence an operator wants without
        # having had the foresight to start a log first. Keyed per identity, so
        # a peer that goes on trying is one line with a count.
        short = node_id.raw.hex()[:16]
        self.log(f"a peer's standing crossed to {standing}", source="peers",
                 level=logbook.WARN, topic="abuse", node=short,
                 reason=str(reason or "")[:120],
                 score=round(self._reputation.score(node_id), 2))
        self.alert(f"standing:{short}", f"a peer is {standing}",
                   level=alerts.ERROR if standing != "suspect" else alerts.WARN,
                   source="peers", node=node_id.raw.hex(),
                   detail=str(reason or "")[:120])
        for peer in [p for p in self._peers if p.authenticated_id == node_id]:
            self._tarpit(peer)
        self._note_change("links")

    def _maybe_announce(self, node_id: NodeID, was: str, kind: int) -> None:
        """Tell the network, if what *we* saw has just crossed a threshold.

        Only what we saw ourselves, and that is a question about the evidence
        rather than about which code path we arrived on. The announcement used
        to fire on any crossing of the *combined* standing, hearsay included: a
        crowd convinced us, we re-signed their verdict under our own key, and
        our neighbours counted us as one more independent accuser. One node's
        opinion became as many as there are hops — which is exactly the number
        the receiver is trying to count.

        A witness the operator designated is believed here as if we had seen it
        (its word goes in the direct bucket), and is still not repeated under
        our name: our neighbours did not designate it, and to them our signature
        would be a second independent observation of one event."""
        direct = self._reputation.direct_standing(node_id)
        if direct == OK or direct == was:
            return
        if self._gossip_abuse and self._claim_accusation(node_id):
            self._announce_accusation(node_id, direct, kind)

    def _tarpit(self, peer: '_Peer') -> None:
        """Stop serving a link, without telling it.

        Not a close: a peer that is disconnected knows the moment it happens,
        changes identity and starts again, so the useful thing to take away is
        not the connection but the feedback. Everything it sends is dropped at
        the top of `_handle_packet`, nothing is answered, and the link is let go
        after a delay drawn at random — a fixed one is a message too, only
        slower."""
        if peer.tarpit_until:
            return
        hold = random.uniform(_TARPIT_MIN, _TARPIT_MAX)
        peer.tarpit_until = time.monotonic() + hold
        # Said here, because nothing else will: from now on everything this
        # link sends is dropped without a word, and to a person reading the
        # trace that looks exactly like a link losing every packet.
        self.log("link tarpitted: its traffic is now dropped silently",
                 source="peers", level=logbook.WARN, topic="abuse",
                 node=self._short_id(peer.authenticated_id), link=self._label(peer),
                 hold_s=round(hold), standing=self._reputation.standing(
                     peer.authenticated_id) if peer.authenticated_id else "")

    def _reap_expired_tarpits(self) -> None:
        """Let go of the links whose hold has run out. Never raises, never
        awaits — the keepalive sweep already walks every peer.

        A task per tarpitted link would have been the obvious shape and the
        wrong one: each would sit asleep for minutes holding one of the
        `_MAX_DETACHED` slots the whole node shares, so a flood arriving from
        many identities would starve the fan-outs and teardowns that budget
        exists for. One timer that already runs costs nothing extra."""
        now = time.monotonic()
        for peer in [p for p in self._peers
                     if p.tarpit_until and now >= p.tarpit_until]:
            self._spawn_closing(self._reap_peer(
                peer, "let go: its tarpit hold ran out"))

    def _claim_accusation(self, node_id: NodeID) -> bool:
        """One accusation per node per `_ACCUSE_MIN_GAP`.

        An accusation is a broadcast, and the node making one is by definition
        under pressure: a node being flooded must not answer by becoming the
        flood itself."""
        now = time.monotonic()
        last = self._accusations_sent.get(node_id.raw)
        if last is not None and now - last < _ACCUSE_MIN_GAP:
            return False
        self._accusations_sent[node_id.raw] = now
        while len(self._accusations_sent) > _ACCUSE_TRACKED:
            self._accusations_sent.popitem(last=False)
        return True

    def _announce_accusation(self, node_id: NodeID, standing: str,
                             kind: int) -> None:
        severity = accusation.MAX_SEVERITY if standing == HOSTILE else 1
        try:
            raw = accusation.build(node_id, self._identity.dsa_public_key,
                                   self._identity.sign,
                                   severity=severity, kind=kind)
        except (ValueError, TypeError):
            return
        # Everyone but the node it names. It will find out — its traffic stops
        # being answered — but not from us, and not with a timestamp it can use
        # to work out which of the things it tried was the one that was noticed.
        targets = [p for p in self._gossip_targets(None, _GOSSIP_FANOUT,
                                                   features.ABUSE)
                   if p.authenticated_id != node_id]
        if not targets:
            return
        self._spawn_bounded(self._gossip_accusation(raw, targets))

    async def _gossip_accusation(self, raw: bytes, targets) -> None:
        pkt = Packet.create(ABUSE_REPORT, self._id.raw, _BROADCAST_ID, raw)
        for p in targets:
            try:
                await p.send(pkt)
            except Exception:
                pass

    def _abuse_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._abuse_rate, peer,
                                    _ABUSE_RATE_WINDOW, _ABUSE_RATE_MAX,
                                    plane="abuse")

    def _behaviour_sweep(self) -> None:
        """Judge every authenticated link, and every issuer we watch, once on
        the timer that already runs.

        Never raises: this loop dying would stop the keepalive with it, and a
        detector is not worth a link. Nothing here decides anything — each
        finding goes to the ledger as a weight, and the ledger decides, which is
        the difference between a detector and a censor."""
        try:
            observations = [
                behaviour.Observation(
                    node_id=peer.authenticated_id,
                    transport=self._peer_scheme(peer) or "",
                    packets_in=peer.counters.pkts_in,
                    packets_out=peer.counters.pkts_out,
                    bytes_in=peer.counters.bytes_in,
                    bytes_out=peer.counters.bytes_out,
                    undeclared=peer.undeclared,
                    found_entries=peer.found_entries,
                    found_self=peer.found_self,
                    answers_judged=peer.answers_judged,
                    answers_disjoint=peer.answers_disjoint,
                    ka_outside=peer.ka_outside,
                    ka_ignored=peer.ka_ignored,
                    ka_impossible=peer.ka_impossible,
                )
                for peer in self._peers
                if peer.authenticated_id is not None and not peer.tarpit_until
            ]
            if observations:
                self._behaviour.sweep(observations, self._on_behaviour_finding)
            # Drained whether or not there was anybody to judge, and drained
            # even when the sweep above found nothing: this is a window, and a
            # window that is never emptied is a burst spread over the lifetime
            # of the process — which is no burst at all.
            arrivals: dict = {}
            for issuer_raw, _subject_raw in self._cert_arrivals:
                arrivals[issuer_raw] = arrivals.get(issuer_raw, 0) + 1
            self._cert_arrivals.clear()
            self._behaviour.sweep_issuers(
                {NodeID(issuer): count for issuer, count in arrivals.items()},
                self._on_behaviour_finding)
        except Exception:
            pass

    def _on_behaviour_finding(self, node_id, weight: float, rule_id: str,
                              summary: str, response: str) -> None:
        """One rule, one peer. The id travels with the finding so an operator
        reading "reported for C1" can go and read C1 and disagree.

        Two classes, because two rules can be equally true and call for
        opposite handling. Most score, and the ledger decides what the scores
        add up to. A profile break only ever *notifies*: its honest lookalike
        is "the operator upgraded that machine", and scoring it would punish
        them for administering their own fleet."""
        self.log(f"behaviour rule {rule_id} fired", source="peers",
                 level=logbook.WARN if response != behaviour.NOTICE
                 else logbook.INFO, topic="abuse",
                 node=self._short_id(node_id), rule=rule_id,
                 summary=summary[:120], weight=weight)
        if response == behaviour.NOTICE:
            self._note_behaviour(node_id, rule_id, summary)
            return
        self.report_abuse(node_id, weight, f"{rule_id}: {summary}",
                          kind=accusation.KIND_UNSPECIFIED)

    def _note_behaviour(self, node_id, rule_id: str, summary: str) -> None:
        """Put something in front of the operator, once per node per rule.

        Bounded and de-duplicated: a peer whose habits changed will keep
        looking changed for as long as its old average survives, and a notice
        repeated every twenty seconds is a notice nobody reads."""
        key = (node_id.raw, rule_id)
        if key in self._behaviour_notices:
            self._behaviour_notices.move_to_end(key)
            return
        self._behaviour_notices[key] = {
            "node": node_id.raw.hex(), "rule": rule_id,
            "summary": summary, "at": time.time(),
        }
        while len(self._behaviour_notices) > _BEHAVIOUR_NOTICES:
            self._behaviour_notices.popitem(last=False)
        self._note_change("links")

    def console_accept_change(self, node_hex: str) -> bool:
        """"That change was me." Drops the notice and the history behind it, so
        what the node does now becomes what it is expected to do.

        There has to be such a button and it has to be local: the whole point
        of D5 is that it cannot tell a compromise from an upgrade, and the only
        thing in the world that can is the person who did or did not perform
        the upgrade."""
        try:
            node_id = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        dropped = [key for key in self._behaviour_notices
                   if key[0] == node_id.raw]
        for key in dropped:
            del self._behaviour_notices[key]
        self._behaviour.forget(node_id)
        if dropped:
            self._note_change("links")
        return bool(dropped)

    def behaviour_status(self) -> dict:
        """What each rule did on the last sweep, for the console."""
        return {**self._behaviour.status(),
                "notices": list(reversed(self._behaviour_notices.values()))}

    def _is_accusation_seen(self, parsed: dict) -> bool:
        """Have we already absorbed this statement? Records it if not.

        Keyed on **what it says** — accuser, subject, moment — and not on the
        bytes. ML-DSA signatures are randomised, so signing one statement twice
        gives two different records: a byte-wise check would have stopped a
        relay loop and nothing else, while re-signing stayed a way to be counted
        again. This way one accuser saying one thing at one moment is one
        report, whoever carries it and however many times.

        A digest rather than the fields, because this table is sized to survive
        a flood and an accusation is ~5 kB of key and signature."""
        digest = hashlib.sha256(
            parsed["accuser_id"].raw + parsed["subject_id"].raw
            + struct.pack("!Q", parsed["issued_at"])).digest()[:16]
        if digest in self._abuse_seen:
            return True
        self._abuse_seen[digest] = None
        while len(self._abuse_seen) > _ACCUSE_SEEN_MAX:
            self._abuse_seen.popitem(last=False)
        return False

    async def _handle_abuse_report(self, peer: '_Peer', packet: Packet) -> None:
        """Somebody says a node is misbehaving.

        Weighed, never obeyed. An accusation from a node the operator
        designated counts as if we had seen it ourselves; from an ordinary
        member of our own network it counts as *one accuser*, capped strictly
        below the threshold that cuts anybody off; from a node we cannot place
        in our network, or one we already hold as suspect, it counts as
        nothing. If hearsay alone could get a node cut off, anybody able to
        speak could cut anybody off, and this would be a censorship primitive
        with a reputation label on it."""
        if not self._gossip_abuse or not self._abuse_allowed(peer):
            return
        raw = packet.payload
        if not raw or len(raw) > _ACCUSATION_MAX:
            return self._charge_abuse(peer)
        parsed = accusation.parse(raw, self._identity.verify)
        if parsed is None:
            return self._charge_abuse(peer)
        # Absorbed once, whoever brings it and however often. This is both what
        # makes the epidemic die out — otherwise one accusation circulates
        # between neighbours for the whole hour it stays valid — and what keeps
        # a single signature worth a single report: without it, replaying one
        # designated witness's record was an unbounded score from one signature.
        # Claimed after the signature, never before: everything above it is
        # anybody's to write, and claiming first would let unsigned rubbish
        # evict live entries — the same rule as the app-auth nonce cache.
        if self._is_accusation_seen(parsed):
            return
        accuser, subject = parsed["accuser_id"], parsed["subject_id"]
        if subject == self._id:
            # Somebody is telling the mesh we are the problem. Not something to
            # act on and not something to relay: a node cannot be asked to
            # spread the case against itself, and a receiver that did would make
            # every accusation self-amplifying.
            return
        if self._reputation.is_suspect(accuser):
            return
        before = self._reputation.standing(subject)
        label = accusation.KIND_NAMES.get(parsed["kind"], "")
        if accuser.raw in self._witnesses:
            after = self._reputation.note(subject, parsed["severity"],
                                          f"{label} (witness)".strip())
        elif self._cert_store.get_chain_to_root(accuser) is not None:
            # Grouped by whose line it belongs to, not counted one by one. The
            # rumour bucket is capped below the hostile threshold but not below
            # the *suspect* one, so eight certified identities — an afternoon's
            # work for one compromised issuer — used to be enough to make this
            # node stop serving anybody they agreed to name.
            after = self._reputation.note_accusation(
                subject, accuser, 1.0, label,
                family=self._cert_store.family(accuser))
        else:
            return          # a stranger's opinion of a stranger is not evidence
        if after != before:
            self._on_standing_changed(subject, after, label, parsed["kind"])
        self._spawn_bounded(self._gossip_accusation(
            raw, [p for p in self._gossip_targets(peer, _GOSSIP_FANOUT,
                                                  features.ABUSE)
                  if p.authenticated_id != subject]))

    def console_add_witness(self, node_hex: str) -> bool:
        """Count this node's accusations as if we had seen it ourselves.

        A local decision and only ever local. The natural entries are the
        operators this node is enrolled with in Fleet — that is already where
        "I trust this specific node" lives, and it is the one relationship a
        human established deliberately."""
        try:
            node_id = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if node_id == self._id or len(self._witnesses) >= 64:
            return False
        self._witnesses.add(node_id.raw)
        return True

    def console_remove_witness(self, node_hex: str) -> bool:
        try:
            node_id = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if node_id.raw not in self._witnesses:
            return False
        self._witnesses.discard(node_id.raw)
        return True

    def console_forgive(self, node_hex: str) -> bool:
        """Drop everything held against a node — the operator overruling us.

        There has to be one, and it has to be local: every input to this table
        is a judgement made under pressure by software, and some of them will be
        wrong about somebody's node."""
        try:
            node_id = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if not self._reputation.forgive(node_id):
            return False
        self._accusations_sent.pop(node_id.raw, None)
        self._note_change("links")
        return True

    def abuse_status(self) -> dict:
        """The suspicion table, for the console."""
        return {
            "gossip": self._gossip_abuse,
            "witnesses": sorted(raw.hex() for raw in self._witnesses),
            "nodes": self._reputation.rows(),
        }

    def console_remove_root(self, node_hex: str) -> bool:
        """Stop trusting an anchor. A local decision, and only ever local:
        there is nobody above a root to appeal to."""
        try:
            node_id = NodeID.from_hex(node_hex)
        except ValueError:
            return False
        if not self._cert_store.remove_root(node_id):
            return False
        self._note_cert_change()
        self._enforce_revocation(node_id)
        return True

    def trust_status(self) -> dict:
        """What this node can prove about itself, for the console.

        A membership that is running out is the one trust failure a node can see
        coming, and the only one it can still do something about — so it is
        shown as a date and a countdown, not discovered from peers that quietly
        stop authenticating.

        ``standing`` is the whole answer in one word, computed here rather than
        re-derived from four booleans by whoever displays it:

        ``member``   a chain to a root somebody else signed — the ordinary case.
        ``root``     our own root, and we have vouched for others, so it *is* a
                     root out there: a founder's one-certificate chain
                     authenticates everywhere its members are.
        ``expired``  our own root only, but we still trust a root we did not
                     sign: we were admitted to a network and are not any more.
        ``none``     our own root only, and we trust nobody else's — nothing on
                     the network will authenticate this node.

        The last two look identical in every other field, and they are the
        difference between "your membership ran out" and "you never joined",
        which are different next actions. They are told apart by the anchors we
        trust and the certificates we have issued, both of which are persisted —
        never by the expired certificate itself, which `add` refuses to read
        back and `prune_expired` deletes."""
        chain = self._cert_store.get_chain_to_root(self._id) or []
        expires = self._cert_store.chain_expires_at(self._id)
        rooted = bool(chain) and chain[-1].subject_id != self._id
        foreign_roots = [r for r in self._cert_store.roots()
                         if r != self._id.raw.hex()]
        if rooted:
            standing = "member"
        elif not chain:
            standing = "none"          # nothing to present at all
        elif self._cert_store.has_issued():
            standing = "root"
        elif foreign_roots:
            standing = "expired"
        else:
            standing = "none"
        return {
            "standing": standing,
            "chain_length": len(chain),
            "self_rooted": bool(chain) and not rooted,
            "anchor": chain[-1].subject_id.raw.hex() if chain else None,
            "issuer": (chain[0].issuer_id.raw.hex()
                       if chain and not chain[0].is_self_signed else None),
            "expires_at": expires,
            "seconds_left": (None if not expires
                             else max(0, expires - int(time.time()))),
            "renewing": bool(expires) and (
                expires - int(time.time()) <= _CERT_RENEW_WINDOW),
            "roots": self._cert_store.root_count(),
            "root_ids": foreign_roots,
            "revoked": len(self._cert_store.revocations()),
        }

    # -----------------------------------------------------------------------
    # Hole-punching handlers
    # -----------------------------------------------------------------------

    async def _handle_punch_request(self, peer: '_Peer', packet: Packet) -> None:
        """Relay role: a peer asks us to coordinate a hole punch to *target*.

        We look up the target among our authenticated peers and send
        PUNCH_RELAY to both sides, telling each the other's public UDP
        address (as we observed it) and the UDP port they're listening on.
        """
        if not self._punch_enabled:
            return
        # Every request makes us emit two packets, one of them over a *different*
        # link than the one that paid for it. Every other plane that spends our
        # bandwidth on a peer's say-so has a valve; this one had none.
        if not self._punch_request_allowed(peer):
            return
        decoded = _decode_punch_request(packet.payload)
        if decoded is None:
            return
        target_id_raw, requester_udp_port = decoded
        if not requester_udp_port:
            return          # no such port: nothing could be sent to it
        target_id = NodeID(target_id_raw)

        # Find the target among our authenticated peers
        target_peer = self._link_to(target_id)
        if target_peer is None:
            return  # can't relay if we don't have a link to the target

        # The last field of a PUNCH_RELAY is where we see its **receiver**.
        # Filled with the other node's address, it made every receiver of an
        # older build take that address for its own.
        # Observe the requester's source IP
        requester_ip = medium.remote_ip(peer.transport)
        if requester_ip is None or not _is_ip_address(requester_ip):
            return
        requester_udp_addr = f"{requester_ip}:{requester_udp_port}"

        # Observe the target's source IP (from its TCP connection to us)
        target_ip = medium.remote_ip(target_peer.transport)
        if target_ip is None or not _is_ip_address(target_ip):
            return
        # We don't know the target's UDP port yet — ask it by sending a
        # PUNCH_RELAY with the requester's info. The target will respond
        # with its own PUNCH_REQUEST if it wants to punch back.
        # For now, send the target the requester's UDP address.
        target_payload = _encode_punch_relay(
            packet.src_id, requester_udp_addr, target_ip,
        )
        target_pkt = Packet.create(PUNCH_RELAY, self._id.raw,
                                   target_id.raw, target_payload)
        await target_peer.send(target_pkt)

        # Send the requester the target's known TCP address as a starting
        # point. The target will send its own probes once it receives the
        # relay. We include the target's observed IP.
        target_tcp_addr = target_peer.remote_addr or ""
        requester_payload = _encode_punch_relay(
            target_id.raw, target_tcp_addr, requester_ip,
        )
        requester_pkt = Packet.create(PUNCH_RELAY, self._id.raw,
                                      packet.src_id, requester_payload)
        await peer.send(requester_pkt)

    def _punch_request_allowed(self, peer: '_Peer') -> bool:
        return self._gossip_allowed(self._punch_req_rate, peer,
                                    _PUNCH_REQ_WINDOW, _PUNCH_REQ_MAX,
                                    plane="punch_req")

    async def _handle_punch_relay(self, peer: '_Peer', packet: Packet) -> None:
        """We received relay info about a peer we want to punch to.

        Start sending UDP probes to the peer's address. The peer will be
        doing the same simultaneously, creating NAT mappings on both sides.
        """
        if not self._punch_enabled:
            return
        # Nobody has to have asked for this one, and each buys a burst of
        # datagrams towards an address of the sender's choosing.
        if not self._gossip_allowed(self._punch_relay_rate, peer,
                                    _PUNCH_REQ_WINDOW, _PUNCH_REQ_MAX,
                                    plane="punch_relay"):
            return
        decoded = _decode_punch_relay(packet.payload)
        if decoded is None:
            return
        peer_id_raw, peer_addr_str, _observed = decoded
        peer_id = NodeID(peer_id_raw)

        if peer_id == self._id:
            return
        self._prune_punch_pending()
        if len(self._punch_pending) >= _PUNCH_MAX_PENDING:
            return
        if peer_id in self._punch_pending:
            return  # already punching to this target

        # We need a UDP listener to punch
        if self._udp_server is None:
            return

        # The relay told us the peer's address. If it's a TCP address, we
        # can't punch to it directly — we need the peer's UDP address.
        # The peer will send us its UDP probes, and we'll learn its UDP
        # address from the datagram source. For now, parse what we can.
        # If the peer_addr is host:port format, use it as the UDP target.
        udp_addr = peer_addr_str
        if "://" in udp_addr:
            # It's a URI like tcp://host:port — extract host:port
            result = _validate_uri(udp_addr)
            if result is None:
                return
            _, opaque = result
            udp_addr = opaque

        # The last field is never kept: an older relay fills it with where it
        # sees *the other node*, and one peer's word is not our address anyway.
        state = _PunchState(peer_id, udp_addr, _observed)
        state.deadline = time.monotonic() + _PUNCH_TIMEOUT
        self._punch_pending[peer_id] = state
        self._punch_stats["attempted"] += 1

        # Start sending probes
        # Bounded and tracked, like every other detached task — but the punch
        # state stays whatever happens: `gotchas.md` warns that deleting
        # `_punch_pending` early blocks the punch deterministically, and a task
        # the ceiling refuses must not take that state with it.
        self._spawn_bounded(self._send_punch_probes(state))

    def _prune_punch_pending(self) -> None:
        """Drop hole-punch attempts past their deadline (counted as failed)."""
        now = time.monotonic()
        for target in [t for t, s in self._punch_pending.items()
                       if not s.completed and now > s.deadline]:
            del self._punch_pending[target]
            self._punch_stats["failed"] += 1

    async def _send_punch_probes(self, state: '_PunchState') -> None:
        """Send a burst of UDP probe datagrams to punch the NAT hole."""
        # No UDP listener → we can't punch at all.
        if self._udp_server is None:
            self._punch_pending.pop(state.target, None)
            return

        # Without the peer's DSA key we can neither sign our probes nor verify
        # theirs — the punch can never complete, so drop it now.
        entry = self._routing.get(state.target)
        if entry is None or not entry.dsa_pub:
            self._punch_pending.pop(state.target, None)
            return

        # The relay often can't tell us the peer's UDP address: it only sees the
        # peer's TCP link, whose server-side remote_addr is None, so the address
        # relayed to us is empty. We then can't probe proactively — but the peer
        # DID get our address (the relay knows our UDP port from the request) and
        # is probing us. Keep the pending state so an incoming probe completes
        # the punch from its source address; dropping it here strands the punch
        # exactly on the side (larger NodeID) that must drive the handshake.
        # `split_host_port` returns None rather than raising, and `int(port)`
        # can still reject a non-numeric one; both mean "no usable address",
        # which is the same situation as the empty case handled above.
        hp = split_host_port(state.remote_udp_addr) if state.remote_udp_addr else None
        if hp is None:
            return
        try:
            host, port = hp[0], int(hp[1])
        except (TypeError, ValueError):
            return
        if not host:
            return

        target_addr = (host, port)

        for i in range(_PUNCH_PROBE_COUNT):
            if time.monotonic() > state.deadline:
                break
            nonce = os.urandom(16)
            signature = self._identity.sign(_punch_signed_blob(
                _PUNCH_PROBE_MAGIC, self._id.raw, state.target.raw, nonce,
                _punch_minutes()[0]))
            probe = _build_punch_probe(self._id.raw, nonce, signature)
            if not self._udp_server.send_raw(probe, target_addr):
                break
            state.probes_sent += 1
            if i < _PUNCH_PROBE_COUNT - 1:
                await asyncio.sleep(_PUNCH_PROBE_INTERVAL)

    def handle_udp_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        """Called by the UDP server when a raw datagram arrives that is not
        a reliable transport frame (i.e. a punch probe or punch ack).

        This runs on the event loop via the datagram protocol callback.
        """
        # STUN binding response to our keepalive (magic cookie at bytes 4:8) —
        # handled regardless of punch state so continuous mode keeps learning
        # our public UDP mapping.
        if len(data) >= 20 and data[4:8] == b"\x21\x12\xa4\x42":
            self._handle_stun_keepalive_response(data, addr)
            return
        if not self._punch_enabled:
            return  # punching disabled — ignore probes and acks entirely
        # Before any crypto. These datagrams arrive with no link, no session and
        # no handshake — the cheapest thing an attacker can send — and each one
        # that names a node we know buys a full ML-DSA verification, plus a
        # *signature* if it verifies. Every other expensive plane in this file
        # has a valve; this was the only one reachable with no link at all.
        if not self._punch_datagram_allowed(addr):
            return
        # Try to parse as a punch probe
        probe = _parse_punch_probe(data)
        if probe is not None:
            node_id_raw, nonce, signature = probe
            self._handle_punch_probe_datagram(node_id_raw, nonce, signature, addr)
            return

        # Try to parse as a punch ack
        ack = _parse_punch_ack(data)
        if ack is not None:
            node_id_raw, nonce, signature = ack
            self._handle_punch_ack_datagram(node_id_raw, nonce, signature, addr)
            return

        # Not a probe or ack — could be a reliable transport frame or garbage.
        # The UDPTransport handles reliable frames via its own feed_datagram.
        # This method is only called for datagrams that don't match any
        # known transport in the server's dispatch table.

    def _punch_datagram_allowed(self, addr: tuple[str, int]) -> bool:
        """Per-source-address ceiling on raw punch datagrams.

        Keyed on the address because there is nothing else: no peer, no
        identity, nothing authenticated. A spoofed source therefore only spends
        the budget of the address it forged, which is the honest bound — and the
        table itself is bounded and pruned, so spraying addresses costs memory
        that is capped rather than memory that grows."""
        now = time.monotonic()
        table = self._punch_dgram_rate
        for k in [k for k, (_, ws) in table.items()
                  if now - ws > _PUNCH_DGRAM_WINDOW]:
            del table[k]
        while len(table) > _PUNCH_DGRAM_TRACKED:
            table.popitem(last=False)
        # The address without its port: a port is free to change, and keyed on
        # both, one machine had as many allowances as it had ports.
        key = (source_key(addr[0])
               or str(addr[0]).encode("utf-8", "replace")[:64])
        cnt, ws = table.get(key, (0, now))
        if now - ws > _PUNCH_DGRAM_WINDOW:
            cnt, ws = 0, now
        if cnt >= _PUNCH_DGRAM_MAX:
            table[key] = (cnt, ws)
            return False
        # An address is forged for nothing, so there is a ceiling over all of
        # them — and it must not become the way to stop a punch under way.
        total, since = self._punch_dgram_total
        if now - since > _PUNCH_DGRAM_WINDOW:
            total, since = 0, now
        if total >= _PUNCH_DGRAM_TOTAL and not self._punching_towards(addr[0]):
            return False
        self._punch_dgram_total = (total + 1, since)
        table[key] = (cnt + 1, ws)
        return True

    def _punching_towards(self, host: str) -> bool:
        for state in self._punch_pending.values():
            named = split_host_port(state.remote_udp_addr or "")
            if named is not None and named[0] == host:
                return True
        return False

    def _handle_stun_keepalive_response(self, data: bytes,
                                        addr: tuple[str, int] | None = None) -> None:
        """Parse a STUN Binding Response received on the listener socket and
        record the public UDP address peers actually reach us at.

        Only for a request we actually sent. `_parse_binding_response` does
        compare the transaction id — but it was handed `data[8:20]`, the id out
        of the datagram being checked, which makes the comparison a tautology.
        The listener socket is unconnected, so that left any host able to set
        the address this node believes it has, and then advertises to the mesh."""
        from .stun import _parse_binding_response
        if len(data) < 20:
            return
        txn_id = bytes(data[8:20])
        pending = self._stun_pending.pop(txn_id, None)
        if pending is None:
            return
        server_ip, expiry = pending
        if expiry <= time.monotonic():
            return
        if addr is not None and addr[0] != server_ip:
            return          # answered by somebody we did not ask
        result = _parse_binding_response(data, txn_id)
        if result is None:
            return
        ip, port = result
        self._observed_udp_addr = (ip, port)
        if self._own.learn(ip, own_addresses.STUN):
            self._poke_net("stun-keepalive")

    def _handle_punch_probe_datagram(self, node_id_raw: bytes, nonce: bytes,
                                      signature: bytes,
                                      addr: tuple[str, int]) -> None:
        """Handle a raw UDP punch probe from a peer."""
        src_id = NodeID(node_id_raw)
        if src_id == self._id:
            return

        # Look up the peer's DSA key to verify the signature
        entry = self._routing.get(src_id)
        if entry is None or not entry.dsa_pub:
            return

        # Verify the probe signature. It has to name *us* and a recent minute,
        # or a probe captured once is a token good at every node for ever.
        if not any(self._identity.verify(
                _punch_signed_blob(_PUNCH_PROBE_MAGIC, node_id_raw,
                                   self._id.raw, nonce, minute),
                signature, entry.dsa_pub)
                for minute in _punch_minutes()):
            return  # invalid, stale, or addressed elsewhere — ignore

        # Send a punch ACK back via UDP to confirm the hole is punched
        ack_nonce = os.urandom(16)
        ack_sig = self._identity.sign(_punch_signed_blob(
            _PUNCH_ACK_MAGIC, self._id.raw, node_id_raw, ack_nonce,
            _punch_minutes()[0]))
        ack = _build_punch_ack(self._id.raw, ack_nonce, ack_sig)
        if self._udp_server is not None:
            self._udp_server.send_raw(ack, addr)

        # If we have a pending punch to this peer, complete it
        state = self._punch_pending.get(src_id)
        if state is not None:
            state.probes_received += 1
            state.peer_nonce = nonce
            # The hole is punched — we can now create a UDP transport
            # to this peer. We'll do this once we also receive a PUNCH_ACK
            # (or after enough probes, optimistically).
            if not state.ack_received:
                # Optimistically create the transport after receiving a probe
                self._complete_punch(state, addr)

    def _handle_punch_ack_datagram(self, node_id_raw: bytes, nonce: bytes,
                                    signature: bytes,
                                    addr: tuple[str, int]) -> None:
        """Handle a raw UDP punch ack from a peer."""
        src_id = NodeID(node_id_raw)
        if src_id == self._id:
            return

        entry = self._routing.get(src_id)
        if entry is None or not entry.dsa_pub:
            return

        if not any(self._identity.verify(
                _punch_signed_blob(_PUNCH_ACK_MAGIC, node_id_raw,
                                   self._id.raw, nonce, minute),
                signature, entry.dsa_pub)
                for minute in _punch_minutes()):
            return

        state = self._punch_pending.get(src_id)
        if state is not None:
            state.ack_received = True
            self._complete_punch(state, addr)

    def _note_punch_link_up(self, peer: '_Peer') -> None:
        """A newly authenticated peer just came up over UDP. If we had a
        hole-punch attempt pending toward it, the authenticated link is proof
        the hole is open — count the completion here.

        The responder side (smaller NodeID) never drives _complete_punch: its
        link is created by the UDP accept path when the initiator's frames
        arrive. Its probe/ack exchange can also race ahead of the pending state
        set up from PUNCH_RELAY. Anchoring the completion to the handshake makes
        the counter reflect reality on both sides regardless of that race."""
        target = peer.authenticated_id
        if target is None:
            return
        # Only a link on the UDP medium can settle a punch; a link that arrived
        # over TCP or a spool file says nothing about this attempt. Asked of the
        # link itself: the initiator's dialled link has no listener behind it,
        # so asking the server which links it owns answers "no" for half the
        # punches and loses the completion entirely.
        ask = getattr(peer.transport, "scheme", None)
        if ask is None or ask() != "udp":
            return
        state = self._punch_pending.get(target)
        if state is None or state.completed:
            return  # no attempt, or _complete_punch already counted it
        state.completed = True
        self._punch_pending.pop(target, None)
        self._punch_stats["completed"] += 1

    def _complete_punch(self, state: '_PunchState',
                        addr: tuple[str, int]) -> None:
        """Finish a punched attempt once the hole is open.

        Both sides reach here (each got the other's probe), so the roles must
        be deterministic and only ONE side may drive the mesh handshake — else
        each side's UDP server would also auto-accept the other's frames and a
        duplicate peer would race the handshake to a dead link.

        The node with the larger NodeID is the *initiator*: it opens the UDP
        transport, registers it, and sends the first frame (acting like a
        client connecting). The other side does nothing here — its UDP server
        accept loop creates the peer and challenges when the initiator's frames
        arrive, exactly as for any inbound UDP connection."""
        if state.completed:
            return  # already handled (probe and ack both landed)
        if self._udp_server is None:
            return

        state.completed = True  # guards re-entry from probe+ack
        self._punch_pending.pop(state.target, None)
        self._punch_stats["completed"] += 1

        if self._id.raw <= state.target.raw:
            # Responder: let the standard UDP accept path handle it.
            return
        if len(self._peers) >= _MAX_PEERS:
            return

        # Both peers may punch at once (each upgrades its own relayed traffic),
        # so several attempts can complete toward the same endpoint. There is
        # one link per source address: if one is already live — a prior attempt,
        # or the accept path — a second peer here would race the first to a
        # dead, never-authenticated link. `holds` is that question, and this is
        # the only caller that must *stop* rather than reuse.
        if self._udp_server.holds(addr):
            return
        transport = self._udp_server.adopt(addr)
        if transport is None:
            return
        peer = self._new_peer(transport, is_client_side=True)
        host, port = addr
        peer.remote_addr = (f"udp://[{host}]:{port}" if ":" in host
                            else f"udp://{host}:{port}")
        self._peers.append(peer)
        existing = self._routing.get(state.target)
        # Not the node's own word: whoever answered the probes is unproven.
        self._routing.add(state.target, [peer.remote_addr],
                          existing.dsa_pub if existing else b"", source=b"")
        self._spawn_bounded(peer.start(self._handle_packet))
        self._spawn_bounded(self._kick_punched_link(peer, transport))

    async def _kick_punched_link(self, peer: '_Peer',
                                 transport: 'UDPTransport') -> None:
        """Open the punched link with a bounded burst of keepalive kicks.

        The responder challenges only once it sees a frame from us; a single
        lost datagram would otherwise strand the punch. Stop as soon as the
        link authenticates (further kicks are harmless dedup'd keepalives) or
        the transport dies — bounded so a dead peer can't loop us forever."""
        for i in range(_PUNCH_KICK_COUNT):
            if peer.authenticated_id is not None or transport.is_closed():
                return
            if not transport.keepalive():
                return
            if i < _PUNCH_KICK_COUNT - 1:
                await asyncio.sleep(_PUNCH_KICK_INTERVAL)


# ---------------------------------------------------------------------------
# Packet dispatch
# ---------------------------------------------------------------------------
# Built once, from the unbound methods, rather than as a dict literal inside
# `_handle_packet`. That literal allocated a thirty-entry dict and thirty bound
# methods for **every packet the node received** — the hottest path there is —
# and threw them away again. Nothing about the dispatch changes; only the moment
# the table is built.

_HANDLERS = {
    DATA:              MeshNode._handle_data,
    PING:              MeshNode._handle_ping,
    PONG:              MeshNode._handle_pong,
    FIND_NODE:         MeshNode._handle_find_node,
    FOUND_NODE:        MeshNode._handle_found_node,
    FIND_VALUE:        MeshNode._handle_find_value,
    FOUND_VALUE:       MeshNode._handle_found_value,
    STORE:             MeshNode._handle_store,
    OBSERVED_ADDR:     MeshNode._handle_observed_addr,
    HANDSHAKE:         MeshNode._handle_handshake,
    HANDSHAKE_ACK:     MeshNode._handle_handshake_ack,
    CHALLENGE:         MeshNode._handle_challenge,
    INVITE:            MeshNode._handle_invite,
    INVITE_ACK:        MeshNode._handle_invite_ack,
    E2E_HANDSHAKE:     MeshNode._handle_e2e_handshake,
    E2E_HANDSHAKE_ACK: MeshNode._handle_e2e_handshake_ack,
    PUNCH_REQUEST:     MeshNode._handle_punch_request,
    PUNCH_RELAY:       MeshNode._handle_punch_relay,
    REACH_PROBE:       MeshNode._handle_reach_probe,
    REACH_PROBE_ACK:   MeshNode._handle_reach_probe_ack,
    CATALOG_ANNOUNCE:  MeshNode._handle_catalog_announce,
    PSEUDO_ANNOUNCE:   MeshNode._handle_pseudo_announce,
    RELEASE_ANNOUNCE:  MeshNode._handle_release_announce,
    RELEASE_FETCH:     MeshNode._handle_release_fetch,
    RELEASE_DATA:      MeshNode._handle_release_data,
    DIR_STORE:         MeshNode._handle_dir_store,
    DIR_FIND:          MeshNode._handle_dir_find,
    DIR_FOUND:         MeshNode._handle_dir_found,
    PKG_STORE:         MeshNode._handle_pkg_store,
    PKG_FIND:          MeshNode._handle_pkg_find,
    PKG_FOUND:         MeshNode._handle_pkg_found,
    PKG_ANNOUNCE:      MeshNode._handle_pkg_announce,
    KEY_OFFER:         MeshNode._handle_key_offer,
    KEY_ACCEPT:        MeshNode._handle_key_accept,
    KEY_GRANT:         MeshNode._handle_key_grant,
    ECHO_REQUEST:      MeshNode._handle_echo_request,
    SPEED_PROBE:       MeshNode._handle_speed_probe,
    SPEED_ECHO:        MeshNode._handle_speed_echo,
    STOP_RELAY:        MeshNode._handle_stop_relay,
    LINK_RELEASE:      MeshNode._handle_link_release,
    ECHO_REPLY:        MeshNode._handle_echo_reply,
    CERT_RENEW:        MeshNode._handle_cert_renew,
    CERT_RENEWED:      MeshNode._handle_cert_renewed,
    CERT_REVOKE:       MeshNode._handle_cert_revoke,
    ABUSE_REPORT:      MeshNode._handle_abuse_report,
    CAPABILITIES:      MeshNode._handle_capabilities,
    KA_PROPOSE:        MeshNode._handle_ka_propose,
    KA_REQUEST:        MeshNode._handle_ka_request,
}

# Which plane of the protocol each message belongs to — the map rule C1 reads.
# Only the *optional* planes appear: `features.CORE` is never negotiable, so a
# core message can never be "undeclared", and a type absent from this table is
# one whose plane nobody has named yet. Absence means silence, not suspicion.
_MESSAGE_PLANE = {
    FIND_NODE: features.KADEMLIA, FOUND_NODE: features.KADEMLIA,
    FIND_VALUE: features.KADEMLIA, FOUND_VALUE: features.KADEMLIA,
    STORE: features.KADEMLIA,
    E2E_HANDSHAKE: features.E2E, E2E_HANDSHAKE_ACK: features.E2E,
    DIR_STORE: features.DIRECTORY, DIR_FIND: features.DIRECTORY,
    DIR_FOUND: features.DIRECTORY,
    PKG_STORE: features.PACKAGES, PKG_FIND: features.PACKAGES,
    PKG_FOUND: features.PACKAGES, PKG_ANNOUNCE: features.PACKAGES,
    KEY_OFFER: features.HANDOVER, KEY_ACCEPT: features.HANDOVER,
    KEY_GRANT: features.HANDOVER,
    PSEUDO_ANNOUNCE: features.PSEUDO,
    CATALOG_ANNOUNCE: features.CATALOG,
    RELEASE_ANNOUNCE: features.RELEASE, RELEASE_FETCH: features.RELEASE,
    RELEASE_DATA: features.RELEASE,
    PUNCH_REQUEST: features.PUNCH, PUNCH_RELAY: features.PUNCH,
    REACH_PROBE: features.REACH, REACH_PROBE_ACK: features.REACH,
    INVITE_SEEK: features.RELAY, RELAY_CARRY: features.RELAY,
    INVITE_OFFER: features.RENDEZVOUS,
    CERT_RENEW: features.RENEW, CERT_RENEWED: features.RENEW,
    CERT_REVOKE: features.REVOKE,
    ABUSE_REPORT: features.ABUSE,
    KA_PROPOSE: features.KEEPALIVE, KA_REQUEST: features.KEEPALIVE,
    SPEED_PROBE: features.SPEEDTEST, SPEED_ECHO: features.SPEEDTEST,
    STOP_RELAY: features.STOP_RELAY,
    LINK_RELEASE: features.LINK_RELEASE,
}

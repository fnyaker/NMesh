"""
A link to one peer, and the pieces that describe one.

``_Peer`` is a *link*, not a node — a node may hold several at once,
which is why every counter it keeps is named for the link.
"""

import asyncio
import itertools
import os
import time
from collections import deque

from .. import faults, features
from ..transports import medium
from ..crypto import SessionKey
from ..metrics import Counters, LinkQuality
from .constants import *  # noqa: F401,F403
from .messages import (CAPABILITIES, CHALLENGE, GOV, HANDSHAKE, HANDSHAKE_ACK,
                       KA_PROPOSE, KA_REQUEST, LINK2, LINK_RELEASE,
                       OBSERVED_ADDR, PING, PONG, STOP_RELAY)
from .sending import Outgoing, Patience
from ..node_id import NodeID
from ..packet import (MSG_ID_BLAKE2B, MSG_ID_SHA256, Packet, SEALED_OVERHEAD,
                      SealedFrame)
from ..proto2.sealed import LinkBroken, SealedLink
from ..proto2.wire import Refused
from ..transport import BaseTransport
from ..transports.contract import LinkBusy


# ---------------------------------------------------------------------------
# Peer state
# ---------------------------------------------------------------------------

# What the link itself lives on: ahead of whatever it carries.
_URGENT = frozenset((PING, PONG, CHALLENGE, HANDSHAKE, HANDSHAKE_ACK, LINK2, GOV,
                     KA_PROPOSE, KA_REQUEST, LINK_RELEASE, OBSERVED_ADDR,
                     CAPABILITIES, STOP_RELAY))

# Numbers the links this process opens, so a line in the log and a line in a
# trace can be said to be about the same link. Process-local and meaningless
# anywhere else, which is the point: it names a link without naming anybody.
_LINK_SERIAL = itertools.count(1)


def _describe_end(exc: BaseException) -> str:
    """A receive loop's last exception, in words, for a medium that gave none."""
    if isinstance(exc, asyncio.IncompleteReadError):
        return "the peer closed the connection"
    if isinstance(exc, EOFError):
        return "the peer closed the connection"
    text = " ".join(str(exc).split())[:96]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class _Sealing:
    """A packet on its way out of a sealed link. The medium asks for its bytes
    when they are about to go, and that is when it gets its number."""

    __slots__ = ("_link", "_packet")

    def __init__(self, link: SealedLink, packet: Packet) -> None:
        self._link, self._packet = link, packet

    @property
    def wire_len(self) -> int:
        return self._packet.wire_len + SEALED_OVERHEAD

    def pack(self) -> bytes:
        return self._link.seal(self._packet.pack(), time.monotonic())


class _Peer:

    def __init__(self, transport: BaseTransport, is_client_side: bool = False) -> None:
        self.transport = transport
        # Which link this is, for a person reading a log beside a trace:
        # ``L17/udp``. Fixed at birth — a label that changed would be two links.
        self.serial: int = next(_LINK_SERIAL)
        scheme = getattr(type(transport), "SCHEME", None)
        self.label: str = f"L{self.serial}/{scheme or 'link'}"
        # Why the receive loop stopped, in words: the medium's own account
        # where it gives one (`medium.end_reason`), the exception otherwise.
        # Set by the loop, read once by whoever writes the line saying the
        # link dropped. A link closed on purpose says why through its closer.
        self.end_reason: str = ""
        # Who to tell that a handler held this loop too long (`_SLOW_HANDLER`).
        # Set by the node; the link only measures.
        self.on_slow = None
        # The line saying this link ended has been written. One link, one
        # line, however many of the paths that end a link it went down.
        self.end_logged: bool = False
        # What its medium may still write into the log this minute
        # (`_LINK_NOTES_PER_MINUTE`): ``[minute started, lines written]``.
        self.notes_budget: list = [0.0, 0]
        # When probes on this link last could not be queued, so a link that is
        # busy for a minute is one line and not six hundred.
        self.busy_noted_at: float = 0.0
        # Whether the sweep last judged this link failing (`_link_is_failing`),
        # so the log says when it crossed and when it came back, not every
        # twenty seconds in between.
        self.failing: bool = False
        # What the traffic this link carries asks of it, as last told to the
        # medium (`MeshNode._apply_traffic_profiles`).
        self.traffic_profile: frozenset = frozenset()
        # Not None once the link is authenticated: v1's key, which encrypts
        # nothing, or the sealed link itself.
        self.session: SessionKey | SealedLink | None = None
        # -- protocol v2 (`sealing.py`) --
        # Whether a missing or altered frame can only be an attack here.
        self.ordered: bool = getattr(transport, "ORDERED", False) is True
        self.sealed: SealedLink | None = None       # every packet goes through it
        self.opening: SealedLink | None = None      # client: waiting for WELCOME
        self.exchange = None                        # sealing.LinkExchange
        self.invitation = None                      # what a joiner presents here
        # What it showed to be let in, judged again when something changes, the
        # date at which it runs out, and until when a repair is waited for.
        self.credential: bytes = b""
        self.judge_at: int | None = None
        self.orphan_until: float | None = None
        # Signature checks this peer may still cost, and since when; the time of
        # the next question to it about members and bans.
        self.gov_budget: list = [128.0, time.monotonic()]
        self.gov_asked_at: float | None = None
        # Why the exchange on this link failed, for whoever dialled it.
        self.refusal: str = ""
        self.refusal_code: int | None = None
        self.refusal_proved: bool = False
        self.proof = None           # a witness's question: who answers here?
        self.pending_kem_secret: bytes | None = None
        self.pending_challenge: bytes | None = None
        self.received_challenge: bytes | None = None
        self.authenticated_id: NodeID | None = None
        # The certificates that let this link in, so a revocation can tell the
        # links it takes back from those standing on another membership.
        self.admitted_by: tuple = ()
        # Who this link proved to be, whether or not we went on to serve it.
        # `authenticated_id` is only set for a link we keep; one refused because
        # it answered as somebody else — or as us — has still proved an identity
        # (the signature over our own challenge), and that is the one thing that
        # tells the dialler "wrong address" from "nobody answered".
        self.answered_as: NodeID | None = None
        # The node this link was dialled to reach, when the dialler knew. An
        # answer from anybody else ends at the handshake, before the link counts.
        self.expected_id: NodeID | None = None
        # Made by a meeting (`traversal.py`): the address it runs to is a mapping
        # in somebody's box, and nobody's address tomorrow.
        self.met: bool = False
        # The challenge on this link named our own id. Not proof of anything —
        # nothing has authenticated yet — so it names the dial outcome for an
        # operator and never strikes an address off. See `_handle_challenge`.
        self.claimed_self: bool = False
        self.is_client_side: bool = is_client_side
        # Last time a conversation (E2E handshake, data) crossed this link, in
        # either direction or on its way through. Keepalives and lookups do not
        # count: a link carrying only those is held for nothing.
        self.last_used: float = 0.0
        # The far end redialled a link we had closed for being idle: it wants
        # this one, so it is not ours to close again.
        self.peer_wants: bool = False
        # It said what it holds, and was sent the rest (`catchup.py`).
        self.caught_up: bool = False
        # The far end said it was closing this link on purpose: its ending is
        # not a loss to chase.
        self.released: bool = False
        # A second link to a node we already reach, opened to measure it
        # (address steering). It is a duplicate on purpose and the pass that
        # opened it closes the loser, so the duplicate reaper leaves it alone.
        self.probation: bool = False
        self.remote_addr: str | None = None   # dialled URI, for routing/reconnect
        # The address of this machine the link runs from, as it came up
        # (`ip_utils.link_source`). ``None`` where the medium has none.
        self.local_source: str | None = None
        # When this link stopped being served. Non-zero means everything that
        # arrives is dropped without a word — the link stays open and quiet
        # rather than closing, so the far end cannot tell "I have been found
        # out" from "the network is bad today", and keeps spending its effort
        # on a socket that leads nowhere. Cleared only by the link ending.
        self.tarpit_until: float = 0.0
        # What this peer said it can speak, and what that leaves us both able to
        # use. `None` — not an empty set — means it has said nothing, which is a
        # node from before the negotiation existed and must keep working exactly
        # as it did. Absence is never read as refusal (see `features.py`).
        self.features: frozenset | None = None
        self.agreed: frozenset | None = None
        # What the behavioural sweep reads. Three integers, incremented in the
        # receive loop and nowhere else: everything they feed is computed later,
        # on a timer that already runs. A detector that costs the hot path
        # anything has already done more damage than what it detects.
        self.undeclared: int = 0        # messages of a plane it said it lacks
        self.found_entries: int = 0     # routing candidates it has handed us
        self.found_self: int = 0        # …of which it named itself
        # Rule E2: answers we could hold beside other peers' answers to the
        # same question, and how many of them shared almost nothing with any of
        # them. Incremented once per lookup round, never per packet.
        self.answers_judged: int = 0
        self.answers_disjoint: int = 0
        # Handshakes this link has been allowed to make us verify. A joiner
        # legitimately needs more than one (the invite exchange re-drives it,
        # and a lost packet is retried), but not without end: the work is a
        # post-quantum verification per certificate plus one for the handshake
        # itself, and nothing above this handler is authenticated.
        self._handshake_attempts: int = 0
        self.dsa_pub: bytes = b""
        self._malformed: int = 0
        # Liveness / round-trip: set when we PING, cleared+measured on the PONG.
        self.ping_sent_at: float | None = None
        self.last_rtt: float | None = None
        self.quality = LinkQuality()  # latency spread and probe loss
        # -- the keepalive accord (see mlo.py) ------------------------------
        # What the peer proposed, and what that leaves the two of us held to.
        # `None` — not a default window — means it has proposed nothing, which
        # is a node from before this existed and keeps the classic cadence.
        self.ka_window: tuple | None = None
        self.ka_accord: tuple | None = None
        # When the accord last moved. A proposal crosses the link at the speed
        # of the link, so nothing is held against a peer for a short while
        # afterwards (`_KA_GRACE`).
        self.ka_accord_at: float = 0.0
        # The gap it last announced before its next probe, and what we last
        # asked it for. A request is cancelled by the peer announcing the
        # accord's floor: that is the one refusal the protocol allows, and it
        # is what keeps "I want the fast lane back" from looking like silence.
        self.ka_next_ms: int | None = None
        self.ka_asked_ms: int | None = None
        self.ka_asked_at: float = 0.0
        # What the far end asked *us* for, and when. Only ever slower than what
        # we were doing — a request can never make this node spend more (see
        # `_handle_ka_request`) — and it lapses at `_KA_TOLD_TTL` rather than
        # holding for ever: a request is a "go quiet for now", and a peer that
        # still wants it says so again.
        self.ka_told_ms: int | None = None
        self.ka_told_at: float = 0.0
        # What this link was last told about where we are, and when. `None` is
        # "nothing yet", which no advertised set can equal — so the first probe
        # on a link always carries the addresses.
        self.addrs_sent: tuple | None = None
        self.addrs_sent_at: float = 0.0
        # When this link is next probed. A fresh one is due at the classic
        # interval, exactly as it was when one interval served every link; what
        # moves it in is the sweep deciding this link has a twin worth
        # measuring against.
        self.ka_due: float = time.monotonic() + _LINK_KEEPALIVE_INTERVAL
        # …and what cadence that role calls for. Written by `_update_bundles`
        # on the sweep and read per probe: deciding it per probe would walk
        # every link to find out whether this one has a twin — ten times a
        # second, per link.
        self.ka_wanted_ms: int | None = None
        # Counters the behaviour sweep reads (rules K1–K3). Integers bumped in
        # the two handlers, never anything computed there.
        self.ka_outside: int = 0
        self.ka_ignored: int = 0
        self.ka_impossible: int = 0
        self.connected_at: float = time.monotonic()
        self.counters = Counters()   # per-link throughput
        self.total = None            # node-wide Counters, set by the node
        # Node-wide Trace, set by the node alongside `total`. None (or disabled)
        # costs one attribute test per packet, which is the point: this sits on
        # the hot path of every packet in and out.
        self.trace = None
        # Invoked when the receive loop exits on its own (dead link or abuse),
        # so the node can prune this peer. Cleared on intentional stop().
        self.on_dead = None
        # Invoked when a *frame* would not decode. The link's own counter below
        # is all this object can keep, and `AGENTS.md` is explicit that a count
        # kept per link is a count a peer sheds by reconnecting — so the node
        # hangs its identity-wide book here. Set by `MeshNode._new_peer`; a peer
        # nobody owns simply counts locally, which is the honest fallback.
        self.on_abuse = None
        # Called when an authenticated link has used up its allowance: the
        # node mutes it (`MeshNode._tarpit`) rather than have it closed here.
        self.on_overflow = None
        self._task: asyncio.Task | None = None
        # The link failed under a packet nobody was waiting for, or was too full
        # for one. Set by the node.
        self.on_broken = None
        self.on_refused = None
        self.patience = Patience()
        self.gov_answers: deque = deque()   # to its HAVE; one task sends them
        self.gov_answering = False
        self._outgoing = Outgoing(self._carry, self._offer, self._broken,
                                  self._refused)

    async def start(self, on_packet) -> None:
        self._task = asyncio.create_task(self._run(on_packet))

    async def _run(self, on_packet) -> None:
        try:
            await self._loop(on_packet)
        finally:
            cb = self.on_dead
            if cb is not None:
                self.on_dead = None
                try:
                    await cb(self)
                except Exception:
                    pass

    async def _loop(self, on_packet) -> None:
        while True:
            try:
                packet = await self.transport.receive()
            except asyncio.CancelledError:
                raise
            except (asyncio.IncompleteReadError, ConnectionError, OSError,
                    EOFError) as exc:
                # The link is dead — exit so the node reaps this peer, and say
                # how it died: the line that reports a dropped link is the one
                # an operator reads first, and it used to carry no reason.
                self.end_reason = (medium.end_reason(self.transport)
                                   or _describe_end(exc))
                return
            except Exception:
                # Malformed frame on a still-live link (e.g. bad length prefix,
                # oversized payload). One bad packet must never kill the link:
                # drop it, count the abuse, and keep serving. Persistent garbage
                # is treated as hostile and the peer is cut.
                self._charge_identity()
                if self.note_abuse():
                    if not self._muted_instead():
                        self.end_reason = "cut: too many frames that would not decode"
                        return
                    await asyncio.sleep(_MUTED_READ_PAUSE)
                continue
            # …and what came back has to *be* a packet. Everything below counts
            # its length, traces it and hands it to a handler, all three of
            # which assumed one — so a transport answering `None` raised
            # outside this guard, took the link down and left an unretrieved
            # task behind it. A medium that answers nonsense is charged for it
            # exactly like a frame that would not decode (`src/transports/medium.py`).
            packet = medium.received(packet)
            if packet is None:
                self._charge_identity()
                if self.note_abuse():
                    if not self._muted_instead():
                        self.end_reason = "cut: the medium handed back no packet"
                        return
                    await asyncio.sleep(_MUTED_READ_PAUSE)
                continue
            nbytes = packet.wire_len
            link = self.sealed or self.opening
            if link is not None or type(packet) is SealedFrame:
                # Nothing counts as a sign of life until it has verified, and
                # what does not verify is charged to nobody: on a datagram
                # medium anybody can send it.
                if link is None:
                    continue
                data = packet.data if type(packet) is SealedFrame else b"\x01" * 26
                try:
                    data = link.open(data, time.monotonic())
                except LinkBroken as exc:
                    self.end_reason = f"cut: {exc} (sealed link)"
                    return
                except Refused:
                    continue
                try:
                    packet = Packet.unpack(data)
                except Exception:
                    self._charge_identity()
                    if self.note_abuse() and not self._muted_instead():
                        self.end_reason = "cut: too many frames that would not decode"
                        return
                    continue
            self.counters.on_in(nbytes)
            if self.total is not None:
                self.total.on_in(nbytes)
            if self.trace is not None:
                self.trace.record("in", packet, nbytes, self.authenticated_id,
                                  self.label)
            started = time.monotonic()
            try:
                await on_packet(self, packet)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # malformed payload or handler bug — drop, loop continues
            held = time.monotonic() - started
            if held >= _SLOW_HANDLER and self.on_slow is not None:
                try:
                    self.on_slow(self, packet.type, held)
                except Exception:            # noqa: BLE001 — never the reason
                    pass

    def _muted_instead(self) -> bool:
        """Past its allowance, an authenticated link is muted, not closed.

        A close is the one signal a detected peer can read — it changes
        identity and starts again — so the link is handed to the node's tarpit,
        which drops what it sends and lets it go at a random moment. A link
        with no identity has nothing to hide that from, and closing it is what
        bounds the connections a stranger can hold open. Never raises."""
        if self.tarpit_until:
            return True
        hook = self.on_overflow
        if hook is None or self.authenticated_id is None:
            return False
        try:
            hook(self)
        except Exception:                       # noqa: BLE001 — never the reason
            return False
        return bool(self.tarpit_until)

    def _charge_identity(self) -> None:
        """Tell the node a frame would not decode, so the *identity* is charged.

        Every other violation in this product goes through
        `MeshNode._charge_abuse`, which charges the link **and** the node's
        reputation book. Frames that fail to decode were the exception: they
        were counted here, on the link, and nowhere else — so an authenticated
        peer could send noise up to the cut, reconnect, and start again, for
        ever, without its standing ever moving. That is exactly the shape
        `AGENTS.md` names when it says a count is kept per identity and not per
        link.

        Never raises: this is the receive loop, and a bookkeeping failure must
        not be a way to end one."""
        hook = self.on_abuse
        if hook is None or self.authenticated_id is None:
            return          # nothing better than the link counter to charge
        try:
            hook(self)
        except Exception:                       # noqa: BLE001 — never the reason
            pass

    def note_handshake_attempt(self) -> bool:
        """Claim one handshake attempt on this link. False once they run out."""
        self._handshake_attempts += 1
        return self._handshake_attempts <= _MAX_HANDSHAKE_ATTEMPTS

    def note_abuse(self) -> bool:
        """Count one thing this peer did that a correct node never does, and say
        whether it has now earned being cut.

        The receive loop counts frames it could not even decode; handlers count
        what decoded but was a lie — a claim signed by nobody, a name in a form
        the protocol forbids. Both are the same judgement ("this peer is not
        playing the protocol") so both feed the same counter, and the console
        shows it under one heading."""
        self._malformed += 1
        return self._malformed > _MAX_MALFORMED

    def msg_id_algorithm(self) -> int:
        """The hash this link's `msg_id` is sent under: BLAKE2b once the peer
        has *said* it accepts it, SHA-256 otherwise — silence here is a node
        that would drop the new id (`features.SINCE_NEGOTIATION`)."""
        agreed = self.agreed
        if agreed is not None and features.BLAKE2B_IDS in agreed:
            return MSG_ID_BLAKE2B
        return MSG_ID_SHA256

    async def send(self, packet: Packet) -> None:
        """Wait for the medium to take it. Never from the receive loop of
        another link: that is what :meth:`post` is for."""
        await self._outgoing.send(packet, packet.type in _URGENT)

    def post(self, packet: Packet) -> bool:
        """Leave it to go when it can; False when the link is too full for that.
        Never waits, and raises when the link is known to be gone."""
        return self._outgoing.post(packet, packet.wire_len, packet.type in _URGENT)

    async def pass_on(self, packet: Packet, came_by: '_Peer | None' = None) -> bool:
        """:meth:`post`, holding the receive loop of the link it came by a short
        while for room, on that link's own allowance. An answer of ours came by
        none, and holds nobody."""
        if came_by is None:
            return self.post(packet)
        return await self._outgoing.pass_on(packet, packet.wire_len,
                                            packet.type in _URGENT, came_by.patience)

    def _for_medium(self, packet: Packet) -> tuple:
        packet = packet.for_link(self.msg_id_algorithm())
        return packet, (packet if self.sealed is None
                        else _Sealing(self.sealed, packet))

    async def _carry(self, packet: Packet) -> None:
        packet, carried = self._for_medium(packet)
        await self.transport.send(carried)
        self._note_out(packet, carried.wire_len)

    def _offer(self, packet: Packet) -> bool:
        packet, carried = self._for_medium(packet)
        offer = getattr(self.transport, "offer", None)
        try:
            if offer is None or offer(carried) is not True:
                return False
        except LinkBusy:                        # full, said the way `send` says it
            return False
        self._note_out(packet, carried.wire_len)
        return True

    def _broken(self, exc: BaseException) -> None:
        self._tell(self.on_broken, exc)

    def _refused(self, packet: Packet) -> None:
        self._tell(self.on_refused, packet)

    def _tell(self, hook, what) -> None:
        if hook is not None:
            try:
                hook(self, what)
            except Exception as exc:            # noqa: BLE001 — a bug of ours
                faults.note("link hook", exc)

    def _note_out(self, packet: Packet, nbytes: int) -> None:
        self.counters.on_out(nbytes)
        if self.total is not None:
            self.total.on_out(nbytes)
        if self.trace is not None:
            self.trace.record("out", packet, nbytes, self.authenticated_id,
                              self.label)

    async def stop(self) -> None:
        self.on_dead = None  # intentional shutdown — do not trigger reaping
        self._outgoing.stop()
        if self._task:
            self._task.cancel()
            # Bounded. A cancelled receive task normally dies at once, but when
            # the cancellation lands on a read future that was already cancelled
            # the task is left flagged "cancelling", waiting for a wake-up that
            # never comes — and stop() waited with it, forever (seen roughly one
            # teardown in three with several peers). Closing the transport below
            # tears the link down regardless, so give up waiting and finish.
            try:
                async with asyncio.timeout(_PEER_STOP_TIMEOUT):
                    await self._task
            except (asyncio.CancelledError, TimeoutError, Exception):
                pass
        await medium.close(self.transport)


__all__ = [
    "_Peer",
]

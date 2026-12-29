"""
UDP transport — the mesh over UDP with a reliability layer and NAT hole punching.

UDP is connectionless and unreliable: datagrams can be lost, duplicated, or
reordered. The mesh protocol (handshake, E2E key exchange, data) assumes
reliable, in-order delivery. This transport bridges that gap with a lightweight
reliability layer on top of asyncio datagram sockets:

- Sequence numbers + cumulative/selective ACKs
- Retransmission on a timer measured from the link's own round trips
  (RFC 6298), backed off once per timeout rather than once per frame
- A congestion window (slow start, then additive increase, halved on loss)
  and a hard flow-control window: a frame is never sent untracked
- Reordering buffer (bounded)
- Packets larger than a safe datagram split across frames, once the far end
  says it puts them back together
- Keepalive frames to maintain NAT mappings

Because it speaks the same ``BaseTransport`` / ``BaseServer`` interface as TCP,
the whole mesh — invite, handshake, routing, E2E — runs over it unchanged.

A single ``UDPServer`` binds one UDP socket and multiplexes all peer transports
through a dispatch table keyed by its numeric ``(ip, port)``. Incoming datagrams from an
unknown source create a new ``UDPTransport`` and trigger
``on_new_connection`` — exactly like a TCP accept loop.

Robustness (see AGENTS.md): every buffer is bounded, every frame is
structurally validated, and hostile datagrams are counted and dropped — never
crashing the receive loop.
"""
from __future__ import annotations

import asyncio
import math
import os
import socket
import struct
import time
from collections import deque

from .contract import (BaseTransport, BaseServer, LinkBusy, ListenError,
                       listen_error, option)
from .resolve import canonical, host_port, numeric, resolve, source_key
from .. import faults
from ..mesh.constants import UDP_OPENING_WAITS, UDP_REOPEN_FIRST, UDP_REOPEN_MAX
from ..packet import MAX_FRAME, Packet, SealedFrame, read_frame

# ---------------------------------------------------------------------------
# Frame format
#
#   seq(4)        — sequence number of this frame (uint32, wraps at 2^32)
#   ack(4)        — highest consecutive seq received from peer
#   sack(4)       — bitmap: bit i set = seq (ack+1+i) received (selective ACK)
#   flags(1)      — 0x01=ACK-only, 0x02=keepalive, 0x04=data, 0x08=fin,
#                   0x10=more (this data frame is a segment, the packet goes
#                   on in the next one), 0x20=segments (the sender reassembles)
#   payload_len(2)— length of payload (0 for keepalive/ACK-only)
#   payload(N)    — Packet.pack() bytes, a segment of them, or empty
#
# Total header: 15 bytes. Max payload: 65535 (but MAX_FRAME is less).
# ---------------------------------------------------------------------------

_FRAME = struct.Struct("!IIIBH")
_FRAME_SIZE = _FRAME.size
_MAGIC = b"NUDP"  # 4-byte magic prefix to distinguish from raw garbage / probes

FLAG_ACK_ONLY = 0x01
FLAG_KEEPALIVE = 0x02
FLAG_DATA = 0x04
FLAG_FIN = 0x08
FLAG_MORE = 0x10
FLAG_SEGMENTS = 0x20

_MAX_PAYLOAD = 60000
# A packet larger than one datagram of `_SEGMENT` bytes is split across frames,
# once the far end has said it reassembles (FLAG_SEGMENTS on any frame of its):
# a datagram above the path MTU is fragmented by IP, and losing any fragment
# loses the whole frame. 1 200 bytes fits every path IPv6 allows (1 280) under
# its headers. An old peer never sets the flag and keeps getting whole packets.
_SEGMENT = 1200
_SEGMENT_PAYLOAD = _SEGMENT - len(_MAGIC) - _FRAME_SIZE
_MAX_UNACKED = 256          # max unacknowledged frames in retransmit buffer
_MAX_REORDER = 256          # max out-of-order frames buffered
# A frame count is not a memory bound: a frame carries up to _MAX_PAYLOAD, so
# 256 of them is 15 MB per link and an attacker chooses every byte by sending
# sequence numbers ahead of the cursor and never filling the gap. Both buffers
# are therefore bounded in bytes as well as in entries — whichever binds first.
_MAX_REORDER_BYTES = 2 * 1024 * 1024    # out-of-order frames held, in bytes
_MAX_DECODED_BYTES = 2 * 1024 * 1024    # decoded packets waiting for receive()
_MAX_SEND_QUEUE = 128       # max packets waiting to be framed and sent
# …and in bytes: the queue is first in, first out, so what sits in it is what the
# next packet waits behind — 128 packets of 60 kB are eight seconds of a 1 MB/s
# line. Closed at this much, so it holds at most one packet more.
_MAX_SEND_QUEUE_BYTES = 128 * 1024
# How long send() waits for room in that queue before refusing the packet.
# Waiting, not failing: a full queue is a link that is busy, and refusing the
# packet outright turned every burst into an error at the caller. What it
# raises then is `LinkBusy`, never `ConnectionError`: the link is full, not gone,
# and the caller that read "gone" tore down a working link under load.
_SEND_WAIT = 10.0
# Floors of the retransmit timeout, seconds. A short timer recovers a lost
# frame sooner and resends frames that were only late: a wifi or VPN path that
# stalls for a few hundred milliseconds overruns any timer shorter than the
# stall. Traffic declared realtime (a lost frame is a gap in a call) or bulk (a
# timer waiting on a lossy path is throughput lost) keeps 50 ms; a link carrying
# neither waits at least 200 ms and leaves most stalls alone (`gotchas.md`, "A
# timer that fired on every stall").
_RTO_MIN = 0.050
_RTO_FLOOR = 0.200
_RTO_INITIAL = 0.200        # before the first round trip has been measured
_RTO_MAX = 2.0              # max retransmit timeout after backoff
# The congestion window, in bytes of frames in flight. It starts small, doubles
# every round trip that loses nothing (slow start), grows by one step per round
# trip past the threshold, and halves on a loss — once per window, not once per
# frame lost. Sending everything queued at once is what overflowed a 208 kB
# socket buffer and turned one burst into a two-second stall.
_CWND_INITIAL = 64 * 1024
_CWND_MIN = 32 * 1024
_CWND_MAX = 8 * 1024 * 1024
_CWND_STEP = 16 * 1024      # congestion-avoidance growth per round trip
# The window is held by delay too. A router that queues megabytes before it drops
# anything gives loss-based control nothing to react to until every packet waits
# seconds in it. So the shortest round trip of the last minutes is the path, and
# what a whole round takes above that is a queue of ours: past `_DELAY_TARGET`,
# twice running, the window is cut in proportion. The round's *shortest* trip,
# and twice, because a wifi path that stalls once delays every frame it holds.
_DELAY_TARGET = 0.150
_DELAY_ROUND_MIN = 0.050
_BASE_BUCKET = 300.0        # the shortest trip is kept over two of these
# Selectively acknowledged frames above a hole that make the hole a loss rather
# than a reordering (TCP's three duplicate ACKs).
_DUP_THRESHOLD = 3
# What the socket asks the kernel for. Best effort: the kernel caps it at
# net.core.rmem_max / wmem_max, and the window above is what actually keeps a
# burst inside whatever buffer it grants.
_SOCK_BUFFER = 4 * 1024 * 1024
_RTX_CHECK = 0.020          # retransmit check interval
_KEEPALIVE_INTERVAL = 25.0  # NAT mapping refresh, seconds
# Dead-link horizon: 3 missed keepalives, so it MUST exceed both this interval
# and the mesh-level PING cadence (20s) — a shorter value condemns healthy,
# merely-quiet links whenever the two timers' phases align (route flapping).
_KEEPALIVE_TIMEOUT = 75.0   # 3 missed keepalives → dead link
_ACK_DELAY = 0.010          # max delay before sending a standalone ACK
_RECV_TIMEOUT = 120.0       # overall receive inactivity timeout
# A waiting receive() is woken by the arrival event; this only bounds how long
# it sits there before re-reading `_closed`, which nothing signals.
_RECV_WAKE = 0.5
# A link closed here is remembered for this long, so that frames still arriving
# from a far end that missed our FIN are answered with one rather than taken
# for a new connection (see `UDPServer._answer_closed`). Bounded in entries, and
# the answer is rate-limited per address: it is a datagram sent in reply to a
# datagram, and must never be a way to make this node send more than it gets.
_CLOSED_MEMORY = 30.0
_CLOSED_TRACKED = 256
_FIN_REPLY_GAP = 1.0
# How far from the expected sequence a frame of the link can be: resends of what
# we already have on one side, a full window and its reordering on the other.
_WINDOW = _MAX_UNACKED + _MAX_REORDER
# A link is doubted once nothing of its own has arrived for this long: only then
# may a frame that does not belong to it open another from the same address, or
# one that does belong, from another port, move it there. A link in use never is.
_LINK_SILENT = 2.0
_SUCCESSOR_GAP = 5.0        # between two successors, or two moves, of one link
_MOVE_GAP = 5.0
# How often one link may report a retransmit timeout or a refused send. Under
# real loss these happen many times a second, and a log that says so many times
# a second says nothing the count beside it does not.
_NOTE_GAP = 5.0


def _parse_frame(data: bytes) -> tuple | None:
    """``(seq, ack, sack, flags, payload)``, or None for what is not a frame."""
    if len(data) < len(_MAGIC) + _FRAME_SIZE or data[:len(_MAGIC)] != _MAGIC:
        return None
    seq, ack, sack, flags, length = _FRAME.unpack_from(data, len(_MAGIC))
    payload = data[len(_MAGIC) + _FRAME_SIZE:]
    return (seq, ack, sack, flags, payload) if len(payload) == length else None


def _near(seq: int, cursor: int, reach: int) -> bool:
    """Is ``seq`` less than ``reach`` ahead of ``cursor``, or no more behind?"""
    return ((seq - cursor + reach) & 0xFFFFFFFF) < 2 * reach


def _fmt_addr(host: str, port: int) -> str:
    """Format an address for display / logging."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _uri(scheme: str, host: str, port: int) -> str:
    host = str(host).split("%", 1)[0]
    return f"{scheme}://[{host}]:{port}" if ":" in host else f"{scheme}://{host}:{port}"


class _Sent:
    """One frame in flight: what to resend, when, and whether its round trip
    can still be trusted as a measurement (Karn: never time a retransmit)."""

    __slots__ = ("frame", "deadline", "sent_at", "resent", "fast", "resent_at")

    def __init__(self, frame: bytes, deadline: float, sent_at: float) -> None:
        self.frame = frame
        self.deadline = deadline
        self.sent_at = sent_at
        self.resent = False
        self.fast = False
        self.resent_at = 0.0


def _open_socket(family: int, *, bind: tuple | None = None,
                 connect: tuple | None = None) -> socket.socket:
    """A non-blocking datagram socket on a numeric address. OSError, holding
    nothing, when the system says no."""
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        if bind is not None:
            if family == socket.AF_INET6:
                # A wildcard IPv6 listener serves IPv4 too, whatever the
                # system's default: a node has one UDP listener.
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock.bind(bind)
        if connect is not None:
            sock.connect(connect)
    except BaseException:
        sock.close()
        raise
    return sock


async def _attach(sock: socket.socket, owner) -> asyncio.DatagramTransport:
    """Hand a bound or connected socket to the loop."""
    try:
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _DatagramProtocol(owner), sock=sock)
    except BaseException:
        sock.close()
        raise
    _grow_buffers(transport)
    return transport


async def _bind(address: str) -> socket.socket:
    """A socket bound to ``address``, or :class:`ListenError`."""
    host, port = host_port(address, listening=True)
    last: OSError | None = None
    try:
        for family, sockaddr in await resolve(host, port):
            try:
                return _open_socket(family, bind=sockaddr)
            except OSError as exc:
                last = last or exc
        raise last
    except OSError as exc:
        raise listen_error(address, exc) from exc


def _grow_buffers(transport) -> None:
    """Ask for larger socket buffers. Never fatal: the kernel may refuse or cap
    it, and the congestion window copes with whatever it grants."""
    try:
        sock = transport.get_extra_info("socket")
        if sock is None:
            return
        for option in (socket.SO_RCVBUF, socket.SO_SNDBUF):
            try:
                sock.setsockopt(socket.SOL_SOCKET, option, _SOCK_BUFFER)
            except OSError:
                pass
    except Exception:
        pass


class _SendQueue(asyncio.Queue):
    """Packets waiting to be framed, bounded in entries and in bytes. An empty
    one takes any packet."""

    _bytes = 0

    def _put(self, packet) -> None:
        super()._put((packet, packet.wire_len))
        self._bytes += packet.wire_len

    def _get(self):
        packet, size = super()._get()
        self._bytes -= size
        return packet

    def full(self) -> bool:
        return super().full() or self._bytes >= _MAX_SEND_QUEUE_BYTES


class _ReliableLink:
    """
    Reliability state for one direction of a UDP transport.

    Manages sequence numbers, retransmission, ACK tracking, and reordering.
    Both send and receive sides are encapsulated here so UDPTransport stays
    thin.
    """

    def __init__(self) -> None:
        # Send side. The initial sequence is random, not zero: the frame header
        # is not authenticated (only the mesh Packet inside it is), and the
        # endpoints of a link are public — they are gossiped in
        # `advertised_uris` and in FOUND_NODE. A predictable cursor let anyone
        # who knew both addresses spoof a frame at exactly the next expected
        # sequence, so the real peer's next frame looked like a duplicate and
        # was dropped. Randomising costs nothing and removes the guess.
        self._send_seq: int = int.from_bytes(os.urandom(4), "big")
        # Whether the far end has shown it knows where our sequence starts:
        # it acknowledged a frame, or the point just before the first one.
        self.opened: bool = False
        self._unacked: dict[int, _Sent] = {}   # seq → frame in flight, in order
        self._inflight: int = 0                # bytes of those frames
        self._send_queue: _SendQueue = _SendQueue(_MAX_SEND_QUEUE)
        # Set when an ACK frees room in the window, so a send loop parked on a
        # full window wakes the moment it can go rather than on a timer.
        self._room: asyncio.Event = asyncio.Event()
        # Round-trip estimate (RFC 6298). `_rto` is what a frame waits now: the
        # estimate times the backoff, which doubles once per timeout of the
        # oldest frame and resets on the next clean measurement.
        self._srtt: float | None = None
        self._rttvar: float = 0.0
        # The shortest round trip measured on this link: no answer to a resend
        # can come back faster than half of it (`_acknowledge`).
        self._min_rtt: float | None = None
        # Set when an ACK proved a resend needless; read once per ACK.
        self._late_original: bool = False
        self._rto_base: float = _RTO_INITIAL
        self._rto_floor: float = _RTO_FLOOR
        self._backoff: int = 1
        self._rto: float = _RTO_INITIAL
        # When the far end's cursor last moved: every timer runs from then at
        # the earliest (RFC 6298, 5.3).
        self._advanced_at: float = -math.inf
        # Congestion control. `_recover` is the first sequence sent after the
        # last reduction: a loss among frames sent before it belongs to the
        # same event and does not halve the window a second time.
        self._cwnd: float = float(_CWND_INITIAL)
        self._ssthresh: float = float(_CWND_MAX)
        self._recover: int = self._send_seq
        # The path's own round trip: the shortest of this bucket and of the one
        # before (`_BASE_BUCKET`), and when the bucket ends.
        self._base: list[float] = [math.inf, math.inf]
        self._base_until: float = 0.0
        # The round being watched (`_watch_delay`): its start, its shortest
        # trip, the most in flight during it, and how many rounds running have
        # stood above the target.
        self._round_start: float = 0.0
        self._round_min: float = math.inf
        self._round_peak: int = 0
        self._standing: int = 0
        # A trip longer than this in the round after a cut: it changed nothing.
        self._unmoved: float = math.inf
        self._no_growth_before: float = 0.0
        self._over_window: bool = False
        # F-RTO (RFC 5682). A timeout resends the oldest frame alone, then the
        # next two ACKs say whether anything was lost: 1 waits for the first
        # one that moves the cursor, 2 for the second. `_undo` holds what the
        # window and threshold were before the last cut, and whether a timeout
        # or a fast retransmit made it, for the case where it answered no loss
        # at all.
        self._frto: int = 0
        self._undo: tuple[float, float, bool] | None = None

        # Receive side. Set from the first frame that arrives, so the peer's
        # random initial sequence is adopted rather than assumed to be zero.
        self._recv_next: int = 0          # next expected seq to deliver in-order
        self._recv_started: bool = False
        # seq → (payload, FLAG_MORE set), the out-of-order buffer
        self._reorder: dict[int, tuple[bytes, bool]] = {}
        self._reorder_bytes: int = 0      # what that buffer is actually holding
        self._sack: int = 0               # selective-ack bitmap, kept in step
        # Segments of a packet delivered in order, waiting for its last one.
        # Never more than one packet's worth: past that the far end is lying,
        # and what it sends is dropped up to the end of that packet.
        self._partial: list[bytes] = []
        self._partial_bytes: int = 0
        self._partial_spoilt: bool = False
        # Whether the far end reassembles segments (`_SEGMENT`). Learnt from
        # FLAG_SEGMENTS on a frame inside its window, and never unlearnt.
        self.peer_reassembles: bool = False

        # ACK coalescing
        self._ack_pending: bool = False
        self._ack_timer: asyncio.Task | None = None

        # Keepalive
        self._last_recv_time: float = time.monotonic()
        self._keepalive_misses: int = 0
        # Observability: how much work the reliability layer had to redo.
        self.retransmits: int = 0
        self.reordered: int = 0
        # Times the oldest frame ran out its timer — the event that drops the
        # window to its floor, and the one that says a path stopped carrying.
        self.timeouts: int = 0
        # Timeouts F-RTO found spurious: the originals were only late.
        self.spurious: int = 0
        # The same for fast retransmits: a SACK hole the original then filled.
        self.spurious_fast: int = 0

    # -- send side --------------------------------------------------------

    def enqueue(self, packet: Packet) -> bool:
        """Queue a packet for sending. Returns False if the queue is full."""
        try:
            self._send_queue.put_nowait(packet)
            return True
        except asyncio.QueueFull:
            return False

    def can_send(self, size: int) -> bool:
        """Is there room in the window for a frame of ``size`` bytes?

        Always yes for the first frame in flight, so a single frame larger
        than the congestion window still goes. Never past `_MAX_UNACKED`
        frames: a frame sent without being tracked is a frame nobody will ever
        resend, and the receiver's cursor then waits for it for ever — the
        reliable link silently stops being one."""
        if not self._unacked:
            return True
        return (len(self._unacked) < _MAX_UNACKED
                and self._inflight + size <= self._cwnd)

    def segments(self, payload: bytes) -> list[bytes]:
        """How ``payload`` goes on the wire: whole to a far end that does not
        reassemble, in `_SEGMENT_PAYLOAD` pieces to one that does."""
        if not self.peer_reassembles or len(payload) <= _SEGMENT_PAYLOAD:
            return [payload]
        return [payload[i:i + _SEGMENT_PAYLOAD]
                for i in range(0, len(payload), _SEGMENT_PAYLOAD)]

    def build_frame(self, packet: Packet) -> bytes:
        """Build a data frame for the given packet and track it for retransmit."""
        return self.build_segment(packet.pack(), more=False)

    def build_segment(self, payload: bytes, more: bool) -> bytes:
        """Build a data frame and track it for retransmit; ``more`` says the
        packet goes on in the next frame.

        Always tracked. The window is the send loop's to respect
        (`can_send`); this never drops a frame from the book to make room."""
        seq = self._send_seq
        self._send_seq = (self._send_seq + 1) & 0xFFFFFFFF
        ack, sack = self._build_ack()
        flags = FLAG_DATA | FLAG_SEGMENTS | (FLAG_MORE if more else 0)
        header = _FRAME.pack(seq, ack, sack, flags, len(payload))
        frame = _MAGIC + header + payload
        now = time.monotonic()
        self._unacked[seq] = _Sent(frame, now + self._rto, now)
        self._inflight += len(frame)
        self._round_peak = max(self._round_peak, self._inflight)
        return frame

    def opening_clear(self) -> bool:
        """May another data frame go, as far as the opening is concerned?

        The far end adopts its cursor from the first frame it sees. Until it is
        known to have one, a second frame in flight that overtakes a lost first
        one would set that cursor past it, and the first — resent — would be
        refused as old and acknowledged as delivered. So one at a time, for one
        round trip."""
        return self.opened or not self._unacked

    def _control_seq(self) -> int:
        """The sequence a frame carrying no data goes under: the next one — or,
        while the opening frame may be lost, that frame's own, for the reason
        above. An ACK is what usually overtakes it."""
        if not self.opened and self._unacked:
            return next(iter(self._unacked))
        return self._send_seq

    def build_keepalive(self) -> bytes:
        """Build a keepalive frame (no payload, no retransmit tracking)."""
        ack, sack = self._build_ack()
        header = _FRAME.pack(self._control_seq(), ack, sack,
                             FLAG_KEEPALIVE | FLAG_SEGMENTS, 0)
        return _MAGIC + header

    def build_ack_only(self) -> bytes:
        """Build a standalone ACK frame."""
        ack, sack = self._build_ack()
        header = _FRAME.pack(self._control_seq(), ack, sack,
                             FLAG_ACK_ONLY | FLAG_SEGMENTS, 0)
        return _MAGIC + header

    def build_fin(self) -> bytes:
        """Build a FIN frame to signal graceful close."""
        ack, sack = self._build_ack()
        header = _FRAME.pack(self._control_seq(), ack, sack,
                             FLAG_FIN | FLAG_SEGMENTS, 0)
        return _MAGIC + header

    def _build_ack(self) -> tuple[int, int]:
        """Build cumulative ack + selective ack bitmap.

        The bitmap is maintained as frames land rather than rebuilt here: this
        is called for every frame built *and* every standalone ACK, which
        `_process_frame` emits after every data frame, and it used to walk the
        whole reorder buffer each time — up to 1 024 entries at the maximum
        setting."""
        return (self._recv_next - 1) & 0xFFFFFFFF, self._sack

    def _recompute_sack(self) -> None:
        """Rebuild the bitmap from the buffer. Only when the cursor moves.

        Bit ``i`` is sequence ``ack + 1 + i`` — the sender reads it so
        (`process_ack`), and bit 0 is the hole the cursor waits on, so it is
        never set. One bit off and the sender retires the very frame that is
        missing, never resends it, and the cursor waits on it for ever."""
        sack = 0
        base = self._recv_next
        for seq in self._reorder:
            offset = (seq - base) & 0xFFFFFFFF
            if 0 < offset < 32:
                sack |= (1 << offset)
        self._sack = sack

    def process_ack(self, ack: int, sack: int) -> list[bytes]:
        """Process incoming ACK + SACK, removing acknowledged frames.

        Cumulative ACK means all frames with seq <= ack have been received.
        We use unsigned wraparound distance: a frame s is cumulatively ACKed
        if the forward distance (ack - s) mod 2^32 is small (< _MAX_UNACKED).

        Returns the frames to resend *now*: a hole with `_DUP_THRESHOLD`
        selectively acknowledged frames above it is a loss, and waiting out the
        timer for it would idle the whole window behind one frame.
        """
        now = time.monotonic()
        acked = 0
        advanced = 0
        if (not self.opened and self._unacked
                and (ack + 1) & 0xFFFFFFFF == next(iter(self._unacked))):
            self.opened = True
            self._room.set()
        # Sequence numbers are issued in order, so `_unacked` is in order too:
        # the cumulative ack clears a *prefix*. Walking the whole window (and
        # copying its key list) on every incoming frame was O(window) per
        # datagram, for a window of up to `_MAX_UNACKED`.
        cleared = []
        for s in self._unacked:
            if ((ack - s) & 0xFFFFFFFF) >= _MAX_UNACKED:
                break
            cleared.append(s)
        for s in cleared:
            acked += self._acknowledge(self._unacked.pop(s), now)
        advanced = len(cleared)
        if advanced:
            self._advanced_at = now

        # Selective ACK: bits indicate seqs received above the cumulative ack
        base = (ack + 1) & 0xFFFFFFFF
        if sack:
            for i in range(32):
                if sack & (1 << i):
                    entry = self._unacked.pop((base + i) & 0xFFFFFFFF, None)
                    if entry is not None:
                        acked += self._acknowledge(entry, now)

        if self._late_original:
            self._late_original = False
            self._needless_cut()
        elif self._frto:
            self._frto_step(advanced, sack, now)
        if acked:
            self._grow(acked, now)
        if acked:
            self.opened = True
        if acked or not self._unacked:
            self._room.set()
        return self._fast_retransmit(base, sack, now) if sack else []

    def _frto_step(self, advanced: int, sack: int, now: float) -> None:
        """Decide a timeout from the ACKs that follow it (RFC 5682).

        Only the oldest frame went out again, so every other frame of the
        window is an original. An ACK that moves the cursor twice running is
        those originals arriving: the timer fired on a late path, not a lossy
        one, the cut is undone, and their round trips — which Karn's rule
        allows, since they were sent once — teach the estimate how late the
        path is. A duplicate ACK at either step says a frame really is missing,
        and the rest of the window is resent as before.

        Resending the whole window instead leaves nothing that may be timed,
        so on a path grown slower than the timer the estimate keeps the idle
        round trip while the timer backs off to its ceiling."""
        if not advanced:
            if sack:
                self._frto_lost(now)
            return
        if self._frto == 1 and self._outstanding_before_recover():
            self._frto = 2
            return
        if self._frto == 2:
            self._needless_cut()
            return
        self._frto = 0
        self._undo = None

    def _needless_cut(self) -> None:
        """The originals were only late: count it against what cut the
        window, and undo the cut, once."""
        if self._frto or (self._undo is not None and self._undo[2]):
            self.spurious += 1
        elif self._undo is not None:
            self.spurious_fast += 1
        if self._undo is not None:
            self._cwnd = max(self._cwnd, self._undo[0])
            self._ssthresh = max(self._ssthresh, self._undo[1])
        self._frto = 0
        self._undo = None

    def _frto_lost(self, now: float) -> None:
        """A real loss after all: what the timeout held back goes now."""
        self._frto = 0
        self._undo = None
        for seq, entry in self._unacked.items():
            if not entry.resent and self._before_recover(seq):
                entry.deadline = now

    def _before_recover(self, seq: int) -> bool:
        """Was ``seq`` sent before the last reduction of the window?"""
        return ((seq - self._recover) & 0xFFFFFFFF) >= 0x80000000

    def _outstanding_before_recover(self) -> bool:
        return any(self._before_recover(seq) for seq in self._unacked)

    def _acknowledge(self, entry: _Sent, now: float) -> int:
        """Retire one frame; time it if its round trip means anything.

        Karn's rule forbids timing a resent frame, since the ACK cannot say
        which copy it answers — except when it arrives sooner after the resend
        than half the shortest round trip this link has ever made: then it
        answers the original, which was late, not lost (Allman & Paxson, 1999).
        With one frame in flight — an idle link carrying its probes — the
        frames slower than the timer are exactly the ones resent and F-RTO
        needs a second frame to decide, so this is the only way such a link
        learns how late its path gets."""
        self._inflight -= len(entry.frame)
        if not entry.resent:
            self._sample(now - entry.sent_at)
            self._watch_delay(entry.sent_at, now)
        elif (self._min_rtt is not None
                and now - entry.resent_at < self._min_rtt / 2):
            self._sample(now - entry.sent_at)
            self._late_original = True
        return len(entry.frame)

    def _sample(self, rtt: float) -> None:
        """RFC 6298, with a floor of `_RTO_FLOOR` (`_RTO_MIN` for declared
        traffic) rather than a second: a mesh link across a room must not wait
        a second to resend.

        The only thing that brings a backed-off timer back down. A window that
        merely emptied says nothing about the path, and resetting there would
        put the timer back on the estimate that had just fired too early."""
        rtt = max(0.0, rtt)
        if self._min_rtt is None or rtt < self._min_rtt:
            self._min_rtt = rtt
        if self._srtt is None:
            self._srtt, self._rttvar = rtt, rtt / 2
        else:
            self._rttvar = 0.75 * self._rttvar + 0.25 * abs(self._srtt - rtt)
            self._srtt = 0.875 * self._srtt + 0.125 * rtt
        self._backoff = 1
        self._set_timer()

    def _set_timer(self) -> None:
        self._rto_base = min(_RTO_MAX, max(
            self._rto_floor, self._srtt + max(_RTX_CHECK, 4 * self._rttvar)))
        self._rto = min(_RTO_MAX, self._rto_base * self._backoff)

    def set_rto_floor(self, floor: float) -> None:
        """The shortest the timer may run, applied now, not at the next ACK."""
        self._rto_floor = floor
        if self._srtt is not None:
            self._set_timer()

    def _watch_delay(self, sent_at: float, now: float) -> None:
        """One clean round trip, for the delay bound (`_DELAY_TARGET`).

        Only frames sent inside a round are counted in it, so a round begun
        after a cut, or after a stall, sees none of the queue that came before.

        A wait that stands with no more in flight than the smallest window, or
        that a cut did not shorten, is not our queue: the path got longer, or
        somebody else fills it. It is then the path, or this link would crawl
        until the memory of a faster one ran out."""
        rtt = max(0.0, now - sent_at)
        if now >= self._base_until:
            self._base = [math.inf, self._base[0]]
            drain = self._base_until and self._round_peak > _CWND_MIN
            self._base_until = now + _BASE_BUCKET
            if drain:
                # Let our own queue out, or the next bucket takes it for the
                # path. The threshold is kept, so the window comes back at once.
                self._cwnd = max(float(_CWND_MIN),
                                 min(self._cwnd, self._round_peak) / 4)
                self._no_growth_before = now + 2 * self._srtt
        self._base[0] = min(self._base[0], rtt)
        if sent_at <= self._round_start:
            return
        self._round_min = min(self._round_min, rtt)
        if now - self._round_start < max(_DELAY_ROUND_MIN, self._srtt):
            return
        shortest, peak = self._round_min, self._round_peak
        self._round_start, self._round_min = now, math.inf
        self._round_peak = self._inflight
        limit = min(self._base) + _DELAY_TARGET
        unmoved, self._unmoved = self._unmoved, math.inf
        if shortest <= limit:
            self._standing = 0
            return
        if shortest > unmoved:
            self._base = [shortest, math.inf]
            return
        self._standing += 1
        if self._standing < 2:
            return
        self._standing = 0
        if peak <= _CWND_MIN:
            self._base = [shortest, math.inf]
            return
        used = min(self._cwnd, peak)
        self._cwnd = self._ssthresh = max(float(_CWND_MIN), used * limit / shortest)
        self._over_window = True
        kept = self._cwnd / used
        if kept < 0.8:                      # enough of a cut to tell by
            self._unmoved = shortest * (1 + kept) / 2

    def _grow(self, acked: int, now: float) -> None:
        if now < self._no_growth_before:
            return
        # After a cut for delay, what is acknowledged first was sent before it,
        # and growing on that would undo it.
        if self._over_window:
            if self._inflight > self._cwnd:
                return
            self._over_window = False
        if self._cwnd < self._ssthresh:
            self._cwnd += acked                              # slow start
        else:
            self._cwnd += acked * _CWND_STEP / self._cwnd    # one step per RTT
        self._cwnd = min(self._cwnd, float(_CWND_MAX))

    def _loss(self, seq: int, timeout: bool) -> None:
        """One congestion event: halve the window, once per window of frames.

        A loss of a frame sent before the last reduction is the same event
        seen again — a burst that lost twenty frames lost them to one queue
        overflowing, and halving twenty times is what used to collapse the
        link. A timeout of the oldest frame is the stronger signal and drops
        the window to its floor, as TCP does."""
        if self._before_recover(seq):
            return                    # sent before the last reduction
        self._undo = (self._cwnd, self._ssthresh, timeout)
        self._ssthresh = max(self._cwnd / 2, float(_CWND_MIN))
        self._cwnd = float(_CWND_MIN) if timeout else self._ssthresh
        self._recover = self._send_seq

    def _fast_retransmit(self, base: int, sack: int, now: float) -> list[bytes]:
        frames: list[bytes] = []
        above = bin(sack).count("1")
        for i in range(32):
            if above < _DUP_THRESHOLD:
                break
            if sack & (1 << i):
                above -= 1
                continue
            seq = (base + i) & 0xFFFFFFFF
            entry = self._unacked.get(seq)
            if entry is None or entry.fast:
                continue
            entry.fast = entry.resent = True
            entry.resent_at = now
            entry.deadline = now + self._rto
            self._loss(seq, timeout=False)
            frames.append(entry.frame)
        self.retransmits += len(frames)
        return frames

    def get_retransmit_frames(self) -> list[bytes]:
        """Return frames that have exceeded their RTO deadline for retransmit.

        The timer backs off once per timeout of the **oldest** frame — the one
        TCP keeps its single timer on — never once per frame: doubling for
        every frame of a lost burst took the timeout from 50 ms to its two
        second ceiling in one pass, and every frame after it then waited two
        seconds. What is resent at once is bounded by the congestion window
        too; the rest waits its turn rather than refilling the queue that has
        just overflowed.

        A first timeout resends the oldest frame **alone** and leaves the rest
        to the ACKs that follow (`_frto_step`). A frame of a loss event already
        being recovered running out its timer is that recovery, not a new
        timeout: it neither counts nor backs off again — the frames a window too
        small to resend at once holds back come due a round later, and counting
        each round would walk the timer to its ceiling on one loss."""
        if not self._unacked:
            return []
        now = time.monotonic()
        # What waits behind frames being acknowledged one by one is in a queue,
        # not lost. Judged on its own age alone, a line slower than the last
        # estimate had whole windows resent into it, none of which could be
        # timed, so the estimate never learnt and the line carried copies.
        if now < self._advanced_at + self._rto:
            return []
        oldest = next(iter(self._unacked))
        expired = [(seq, entry) for seq, entry in self._unacked.items()
                   if now >= entry.deadline]
        if not expired:
            return []
        if expired[0][0] == oldest:
            first = self._unacked[oldest]
            if first.resent or not self._before_recover(oldest):
                self.timeouts += 1
                self._backoff = min(self._backoff * 2, 64)
                self._rto = min(_RTO_MAX, self._rto_base * self._backoff)
                if not first.resent:
                    self._loss(oldest, timeout=True)
                    self._frto = 1
                    for _, entry in expired:
                        entry.deadline = now + self._rto
                    first.resent = True
                    first.resent_at = now
                    self.retransmits += 1
                    return [first.frame]
            # The resend itself was lost, or the frames held back by the
            # timeout came due before the ACKs decided: a loss either way.
            self._frto = 0
            self._undo = None
        frames: list[bytes] = []
        budget = max(self._cwnd, float(len(expired[0][1].frame)))
        for seq, entry in expired:
            entry.deadline = now + self._rto
            if budget < len(entry.frame) and frames:
                continue              # deferred to the next round, not lost
            budget -= len(entry.frame)
            entry.resent = True
            entry.resent_at = now
            frames.append(entry.frame)
        self.retransmits += len(frames)
        return frames

    # -- receive side -----------------------------------------------------

    def process_incoming(self, seq: int, flags: int, payload: bytes) -> list[bytes]:
        """
        Process an incoming frame. Returns list of deliverable payloads
        (in-order, possibly multiple if reordering gap was filled).
        Empty list if the frame is a duplicate, ACK-only, or out-of-order
        pending. A frame carrying FLAG_MORE is a segment: what is delivered is
        the packet it belongs to, once its last segment is in.

        Sequence comparison is modular (RFC 1982): a frame is "ahead" of the
        delivery cursor within half the 2^32 space, "behind" (a retransmit or
        a stale hostile replay) otherwise. Duplicate detection needs no seen
        set: ahead-and-buffered is already covered by ``_reorder``, and
        anything behind the cursor was delivered before. State stays bounded
        by ``_MAX_REORDER`` no matter how a peer sprays sequence numbers —
        and the seq wrap at 2^32 no longer wedges the link.
        """
        self._last_recv_time = time.monotonic()
        self._keepalive_misses = 0

        # The peer's starting sequence is learned from the FIRST frame of any
        # kind — which on a real link is the keepalive `connect()` sends before
        # any data, so the cursor is set before a data frame can arrive. Adopting
        # it from the first *data* frame instead would mean a reordered opening
        # frame moved the cursor past its predecessors, and those would then be
        # dropped as duplicates for ever: a stalled link, which is worse than
        # what randomising protects against.
        if not self._recv_started:
            self._recv_started = True
            self._recv_next = seq

        if flags & (FLAG_ACK_ONLY | FLAG_KEEPALIVE | FLAG_FIN):
            return []  # no data payload to deliver

        dist = (seq - self._recv_next) & 0xFFFFFFFF

        more = bool(flags & FLAG_MORE)

        # In-order: deliver immediately and flush any buffered successors
        if dist == 0:
            self._recv_next = (self._recv_next + 1) & 0xFFFFFFFF
            delivered: list[bytes] = []
            self._reassemble(payload, more, delivered)
            # Flush consecutive buffered frames
            while self._recv_next in self._reorder:
                buffered, buffered_more = self._reorder.pop(self._recv_next)
                self._reorder_bytes -= len(buffered)
                self._reassemble(buffered, buffered_more, delivered)
                self._recv_next = (self._recv_next + 1) & 0xFFFFFFFF
            self._recompute_sack()        # the cursor moved
            self._schedule_ack()
            return delivered

        if dist < 0x80000000:
            # Ahead of the cursor: out-of-order. A seq already buffered is a
            # retransmit — drop it but re-ACK so the sender stops resending.
            if (seq not in self._reorder
                    and len(self._reorder) < UDPTransport.setting("max_reorder")
                    and self._reorder_bytes + len(payload) <= _MAX_REORDER_BYTES):
                self._reorder[seq] = (payload, more)
                self._reorder_bytes += len(payload)
                self.reordered += 1
                offset = (seq - self._recv_next) & 0xFFFFFFFF
                if 0 < offset < 32:
                    self._sack |= (1 << offset)
            self._schedule_ack()
            return []

        # Behind the cursor: delivered long ago (retransmit) or stale garbage —
        # drop, and re-ACK the current window so a lossy sender can move on.
        self._schedule_ack()
        return []

    def _reassemble(self, payload: bytes, more: bool,
                    delivered: list[bytes]) -> None:
        """Add one in-order frame to the packet being rebuilt; a frame without
        FLAG_MORE ends it. A packet growing past what one can be is dropped
        whole, up to its last segment, and the frames after it are unaffected."""
        if self._partial_spoilt or (
                self._partial_bytes + len(payload) > MAX_FRAME):
            self._partial_spoilt = more
            self._partial.clear()
            self._partial_bytes = 0
            return
        if not more and not self._partial:
            delivered.append(payload)
            return
        self._partial.append(payload)
        self._partial_bytes += len(payload)
        if not more:
            delivered.append(b"".join(self._partial))
            self._partial.clear()
            self._partial_bytes = 0

    def note_segments(self, seq: int, flags: int) -> None:
        """Learn that the far end reassembles, from a frame it could have sent.

        The header is not authenticated, so this is believed on the evidence a
        FIN is (`accepts_fin`): a spoofed bit would have us segment to a node
        that delivers each piece as a packet, and the link would carry nothing.
        Before the first frame there is no window yet, and that frame is the
        one the cursor is adopted from anyway."""
        if (flags & FLAG_SEGMENTS and not self.peer_reassembles
                and (not self._recv_started
                     or ((seq - self._recv_next) & 0xFFFFFFFF) < _MAX_UNACKED)):
            self.peer_reassembles = True

    def accepts_fin(self, seq: int) -> bool:
        """Is a FIN carrying ``seq`` one the peer could have sent?

        The frame header is not authenticated (`BUGSVULNS.MD` finding 13), so
        a FIN is believed on the same evidence a data frame is: it must sit in
        the window the peer's own random cursor defines. A sender's FIN carries
        its next sequence, which is our delivery cursor plus whatever it still
        has in flight — never more than `_MAX_UNACKED` ahead. Somebody spoofing
        the peer's address without seeing its traffic is guessing a 32-bit
        number, which is exactly the protection every data frame already has.

        Never before the first frame: a link whose cursor we have not learned
        has no window to be inside of."""
        if not self._recv_started:
            return False
        return ((seq - self._recv_next) & 0xFFFFFFFF) < _MAX_UNACKED

    def owns(self, seq: int) -> bool:
        """Could the far end of this link have sent ``seq``? Before its first
        frame any sequence could be it."""
        return not self._recv_started or _near(seq, self._recv_next, _WINDOW)

    def answers(self, ack: int) -> bool:
        """Does ``ack`` answer what this link sent last? Whoever does not see our
        frames is guessing one number in 2^24."""
        return (self.opened
                and ((self._send_seq - 1 - ack) & 0xFFFFFFFF) <= _MAX_UNACKED)

    def silent_for(self) -> float:
        return time.monotonic() - self._last_recv_time

    def note_arrival(self) -> None:
        """A frame arrived that will not be processed (the reader is behind).
        The link is still alive; only the data waits for a retransmit."""
        self._last_recv_time = time.monotonic()
        self._keepalive_misses = 0

    def needs_ack(self) -> bool:
        return self._ack_pending

    def _schedule_ack(self) -> None:
        self._ack_pending = True

    def clear_ack_pending(self) -> None:
        self._ack_pending = False

    def is_alive(self) -> bool:
        """Check if the link is still alive based on keepalive timing."""
        return (self.silent_for()
                < UDPTransport.setting("keepalive_timeout"))

    def pending_packets(self) -> int:
        """Number of packets queued for sending."""
        return self._send_queue.qsize()

    def unacked_count(self) -> int:
        """Number of unacknowledged frames."""
        return len(self._unacked)


class UDPTransport(BaseTransport):
    """
    A single bidirectional link over UDP with reliability.

    One instance = one peer connection. Uses a shared datagram socket
    (provided by UDPServer or created on connect) and a remote address.
    """

    SCHEME = "udp"

    OPTIONS = (
        option("keepalive_interval", "float", _KEEPALIVE_INTERVAL,
               "How often an idle link refreshes its NAT mapping. Longer means "
               "less traffic and a mapping more likely to have been dropped.",
               minimum=5.0, maximum=120.0, unit="s"),
        option("keepalive_timeout", "float", _KEEPALIVE_TIMEOUT,
               "A link with nothing arriving for this long is declared dead. "
               "Keep it well above the interval — three missed keepalives is "
               "the usual rule.",
               minimum=15.0, maximum=600.0, unit="s"),
        option("priority", "int", -10,
               "How much this node prefers UDP over another medium, from "
               "-254 to 254. Weighed against measured latency; the balance "
               "between the two is set once for the node, under Reachability. "
               "It ships below TCP: UDP is what reaches a node no listener "
               "can be opened to, and that is worth having — but a datagram "
               "path loses where a stream does not, and a link losing probes "
               "is a link an operator ends up reconnecting by hand. Raise it "
               "where UDP is the better medium and you know it.",
               minimum=-254, maximum=254),
        option("mlo", "bool", True,
               "Let this medium carry half of a peer's traffic beside another "
               "link (multi-link operation). It buys throughput and a much "
               "faster reaction to a link going bad, and it costs a probe "
               "every hundred milliseconds on every link it bundles — which on "
               "a socket over IP is cheap, so it is on here. Turn it off on a "
               "metered or battery-powered link.",
               label="MLO ready"),
        option("retry_interval", "float", 0.0,
               "How often to re-dial a known node this one has no link to, on "
               "each of its UDP addresses. Zero switches it off: nothing "
               "is retried until something needs a route. Raise it on a link "
               "that drops and comes back on its own; leave it off where a dial "
               "costs more than waiting.",
               minimum=0.0, maximum=3600.0, unit="s", label="retry interval"),
        option("max_reorder", "int", _MAX_REORDER,
               "Out-of-order frames held while waiting for the gap to fill. "
               "Bigger tolerates more reordering and costs more memory per link.",
               minimum=16, maximum=1024),
    )
    SETTINGS: dict = {}

    def __init__(self, sock: asyncio.DatagramTransport | None = None,
                 remote_addr: tuple[str, int] | None = None) -> None:
        super().__init__()
        self._sock: asyncio.DatagramTransport | None = sock
        self._remote: tuple[str, int] | None = remote_addr
        self._link = _ReliableLink()
        # Decoded packets waiting for receive(). A deque because the consumer
        # takes from the front, and bounded in bytes because nothing couples
        # arrival to consumption: a sender faster than _Peer._loop — or a
        # transport whose consumer never started — grew this without limit.
        self._decoded: deque[Packet | SealedFrame] = deque()
        self._decoded_bytes: int = 0
        # Set when a packet lands, cleared when the queue empties. receive()
        # waits on it instead of polling: the poll cost 10 ms of latency per
        # packet and 100 wakeups a second per link, at rest, for nothing.
        self._arrived: asyncio.Event = asyncio.Event()
        self._closed: bool = False
        self._rtx_task: asyncio.Task | None = None
        self._keepalive_task: asyncio.Task | None = None
        self._send_task: asyncio.Task | None = None
        # When True, this transport owns its socket (connect path) and must
        # close it. When False, the socket is shared (server path).
        self._owns_socket: bool = False
        # What the socket is told to send to: `_remote` in the socket's own
        # address family, or None on a socket connected to it.
        self._sendto: tuple | None = remote_addr
        # A link can be over long before anybody calls close() on it, and that
        # is when its tasks and its socket go (`_release`).
        self._opening_task: asyncio.Task | None = None
        # Whether the far end dialled us: only such a link may be let go to
        # make room for another (`UDPServer._make_room`).
        self._accepted: bool = False
        self._since = time.monotonic()
        # The server whose dispatch table holds us, so closing can say so
        # rather than leaving a dead entry to be swept later.
        self._server: "UDPServer | None" = None
        # Not before these may another successor, or another move, happen.
        self._successor_after: float = 0.0
        self._move_after: float = 0.0
        # Delivered payloads that were not decodable packets. See _process_frame.
        self.undecodable: int = 0
        # What the traffic on this link asks of it (`set_profile`).
        self._profile: frozenset = frozenset()
        # Why this link ended, said by whatever ended it. A receive loop that
        # ends on a bare "closed" is a link dropped for a reason nobody can
        # read afterwards — and "the peer said goodbye", "the peer went silent
        # for 75 s" and "we closed it" are three different investigations.
        self._end_reason: str = ""
        # When each kind of trouble was last reported, and how many happened
        # since. See `_NOTE_GAP`.
        self._noted_at: dict = {}
        self._noted_timeouts: int = 0
        self._busy_since_note: int = 0

    def _note_throttled(self, kind: str, message: str, level: str,
                        **fields) -> bool:
        """Report at most once per `_NOTE_GAP` per kind of trouble."""
        now = time.monotonic()
        if now - self._noted_at.get(kind, -_NOTE_GAP) < _NOTE_GAP:
            return False
        self._noted_at[kind] = now
        self.note(message, level, **fields)
        return True

    def _link_figures(self) -> dict:
        """The numbers that say what state the reliability layer was in."""
        link = self._link
        return {
            "srtt_ms": None if link._srtt is None else round(link._srtt * 1000, 1),
            "rto_ms": round(link._rto * 1000, 1),
            "window_kb": round(link._cwnd / 1024),
            "unacked": len(link._unacked),
            "queued": link._send_queue.qsize(),
            "retransmits": link.retransmits,
        }

    def end_reason(self) -> str:
        return self._end_reason

    def set_profile(self, profile: frozenset) -> None:
        """Declared traffic gets the short timer floor; see `_RTO_FLOOR`."""
        self._profile = frozenset(profile)
        self._link.set_rto_floor(_RTO_MIN if self._profile else _RTO_FLOOR)

    def endpoints(self) -> dict:
        local = None
        if self._sock is not None:
            try:
                name = self._sock.get_extra_info("sockname")
                if name:
                    local = _uri("udp", name[0], name[1])
            except Exception:
                pass
        remote = _uri("udp", *self._remote) if self._remote else None
        return {"local": local, "remote": remote}

    def stats(self) -> dict:
        """What the reliability layer is doing right now. Retransmits rising on
        a link whose RTT looks fine is the signature of a lossy path — a fact no
        packet counter shows."""
        link = self._link
        return {
            "retransmits": link.retransmits,
            "reordered": link.reordered,
            "unacked": len(link._unacked),
            "reorder buffer": len(link._reorder),
            "rto ms": round(link._rto * 1000, 1),
            "srtt ms": None if link._srtt is None else round(link._srtt * 1000, 2),
            "window kB": round(link._cwnd / 1024),
            "in flight kB": round(link._inflight / 1024),
            "keepalive misses": link._keepalive_misses,
            "timeouts": link.timeouts,
            "spurious timeouts": link.spurious,
            "spurious fast retransmits": link.spurious_fast,
            "undecodable": self.undecodable,
            "segments": link.peer_reassembles,
            "profile": ", ".join(sorted(self._profile)) or "default",
        }

    @classmethod
    def _from_server(cls, sock: asyncio.DatagramTransport,
                     remote_addr: tuple[str, int],
                     server: "UDPServer | None" = None) -> "UDPTransport":
        """Create a transport for an incoming connection accepted by the server."""
        t = cls(sock, remote_addr)
        t._owns_socket = False
        t._server = server
        return t

    async def connect(self, address: str) -> None:
        """Open an outgoing UDP connection to the given address.

        UDP is connectionless — connect() just creates the socket and sends
        an initial keepalive frame so the remote server learns our source
        address and can create a transport for us.
        """
        host, port = host_port(address)
        last: OSError | None = None
        for family, sockaddr in await resolve(host, port):
            try:
                sock = _open_socket(family, connect=sockaddr)
                break
            except OSError as exc:      # no route in this family: try the next
                last = last or exc
        else:
            raise last
        self._owns_socket = True
        self._remote = canonical(sockaddr)
        self._sendto = None             # connected: the kernel knows
        self._sock = await _attach(sock, self)
        self._start_tasks()
        # Send an initial keepalive so the server discovers our source address
        # and creates a transport for us (UDP has no connection handshake).
        self._send_raw(self._link.build_keepalive())
        self._opening_task = asyncio.create_task(self._opening_loop())

    async def _opening_loop(self) -> None:
        """Say hello again until the far end is heard.

        The hello is the one datagram nothing acknowledges and nothing resends,
        and the side that receives it is the side that speaks first: losing it
        left both ends waiting."""
        for wait in UDP_OPENING_WAITS:
            await asyncio.sleep(wait)
            if self._closed or self._link._recv_started:
                return
            self._send_raw(self._link.build_keepalive())

    async def listen(self, address: str) -> None:
        """Listen for a single incoming connection (point-to-point mode).

        Binds a UDP socket and waits for the first datagram from any source.
        That source becomes the peer for this transport.
        """
        self._sock = await _attach(await _bind(address), self)
        self._owns_socket = True
        # Wait for the first datagram to establish the peer
        while self._remote is None and not self._closed:
            await asyncio.sleep(0.01)
        if self._remote is not None:
            self._start_tasks()

    def _start_tasks(self) -> None:
        """Start background tasks for retransmission, keepalive, and sending."""
        if self._rtx_task is None:
            self._rtx_task = asyncio.create_task(self._rtx_loop())
        if self._keepalive_task is None:
            self._keepalive_task = asyncio.create_task(self._keepalive_loop())
        if self._send_task is None:
            self._send_task = asyncio.create_task(self._send_loop())

    def feed_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        """Feed a raw datagram into this transport (called by the server or protocol)."""
        if self._remote is None:
            self._remote = canonical(addr)
            self._sendto = addr
            self._start_tasks()
        self._process_frame(data)

    def _process_frame(self, data: bytes) -> None:
        """Parse and process a raw datagram; what is not a frame is ignored."""
        frame = _parse_frame(data)
        if frame is not None:
            self._take_frame(*frame)

    def _take_frame(self, seq: int, ack: int, sack: int, flags: int,
                    payload: bytes) -> None:
        if not self._link.owns(seq):
            # Not this link's, whoever sent it, and it earns nothing: not even
            # liveness, which let anybody hold up a link that was dead.
            if self._link.silent_for() >= _LINK_SILENT and self._link.answers(ack):
                self._far_end_restarted(seq)
            return

        # Process ACK info, and resend at once what it shows was lost.
        for frame in self._link.process_ack(ack, sack):
            self._send_raw(frame)
        self._link.note_segments(seq, flags)

        # The far end has closed its side. Believed only inside the window
        # (`accepts_fin`), and acted on at once: a FIN used to be counted as a
        # mere arrival — it *refreshed* the liveness it announces the end of —
        # so the link it closed lived on here as a zombie, its frames answered
        # by a fresh transport on the far side that drops them unauthenticated,
        # until our own probes gave up on it a minute and a half later.
        if flags & FLAG_FIN:
            if self._link.accepts_fin(seq):
                self._peer_finished()
            return

        # A reader that has fallen behind refuses the frame *before* it is
        # acknowledged, so the sender keeps it and resends it later — and sees a
        # loss, which is what slows it down. Taking it, acknowledging it and
        # then dropping it because the queue was full lost a packet on a link
        # that promises not to, with no one on either side able to tell.
        if (payload and flags & FLAG_DATA
                and self._decoded_bytes + len(payload) > _MAX_DECODED_BYTES):
            self._link.note_arrival()
            return

        # Every frame is handed over, not only the ones carrying data: an idle
        # link sends nothing but keepalives, and `process_incoming` is where an
        # arrival is recorded — the time `is_alive` reads for its death verdict,
        # and the peer's cursor, adopted from the first frame of any kind. It
        # returns nothing to deliver for a keepalive, an ack or a fin, so the
        # loop below does not run for them.
        # A DATA frame declaring no payload is the one exception: no sender
        # builds one, so it is dropped with no side effect rather than moving
        # the cursor on.
        if payload or not (flags & FLAG_DATA):
            delivered = self._link.process_incoming(seq, flags, payload)
            for raw in delivered:
                try:
                    packet = read_frame(raw)
                except Exception:
                    # A delivered payload that is not a packet is a fault, not
                    # noise: a real peer's frames decode. Counting it is what
                    # lets an operator see a link being interfered with rather
                    # than one that has mysteriously gone quiet.
                    self.undecodable += 1
                    continue
                # Never reached from the check above for the frame itself, but a
                # frame that fills a gap also releases the reorder buffer behind
                # it. Those were acknowledged when they arrived, so they are
                # delivered rather than dropped: the queue may pass its bound by
                # at most the reorder buffer's, which is bounded too.
                if (self._decoded_bytes + len(raw)
                        > _MAX_DECODED_BYTES + _MAX_REORDER_BYTES + _MAX_PAYLOAD):
                    continue
                self._decoded.append(packet)
                self._decoded_bytes += len(raw)
                self._arrived.set()

        # Send a piggybacked or standalone ACK if needed
        if self._link.needs_ack():
            self._link.clear_ack_pending()
            self._send_raw(self._link.build_ack_only())

    def _peer_finished(self) -> None:
        """The far end closed this link: end it here too, without answering.

        No FIN back — the far end has already forgotten us, and a reply would
        only arrive at a socket that no longer has a link for it. The link is
        still remembered: a frame the far end sent just before its FIN can
        arrive after it, and taken for a new dial it opens a transport whose
        fresh cursor the far end takes for a new dial in turn."""
        if self._closed:
            return
        self._end_reason = "the peer closed the link (FIN)"
        self._closed = True
        self._arrived.set()            # a parked receive() must not wait it out
        if self._server is not None and self._remote is not None:
            self._server.remove_transport(self._remote, self)
            self._server.remember_closed(self._remote, self._link)
        self.note("the peer closed the link", "info", **self._link_figures())
        self._release()

    def _far_end_restarted(self, seq: int) -> None:
        """A sequence that is not this link's, answering what this link sent, and
        nothing else for a while: the far end lost its state and took our frames
        for a new link. Neither side of that can work, so it ends on both, at
        once: the FIN is inside the window the far end took from our frames. A
        dial then finds nothing in its way."""
        self._link._recv_next = seq     # its next frames get a FIN too
        self._end_reason = "the far end restarted and lost this link"
        self.note("the far end restarted", "info", **self._link_figures())
        self._finish()

    def _evicted(self) -> None:
        """Ended by the server to make room. Nothing is said to the far end: it
        never showed it was there, so its address may be somebody else's."""
        self._end_reason = "let go unanswered, to make room for another link"
        self._closed = True
        self._arrived.set()
        self._release()

    def _release(self) -> list[asyncio.Task]:
        """Give back what a finished link holds: its tasks and, if it is ours,
        its socket. Safe to repeat, and from one of those tasks; returns the
        ones cancelled."""
        current = None
        try:
            current = asyncio.current_task()
        except RuntimeError:
            pass
        tasks = [task for task in (self._rtx_task, self._keepalive_task,
                                   self._send_task, self._opening_task)
                 if task is not None and task is not current]
        self._rtx_task = self._keepalive_task = None
        self._send_task = self._opening_task = None
        for task in tasks:
            task.cancel()
        if self._owns_socket and self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        self._sock = None
        return tasks

    def _send_raw(self, frame: bytes) -> None:
        """Send a raw frame via the datagram socket."""
        if self._sock is None or self._remote is None:
            return
        try:
            self._sock.sendto(frame, self._sendto)
        except (OSError, ConnectionError):
            pass

    def _unproven(self) -> bool:
        """The far end opened it, and has shown for a while that it does not
        read us: anybody can have, under somebody else's address."""
        return (self._accepted and not self._link.opened
                and time.monotonic() - self._since >= _LINK_SILENT)

    def offer(self, packet: Packet) -> bool:
        self._check_open()
        return self._link.enqueue(packet)

    def _check_open(self) -> None:
        if self._closed:
            raise ConnectionError(self._end_reason or "udp transport closed")
        # Without a socket but with a server, the listener is being opened again
        # (`_reopen`) and the link goes on over the new one.
        if self._remote is None or (self._sock is None and self._server is None):
            raise ConnectionError("udp transport not connected")

    async def send(self, packet: Packet) -> None:
        """Send a packet over the reliable UDP link."""
        if self.offer(packet):
            return
        try:
            async with asyncio.timeout(_SEND_WAIT):
                await self._link._send_queue.put(packet)
        except TimeoutError:
            self._busy_since_note += 1
            if self._note_throttled(
                    "busy", "send refused: the queue stayed full", "warn",
                    waited_s=_SEND_WAIT, refused=self._busy_since_note,
                    **self._link_figures()):
                self._busy_since_note = 0
            raise LinkBusy("udp send queue full") from None
        if self._closed:
            raise ConnectionError(self._end_reason or "udp transport closed")

    async def _send_loop(self) -> None:
        """Background task: dequeue packets and send them as reliable frames."""
        while not self._closed:
            try:
                packet = await asyncio.wait_for(
                    self._link._send_queue.get(), timeout=0.5
                )
            except asyncio.TimeoutError:
                continue
            pieces = self._link.segments(packet.pack())
            for index, piece in enumerate(pieces):
                if not await self._wait_for_room(len(_MAGIC) + _FRAME_SIZE + len(piece)):
                    return
                self._send_raw(self._link.build_segment(
                    piece, more=index < len(pieces) - 1))

    async def _wait_for_room(self, size: int) -> bool:
        """Wait for the window rather than overrun it; False once closed.
        Woken by the ACK that makes room; the timeout only re-reads `_closed`."""
        def ready() -> bool:
            return self._link.opening_clear() and self._link.can_send(size)

        while not self._closed and not ready():
            self._link._room.clear()
            try:
                async with asyncio.timeout(0.5):
                    await self._link._room.wait()
            except TimeoutError:
                pass
        return not self._closed

    async def _rtx_loop(self) -> None:
        """Background task: retransmit unacknowledged frames past their RTO."""
        while not self._closed:
            await asyncio.sleep(_RTX_CHECK)
            if self._closed:
                break
            for frame in self._link.get_retransmit_frames():
                self._send_raw(frame)
            if self._link.timeouts != self._noted_timeouts and self._note_throttled(
                    "timeout", "retransmit timeout: window dropped to its floor",
                    "warn", timeouts=self._link.timeouts - self._noted_timeouts,
                    **self._link_figures()):
                self._noted_timeouts = self._link.timeouts

    async def _keepalive_loop(self) -> None:
        """Background task: send keepalives and detect dead links."""
        while not self._closed:
            await asyncio.sleep(UDPTransport.setting("keepalive_interval"))
            if self._closed:
                break
            self._send_raw(self._link.build_keepalive())
            if not self._link.is_alive():
                silent = self._link.silent_for()
                self._end_reason = (f"no frame from the peer for {silent:.0f} s "
                                    f"(udp keepalive timeout)")
                self.note("the peer went silent", "warn",
                          silent_s=round(silent, 1), **self._link_figures())
                self._closed = True
                self._arrived.set()    # a parked receive() must not wait it out
                if self._server is not None and self._remote is not None:
                    self._server.remove_transport(self._remote, self)
                self._release()
                break

    async def receive(self) -> Packet | SealedFrame:
        """Block until a packet is received and return it."""
        while True:
            if self._decoded:
                packet = self._decoded.popleft()
                self._decoded_bytes -= packet.wire_len
                if not self._decoded:
                    self._arrived.clear()
                return packet
            if self._closed:
                raise ConnectionError(self._end_reason or "udp transport closed")
            self._arrived.clear()
            if self._decoded or self._closed:
                continue          # raced with a datagram landing — go round
            try:
                async with asyncio.timeout(_RECV_WAKE):
                    await self._arrived.wait()
            except asyncio.TimeoutError:
                pass              # re-check _closed, which nothing signals

    def idle_timeout(self) -> float | None:
        """A UDP link with nothing arriving for this long is declared dead by
        the reliability layer's own keepalive. Read off the setting, so a value
        an operator changed is the value the cadence is held to."""
        return float(self.setting("keepalive_timeout") or 0.0) or None

    def remote_ip(self) -> str | None:
        """The peer's source IP as observed locally."""
        if self._remote is None:
            return None
        return str(self._remote[0]).split("%", 1)[0]

    def is_closed(self) -> bool:
        """Whether this link has been torn down."""
        return self._closed

    def keepalive(self) -> bool:
        """Put one reliable-link keepalive on the wire.

        Goes straight out as a frame rather than through ``send``: the whole
        point is to reach a peer whose accept loop has not challenged us yet,
        so there is no session to speak packets in. Returns False once the
        socket is gone, which is the caller's signal to stop its burst."""
        if self._closed or self._sock is None or self._remote is None:
            return False
        self._send_raw(self._link.build_keepalive())
        return True

    def remote_address(self) -> str | None:
        """The peer's full address as host:port string."""
        if self._remote is None:
            return None
        host, port = self._remote
        return _fmt_addr(host, port)

    async def close(self) -> None:
        """Close this connection and release resources."""
        if self._closed:
            self._release()        # already over; nothing left to say
            return
        self._end_reason = self._end_reason or "closed by this node"
        for task in self._finish():
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def _finish(self) -> list[asyncio.Task]:
        """End the link and tell the far end; the tasks this cancelled."""
        self._closed = True
        self._arrived.set()        # wake a parked receive() so it can raise
        if self._server is not None and self._remote is not None:
            self._server.remove_transport(self._remote, self)
            self._server.remember_closed(self._remote, self._link)
        # Send FIN to signal graceful close. Twice: it is one unacknowledged
        # datagram, and losing it costs the far end a link that answers nothing
        # for as long as it takes its probes to give up. A third copy is sent
        # by the server if the far end keeps talking (`_answer_closed`).
        if self._sock is not None and self._remote is not None:
            fin = self._link.build_fin()
            self._send_raw(fin)
            self._send_raw(fin)
        return self._release()


class _DatagramProtocol(asyncio.DatagramProtocol):
    """asyncio datagram protocol that feeds received datagrams to a transport
    or to a server's dispatch callback."""

    def __init__(self, transport_or_server) -> None:
        self._owner = transport_or_server

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        if isinstance(self._owner, UDPTransport):
            self._owner._sock = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if isinstance(self._owner, UDPTransport):
            self._owner.feed_datagram(data, addr)
        elif isinstance(self._owner, UDPServer):
            self._owner._dispatch_datagram(data, addr)

    def connection_lost(self, exc: Exception | None) -> None:
        if isinstance(self._owner, UDPServer):
            self._owner._socket_lost(exc)

    def error_received(self, exc: Exception) -> None:
        pass  # never crash on socket errors — the link will time out naturally


class UDPServer(BaseServer):
    """
    Accepts multiple incoming UDP connections via a single shared socket.

    Each unique source address gets its own UDPTransport. The server
    dispatches incoming datagrams to the appropriate transport based on
    the source (ip, port).
    """

    def __init__(self) -> None:
        super().__init__()
        self._sock: asyncio.DatagramTransport | None = None
        self._family: int = socket.AF_INET
        # Keyed by `canonical` address, never by a name or by whatever tuple
        # the socket's family happens to hand over.
        self._transports: dict[tuple[str, int], UDPTransport] = {}
        # A second link from an address whose first has gone silent: the far end
        # restarted, or somebody says so (`_successor`). One per address; it
        # takes the first one's place when that one ends.
        self._successors: dict[tuple[str, int], UDPTransport] = {}
        # Where the socket is bound, to bind there again if it is taken away.
        self._bound: tuple | None = None
        self._reopen_task: asyncio.Task | None = None
        # Links this server closed lately: address → (forget at, the next
        # sequence we would have sent, the cursor we had reached, when we last
        # answered it). See `_answer_closed`.
        self._closed_links: dict = {}
        self._closed: bool = False
        # Callback for raw datagrams that are not reliable transport frames
        # (e.g. NAT hole-punch probes). Set by MeshNode.
        self.on_raw_datagram = None

    async def listen(self, address: str) -> None:
        """Bind to the given address and start accepting datagrams."""
        if self._sock is not None or self._reopen_task is not None:
            raise ListenError(address, "this server is already listening")
        sock = await _bind(address)
        self._closed = False
        self._adopt_socket(await _attach(sock, self))

    def _adopt_socket(self, transport: asyncio.DatagramTransport) -> None:
        sock = transport.get_extra_info("socket")
        self._sock, self._family, self._bound = (
            transport, sock.family, sock.getsockname())

    def _socket_lost(self, exc: Exception | None) -> None:
        """The loop closed our socket. If we did not ask, open it again: every
        link it carries, and the port peers know us by, went with it."""
        if self._closed or self._bound is None:
            return
        if exc is not None:
            faults.note("udp listener socket", exc)
        self._sock = None
        for _addr, link in self._links():
            link._sock = None       # what it sends meanwhile is simply lost
        if self._reopen_task is None:
            self._reopen_task = asyncio.create_task(self._reopen())

    async def _reopen(self) -> None:
        wait = UDP_REOPEN_FIRST
        while not self._closed:
            # Always a wait first: the loop still holds the old socket here.
            await asyncio.sleep(wait)
            wait = min(wait * 2, UDP_REOPEN_MAX)
            try:
                transport = await _attach(
                    _open_socket(self._family, bind=self._bound), self)
            except OSError as exc:
                faults.note("udp listener reopen", exc)
                continue
            self._reopen_task = None
            self._adopt_socket(transport)
            for _addr, link in self._links():
                link._sock = transport
            return

    def _wire(self, remote) -> tuple | None:
        """``remote`` as this socket has to be given it, or None if it is not an
        address it can send to. Everything sent from the listener passes here:
        some of these addresses are a peer's choice, a name would be resolved by
        the kernel call on the loop, and asyncio answers a port it cannot encode
        by closing the socket."""
        if not isinstance(remote, tuple) or len(remote) < 2:
            return None
        known = numeric(remote[0], remote[1])
        if known is None:
            return None
        family, sockaddr = known
        if family == self._family:
            return sockaddr
        # A dual-stack socket names an IPv4 host this way. One bound to a single
        # address, or to every IPv4 one, reaches none of the other family.
        if self._bound is None or self._bound[0] != "::":
            return None
        return (f"::ffff:{sockaddr[0]}", sockaddr[1], 0, 0)

    async def dial(self, address: str) -> UDPTransport | None:
        host, port = host_port(address)
        if self._closed or self._sock is None:
            return None
        for _family, sockaddr in await resolve(host, port):
            remote = canonical(sockaddr)
            if self._wire(remote) is not None:
                return self.adopt(remote)
        return None

    def reachability(self, uri: str, ctx: dict) -> list[dict]:
        from ..ip_utils import ip_reachability
        return ip_reachability(
            "udp", uri, ctx.get("local_ips", []), ctx.get("public_addrs", []),
            "udp" in ctx.get("inbound_schemes", ()),
            "udp" in ctx.get("public_schemes", ()))

    async def broadcast(self, data: bytes) -> bool:
        """Send a datagram to the LAN limited-broadcast address on our port."""
        if self._sock is None:
            return False
        sock = self._sock.get_extra_info("socket")
        port = None
        try:
            if sock is not None:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                port = sock.getsockname()[1]
        except OSError:
            return False
        if port is None:
            return False
        if self._family != socket.AF_INET:
            return False            # IPv6 has no broadcast
        try:
            self._sock.sendto(data, ("255.255.255.255", port))
            return True
        except OSError:
            return False

    def _dispatch_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        """Dispatch an incoming datagram to the appropriate transport. From
        here up, ``addr`` is the one `canonical` spelling of its source.

        Datagrams starting with the NUDP magic are reliable transport frames.
        Datagrams starting with punch probe/ack magic are hole-punching
        signals — forwarded to on_raw_datagram if set.
        Everything else is garbage — silently dropped.
        """
        addr = canonical(addr)
        # Hole-punch probe/ack magic, or a STUN binding response (magic cookie
        # 0x2112A442 at bytes 4:8) that keepalive STUN sent from this very
        # socket — both are handled by the node's raw-datagram callback, not
        # by a reliable transport.
        if (len(data) >= 4 and data[:4] in (b"NPPB", b"NPAK")) or (
                len(data) >= 8 and data[4:8] == b"\x21\x12\xa4\x42"):
            if self.on_raw_datagram is not None:
                try:
                    self.on_raw_datagram(data, addr)
                except Exception:
                    pass
            return

        frame = _parse_frame(data)
        if frame is None:
            return  # garbage — silently drop

        transport = self._live(addr)
        if transport is None:
            transport, known = self._moved(addr, frame)
            if transport is None:
                if known or self._answer_closed(frame, addr):
                    return
                transport = self._accept(addr, self._transports)
        elif not transport._link.owns(frame[0]):
            transport = self._successor(transport, addr, frame)
        if transport is not None:
            transport._take_frame(*frame)

    def _live(self, addr: tuple[str, int]) -> UDPTransport | None:
        transport = self._transports.get(addr)
        while transport is not None and transport._closed:
            self.remove_transport(addr, transport)
            transport = self._transports.get(addr)
        return transport

    def _in_use(self, addr: tuple[str, int]) -> UDPTransport | None:
        """The live link there, unless anybody at all could have opened it."""
        transport = self._live(addr)
        return None if transport is None or transport._unproven() else transport

    def _links(self) -> list[tuple[tuple[str, int], UDPTransport]]:
        return [*self._transports.items(), *self._successors.items()]

    def _accept(self, addr: tuple[str, int], table: dict) -> UDPTransport | None:
        """A link the far end opened, entered in ``table`` and announced."""
        if self._closed or self.on_new_connection is None:
            return None
        wire = self._wire(addr)
        if wire is None or not self._has_room():
            return None         # nothing could be answered there, or it is full
        transport = UDPTransport._from_server(self._sock, addr, self)
        transport._sendto = wire
        transport._accepted = True
        table[addr] = transport
        transport._start_tasks()
        asyncio.create_task(self._safe_on_new_connection(transport))
        return transport

    def _successor(self, old: UDPTransport, addr: tuple[str, int],
                   frame: tuple) -> UDPTransport | None:
        """Who takes a frame from the address of ``old`` that is not one of its.

        A far end that restarted and dials from the same port has a new cursor,
        and its frames were dropped until the keepalive gave up on the old link.
        It gets a link beside the old one, which goes on: a source address
        proves nothing, so nobody loses a link to a datagram. The node ends the
        old one when the new one has authenticated; one that never does is let
        go like any other."""
        seq, ack, _sack, flags, _payload = frame
        now = time.monotonic()
        if old._link.silent_for() < _LINK_SILENT and not old._unproven():
            return None
        waiting = self._successors.get(addr)
        if old._link.answers(ack):
            if waiting is not None:
                waiting._finish()       # opened to the same far end, as lost
            return old                  # which reads the same evidence, and ends
        if waiting is not None and not waiting._closed:
            if waiting._link.owns(seq):
                return waiting
            if waiting._link.opened or now < old._successor_after:
                return None
            self.remove_transport(addr, waiting)
            waiting._evicted()
        if (now < old._successor_after or flags & FLAG_FIN
                or self._answer_closed(frame, addr)):
            return None
        old._successor_after = now + _SUCCESSOR_GAP
        return self._accept(addr, self._successors)

    def _moved(self, addr: tuple[str, int],
               frame: tuple) -> tuple[UDPTransport | None, bool]:
        """The link a frame from an unknown port belongs to, moved there, and
        whether the frame is known to be of a link we hold.

        A NAT that forgot its mapping gives the far end another port. What says
        it is the same far end is the header: a sequence inside our window *and*
        an acknowledgement of what we sent last, one chance in 2^46 for somebody
        who sees neither. Whoever does see them can copy a frame, so a link
        still heard from where it was does not move, and one that moved stays a
        while. A frame that may not move the link yet is dropped, never taken
        for a new link: that one would acknowledge the old one's data."""
        seq, ack = frame[:2]
        found = [(old, transport) for old, transport in self._transports.items()
                 if old[0] == addr[0] and not transport._closed
                 and transport._link.answers(ack)
                 and _near(seq, transport._link._recv_next, _MAX_UNACKED)]
        if not found:
            return None, False
        old, transport = found[0]
        now = time.monotonic()
        wire = self._wire(addr)
        if (len(found) > 1 or wire is None or now < transport._move_after
                or transport._link.silent_for() < _LINK_SILENT):
            return None, True
        transport._move_after = now + _MOVE_GAP
        self.remove_transport(old, transport)
        transport._remote, transport._sendto = addr, wire
        self._transports[addr] = transport
        transport.note("the far end moved to another port", "info",
                       old=_fmt_addr(*old), new=_fmt_addr(*addr))
        return transport, True

    def _has_room(self) -> bool:
        """Count the *live* links. A closed one left in the table is not a peer,
        and counting it meant 128 datagrams from 128 source ports disabled UDP
        for the life of the process, including for a known peer whose link had
        simply died and wanted to come back."""
        self._reap_closed()
        return (len(self._transports) + len(self._successors) < _MAX_PEERS_UDP
                or self._make_room())

    def _make_room(self) -> bool:
        """Let go of one link the far end opened and then never answered on.

        One datagram opens a link, from an address nobody has proved, so a table
        full of those must not shut out the next dial. The oldest of the source
        holding the most goes. A link whose far end acknowledged anything is
        never it, nor one this node opened; whether a link that answers may stay
        is the node's judgement, not this table's."""
        held: dict[str, list] = {}
        for addr, transport in self._links():
            if transport._accepted and not transport._link.opened:
                held.setdefault(source_key(addr[0]), []).append((addr, transport))
        if not held:
            return False
        addr, transport = max(held.values(), key=len)[0]
        self.remove_transport(addr, transport)
        transport._evicted()
        return True

    def remember_closed(self, addr: tuple[str, int], link: _ReliableLink) -> None:
        """Keep what is needed to tell a far end, later, that this link is gone.

        Bounded in time and in entries; the oldest goes first."""
        now = time.monotonic()
        for key in [key for key, entry in self._closed_links.items()
                    if entry[0] <= now]:
            del self._closed_links[key]
        while len(self._closed_links) >= _CLOSED_TRACKED:
            del self._closed_links[next(iter(self._closed_links))]
        self._closed_links[addr] = (now + _CLOSED_MEMORY, link._send_seq,
                                    (link._recv_next - 1) & 0xFFFFFFFF,
                                    link._recv_next, -_FIN_REPLY_GAP)

    def _answer_closed(self, frame: tuple, addr: tuple[str, int]) -> bool:
        """A frame for a link we closed: answer it with a FIN, and say whether
        it was one.

        Without this, the frames of a far end that missed our FIN were taken
        for a **new connection**: a fresh transport, adopting their cursor,
        acknowledging their data and keeping their link alive with its
        keepalives — while the node dropped every packet on it as
        unauthenticated. Both ends then held a link that carried nothing.

        Which frames belong to the old link is read off their sequence: the far
        end continues from where we stopped receiving, and a genuinely new dial
        starts from a fresh random cursor, so it is taken as new as before. A
        FIN is never a new connection, whoever sends it."""
        seq, _ack, _sack, flags, _payload = frame
        entry = self._closed_links.get(addr)
        now = time.monotonic()
        if entry is not None and entry[0] <= now:
            del self._closed_links[addr]
            entry = None
        if entry is None:
            return bool(flags & FLAG_FIN)
        until, send_seq, ack, recv_next, answered_at = entry
        # Either side of the cursor: a far end that never saw our last ACKs
        # resends frames we had already delivered.
        if not _near(seq, recv_next, _WINDOW):
            del self._closed_links[addr]      # a new dial from the same port
            return bool(flags & FLAG_FIN)
        if not flags & FLAG_FIN and now - answered_at >= _FIN_REPLY_GAP:
            self._closed_links[addr] = (until, send_seq, ack, recv_next, now)
            fin = _MAGIC + _FRAME.pack(send_seq, ack, 0, FLAG_FIN | FLAG_SEGMENTS, 0)
            try:
                wire = self._wire(addr)
                if self._sock is not None and wire is not None:
                    self._sock.sendto(fin, wire)
            except (OSError, ConnectionError):
                pass
        return True

    async def _safe_on_new_connection(self, transport: UDPTransport) -> None:
        try:
            if self.on_new_connection is not None:
                await self.on_new_connection(transport)
        except Exception:
            pass

    def remove_transport(self, addr: tuple[str, int],
                         transport: UDPTransport) -> None:
        """``transport`` is over: out of the table (called when a link ends). A
        successor waiting at its address takes its place."""
        if self._successors.get(addr) is transport:
            del self._successors[addr]
        elif self._transports.get(addr) is transport:
            del self._transports[addr]
            if addr in self._successors:
                self._transports[addr] = self._successors.pop(addr)

    def _reap_closed(self) -> None:
        """Drop entries whose transport has gone: a link may end where nothing
        calls `remove_transport`, so the table is swept where it is read."""
        for addr, transport in self._links():
            if transport._closed:
                self.remove_transport(addr, transport)

    # -- the datagram capabilities the punch path asks for ------------------
    # See `BaseServer` for what each is for and why the core asks rather than
    # inspecting. These four are the whole of what NAT traversal needs, and
    # naming them here is what lets `node.py` stop reading `_sock` and
    # `_transports` — privates it had to know because there was no other door.

    def bound_endpoint(self) -> tuple[str, int] | None:
        """The host/port this listener is bound to, or None if it is not up.

        Read off the socket rather than remembered, so a listener bound to port
        0 reports the port the kernel actually gave it — the one a peer can
        reach, not the 0 that was asked for."""
        if self._sock is None:
            return None
        sock = self._sock.get_extra_info("socket")
        if sock is None:
            return None
        try:
            return sock.getsockname()[:2]
        except (OSError, IndexError):
            return None

    def holds(self, remote: tuple[str, int]) -> bool:
        """Whether a live link to ``remote`` already exists on this listener."""
        if self._closed:
            return False
        wire = self._wire(remote)
        if wire is None:
            return False
        return self._in_use(canonical(wire)) is not None

    def adopt(self, remote: tuple[str, int]) -> UDPTransport | None:
        """A transport to ``remote`` over this listener's socket, or None.

        Idempotent by construction: an existing live transport for this address
        is returned untouched. That is not a convenience — two transports for
        one source address would both be fed the same datagrams and race each
        other's handshakes to a link that never authenticates, which is the
        duplicate-peer bug this table exists to prevent."""
        if self._closed or self._sock is None:
            return None
        wire = self._wire(remote)
        if wire is None:
            return None
        remote = canonical(wire)
        existing = self._in_use(remote)
        if existing is not None:
            return existing
        unproven = self._live(remote)
        if unproven is not None:
            self.remove_transport(remote, unproven)
            unproven._evicted()
        if not self._has_room():
            return None        # bounded: the table is full, as on the accept path
        transport = UDPTransport._from_server(self._sock, remote, self)
        transport._sendto = wire
        self._transports[remote] = transport
        transport._start_tasks()
        return transport

    def send_raw(self, data: bytes, remote: tuple[str, int]) -> bool:
        """Send ``data`` as-is from this listener's socket. Best-effort.

        Uses the listener socket on purpose — that is the mapping the punch
        opened — and never raises: a probe or a keepalive that does not leave is
        a punch that did not land, which the caller already treats as ordinary."""
        wire = self._wire(remote)
        if self._closed or self._sock is None or wire is None:
            return False
        try:
            self._sock.sendto(data, wire)
            return True
        except (OSError, ConnectionError):
            return False

    async def close(self) -> None:
        """Stop accepting connections and release resources."""
        self._closed = True
        reopening, self._reopen_task = self._reopen_task, None
        if reopening is not None:
            reopening.cancel()
        for _addr, transport in self._links():
            try:
                await transport.close()
            except Exception:
                pass
        self._transports.clear()
        self._successors.clear()
        transport, self._sock, self._bound = self._sock, None, None
        if transport is None:
            return
        try:
            sock = transport.get_extra_info("socket")
            transport.close()
            # The loop closes the socket a turn or two later. Wait for it: a
            # caller that closes a listener to open it again on the same port
            # would find the port in use, by itself.
            for turn in range(20):
                if sock is None or sock.fileno() == -1:
                    break
                if turn == 10:
                    transport.abort()       # it was waiting to flush
                await asyncio.sleep(0)
        except Exception:
            pass


_MAX_PEERS_UDP = 128

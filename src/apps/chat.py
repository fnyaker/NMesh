"""
Chat — the reference NMesh application.

Runs on top of the data connector: a full 1:1 and group messenger with rich
profiles, message replies, edits, deletes, emoji reactions, delivered/read
receipts, typing indicators, chunked+verified file/media transfer, and a
real-time frame stream (the primitive a voice/video call would use — see
:mod:`src.apps.call`).

Wire format inside each E2E DATA payload: a one-byte type followed by a body.
Every message a peer sends is validated and bounded; a malformed application
message is dropped, never fatal (the charter applies at the app layer too).

Message addressing: every user-visible message (text, group text, file) carries
a 16-byte **msg id** its sender minted, so replies / edits / deletes / reactions
/ receipts can reference it. A conversation scope is a 16-byte **group id**, or
all-zero for a direct (1:1) conversation with the sender.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import struct
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from ..accusation import KIND_FLOOD as ABUSE_FLOOD
from ..app_guard import AppGuard, Limit
from ..node_id import NodeID
from .chat_state import ChatState

_TEXT = 0x01
_FILE_OFFER = 0x02
_FILE_CHUNK = 0x03
_STREAM = 0x04
_PROFILE = 0x05        # announce my bio + avatar (the name comes from the node)
_GROUP_INVITE = 0x06   # define/join a group (roster)
_GROUP_TEXT = 0x07     # a message addressed to a group
_RECEIPT = 0x0A        # delivered/read receipt for a set of msg ids
_TYPING = 0x0B         # typing / stopped-typing indicator
_EDIT = 0x0C           # replace the text of one of my earlier messages
_DELETE = 0x0D         # delete one of my earlier messages
_REACTION = 0x0E       # set/clear my emoji reaction on a message
# "That file of yours will not arrive." A node that does not know the type drops
# it like any other unknown one, and is then where it always was: not told.
_FILE_FAILED = 0x0F
# "These pieces of your file never came: send them again." Ignored the same way
# by a node that does not know it, and the transfer then ends as it always did.
_FILE_WANT = 0x10

MSG_ID_LEN = 16
GROUP_ID_LEN = 16
_ZERO_GID = b"\x00" * GROUP_ID_LEN

# What one sender may send us, per kind, in ten seconds. Sized per kind and not
# as one bucket on purpose: these messages are not comparable. A typing notice
# is a byte and arrives constantly; a file offer allocates a reassembly buffer
# and should arrive rarely; a media frame is the highest-rate thing on the mesh
# and throttling it breaks a call. One shared ceiling would have to be set for
# the loudest of them, which hands that same allowance to the expensive ones —
# so the two that actually cost something would never be reached.
#
# The weights say what a breach is worth to the node. Flooding text is rude and
# might be a stuck client; flooding profile updates or group invitations is not
# something a correct client does at all, so it says more about the sender.
_LIMITS = {
    "messages":     Limit(40, 10.0),
    "group texts":  Limit(40, 10.0),
    "edits":        Limit(30, 10.0),
    "deletions":    Limit(30, 10.0),
    "reactions":    Limit(60, 10.0),
    "read receipts": Limit(60, 10.0),
    "typing notices": Limit(30, 10.0),
    # Real-time media. High, because a codec is legitimately fast — 300/s is far
    # above any of them — and finite, because "unbounded" is where a flood hides.
    "call frames":  Limit(3000, 10.0),
    # Bulk transfer: the chunk rate has to allow a file to actually move. What
    # bounds a transfer is `_MAX_TRANSFERS`, its declared size and its digest,
    # not this.
    "file chunks":  Limit(2000, 10.0),
    # The expensive and the rare. A correct client sends a handful of these.
    "file offers":  Limit(8, 10.0, weight=2),
    "group invitations": Limit(10, 10.0, weight=3),
    "profile updates":   Limit(5, 10.0, weight=3),
    # One per transfer of ours, so far above what a correct peer has to say.
    "file reports": Limit(32, 10.0),
    "file requests": Limit(32, 10.0),
}

# Which allowance each message type draws on.
_KINDS = {
    _TEXT: "messages",
    _FILE_OFFER: "file offers",
    _FILE_CHUNK: "file chunks",
    _STREAM: "call frames",
    _PROFILE: "profile updates",
    _GROUP_INVITE: "group invitations",
    _GROUP_TEXT: "group texts",
    _RECEIPT: "read receipts",
    _TYPING: "typing notices",
    _EDIT: "edits",
    _DELETE: "deletions",
    _REACTION: "reactions",
    _FILE_FAILED: "file reports",
    _FILE_WANT: "file requests",
}

# FILE_OFFER body: msg_id(16) | reply_to(16) | transfer_id(4) | total_chunks(4)
#                  | size(8) | sha256(32) | name_len(2) | name [| group_id(16)]
# The group id comes last because every earlier version reads the name by its
# length and ignores what follows: it shows the file as a direct message.
_OFFER = struct.Struct("!IIQ32sH")
# FILE_CHUNK body: transfer_id(4) | index(4) | data
_CHUNK = struct.Struct("!II")
# STREAM body: stream_id(4) | seq(4) | ts_ns(8) | payload
_FRAME = struct.Struct("!IIQ")

# FILE_WANT body: msg_id(16) | transfer_id(4) | count(2) | count x (first, how many)
_WANT = struct.Struct("!IH")
_RUN = struct.Struct("!II")

FILE_CHUNK_SIZE = 48_000
# A file of several chunks is declared bulk traffic while it goes, renewed this
# often so a long transfer never outlives its declaration.
_PROFILE_RENEW_CHUNKS = 256
_MAX_FILE = 256 * 1024 * 1024
# Derived from the chunk the sender actually uses, not from a round number: at
# 1024 the ceiling was 48x what any real file needs, and since nothing bounded a
# chunk's *length* either, an offer for a one-byte file could buy 15 GB of
# buffer. The count and the size have to agree, and both have to be enforced.
_MAX_CHUNKS = -(-_MAX_FILE // FILE_CHUNK_SIZE)
_MAX_TRANSFERS = 64
# Transfers one peer may hold open at once. The table is keyed by
# (sender, transfer id) and the id is the sender's to choose, so without this a
# single peer fills every slot and nobody else can send a file.
_MAX_TRANSFERS_PER_PEER = 8
# How long an inbound transfer may go without taking a chunk before it is over.
# Only a chunk that was *accepted* counts, and each index is accepted once, so
# this also bounds the life of a transfer somebody drips to hold its slot.
_TRANSFER_IDLE = 120.0
_TRANSFER_SWEEP = 10.0      # seconds between two looks for idle transfers
# Quiet this long, a transfer asks its sender for the chunks it is missing, and
# again as often until it ends. Longer than the pause a paced sender makes.
_RESUME_AFTER = 15.0
_MAX_WANT_RUNS = 256        # runs of missing chunks one request may name
# What the sender keeps to answer it: files sent lately, until the receipt.
_SENT_KEPT = 180.0
_MAX_SENT = 32
_MAX_SENT_BYTES = 96 * 1024 * 1024
_RESEND_FACTOR = 2          # chunks resent for one file, in times its own count
# What inbound transfers may take, in bytes. One peer is held to what it
# *declared*, before anything is buffered: over-declaring costs only itself.
# Everybody together is held to what is really in memory, because a budget
# spent by declarations is one two peers could exhaust without sending a byte.
_MAX_INBOUND_PER_PEER = _MAX_FILE
_MAX_INBOUND = 2 * _MAX_FILE
# What we send, held under the "file chunks" allowance every version of the
# receiver enforces (2000 in a 10 s window). Fewer chunks over a longer window:
# the margin is what the network may bunch together on the way.
_PACE_CHUNKS = 1600
_PACE_PERIOD = 12.0
_MAX_NAME = 512

_MAX_BIO_BYTES = 1024
_NAMES_REFRESH = 30.0   # seconds between re-reading names from the node
_MAX_AVATAR_BYTES = 48 * 1024
_MAX_GROUP_NAME_BYTES = 256
_MAX_GROUP_MEMBERS = 256
_MAX_TEXT = 16_000
_MAX_EMOJI_BYTES = 64
_MAX_RECEIPT_IDS = 256

# Why a file did not arrive (the byte in FILE_FAILED).
FAILED_STALLED = "stalled"      # chunks stopped coming before the end
FAILED_BUSY = "busy"            # the receiver had no room for it
FAILED_DAMAGED = "damaged"      # it all arrived and the digest did not match
_FAIL_CODES = {FAILED_STALLED: 1, FAILED_BUSY: 2, FAILED_DAMAGED: 3}
_FAIL_REASONS = {code: reason for reason, code in _FAIL_CODES.items()}

_DELIVERED = 1
_READ = 2
_MAX_JOBS = 16          # short background jobs alive at once
# Events nobody has asked for yet (`next_event`): how many, and how many bytes
# of file contents among them.
_MAX_EVENTS = 1000
_MAX_EVENT_BYTES = 32 * 1024 * 1024


# ---------------------------------------------------------------------------
# Events surfaced to listeners (the web bridge turns these into UI records).
# ---------------------------------------------------------------------------

@dataclass
class TextMessage:
    src: NodeID
    text: str
    mid: bytes = b""
    reply_to: bytes | None = None
    group_id: bytes | None = None      # set for group messages


@dataclass
class FileReceived:
    src: NodeID
    name: str
    data: bytes
    mid: bytes = b""
    reply_to: bytes | None = None
    group_id: bytes | None = None


@dataclass
class FileFailed:
    """A file that will not arrive: one somebody was sending us, or — with
    ``outgoing`` — one of ours, by the word of the peer it was meant for."""
    src: NodeID                # the other end, whichever way the file went
    mid: bytes
    reason: str                # FAILED_STALLED, FAILED_BUSY or FAILED_DAMAGED
    name: str = ""             # empty when outgoing: the sender knows its file
    size: int = 0
    reply_to: bytes | None = None
    outgoing: bool = False
    group_id: bytes | None = None


class FileNotReceived(Exception):
    """The peer said, while we were still sending, that the file is lost."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"the file was not received ({reason})")
        self.reason = reason


@dataclass
class Frame:
    src: NodeID
    stream_id: int
    seq: int
    latency_ms: float
    payload: bytes


@dataclass
class ProfileReceived:
    src: NodeID
    bio: str = ""
    avatar: bytes = b""


@dataclass
class GroupMessage:
    group_id: bytes
    src: NodeID
    text: str
    mid: bytes = b""
    reply_to: bytes | None = None


@dataclass
class GroupInvited:
    group_id: bytes
    name: str
    members: list = field(default_factory=list)   # list[NodeID]


@dataclass
class Receipt:
    src: NodeID
    kind: int                  # _DELIVERED or _READ
    group_id: bytes | None     # None for direct
    mids: list                 # list[bytes]


@dataclass
class Typing:
    src: NodeID
    group_id: bytes | None
    active: bool


@dataclass
class Edited:
    src: NodeID
    group_id: bytes | None
    mid: bytes
    text: str


@dataclass
class Deleted:
    src: NodeID
    group_id: bytes | None
    mid: bytes


@dataclass
class Reaction:
    src: NodeID
    group_id: bytes | None
    mid: bytes
    emoji: str                 # empty string clears this sender's reaction


class _Transfer:
    """One inbound file, buffered until every chunk has arrived.

    The declared ``size`` is the bound, and it is enforced *while* chunks
    arrive rather than at the end: the sha256 check can only speak once the
    whole thing is in memory, which is too late to be a bound at all."""

    __slots__ = ("name", "size", "digest", "total", "chunks", "mid",
                 "reply_to", "group_id", "held", "touched", "asked")

    def __init__(self, name: str, size: int, digest: bytes, total: int,
                 mid: bytes, reply_to: bytes | None,
                 group_id: bytes | None = None) -> None:
        self.name = name
        self.size = size
        self.digest = digest
        self.total = total
        self.mid = mid
        self.reply_to = reply_to
        self.group_id = group_id
        self.chunks: dict[int, bytes] = {}
        self.held = 0
        self.touched = self.asked = time.monotonic()

    def accept(self, index: int, data: bytes) -> bool:
        """Take one chunk. False when it does not belong to this transfer —
        a duplicate, an index past the end, an oversized piece, or one that
        would push the total past what was declared."""
        if index >= self.total or index in self.chunks:
            return False
        if len(data) > FILE_CHUNK_SIZE or self.held + len(data) > self.size:
            return False
        self.chunks[index] = data
        self.held += len(data)
        self.touched = time.monotonic()
        return True

    def complete(self) -> bool:
        return len(self.chunks) >= self.total

    def assemble(self) -> bytes:
        return b"".join(self.chunks[i] for i in range(self.total))

    def missing(self) -> list[tuple[int, int]]:
        """The chunks not here, as (first, how many) runs, bounded."""
        runs: list[tuple[int, int]] = []
        for index in range(self.total):
            if index in self.chunks:
                continue
            if runs and sum(runs[-1]) == index:
                runs[-1] = (runs[-1][0], runs[-1][1] + 1)
            elif len(runs) == _MAX_WANT_RUNS:
                break
            else:
                runs.append((index, 1))
        return runs


class _Sent:
    """A file that went out, kept for a while in case pieces of it did not."""

    __slots__ = ("data", "tid", "total", "budget", "touched", "busy")

    def __init__(self, data: bytes, tid: int, total: int) -> None:
        self.data = data
        self.tid = tid
        self.total = total
        self.budget = total * _RESEND_FACTOR
        self.touched = time.monotonic()
        self.busy = False

    def piece(self, index: int) -> bytes:
        return self.data[index * FILE_CHUNK_SIZE:(index + 1) * FILE_CHUNK_SIZE]


class _Lane:
    """One recipient's outgoing files: one at a time, at a rate it will take."""

    __slots__ = ("lock", "sent")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.sent: deque = deque()      # when each recent chunk left

    def idle(self, now: float) -> bool:
        return (not self.lock.locked()
                and (not self.sent or now - self.sent[-1] >= _PACE_PERIOD))

    async def turn(self) -> None:
        """Wait until one more chunk fits in the window, and claim it."""
        while True:
            now = time.monotonic()
            while self.sent and now - self.sent[0] >= _PACE_PERIOD:
                self.sent.popleft()
            if len(self.sent) < _PACE_CHUNKS:
                self.sent.append(now)
                return
            await asyncio.sleep(_PACE_PERIOD - (now - self.sent[0]))


def _weight(event) -> int:
    """Bytes of file contents an event carries."""
    return len(event.data) if isinstance(event, FileReceived) else 0


def _gid_or_none(raw: bytes) -> bytes | None:
    return None if raw == _ZERO_GID else raw


def new_mid() -> bytes:
    return secrets.token_bytes(MSG_ID_LEN)


def group_id_for(owner: NodeID, nonce: bytes) -> bytes:
    """The id of the group ``owner`` founded with ``nonce``.

    Derived rather than drawn, so an invitation that carries the nonce proves
    who founded the group: nobody else can find a nonce that gives this id with
    their own node id in it."""
    return hashlib.sha256(b"nmesh-chat-group-v1\x00" + owner.raw
                          + nonce).digest()[:GROUP_ID_LEN]


class ChatApp:
    """Text + file + real-time chat over a :class:`ConnectorClient`, plus the
    app-level social layer: profiles, contacts, groups, reactions, receipts, and
    pseudo lookup — all kept in :class:`ChatState` (the node knows none of it)."""

    def __init__(self, client, *, node_id: NodeID | None = None,
                 state: ChatState | None = None) -> None:
        self._client = client
        self.node_id = node_id
        self.state = state or ChatState()
        self._events: asyncio.Queue = asyncio.Queue()
        self._event_bytes = 0           # file contents waiting in it
        self._queued = True
        self._listeners: list = []
        self._transfers: dict[tuple[bytes, int], _Transfer] = {}
        self._next_tid = 1
        self._lanes: dict[bytes, _Lane] = {}
        # Files being sent right now -> why the peer said it lost it, if it did.
        self._outgoing: dict[tuple[bytes, bytes], str | None] = {}
        self._sent: "OrderedDict[tuple[bytes, bytes], _Sent]" = OrderedDict()
        self._task: asyncio.Task | None = None
        self._sweep_task: asyncio.Task | None = None
        self._names_task: asyncio.Task | None = None
        self._jobs: set = set()
        # Chat is the most exposed app on the node: any authenticated member can
        # send it anything, unasked. It had size bounds on every field and no
        # rate limit at all, so one member could hold the receive loop with
        # profile updates for as long as it liked and nothing anywhere counted.
        self._guard = AppGuard(client, _LIMITS, kind=ABUSE_FLOOD,
                               spawn=self._spawn)

    # -- event fan-out (everything the app receives flows through here) ----

    def add_listener(self, fn) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass

    def listeners_only(self) -> None:
        """Stop queueing for `next_event`: this app's events are listened to.

        A queue nobody reads keeps the last thousand events, files included."""
        self._queued = False
        while not self._events.empty():
            self._events.get_nowait()
        self._event_bytes = 0

    def _enqueue(self, event) -> None:
        size = _weight(event)
        while (self._events.qsize() >= _MAX_EVENTS
               or (size and self._event_bytes + size > _MAX_EVENT_BYTES
                   and not self._events.empty())):
            self._event_bytes -= _weight(self._events.get_nowait())
        self._event_bytes += size
        self._events.put_nowait(event)

    def _emit(self, event) -> None:
        if self._queued:
            self._enqueue(event)
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:
                pass  # a bad listener must not break the app

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())
        self._names_task = asyncio.create_task(self._names_loop())
        self._sweep_task = asyncio.create_task(self._sweep_loop())

    async def stop(self) -> None:
        for attr in ("_task", "_names_task", "_sweep_task"):
            task = getattr(self, attr, None)
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            setattr(self, attr, None)
        # Nothing outlives the app, background reports included.
        jobs = list(self._jobs)
        self._jobs.clear()
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self._transfers.clear()
        self._sent.clear()
        # An app that is off holds no place on the connector, and nothing piles
        # up in a client nobody reads.
        close = getattr(self._client, "close", None)
        if close is not None:
            await close()

    async def _names_loop(self) -> None:
        """Keep the mirrored names fresh.

        Pseudos change, and the node learns new ones as it meets nodes; polling
        the node for them is far cheaper than any push, and it means a rename
        anywhere on the mesh shows up here within a tick."""
        while True:
            try:
                await self.refresh_pseudos()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(_NAMES_REFRESH)

    async def next_event(self):
        event = await self._events.get()
        self._event_bytes = max(0, self._event_bytes - _weight(event))
        return event

    # -- sending: text, replies, files ------------------------------------

    async def send_text(self, target: NodeID, text: str, *,
                        reply_to: bytes | None = None,
                        mid: bytes | None = None) -> bytes:
        mid = mid or new_mid()
        body = (bytes([_TEXT]) + mid + (reply_to or _ZERO_GID)
                + text.encode("utf-8")[:_MAX_TEXT])
        await self._client.send(target, body)
        return mid

    async def send_file(self, target: NodeID, name: str, data: bytes, *,
                        reply_to: bytes | None = None,
                        mid: bytes | None = None,
                        group_id: bytes | None = None) -> bytes:
        """Send one file, chunk by chunk, no faster than a receiver accepts.

        Files to the same peer go one after the other, so several large ones
        together stay under the allowance one alone does. Raises
        :class:`FileNotReceived` as soon as the peer says it is not taking it.
        Returning means every chunk was handed to the node; the peer having the
        file is what its delivered receipt says. Until that receipt, and for
        ``_SENT_KEPT`` seconds, the peer may ask for pieces that were lost."""
        if len(data) > _MAX_FILE:
            raise ValueError("file too large")
        mid = mid or new_mid()
        name_b = name.encode("utf-8")[:_MAX_NAME]
        total = -(-len(data) // FILE_CHUNK_SIZE)
        digest = hashlib.sha256(data).digest()
        lane = self._lane(target)
        key = (target.raw, mid)
        async with lane.lock:
            tid = self._next_tid
            self._next_tid += 1
            offer = (bytes([_FILE_OFFER]) + mid + (reply_to or _ZERO_GID)
                     + _OFFER.pack(tid, total, len(data), digest, len(name_b))
                     + name_b + (group_id or b""))
            kept = _Sent(data, tid, total)
            bulk = total > 1
            self._outgoing[key] = None
            try:
                await self._client.send(target, offer)
                for i in range(total):
                    await lane.turn()
                    self._check_outgoing(key)
                    if bulk and i % _PROFILE_RENEW_CHUNKS == 0:
                        await self.declare_traffic(target, "bulk")
                    await self._client.send(
                        target,
                        bytes([_FILE_CHUNK]) + _CHUNK.pack(tid, i) + kept.piece(i))
                self._check_outgoing(key)
                if total:
                    self._keep_sent(key, kept)
            finally:
                self._outgoing.pop(key, None)
                if bulk:
                    await self.declare_traffic(target, None)
        return mid

    def _keep_sent(self, key: tuple[bytes, bytes], kept: _Sent) -> None:
        kept.touched = time.monotonic()
        self._sent[key] = kept
        self._sent.move_to_end(key)
        # One file sent to a whole group is one copy, however many hold it.
        while len(self._sent) > 1 and (
                len(self._sent) > _MAX_SENT
                or sum({id(s.data): len(s.data) for s in self._sent.values()}.values())
                > _MAX_SENT_BYTES):
            self._sent.popitem(last=False)

    def forget_sent(self, mid: bytes, target: NodeID | None = None) -> None:
        """Stop offering a sent file again: it arrived, or it was deleted."""
        for key in [key for key in self._sent if key[1] == mid
                    and (target is None or key[0] == target.raw)]:
            del self._sent[key]

    def _on_file_want(self, src: NodeID, body: bytes) -> None:
        if len(body) < MSG_ID_LEN + _WANT.size:
            return
        mid = body[:MSG_ID_LEN]
        tid, count = _WANT.unpack_from(body, MSG_ID_LEN)
        off = MSG_ID_LEN + _WANT.size
        if not 0 < count <= _MAX_WANT_RUNS or len(body) != off + count * _RUN.size:
            return
        # Keyed by who it was sent to: nobody else is answered.
        kept = self._sent.get((src.raw, mid))
        if kept is None or kept.busy or kept.tid != tid:
            return
        wanted: list[int] = []
        last = 0
        for i in range(count):
            first, many = _RUN.unpack_from(body, off + i * _RUN.size)
            # In order and inside the file, or it is not a list of what is missing.
            if many == 0 or first < last or first + many > kept.total:
                return
            last = first + many
            wanted.extend(range(first, last))
        # Asking is cheap and answering is not, so what one file may cost is
        # bounded over its whole life.
        wanted = wanted[:kept.budget]
        if not wanted:
            return
        kept.budget -= len(wanted)
        kept.busy = self._spawn(self._resend(src, mid, kept, wanted))

    async def _resend(self, target: NodeID, mid: bytes, kept: _Sent,
                      wanted: list[int]) -> None:
        lane = self._lane(target)
        try:
            async with lane.lock:
                for index in wanted:
                    await lane.turn()
                    if self._sent.get((target.raw, mid)) is not kept:
                        return          # received, deleted, or given up on
                    kept.touched = time.monotonic()
                    await self._client.send(
                        target, bytes([_FILE_CHUNK]) + _CHUNK.pack(kept.tid, index)
                        + kept.piece(index))
        except Exception:
            pass                        # the peer asks again, or gives up
        finally:
            kept.busy = False

    def _lane(self, target: NodeID) -> _Lane:
        now = time.monotonic()
        for raw in [raw for raw, lane in self._lanes.items()
                    if raw != target.raw and lane.idle(now)]:
            del self._lanes[raw]
        return self._lanes.setdefault(target.raw, _Lane())

    def _check_outgoing(self, key: tuple[bytes, bytes]) -> None:
        reason = self._outgoing.get(key)
        if reason is not None:
            raise FileNotReceived(reason)

    async def declare_traffic(self, target: NodeID, profile: str | None,
                              ttl: float = 60.0) -> bool:
        """Tell the node what this traffic to ``target`` needs (`set_profile`
        on the connector). A client that cannot say it, or a node that
        refuses, changes nothing: the traffic goes as it always did."""
        declare = getattr(self._client, "set_profile", None)
        if declare is None:
            return False
        try:
            return bool(await declare(target, profile, ttl))
        except Exception:
            return False

    async def send_frame(self, target: NodeID, stream_id: int, seq: int,
                         payload: bytes) -> None:
        await self._client.send(
            target, bytes([_STREAM]) + _FRAME.pack(stream_id, seq, time.time_ns()) + payload)

    # -- edits / deletes / reactions / receipts / typing ------------------

    async def send_edit(self, target: NodeID, mid: bytes, text: str, *,
                        group_id: bytes | None = None) -> None:
        body = (bytes([_EDIT]) + (group_id or _ZERO_GID) + mid
                + text.encode("utf-8")[:_MAX_TEXT])
        await self._client.send(target, body)

    async def send_delete(self, target: NodeID, mid: bytes, *,
                         group_id: bytes | None = None) -> None:
        await self._client.send(target, bytes([_DELETE]) + (group_id or _ZERO_GID) + mid)

    async def send_reaction(self, target: NodeID, mid: bytes, emoji: str, *,
                           group_id: bytes | None = None) -> None:
        body = (bytes([_REACTION]) + (group_id or _ZERO_GID) + mid
                + emoji.encode("utf-8")[:_MAX_EMOJI_BYTES])
        await self._client.send(target, body)

    async def send_receipt(self, target: NodeID, kind: int, mids: list, *,
                          group_id: bytes | None = None) -> None:
        mids = [m for m in mids if len(m) == MSG_ID_LEN][:_MAX_RECEIPT_IDS]
        if not mids:
            return
        body = (bytes([_RECEIPT, kind]) + (group_id or _ZERO_GID)
                + struct.pack("!H", len(mids)) + b"".join(mids))
        await self._client.send(target, body)

    async def send_typing(self, target: NodeID, active: bool, *,
                         group_id: bytes | None = None) -> None:
        await self._client.send(
            target, bytes([_TYPING]) + (group_id or _ZERO_GID) + bytes([1 if active else 0]))

    # -- social layer: profile, contacts, groups, lookup ------------------

    async def send_profile(self, target: NodeID) -> None:
        """Send what is genuinely ours to say: a bio and an avatar.

        The **name is not in here**. It used to be, and that was a hole: an
        unsigned pseudo in a peer-to-peer message is a peer telling us what to
        call it, which is exactly how you impersonate somebody. Names now come
        only from the node's signed claims (:mod:`src.pseudo_dir`)."""
        bio = self.state.bio.encode("utf-8")[:_MAX_BIO_BYTES]
        avatar = self.state.avatar[:_MAX_AVATAR_BYTES]
        body = (bytes([_PROFILE]) + struct.pack("!H", len(bio)) + bio + avatar)
        await self._client.send(target, body)

    async def set_profile(self, *, bio: str | None = None,
                         avatar: bytes | None = None, announce: bool = True) -> None:
        self.state.set_profile(bio=bio, avatar=avatar)
        if announce:
            await self.announce_profile()

    async def announce_profile(self) -> None:
        for id_hex in [c["id"] for c in self.state.snapshot()["contacts"]]:
            target = NodeID(bytes.fromhex(id_hex))
            if self.node_id is None or target != self.node_id:
                try:
                    await self.send_profile(target)
                except Exception:
                    pass  # a dead contact must not stop the announce loop

    async def refresh_pseudos(self) -> None:
        """Re-read our own name and our contacts' from the node.

        The node holds the signed claims; chat only mirrors them, so this is the
        single point where names enter the app. Failures are silent: an app that
        cannot reach the node for a moment should show the ids it already has,
        not fall over."""
        mine = getattr(self._client, "my_pseudo", None)
        if mine is not None:
            try:
                self.state.set_pseudo(await mine())
            except Exception:
                pass
        resolve = getattr(self._client, "refresh_names", None)
        if resolve is None:
            return
        snap = self.state.snapshot()
        ids = [c["id"] for c in snap["contacts"]] + [k["id"] for k in snap["known"]]
        if not ids:
            return
        try:
            names = await resolve(ids)
        except Exception:
            return
        self.state.learn_pseudos(names)

    async def search_pseudo(self, query: str, *, wide: bool = False) -> list[dict]:
        """Find nodes by pseudo, whole or partial, best match first. ``wide``
        also asks the network for an exact match."""
        fn = getattr(self._client, "lookup_pseudo", None)
        if fn is None:
            return []
        try:
            results = await fn(query, wide=wide)
        except Exception:
            return []
        self.state.learn_pseudos({r.get("id"): r.get("pseudo") for r in results})
        return results

    async def add_contact(self, target: NodeID, *, announce: bool = True) -> bool:
        """Add a contact by id. No name is passed: what this node is called is
        its own to say, and it says it in a signed claim."""
        ok = self.state.add_contact(target.raw.hex())
        if ok:
            await self.refresh_pseudos()
        if ok and announce and (self.node_id is None or target != self.node_id):
            try:
                await self.send_profile(target)
            except Exception:
                pass
        return ok

    def _roster_ids(self, group_id: bytes) -> list[NodeID]:
        return [NodeID(bytes.fromhex(h))
                for h in self.state.group_members(group_id.hex())]

    async def create_group(self, name: str, members: list[NodeID]) -> bytes:
        """Found a group and invite its members. ``ValueError`` when this node
        holds as many groups as it may."""
        roster = [m for m in dict.fromkeys(members) if m != self.node_id]
        nonce = secrets.token_bytes(GROUP_ID_LEN)
        gid = nonce
        owner = ""
        if self.node_id is not None:
            # First, always: it is where a node that recorded no owner looks.
            roster.insert(0, self.node_id)
            gid = group_id_for(self.node_id, nonce)
            owner = self.node_id.raw.hex()
        roster = roster[:_MAX_GROUP_MEMBERS]
        if not self.state.add_group(gid.hex(), name, [n.raw.hex() for n in roster],
                                    owner=owner, proven=bool(owner)):
            raise ValueError("too many groups")
        for m in roster:
            if self.node_id is None or m != self.node_id:
                try:
                    await self._send_group_invite(m, gid, name, roster, nonce)
                except Exception:
                    pass
        return gid

    async def _send_group_invite(self, target: NodeID, gid: bytes, name: str,
                                 roster: list[NodeID], nonce: bytes = b"") -> None:
        name_b = name.encode("utf-8")[:_MAX_GROUP_NAME_BYTES]
        body = (bytes([_GROUP_INVITE]) + gid
                + struct.pack("!H", len(name_b)) + name_b
                + struct.pack("!H", len(roster))
                # Past the roster, where every earlier version stops reading.
                + b"".join(n.raw for n in roster) + nonce)
        await self._client.send(target, body)

    async def send_group_text(self, group_id: bytes, text: str, *,
                             reply_to: bytes | None = None,
                             mid: bytes | None = None) -> bytes:
        mid = mid or new_mid()
        payload = (bytes([_GROUP_TEXT]) + group_id + mid + (reply_to or _ZERO_GID)
                   + text.encode("utf-8")[:_MAX_TEXT])
        for m in self._roster_ids(group_id):
            if self.node_id is None or m != self.node_id:
                try:
                    await self._client.send(m, payload)
                except Exception:
                    pass
        return mid

    # -- receiving --------------------------------------------------------

    async def _loop(self) -> None:
        while True:
            try:
                src, payload = await self._client.recv()
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                return
            try:
                self._dispatch(src, payload)
            except Exception:
                pass  # malformed app message — drop, keep going

    def _spawn(self, coro) -> bool:
        """Run a short job off the receive loop, bounded, cancelled at stop.
        False when it will not run.

        Reporting a flood, telling a peer its file is lost, sending it pieces
        again: none may be awaited inline, because the peer concerned is the one
        whose messages we are in the middle of reading."""
        if len(self._jobs) >= _MAX_JOBS:
            coro.close()
            return False
        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()      # no running loop (teardown) — nothing to run on
            return False
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)
        return True

    def _dispatch(self, src: NodeID, payload: bytes) -> None:
        if not payload:
            return
        mtype, body = payload[0], payload[1:]
        handler = _HANDLERS.get(mtype)
        if handler is None:
            return
        # The allowance is claimed before the handler, not inside it: what has
        # to be bounded is how often this peer makes us do the work, and half
        # of these handlers allocate. An unknown type is not gated because it
        # was already dropped above — and dropping it is all we do, since a
        # type we do not know may simply be one a newer peer has and we do not.
        if not self._guard.allow(_KINDS.get(mtype, ""), src):
            return
        handler(self, src, body)

    # text / files -------------------------------------------------------

    def _on_text(self, src: NodeID, body: bytes) -> None:
        if len(body) < MSG_ID_LEN + GROUP_ID_LEN:
            return
        mid = body[:MSG_ID_LEN]
        reply = _gid_or_none(body[MSG_ID_LEN:MSG_ID_LEN + GROUP_ID_LEN])
        text = body[MSG_ID_LEN + GROUP_ID_LEN:MSG_ID_LEN + GROUP_ID_LEN + _MAX_TEXT]
        self._emit(TextMessage(src, text.decode("utf-8", "replace"), mid, reply))

    def _on_offer(self, src: NodeID, body: bytes) -> None:
        if len(body) < MSG_ID_LEN + GROUP_ID_LEN + _OFFER.size:
            return
        mid = body[:MSG_ID_LEN]
        reply = _gid_or_none(body[MSG_ID_LEN:MSG_ID_LEN + GROUP_ID_LEN])
        off = MSG_ID_LEN + GROUP_ID_LEN
        tid, total, size, digest, name_len = _OFFER.unpack_from(body, off)
        end = off + _OFFER.size + name_len
        name = body[off + _OFFER.size:end].decode("utf-8", "replace")
        gid = body[end:end + GROUP_ID_LEN]
        if len(gid) != GROUP_ID_LEN:
            gid = None
        elif not self._in_group(src, gid):
            return
        if size > _MAX_FILE or total > _MAX_CHUNKS:
            return
        if total == 0:
            if size == 0 and digest == hashlib.sha256(b"").digest():
                self._emit(FileReceived(src, name, b"", mid, reply, gid))
            return
        # The two numbers have to describe the same file. Without this a
        # one-byte offer can declare the maximum chunk count and the buffer
        # bound below never binds, because there is nothing to compare against.
        if total != -(-size // FILE_CHUNK_SIZE):
            return
        key = (src.raw, tid)
        held = self._transfers.get(key)
        if held is not None:
            if held.mid == mid:
                return          # the same offer twice must not lose its chunks
            # A sender that restarted counts its transfers from the start again.
            self._fail(key, FAILED_STALLED)
        self._sweep_transfers()
        offered = _Transfer(name, size, digest, total, mid, reply, gid)
        mine = [t for k, t in self._transfers.items() if k[0] == src.raw]
        if (len(self._transfers) >= _MAX_TRANSFERS
                or len(mine) >= _MAX_TRANSFERS_PER_PEER
                or sum(t.size for t in mine) + size > _MAX_INBOUND_PER_PEER):
            self._report_lost([(src, offered, FAILED_BUSY)])
            return
        self._transfers[key] = offered

    def _on_chunk(self, src: NodeID, body: bytes) -> None:
        if len(body) < _CHUNK.size:
            return
        tid, index = _CHUNK.unpack_from(body, 0)
        data = body[_CHUNK.size:]
        key = (src.raw, tid)
        t = self._transfers.get(key)
        if t is None:
            return
        if not t.accept(index, data):
            return
        if not t.complete():
            self._shed(key)
        else:
            self._transfers.pop(key, None)
            assembled = t.assemble()
            if len(assembled) == t.size and hashlib.sha256(assembled).digest() == t.digest:
                self._emit(FileReceived(src, t.name, assembled, t.mid, t.reply_to,
                                        t.group_id))
            else:
                self._report_lost([(src, t, FAILED_DAMAGED)])

    def _shed(self, grown: tuple[bytes, int]) -> None:
        """Bring what inbound transfers hold back under the budget.

        The peer holding the most gives way, not whoever arrived last: refusing
        the newcomer would let two peers that filled the budget first, and feed
        it a chunk now and then, keep everybody else's files out for ever."""
        while sum(t.held for t in self._transfers.values()) > _MAX_INBOUND:
            by_peer: dict[bytes, int] = {}
            for (raw, _tid), t in self._transfers.items():
                by_peer[raw] = by_peer.get(raw, 0) + t.held
            heaviest = max(by_peer, key=lambda raw: (by_peer[raw], raw == grown[0]))
            self._fail(max((k for k in self._transfers if k[0] == heaviest),
                           key=lambda k: self._transfers[k].held), FAILED_BUSY)

    def _sweep_transfers(self, now: float | None = None) -> None:
        """Give back the slots and the memory of transfers that stopped, and
        ask for what is missing from those that only paused."""
        now = time.monotonic() if now is None else now
        lost = []
        for key in [k for k, t in self._transfers.items()
                    if now - t.touched >= _TRANSFER_IDLE]:
            lost.append((NodeID(key[0]), self._transfers.pop(key), FAILED_STALLED))
        self._report_lost(lost)
        for key in [k for k, kept in self._sent.items()
                    if not kept.busy and now - kept.touched >= _SENT_KEPT]:
            del self._sent[key]
        requests = []
        for (raw, tid), t in self._transfers.items():
            if now - max(t.touched, t.asked) < _RESUME_AFTER:
                continue
            t.asked = now
            runs = t.missing()
            requests.append((NodeID(raw), bytes([_FILE_WANT]) + t.mid
                             + _WANT.pack(tid, len(runs))
                             + b"".join(_RUN.pack(*run) for run in runs)))
        if requests:
            self._spawn(self._send_all(requests))

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(_TRANSFER_SWEEP)
            self._sweep_transfers()

    def _fail(self, key: tuple[bytes, int], reason: str) -> None:
        self._report_lost([(NodeID(key[0]), self._transfers.pop(key), reason)])

    def _report_lost(self, lost: list) -> None:
        """Say that files will not arrive, on this side and on the sender's."""
        if not lost:
            return
        for src, t, reason in lost:
            self._emit(FileFailed(src, t.mid, reason, t.name, t.size, t.reply_to,
                                  group_id=t.group_id))
        # One job for all of them: a sweep may end more than may run at once.
        self._spawn(self._send_all([
            (src, bytes([_FILE_FAILED, _FAIL_CODES[reason]]) + t.mid)
            for src, t, reason in lost]))

    async def _send_all(self, notices: list) -> None:
        for target, payload in notices:
            await self._safe_send(target, payload)

    def _on_file_failed(self, src: NodeID, body: bytes) -> None:
        if len(body) != 1 + MSG_ID_LEN:
            return
        reason = _FAIL_REASONS.get(body[0])
        if reason is None:
            return
        mid = body[1:]
        # Keyed by who we are sending to: nobody else can stop that transfer.
        if (src.raw, mid) in self._outgoing:
            self._outgoing[(src.raw, mid)] = reason
        self.forget_sent(mid, src)
        self._emit(FileFailed(src, mid, reason, outgoing=True))

    def _on_frame(self, src: NodeID, body: bytes) -> None:
        if len(body) < _FRAME.size:
            return
        stream_id, seq, ts_ns = _FRAME.unpack_from(body, 0)
        payload = body[_FRAME.size:]
        latency_ms = (time.time_ns() - ts_ns) / 1e6
        self._emit(Frame(src, stream_id, seq, latency_ms, payload))

    # edits / deletes / reactions / receipts / typing --------------------

    def _on_edit(self, src: NodeID, body: bytes) -> None:
        if len(body) < GROUP_ID_LEN + MSG_ID_LEN:
            return
        gid = _gid_or_none(body[:GROUP_ID_LEN])
        mid = body[GROUP_ID_LEN:GROUP_ID_LEN + MSG_ID_LEN]
        text = body[GROUP_ID_LEN + MSG_ID_LEN:GROUP_ID_LEN + MSG_ID_LEN + _MAX_TEXT]
        self._emit(Edited(src, gid, mid, text.decode("utf-8", "replace")))

    def _on_delete(self, src: NodeID, body: bytes) -> None:
        if len(body) != GROUP_ID_LEN + MSG_ID_LEN:
            return
        gid = _gid_or_none(body[:GROUP_ID_LEN])
        self._emit(Deleted(src, gid, body[GROUP_ID_LEN:]))

    def _on_reaction(self, src: NodeID, body: bytes) -> None:
        if len(body) < GROUP_ID_LEN + MSG_ID_LEN:
            return
        gid = _gid_or_none(body[:GROUP_ID_LEN])
        mid = body[GROUP_ID_LEN:GROUP_ID_LEN + MSG_ID_LEN]
        emoji = body[GROUP_ID_LEN + MSG_ID_LEN:GROUP_ID_LEN + MSG_ID_LEN + _MAX_EMOJI_BYTES]
        self._emit(Reaction(src, gid, mid, emoji.decode("utf-8", "replace")))

    def _on_receipt(self, src: NodeID, body: bytes) -> None:
        if len(body) < 1 + GROUP_ID_LEN + 2:
            return
        kind = body[0]
        if kind not in (_DELIVERED, _READ):
            return
        gid = _gid_or_none(body[1:1 + GROUP_ID_LEN])
        (count,) = struct.unpack_from("!H", body, 1 + GROUP_ID_LEN)
        off = 1 + GROUP_ID_LEN + 2
        if count > _MAX_RECEIPT_IDS or off + count * MSG_ID_LEN > len(body):
            return
        mids = [body[off + i * MSG_ID_LEN:off + (i + 1) * MSG_ID_LEN] for i in range(count)]
        for mid in mids:
            self._sent.pop((src.raw, mid), None)
        self._emit(Receipt(src, kind, gid, mids))

    def _on_typing(self, src: NodeID, body: bytes) -> None:
        if len(body) != GROUP_ID_LEN + 1:
            return
        self._emit(Typing(src, _gid_or_none(body[:GROUP_ID_LEN]), body[GROUP_ID_LEN] == 1))

    # social-layer handlers (all validated & bounded; drop on malformed) --

    def _on_profile(self, src: NodeID, body: bytes) -> None:
        if len(body) < 2:
            return
        (bl,) = struct.unpack_from("!H", body, 0)
        off = 2
        if bl > _MAX_BIO_BYTES or off + bl > len(body):
            return
        bio = body[off:off + bl].decode("utf-8", "replace")
        avatar = body[off + bl:off + bl + _MAX_AVATAR_BYTES]
        self.state.learn_profile(src.raw.hex(), bio=bio, avatar=avatar)
        self._emit(ProfileReceived(src, bio, avatar))

    def _on_group_invite(self, src: NodeID, body: bytes) -> None:
        if len(body) < GROUP_ID_LEN + 2:
            return
        gid = body[:GROUP_ID_LEN]
        off = GROUP_ID_LEN
        (name_len,) = struct.unpack_from("!H", body, off)
        off += 2
        if name_len > _MAX_GROUP_NAME_BYTES or off + name_len + 2 > len(body):
            return
        name = body[off:off + name_len].decode("utf-8", "replace")
        off += name_len
        (count,) = struct.unpack_from("!H", body, off)
        off += 2
        if count > _MAX_GROUP_MEMBERS or off + count * 20 > len(body):
            return
        members = [NodeID(body[off + i * 20:off + i * 20 + 20]) for i in range(count)]
        off += count * 20
        # An invitation to a group its sender is not in, or that we are not in,
        # is not one.
        if src not in members or (self.node_id is not None
                                  and self.node_id not in members):
            return
        nonce = body[off:off + GROUP_ID_LEN]
        proven = len(nonce) == GROUP_ID_LEN and group_id_for(src, nonce) == gid
        if not self.state.join_group(gid.hex(), name, [m.raw.hex() for m in members],
                                     src.raw.hex(), proven=proven,
                                     me=self.node_id.raw.hex() if self.node_id else ""):
            return
        self._emit(GroupInvited(gid, name, members))

    def _in_group(self, src: NodeID, gid: bytes) -> bool:
        """Knowing a group's id is not being in it."""
        return self.state.in_group(gid.hex(), src.raw.hex())

    def _on_group_text(self, src: NodeID, body: bytes) -> None:
        if len(body) < GROUP_ID_LEN + MSG_ID_LEN + GROUP_ID_LEN:
            return
        gid = body[:GROUP_ID_LEN]
        if not self._in_group(src, gid):
            return
        off = GROUP_ID_LEN
        mid = body[off:off + MSG_ID_LEN]
        off += MSG_ID_LEN
        reply = _gid_or_none(body[off:off + GROUP_ID_LEN])
        off += GROUP_ID_LEN
        text = body[off:off + _MAX_TEXT]
        self._emit(GroupMessage(gid, src, text.decode("utf-8", "replace"), mid, reply))

    async def _safe_send(self, target: NodeID, payload: bytes) -> None:
        try:
            await self._client.send(target, payload)
        except Exception:
            pass


_HANDLERS = {
    _TEXT: ChatApp._on_text,
    _FILE_OFFER: ChatApp._on_offer,
    _FILE_CHUNK: ChatApp._on_chunk,
    _STREAM: ChatApp._on_frame,
    _PROFILE: ChatApp._on_profile,
    _GROUP_INVITE: ChatApp._on_group_invite,
    _GROUP_TEXT: ChatApp._on_group_text,
    _RECEIPT: ChatApp._on_receipt,
    _TYPING: ChatApp._on_typing,
    _EDIT: ChatApp._on_edit,
    _DELETE: ChatApp._on_delete,
    _REACTION: ChatApp._on_reaction,
    _FILE_FAILED: ChatApp._on_file_failed,
    _FILE_WANT: ChatApp._on_file_want,
}

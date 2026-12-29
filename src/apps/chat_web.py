"""
Web UI for the chat application.

This is an *option of the chat app*, not of the node: when enabled, it subscribes
to the ChatApp's event stream and surfaces messages to a browser, and sends
outgoing messages back through the ChatApp. Everything still flows through the
chat app — the node and the management console are untouched.

Stdlib-only, same pattern as the management console: a threaded HTTP server that
marshals sends onto the event loop. Loopback + bearer token by default; strict
CSP, same-origin assets, request-size cap.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from .. import app_api
from ..http_server import CONNECTION_TIMEOUT, HardenedServer
from .. import console_feed
from ..http_headers import SECURITY_HEADERS
from ..node_id import NodeID
from . import contacts_link
from .chat import (
    TextMessage, FileReceived, FileFailed, FileNotReceived, GroupMessage,
    Receipt, Typing, Edited, Deleted, Reaction,
    _DELIVERED, _MAX_FILE, _READ, new_mid,
)

_MAX_BODY = 64 * 1024
_CALL_TIMEOUT = 10.0
# A search that asks the network is the one call here that deliberately waits on
# other nodes. The node bounds that round and the connector bounds the question;
# this bridge only has to outlast both, or the answer arrives to nobody — which
# is what made "search by name" look broken rather than slow.
_SEARCH_TIMEOUT = 35.0
_MESSAGES_KEY = "messages"        # drawer key holding the persisted feed
# How much history is kept, in bytes as stored. People this node knows and
# strangers have separate shares, so nothing a stranger sends can push out a
# word of anybody else's. The two together, with the unread counts, stay under
# the 256 KiB one drawer value may hold — and the feed stays one document in
# the shape every earlier version reads. An empty message weighs over 250, so
# this bounds their number as well.
_KNOWN_BUDGET = 188 * 1024
_STRANGER_BUDGET = 48 * 1024
_CONV_BUDGET = 94 * 1024          # one conversation: half of the known share
_RECORD_OVERHEAD = 64             # separators, and its conversation's unread count
_TYPING_TTL = 6.0                 # seconds a typing indicator stays live
_FILES_MAX = 64                   # received/sent blobs cached for serving
_FILES_BYTES = 96 * 1024 * 1024   # total bytes of cached file blobs
# Edits, deletions and reactions that named a message this node has not seen
# yet. An app on a mesh cannot assume order — a routed reply has never been
# obliged to arrive after the one before it, and multi-link operation makes the
# overtaking deliberate and a few milliseconds wide — so an operation that
# arrives first is held rather than dropped. Bounded twice: how many messages
# can be waited on, and how long any of them may be waited on for. An operation
# whose message never comes is a message that was never sent to us.
_ORPHANS_MAX = 128
_ORPHAN_TTL = 60.0
# Files handed over and not finished yet. Each holds its bytes until it is.
_SENDING_MAX = 16
FAILED_UNSENT = "unsent"          # it never left: this node could not send it
# What a deletion names when it means every message of the conversation. No
# message id is spelled like this, so naming no message can never mean all.
ALL_MESSAGES = "*"
# Conversations deleted lately, so a page that read a message just before the
# deletion drops it instead of showing it until it is reloaded.
_DROPPED_MAX = 64
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


def _is_image(name: str) -> bool:
    return name.lower().endswith(_IMAGE_EXTS)


# A voice message is a file whose name says what it is: Opus in a WebM or Ogg
# container, with its length in milliseconds. The name is the sender's, so it is
# checked here and the length is bounded; anything that does not fit is shown
# as the plain file it is.
_VOICE_NAME = re.compile(r"voice-([0-9]{1,7})\.(webm|ogg)")
VOICE_MAX_BYTES = 8 * 1024 * 1024
VOICE_MAX_MS = 10 * 60 * 1000


def voice_length(name, size) -> int | None:
    """Length in milliseconds when ``name`` and ``size`` describe a voice
    message this node will play, otherwise ``None``."""
    found = _VOICE_NAME.fullmatch(name) if isinstance(name, str) else None
    if found is None or type(size) is not int or not 0 < size <= VOICE_MAX_BYTES:
        return None
    length = int(found.group(1))
    return length if 0 < length <= VOICE_MAX_MS else None




def _stored(record: dict) -> str:
    """One message as it goes to disk. Text is written as itself: escaping an
    accent takes six bytes for two, and history is what paid for it."""
    try:
        text = json.dumps(record, ensure_ascii=False)
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:          # half a surrogate pair somebody typed
        return json.dumps(record)


class ChatBridge:
    """Loop-thread-safe messaging state + actions bridging a ChatApp to an HTTP
    front-end. It subscribes to the app's event stream and keeps a rich, bounded
    message model — replies, edits, deletes, reactions, delivered/read receipts,
    typing, and file/media blobs — persisted (text metadata) in the encrypted
    drawer. File/media bytes stay in a bounded in-memory cache served on demand.

    A conversation is keyed by ``conv``: a peer id (hex) for 1:1, or
    ``"g:"+group_id`` for a group. Change tracking uses a monotonic ``version``:
    every new message OR mutation bumps it and stamps the record's ``seq``, so a
    front-end polling ``snapshot(since)`` sees edits/reactions/status too.

    Everything still flows through the chat app — the node and the management
    console core are untouched."""

    # What the rest of the product may ask of chat. Read `src/app_api.py`
    # before adding one: an operation here is reachable from any page an
    # operator has open, so it says what it needs and nothing wider.
    API = (
        app_api.operation(
            "peer", "What chat knows about a node: pseudo, contact, unread",
            [app_api.param("node", "node")]),
        app_api.operation(
            "contact", "Add a node to the address book",
            [app_api.param("node", "node")],
            changes=True),
    )

    def __init__(self, chat_app, *, peer: NodeID | None = None, store=None,
                 contacts=None) -> None:
        self._chat = chat_app
        self._peer = peer
        # The address books, reached the way any app reaches them: through the
        # contacts app's declared operations and the permission it was given.
        self._contacts = contacts
        self._store = store        # DrawerStore | None — persists the feed if set
        self._loop: asyncio.AbstractEventLoop | None = None
        self._messages: list = []               # ordered records (trimmed manually)
        self._by_mid: dict[str, dict] = {}       # wire msg id (hex) -> record
        self._files: "OrderedDict[str, tuple]" = OrderedDict()  # mid -> (name, bytes)
        self._files_bytes = 0
        self._unread: dict[str, int] = {}        # conv -> unread count
        self._typing: dict[str, tuple] = {}      # conv -> (sender_hex, expiry)
        # mid -> (parked_at, [operations]). See `_ORPHANS_MAX`.
        self._orphans: "OrderedDict[str, tuple]" = OrderedDict()
        self._sending: set = set()               # futures of files on their way
        self._dropped: "OrderedDict[str, int]" = OrderedDict()  # conv -> version
        self._msg_id = 0                          # stable per-message local id
        self._version = 0                         # change counter (drives polling)
        self._lock = threading.Lock()
        self._load_messages()

    # -- lifecycle (start binds the loop that sends are marshalled onto) ---

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._chat.add_listener(self._on_event)

    def stop(self) -> None:
        self._chat.remove_listener(self._on_event)
        for sending in list(self._sending):
            sending.cancel()

    @property
    def me(self) -> str | None:
        return self._chat.node_id.raw.hex() if self._chat.node_id else None

    # -- persistence (encrypted drawer; history survives a restart) --------

    def _load_messages(self) -> None:
        if self._store is None:
            return
        try:
            blob = self._store.get(_MESSAGES_KEY)
            doc = json.loads(blob.decode("utf-8")) if blob else None
        except Exception:
            return  # corrupt/unreadable → empty feed, never crash
        if not isinstance(doc, dict):
            return
        for m in doc.get("messages", []) if isinstance(doc.get("messages"), list) else []:
            if (isinstance(m, dict) and isinstance(m.get("id"), int)
                    and isinstance(m.get("conv"), str)
                    and isinstance(m.get("src"), str)):
                self._messages.append(m)
                if m.get("status") == "sending":
                    # The node stopped under it, and nothing resumes a file.
                    m["status"] = "failed"
                    m["failed"] = FAILED_UNSENT
                if m.get("mid"):
                    self._by_mid[m["mid"]] = m
        if isinstance(doc.get("unread"), dict):
            self._unread = {k: int(v) for k, v in doc["unread"].items()
                            if isinstance(v, int)}
        self._settle_unread_locked()
        self._msg_id = max([m["id"] for m in self._messages], default=0)
        self._version = max([m.get("seq", 0) for m in self._messages], default=0)

    def _persist_locked(self) -> None:
        rows = self._trim_locked()
        if self._store is None:
            return
        blob = ('{"messages": [' + ", ".join(rows) + '], "unread": '
                + json.dumps(self._unread) + "}")
        try:
            self._store.put(_MESSAGES_KEY, blob.encode("utf-8"))
        except Exception:
            pass

    def _trim_locked(self) -> list[str]:
        """Shed history beyond the bounds, and return what is left as stored.

        Each share loses the oldest message of its **longest** conversation
        until it fits: whoever wrote most pays, a short conversation is not
        touched, and strangers only ever cost strangers."""
        rows = [_stored(record) for record in self._messages]
        sizes = [len(row.encode("utf-8")) + _RECORD_OVERHEAD for row in rows]
        convs: dict[str, list[int]] = {}        # conv -> its rows, oldest first
        for index, record in enumerate(self._messages):
            convs.setdefault(record["conv"], []).append(index)
        mine = {record["conv"] for record in self._messages if record["src"] == "me"}
        contacts = getattr(getattr(self._chat, "state", None), "contacts", None) or {}
        # Somebody we answered is not a stranger. Being in a group is no proof
        # of anything: anyone can invite us into one.
        known = {conv for conv in convs if conv in contacts or conv in mine}
        gone: set[int] = set()
        for share, budget in ((known, _KNOWN_BUDGET),
                              (set(convs) - known, _STRANGER_BUDGET)):
            weight = {conv: sum(sizes[index] for index in convs[conv]) for conv in share}
            first = dict.fromkeys(share, 0)
            total = sum(weight.values())
            while weight:
                conv = max(weight, key=weight.get)
                if total <= budget and weight[conv] <= _CONV_BUDGET:
                    break
                index = convs[conv][first[conv]]
                first[conv] += 1
                gone.add(index)
                weight[conv] -= sizes[index]
                total -= sizes[index]
                if first[conv] == len(convs[conv]):
                    del weight[conv]
        if gone:
            for index in gone:
                record = self._messages[index]
                if self._by_mid.get(record.get("mid")) is record:
                    del self._by_mid[record["mid"]]
            self._messages = [record for index, record in enumerate(self._messages)
                              if index not in gone]
            rows = [row for index, row in enumerate(rows) if index not in gone]
        self._settle_unread_locked()
        return rows

    def _settle_unread_locked(self) -> None:
        """Never count as unread a message that is no longer there to read."""
        held: dict[str, int] = {}
        for record in self._messages:
            held.setdefault(record["conv"], 0)
            if record["src"] != "me":
                held[record["conv"]] += 1
        self._unread = {conv: max(0, min(count, held[conv]))
                        for conv, count in self._unread.items() if conv in held}

    # -- record model -----------------------------------------------------

    def _add(self, conv: str, src: str, rec: dict) -> dict:
        """Append a new message record (caller holds the lock)."""
        self._msg_id += 1
        self._version += 1
        record = {**rec, "id": self._msg_id, "seq": self._version,
                  "conv": conv, "src": src, "t": time.time()}
        self._messages.append(record)
        if record.get("mid"):
            self._by_mid[record["mid"]] = record
        if src != "me":
            self._unread[conv] = self._unread.get(conv, 0) + 1
        self._persist_locked()
        # Anything that named this message before it arrived can be applied
        # now. After the record is registered, or the replay would park itself
        # again on the very message it was waiting for.
        if record.get("mid"):
            self._release(record["mid"])
        return record

    def _touch(self, record: dict) -> None:
        self._version += 1
        record["seq"] = self._version

    def _cache_file(self, mid_hex: str, name: str, data: bytes) -> None:
        if mid_hex in self._files:
            self._files_bytes -= len(self._files[mid_hex][1])
            self._files.pop(mid_hex)
        self._files[mid_hex] = (name, data)
        self._files_bytes += len(data)
        while self._files and (len(self._files) > _FILES_MAX
                               or self._files_bytes > _FILES_BYTES):
            _, (_, old) = self._files.popitem(last=False)
            self._files_bytes -= len(old)

    # -- ChatApp listener (runs on the event loop thread) -----------------

    def _on_event(self, ev) -> None:
        with self._lock:
            self._dispatch_event(ev)

    def _dispatch_event(self, ev) -> None:
        if isinstance(ev, TextMessage):
            conv = ("g:" + ev.group_id.hex()) if ev.group_id else ev.src.raw.hex()
            self._add(conv, ev.src.raw.hex(), self._text_rec(ev.mid, ev.text, ev.reply_to))
            self._auto_deliver(ev.src, ev.mid, ev.group_id)
        elif isinstance(ev, GroupMessage):
            gid = ev.group_id.hex()
            if any(g["id"] == gid for g in self._chat.state.snapshot()["groups"]):
                self._add("g:" + gid, ev.src.raw.hex(),
                          self._text_rec(ev.mid, ev.text, ev.reply_to))
        elif isinstance(ev, FileReceived):
            conv = ("g:" + ev.group_id.hex()) if ev.group_id else ev.src.raw.hex()
            self._cache_file(ev.mid.hex(), ev.name, ev.data)
            self._add(conv, ev.src.raw.hex(), self._file_rec(ev.mid, ev.name, len(ev.data), ev.reply_to))
            self._auto_deliver(ev.src, ev.mid, ev.group_id)
        elif isinstance(ev, FileFailed):
            if ev.outgoing:
                self._apply_file_failed(ev.src.raw.hex(), ev.mid.hex(), ev.reason)
            else:
                rec = self._file_rec(ev.mid, ev.name, ev.size, ev.reply_to)
                # Nothing to preview or to play: whatever it was, it is not here.
                rec.update(kind="file", available=False, failed=ev.reason)
                rec.pop("duration_ms", None)
                self._add(ev.src.raw.hex(), ev.src.raw.hex(), rec)
        elif isinstance(ev, Edited):
            self._apply_edit(ev.src.raw.hex(), ev.mid.hex(), ev.text)
        elif isinstance(ev, Deleted):
            self._apply_delete(ev.src.raw.hex(), ev.mid.hex())
        elif isinstance(ev, Reaction):
            self._apply_reaction(ev.src.raw.hex(), ev.mid.hex(), ev.emoji)
        elif isinstance(ev, Receipt):
            self._apply_receipt(ev.kind, ev.mids)
        elif isinstance(ev, Typing):
            conv = ("g:" + ev.group_id.hex()) if ev.group_id else ev.src.raw.hex()
            if ev.active:
                self._typing[conv] = (ev.src.raw.hex(), time.time() + _TYPING_TTL)
            else:
                self._typing.pop(conv, None)

    def _text_rec(self, mid: bytes, text: str, reply: bytes | None) -> dict:
        return {"mid": mid.hex(), "kind": "text", "text": text,
                "reply": reply.hex() if reply else None, "reactions": {}}

    def _file_rec(self, mid: bytes, name: str, size: int, reply: bytes | None) -> dict:
        rec = {"mid": mid.hex(), "kind": "image" if _is_image(name) else "file",
               "name": name, "size": size, "available": True,
               "reply": reply.hex() if reply else None, "reactions": {}}
        length = voice_length(name, size)
        if length is not None:
            rec["kind"] = "voice"
            rec["duration_ms"] = length
        return rec

    def _auto_deliver(self, src: NodeID, mid: bytes, group_id) -> None:
        # Acknowledge receipt of a 1:1 message so the sender sees a delivered tick.
        if group_id is not None or self._loop is None:
            return
        asyncio.ensure_future(self._safe(self._chat.send_receipt(src, _DELIVERED, [mid])),
                              loop=self._loop)

    # -- operations that outran the message they name ---------------------
    #
    # Chat's answer to arriving out of order, and the answer each app owes for
    # itself. An edit sent a moment after its message can reach us first — over
    # two bundled links that is a few milliseconds wide and deliberate, over a
    # routed path it always could be — and dropping it silently is a message
    # that stays unedited for ever with nothing anywhere saying why.

    def _park(self, mid_hex: str, operation) -> None:
        """Hold one operation until its message arrives (caller holds the lock)."""
        now = time.time()
        for stale in [mid for mid, (at, _) in self._orphans.items()
                      if now - at > _ORPHAN_TTL]:
            del self._orphans[stale]
        held = self._orphans.get(mid_hex)
        if held is None:
            held = self._orphans[mid_hex] = (now, [])
            while len(self._orphans) > _ORPHANS_MAX:
                self._orphans.popitem(last=False)
        self._orphans.move_to_end(mid_hex)
        held[1].append(operation)
        del held[1][:-8]        # one message, a handful of operations

    def _release(self, mid_hex: str) -> None:
        """Its message just landed: replay what was waiting for it."""
        held = self._orphans.pop(mid_hex, None)
        if held is None:
            return
        for operation in held[1]:
            operation()

    def _apply_edit(self, src_hex: str, mid_hex: str, text: str) -> None:
        rec = self._by_mid.get(mid_hex)
        if rec is None:
            return self._park(mid_hex,
                              lambda: self._apply_edit(src_hex, mid_hex, text))
        if rec["src"] == src_hex and rec.get("kind") == "text":
            rec["text"] = text
            rec["edited"] = True
            self._touch(rec)
            self._persist_locked()

    def _apply_delete(self, src_hex: str, mid_hex: str) -> None:
        rec = self._by_mid.get(mid_hex)
        if rec is None:
            return self._park(mid_hex,
                              lambda: self._apply_delete(src_hex, mid_hex))
        if rec["src"] == src_hex:
            rec["deleted"] = True
            rec["text"] = ""
            rec["reactions"] = {}
            self._touch(rec)
            self._persist_locked()

    def _apply_reaction(self, reactor_hex: str, mid_hex: str, emoji: str) -> None:
        rec = self._by_mid.get(mid_hex)
        if rec is None:
            return self._park(
                mid_hex, lambda: self._apply_reaction(reactor_hex, mid_hex, emoji))
        reactions = rec.setdefault("reactions", {})
        for e in list(reactions):                        # one reaction per person
            reactions[e] = [r for r in reactions[e] if r != reactor_hex]
            if not reactions[e]:
                del reactions[e]
        if emoji:
            reactions.setdefault(emoji, []).append(reactor_hex)
        self._touch(rec)
        self._persist_locked()

    def _apply_file_failed(self, src_hex: str, mid_hex: str, reason: str) -> None:
        """The other end says a file of ours was lost (caller holds the lock).

        Only somebody it was sent to may say so, and never over a receipt: in a
        group, one member losing it does not undo another having it."""
        rec = self._by_mid.get(mid_hex)
        if rec is None or rec["src"] != "me" or "size" not in rec:
            return
        if rec.get("status") not in ("sending", "sent"):
            return
        if all(n.raw.hex() != src_hex for n in self._targets(rec["conv"])):
            return
        rec["status"] = "failed"
        rec["failed"] = reason
        self._touch(rec)
        self._persist_locked()

    def _apply_receipt(self, kind: int, mids: list) -> None:
        rank = {"sent": 0, "delivered": 1, "read": 2}
        new = "read" if kind == _READ else "delivered"
        changed = False
        for m in mids:
            rec = self._by_mid.get(m.hex())
            if rec is not None and rec["src"] == "me":
                if rank.get(rec.get("status", "sent"), 0) < rank[new]:
                    rec["status"] = new
                    rec.pop("failed", None)
                    self._touch(rec)
                    changed = True
        if changed:
            self._persist_locked()

    # -- actions (called from the web thread; sends marshalled onto loop) --

    def _run(self, coro, timeout: float = _CALL_TIMEOUT):
        if self._loop is None:
            coro.close()
            raise RuntimeError("bridge not started")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    async def _safe(self, coro):
        try:
            await coro
        except Exception:
            pass

    def _resolve_peer(self, peer_hex: str | None) -> NodeID:
        if peer_hex:
            return NodeID(bytes.fromhex(peer_hex))
        if self._peer is None:
            raise ValueError("no peer set")
        return self._peer

    def _group_id(self, conv: str) -> bytes | None:
        return bytes.fromhex(conv[2:]) if conv.startswith("g:") else None

    def _targets(self, conv: str) -> list:
        if conv.startswith("g:"):
            gid = bytes.fromhex(conv[2:])
            me = self._chat.node_id
            return [n for n in self._chat._roster_ids(gid) if me is None or n != me]
        return [NodeID(bytes.fromhex(conv))]

    def send_text(self, peer_hex: str | None, text: str, reply: str | None = None) -> None:
        conv = ("g:" + peer_hex[2:]) if (peer_hex or "").startswith("g:") else \
               (peer_hex or (self._peer.raw.hex() if self._peer else ""))
        reply_b = bytes.fromhex(reply) if reply else None
        gid = self._group_id(conv)
        if gid is not None:
            mid = self._run(self._chat.send_group_text(gid, text, reply_to=reply_b))
        else:
            peer = self._resolve_peer(peer_hex)
            conv = peer.raw.hex()
            mid = self._run(self._chat.send_text(peer, text, reply_to=reply_b))
        with self._lock:
            rec = self._text_rec(mid, text, reply_b)
            rec["status"] = "sent"
            self._add(conv, "me", rec)

    # kept for API compatibility; groups now go through send_text with "g:" conv
    def send_group(self, group_id_hex: str, text: str) -> None:
        self.send_text("g:" + group_id_hex, text)

    def send_file(self, peer_hex: str | None, name: str, data: bytes,
                  reply: str | None = None) -> None:
        """Take a file to send. It is in the conversation at once, as
        ``sending``, and its record says how it ended: a large file outlasts
        any request a page could sensibly wait on."""
        reply_b = bytes.fromhex(reply) if reply else None
        if len(data) > _MAX_FILE:
            raise ValueError("file too large")
        if (peer_hex or "").startswith("g:"):
            conv = peer_hex
        else:
            conv = self._resolve_peer(peer_hex).raw.hex()
        targets = self._targets(conv)
        if self._loop is None:
            raise RuntimeError("bridge not started")
        mid = new_mid()
        with self._lock:
            if len(self._sending) >= _SENDING_MAX:
                raise RuntimeError("too many files are being sent")
            self._cache_file(mid.hex(), name, data)
            rec = self._file_rec(mid, name, len(data), reply_b)
            rec["status"] = "sending"
            self._add(conv, "me", rec)
            sending = asyncio.run_coroutine_threadsafe(
                self._deliver_file(targets, mid, name, data, reply_b), self._loop)
            self._sending.add(sending)
        sending.add_done_callback(self._sending.discard)

    async def _deliver_file(self, targets: list, mid: bytes, name: str,
                            data: bytes, reply: bytes | None) -> None:
        """Send one file to everybody it is for, and write down how it went."""
        reason, taken = None, 0
        for target in targets:
            try:
                await self._chat.send_file(target, name, data, reply_to=reply, mid=mid)
                taken += 1
            except FileNotReceived as exc:
                reason = exc.reason
            except Exception:
                reason = FAILED_UNSENT
        with self._lock:
            rec = self._by_mid.get(mid.hex())
            if rec is None:
                return              # the conversation was deleted meanwhile
            if rec.get("status") == "failed" and taken:
                return              # said by the peer itself, and still true
            if rec.get("status") not in ("sending", "failed"):
                return              # a receipt got here first: it arrived
            if taken or reason is None:
                rec["status"] = "sent"
            else:
                rec["status"] = "failed"
                rec["failed"] = reason
            self._touch(rec)
            self._persist_locked()

    def edit_message(self, conv: str, mid: str, text: str) -> bool:
        with self._lock:
            rec = self._by_mid.get(mid)
            if rec is None or rec["src"] != "me" or rec.get("kind") != "text":
                return False
        mid_b = bytes.fromhex(mid)
        gid = self._group_id(conv)
        for t in self._targets(conv):
            self._run(self._chat.send_edit(t, mid_b, text, group_id=gid))
        with self._lock:
            rec = self._by_mid.get(mid)
            if rec is not None:
                rec["text"] = text
                rec["edited"] = True
                self._touch(rec)
                self._persist_locked()
        return True

    def delete_conversation(self, conv: str) -> bool:
        """Forget every message of one conversation, on this node only.

        The person stays in the contacts and may write again. ``False`` when the
        deletion could not be stored — and then nothing is dropped from the
        screen either, or it would be back after a restart with nobody told."""
        if not isinstance(conv, str) or not conv:
            return False
        with self._lock:
            before = (self._messages, dict(self._by_mid), dict(self._unread))
            gone = [m for m in self._messages if m.get("conv") == conv]
            self._messages = [m for m in self._messages if m.get("conv") != conv]
            for m in gone:
                self._by_mid.pop(m.get("mid"), None)
            self._unread.pop(conv, None)
            self._persist_locked()
            if not self._stored_without(conv):
                self._messages, self._by_mid, self._unread = before
                return False
            for m in gone:
                blob = self._files.pop(m.get("mid"), None)
                if blob is not None:
                    self._files_bytes -= len(blob[1])
            self._typing.pop(conv, None)
            self._version += 1
            self._dropped[conv] = self._version
            self._dropped.move_to_end(conv)
            while len(self._dropped) > _DROPPED_MAX:
                self._dropped.popitem(last=False)
        return True

    def _stored_without(self, conv: str) -> bool:
        """Whether what is on disk no longer holds ``conv`` (lock held).

        Read back rather than assumed: persisting is best effort everywhere
        else, and "it is deleted" is the one claim that must not be."""
        if self._store is None:
            return True
        try:
            blob = self._store.get(_MESSAGES_KEY)
            doc = json.loads(blob.decode("utf-8")) if blob else {}
            return (conv not in doc.get("unread", {})
                    and all(m.get("conv") != conv for m in doc.get("messages", [])))
        except Exception:
            return False

    def delete_message(self, conv: str, mid: str) -> bool:
        if mid == ALL_MESSAGES:
            return self.delete_conversation(conv)
        with self._lock:
            rec = self._by_mid.get(mid)
            if rec is None or rec["src"] != "me":
                return False
        mid_b = bytes.fromhex(mid)
        gid = self._group_id(conv)
        for t in self._targets(conv):
            self._run(self._chat.send_delete(t, mid_b, group_id=gid))
        with self._lock:
            self._apply_delete("me", mid)
        return True

    def react(self, conv: str, mid: str, emoji: str) -> bool:
        me = self.me or "me"
        with self._lock:
            rec = self._by_mid.get(mid)
            if rec is None:
                return False
            # Toggle: clicking my current reaction clears it.
            mine = next((e for e, rs in rec.get("reactions", {}).items() if me in rs), None)
            send_emoji = "" if mine == emoji else emoji
        mid_b = bytes.fromhex(mid)
        gid = self._group_id(conv)
        for t in self._targets(conv):
            self._run(self._chat.send_reaction(t, mid_b, send_emoji, group_id=gid))
        with self._lock:
            self._apply_reaction(me, mid, send_emoji)
        return True

    def mark_read(self, conv: str) -> None:
        with self._lock:
            self._unread[conv] = 0
            mids = [bytes.fromhex(m["mid"]) for m in self._messages
                    if m["conv"] == conv and m["src"] != "me" and m.get("mid")]
            self._persist_locked()
        if not mids:
            return
        gid = self._group_id(conv)
        for t in self._targets(conv):
            try:
                self._run(self._chat.send_receipt(t, _READ, mids, group_id=gid))
            except Exception:
                pass

    def set_typing(self, conv: str, active: bool) -> None:
        gid = self._group_id(conv)
        for t in self._targets(conv):
            try:
                self._run(self._chat.send_typing(t, active, group_id=gid))
            except Exception:
                pass

    def get_file(self, mid: str) -> tuple | None:
        with self._lock:
            return self._files.get(mid)

    def get_avatar(self, id_hex: str) -> bytes | None:
        return self._chat.state.get_avatar(id_hex)

    # -- profile / contacts / groups --------------------------------------

    def set_profile(self, *, bio=None, avatar=None) -> None:
        self._run(self._chat.set_profile(bio=bio, avatar=avatar))

    # -- contacts: the books are the contacts app's, chat only asks ----------

    def contacts_access(self) -> str:
        """``"write"``, ``"read"``, ``"denied"`` or ``"unavailable"``: what chat
        may do with the address books right now."""
        return self._contacts.access() if self._contacts is not None else "unavailable"

    def sync_contacts(self) -> str:
        """Bring the copy chat renders from in step with the books.

        Contacts chat kept before the books existed move into them the first
        time chat is allowed to write; until then they are shown as they were,
        so a node that has not answered the permission prompt loses nothing."""
        access = self.contacts_access()
        if access not in ("read", "write"):
            return access
        state = self._chat.state
        try:
            if not state.migrated and state.contacts:
                if access != "write":
                    return access
                for id_hex, rec in list(state.contacts.items()):
                    self._contacts.call("add", node=id_hex,
                                        name=rec.get("label") or rec.get("pseudo") or "")
            names = self._contacts.call("names").get("names", {})
        except (contacts_link.Denied, contacts_link.Unavailable, app_api.AppAPIError):
            return self.contacts_access()
        state.replace_contacts(names if isinstance(names, dict) else {})
        return access

    def add_contact(self, id_hex: str) -> bool:
        """Save a node in the address books, then say hello with our profile.

        ``PermissionError`` (naming the permission) when chat was not allowed to
        write — the page turns that into the question a person answers."""
        if self._contacts is None:
            return self._run(self._chat.add_contact(NodeID(bytes.fromhex(id_hex))))
        pseudo = next((r.get("pseudo", "") for r in
                       self._chat.state.snapshot()["known"] if r["id"] == id_hex), "")
        try:
            result = self._contacts.call("add", node=id_hex, name=pseudo)
        except contacts_link.Denied as exc:
            raise PermissionError(exc.permission or "contacts.write") from None
        except (contacts_link.Unavailable, app_api.AppAPIError):
            return False
        self.sync_contacts()
        target = NodeID(bytes.fromhex(id_hex))
        if self._chat.node_id is None or target != self._chat.node_id:
            try:
                self._run(self._chat.send_profile(target))
            except Exception:
                pass
        return bool(result.get("added"))

    def remove_contact(self, id_hex: str) -> bool:
        if self._contacts is None:
            return self._chat.state.remove_contact(id_hex)
        try:
            removed = self._contacts.call("remove", node=id_hex).get("removed", 0)
        except contacts_link.Denied as exc:
            raise PermissionError(exc.permission or "contacts.write") from None
        except (contacts_link.Unavailable, app_api.AppAPIError):
            return False
        self.sync_contacts()
        return bool(removed)

    def remove_group(self, gid_hex: str) -> bool:
        """Leave a group, and take what was said in it off this node."""
        if not isinstance(gid_hex, str) or not gid_hex:
            return False
        known = self._chat.state.remove_group(gid_hex)
        conv = "g:" + gid_hex
        with self._lock:
            held = conv in self._unread or any(
                m.get("conv") == conv for m in self._messages)
        # A conversation can outlive its group: deleting that is not a refusal.
        return self.delete_conversation(conv) if held else known

    def create_group(self, name: str, member_hexes: list) -> str:
        members = [NodeID(bytes.fromhex(h)) for h in member_hexes]
        gid = self._run(self._chat.create_group(name, members))
        return gid.hex()

    def search_pseudo(self, pseudo: str) -> list:
        """Who answers to this name, whole or partial.

        The node's book of signed claims is the source; it already holds
        everyone this node has heard of, so a contact and a stranger are found
        the same way. ``wide`` asks the network too, for an exact name whose
        owner we have never met."""
        hits = {h["id"]: h for h in self._chat.state.find_by_pseudo(pseudo)}
        if self._contacts is not None:
            # People already in the books come first, found by the name their
            # owner gave them as well as by the one the node signs.
            try:
                saved = self._contacts.call("search", query=pseudo[:200], limit=20)
            except (contacts_link.Denied, contacts_link.Unavailable, app_api.AppAPIError):
                saved = {}
            for contact in saved.get("contacts", []):
                for node in contact.get("nodes", []):
                    hits[node["id"]] = {"id": node["id"], "match": -1, "contact": True,
                                        "pseudo": contact.get("name") or node.get("label") or ""}
        try:
            for r in self._run(self._chat.search_pseudo(pseudo, wide=True),
                               timeout=_SEARCH_TIMEOUT):
                nid = r.get("id")
                if isinstance(nid, str):
                    if nid not in hits or not hits[nid].get("contact"):
                        hits[nid] = {"id": nid, "pseudo": r.get("pseudo", ""),
                                     "match": r.get("match", 3)}
        except Exception:
            pass
        return sorted(hits.values(), key=lambda h: (h.get("match", 3),
                                                    len(h.get("pseudo", ""))))

    # -- the app API (declared in `API` above) -----------------------------

    def api_peer(self, node: str) -> dict:
        """What chat has on this identity. Read-only, and deliberately thin:
        enough for another page to say "Message Ada" instead of "Message
        6b0d54…", never the conversation itself."""
        state = self._chat.state.snapshot()
        entry = next((row for row in state["contacts"] if row["id"] == node), None)
        known = entry is not None
        if entry is None:
            entry = next((row for row in state["known"] if row["id"] == node), None)
        with self._lock:
            unread = int(self._unread.get(node, 0))
        return {"node": node,
                "contact": known,
                "seen": entry is not None,
                "pseudo": (entry or {}).get("label") or (entry or {}).get("pseudo", ""),
                "has_avatar": bool((entry or {}).get("has_avatar")),
                "unread": unread,
                "conversation": "/chat#c/" + node}

    def api_contact(self, node: str) -> dict:
        """Add someone to the address book. Adding a contact grants nothing, and
        names nothing: what a node is called is its own to say, in a signed
        claim. This only says that this node is one we care about."""
        try:
            return {"added": bool(self.add_contact(node))}
        except PermissionError as exc:
            raise app_api.AppAPIError(
                "chat was not given the %s permission" % (str(exc) or "contacts")) from None

    def snapshot(self, since: int, *, have=None, proto: int = 1) -> dict:
        """What a page reads, in the shape it asked for.

        The social half — who this node knows, what it is called — is the same
        answer on nearly every read, and it was re-sent every time beside the
        one message that arrived. Split into sections and handed to
        :mod:`src.console_feed`, which sends back only what moved. The messages
        are already read by sequence and travel beside them."""
        access = self.sync_contacts()
        state = self._chat.state.snapshot()
        now = time.time()
        with self._lock:
            msgs = [m for m in self._messages if m.get("seq", 0) > since]
            typing = {c: s for c, (s, exp) in self._typing.items() if exp > now}
            sections = {
                "peer": self._peer.raw.hex() if self._peer else None,
                "me": self.me,
                "pseudo": state["pseudo"],
                "bio": state.get("bio", ""),
                "has_avatar": state.get("has_avatar", False),
                "contacts": state["contacts"],
                "contacts_access": access,
                "known": state["known"],
                "groups": state["groups"],
                "unread": dict(self._unread),
                # Somebody typing is by definition what just changed, and it
                # expires on a clock rather than on an event — a section that is
                # different on every read costs more as a section than as itself.
                "typing": typing,
            }
            return console_feed.build(sections, have=have, proto=proto, extra={
                "version": self._version,
                "messages": msgs,
                "dropped": {c: v for c, v in self._dropped.items() if v > since},
            })


class ChatWebServer:
    """Standalone chat web UI: its own threaded HTTP server on its own port and
    bearer token, wrapping a :class:`ChatBridge`. The node console hosts the same
    bridge in-process instead (see :mod:`src.webconsole`)."""

    def __init__(self, chat_app, *, host: str = "127.0.0.1", port: int = 0,
                 token: str | None = None, peer: NodeID | None = None) -> None:
        self.host = host
        self.port = port
        self.token = token or secrets.token_urlsafe(18)
        self._token_bytes = self.token.encode("utf-8")
        self.bridge = ChatBridge(chat_app, peer=peer)
        self._server: HardenedServer | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle --------------------------------------------------------

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.bridge.start(loop or asyncio.get_event_loop())
        self._server = HardenedServer((self.host, self.port), _make_handler(self))
        self.port = self._server.server_address[1]
        # Poll the shutdown flag tightly (stdlib default is 0.5s) so stop()
        # returns near-instantly instead of blocking up to half a second.
        self._thread = threading.Thread(
            target=lambda: self._server.serve_forever(poll_interval=0.02),
            name="nmesh-chat-web", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.bridge.stop()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    # -- thin delegates the request handler drives ------------------------

    def send_text(self, peer_hex: str | None, text: str) -> None:
        self.bridge.send_text(peer_hex, text)

    def snapshot(self, since: int, *, have=None, proto: int = 1) -> dict:
        return self.bridge.snapshot(since, have=have, proto=proto)


def _make_handler(server: "ChatWebServer"):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = CONNECTION_TIMEOUT
        server_version = "nmesh-chat"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _send(self, code, ctype, body: bytes):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, "application/json; charset=utf-8",
                       json.dumps(obj).encode("utf-8"))

        def _authed(self) -> bool:
            auth = self.headers.get("Authorization", "")
            return (auth.startswith("Bearer ")
                    and hmac.compare_digest(auth[7:].encode("utf-8"), server._token_bytes))

        def _read_body(self) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                self.close_connection = True
                return None
            if length < 0 or length > _MAX_BODY:
                self.close_connection = True
                return None
            return self.rfile.read(length) if length else b""

        def do_GET(self):
            path = urlparse(self.path).path
            if path in _ASSETS:
                ctype, text = _ASSETS[path]
                self._send(200, ctype, text.encode("utf-8"))
                return
            if path == "/api/messages":
                if not self._authed():
                    self._json(401, {"error": "unauthorized"})
                    return
                query = parse_qs(urlparse(self.path).query)
                try:
                    since = int(query.get("since", ["0"])[0])
                except ValueError:
                    since = 0
                self._json(200, server.snapshot(
                    since, have=(query.get("have") or [""])[0],
                    proto=console_feed.clean_proto((query.get("proto") or [0])[0])))
                return
            self._json(404, {"error": "not found"})

        def do_HEAD(self):
            self.do_GET()

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_body()
            if body is None:
                self._json(413, {"error": "body too large"})
                return
            if path == "/api/send":
                if not self._authed():
                    self._json(401, {"error": "unauthorized"})
                    return
                try:
                    data = json.loads(body.decode("utf-8"))
                    text = data.get("text", "")
                    if not isinstance(text, str) or not text:
                        raise ValueError("text required")
                    server.send_text(data.get("peer"), text)
                    self._json(200, {"ok": True})
                except Exception as exc:
                    self._json(400, {"ok": False, "error": str(exc)[:200]})
                return
            self._json(404, {"error": "not found"})

    return Handler


# ---------------------------------------------------------------------------
# Embedded UI (self-contained, same-origin, strict CSP)
# ---------------------------------------------------------------------------

_HTML = """<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>NMesh Chat</title><link rel="stylesheet" href="/chat.css"></head><body>
<div id="login" class="center"><form id="login-form" class="card">
<h1>NMesh<span>chat</span></h1>
<input id="token" type="password" placeholder="Chat token" autofocus>
<button type="submit">Enter</button><div id="err" class="err"></div></form></div>
<div id="app" class="hidden">
<header><b>NMesh<span>chat</span></b><span id="peer" class="muted mono"></span></header>
<div id="log"></div>
<form id="send-form"><input id="peer-in" class="mono" placeholder="peer id (hex, optional if preset)">
<input id="msg" placeholder="type a message…" autocomplete="off"><button>Send</button></form>
</div><script src="/chat.js"></script></body></html>"""

_CSS = """
:root{--bg:#0e1116;--card:#171b22;--line:#242a33;--fg:#e6e9ef;--muted:#8b93a1;--accent:#4da3ff;--bad:#f85149}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.hidden{display:none!important}.mono{font-family:ui-monospace,Menlo,monospace}.muted{color:var(--muted)}
.err{color:var(--bad);min-height:1.2em;margin-top:8px}
.center{display:flex;min-height:100vh;align-items:center;justify-content:center}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;width:320px;text-align:center}
h1{margin:0 0 12px}h1 span,header span{color:var(--accent);margin-left:5px}
input,button{font:inherit}input{width:100%;background:#0e1116;border:1px solid var(--line);
color:var(--fg);border-radius:8px;padding:9px 11px;margin-top:8px}
button{background:var(--accent);color:#04122a;border:0;border-radius:8px;padding:9px 14px;font-weight:600;cursor:pointer}
#app{max-width:760px;margin:0 auto;height:100vh;display:flex;flex-direction:column;padding:12px}
header{display:flex;gap:10px;align-items:center;padding:8px 4px;border-bottom:1px solid var(--line)}
#log{flex:1;overflow-y:auto;padding:12px 4px;display:flex;flex-direction:column;gap:8px}
.bubble{max-width:75%;padding:8px 12px;border-radius:12px;background:var(--card);border:1px solid var(--line)}
.me{align-self:flex-end;background:#123;border-color:#245}
.who{font-size:11px;color:var(--muted);margin-bottom:2px}
#send-form{display:flex;gap:8px;padding-top:8px}#send-form #msg{flex:1;margin:0}
#peer-in{width:auto;flex:0 0 200px;margin:0}
"""

_JS = r"""
let TOKEN=null, cursor=0;
const $=(id)=>document.getElementById(id);
async function api(path, method="GET", body){
  const h={Authorization:"Bearer "+TOKEN}; if(body)h["Content-Type"]="application/json";
  const r=await fetch(path,{method,headers:h,body:body?JSON.stringify(body):undefined});
  if(r.status===401){logout();throw new Error("unauth");} return r;
}
function logout(){TOKEN=null;$("app").classList.add("hidden");$("login").classList.remove("hidden");}
$("login-form").addEventListener("submit",async(e)=>{
  e.preventDefault(); TOKEN=$("token").value; $("err").textContent="";
  try{ const r=await fetch("/api/messages?since=0",{headers:{Authorization:"Bearer "+TOKEN}});
    if(!r.ok){$("err").textContent="invalid token";return;}
    $("token").value=""; $("login").classList.add("hidden"); $("app").classList.remove("hidden");
    const s=await r.json(); if(s.peer)$("peer").textContent="peer "+s.peer.slice(0,12)+"…";
    render(s.messages); cursor=s.cursor; setInterval(poll,1000);
  }catch(_){$("err").textContent="error";}
});
async function poll(){ try{ const s=await(await api("/api/messages?since="+cursor)).json();
  render(s.messages); if(s.cursor)cursor=s.cursor; }catch(_){}}
function render(msgs){ const log=$("log");
  for(const m of msgs){ const d=document.createElement("div");
    d.className="bubble"+(m.src==="me"?" me":"");
    const who=m.src==="me"?"you":m.src.slice(0,12)+"…";
    let txt = m.type==="file" ? (m.name+" — "+m.size+" B") : m.text;
    d.innerHTML='<div class="who"></div><div class="body"></div>';
    d.querySelector(".who").textContent=who; d.querySelector(".body").textContent=txt;
    log.appendChild(d);
  } if(msgs.length)log.scrollTop=log.scrollHeight;
}
$("send-form").addEventListener("submit",async(e)=>{
  e.preventDefault(); const text=$("msg").value; if(!text)return;
  const peer=$("peer-in").value.trim()||undefined;
  try{ const r=await api("/api/send","POST",{text,peer});
    if(r.ok){$("msg").value="";} else {const j=await r.json();alert("send failed: "+(j.error||""));}
  }catch(_){}
});
"""

_ASSETS = {
    "/": ("text/html; charset=utf-8", _HTML),
    "/chat.css": ("text/css; charset=utf-8", _CSS),
    "/chat.js": ("application/javascript; charset=utf-8", _JS),
}

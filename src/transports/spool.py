"""
Spool transport — the mesh over a shared directory (a file medium, no sockets).

Each link is a directory holding two append-only spool files, one per direction.
A node writes packets into its outbound file and polls the peer's file for new
ones. Because it speaks the same ``BaseTransport`` / ``BaseServer`` interface as
TCP, the whole mesh — invite, handshake, routing, E2E — runs over it unchanged;
it is simply asynchronous and durable.

This is the substrate for store-and-forward: the directory can live on a
removable medium. When both endpoints are online on the same directory it
behaves like a (slow) live link; carrying a spool file offline to another
machine is the delay-tolerant case (see also ``spool.Bundle``).

Robustness (see AGENTS.md): each record is length-prefixed and CRC-checked, and
the reader resynchronises on corruption instead of derailing — the medium is
untrusted. Writes are fsync'd so packets survive power loss or a yanked key.
The names are untrusted too: whoever writes to the directory may put a link to
one of this machine's files where a spool file should be (``_open``).
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import stat
import struct
import threading
import zlib
from collections import OrderedDict, deque

from .contract import BaseTransport, BaseServer, option
from ..packet import Packet, SealedFrame, read_frame

_REC_MAGIC = b"NMSR"
_REC = struct.Struct("!4sII")   # magic(4) | length(4) | crc32(4)
_MAX_REC = 65_535
_POLL = 0.02                     # directory poll interval, seconds
_C2S = "c2s.spool"               # client → server
_S2C = "s2c.spool"               # server → client
# The medium is a shared directory — a removable device, a network share —
# so whoever can write there decides how many sessions appear. Both the live
# links and the memory of names ever seen are bounded, and a name that is not
# exactly what `connect` writes is not a session at all.
_MAX_SESSIONS = 32               # concurrent spool links one server accepts
_MAX_SEEN = 4096                 # session names remembered as already accepted
_SESSION_RE = re.compile(r"^sess-[0-9a-f]{16}\Z")
_MAX_READ = 256 * 1024           # taken from a spool file at once

# What some systems do not have costs nothing there.
_SAFELY = (getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
           | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
_BY_DIRECTORY = os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY")


class NotASpool(ConnectionError):
    """Something else sits where a session or a spool file should be."""


def _open(session_dir: str, name: str, flags: int) -> int:
    """Open a spool file of a session: a plain file, with no other name, in a
    directory that is one. FileNotFoundError if it is not there yet, and
    :class:`NotASpool` for a link, a pipe, a device or anything else.

    Only the part others write to is suspected. What leads to the spool
    directory is the operator's, links included."""
    try:
        if _BY_DIRECTORY:
            directory = os.open(session_dir, os.O_RDONLY | os.O_DIRECTORY | _SAFELY)
            try:
                fd = os.open(name, flags | _SAFELY, 0o600, dir_fd=directory)
            finally:
                os.close(directory)
        else:
            path = os.path.join(session_dir, name)
            if os.path.islink(session_dir) or os.path.islink(path):
                raise NotASpool("a link where a spool should be")
            fd = os.open(path, flags | _SAFELY, 0o600)
    except (FileNotFoundError, NotASpool):
        raise
    except OSError as exc:
        raise NotASpool(f"cannot use {name} as a spool: "
                        f"{exc.strerror or type(exc).__name__}") from exc
    found = os.fstat(fd)
    # A second name is a link that `O_NOFOLLOW` does not see.
    if not stat.S_ISREG(found.st_mode) or found.st_nlink > 1:
        os.close(fd)
        raise NotASpool(f"{name} is not a plain file")
    return fd


def _announced(session_dir: str) -> bool:
    """Has a client opened this session, with a file we would read?"""
    if not _SESSION_RE.match(os.path.basename(session_dir)):
        return False
    try:
        os.close(_open(session_dir, _C2S, os.O_RDONLY))
    except OSError:
        return False
    return True


def _parse_records(data: bytes) -> tuple[list[bytes], int]:
    """Extract complete, CRC-valid records from ``data``.

    Returns (payloads, consumed). ``consumed`` bytes may be discarded; anything
    after is an incomplete record (or a resync tail) to retry once more arrives.
    Corrupt or garbage bytes are skipped by scanning to the next record magic.
    """
    payloads: list[bytes] = []
    i = 0
    n = len(data)
    while True:
        if i + _REC.size > n:
            break  # header not fully present yet
        magic, length, crc = _REC.unpack_from(data, i)
        if magic != _REC_MAGIC or length > _MAX_REC:
            nxt = data.find(_REC_MAGIC, i + 1)
            if nxt == -1:
                i = max(i, n - (len(_REC_MAGIC) - 1))  # keep a possible split magic
                break
            i = nxt
            continue
        rec_end = i + _REC.size + length
        if rec_end > n:
            break  # body not fully written yet
        payload = data[i + _REC.size:rec_end]
        if (zlib.crc32(payload) & 0xFFFFFFFF) == crc:
            payloads.append(payload)
            i = rec_end
        else:
            nxt = data.find(_REC_MAGIC, i + 1)  # corrupt body — resync
            if nxt == -1:
                i = max(i, n - (len(_REC_MAGIC) - 1))
                break
            i = nxt
    return payloads, i


class SpoolTransport(BaseTransport):

    SCHEME = "spool"
    # The address is a path, and dialling it creates it: never on a peer's word.
    DIAL_FROM_GOSSIP = False

    OPTIONS = (
        option("priority", "int", -50,
               "How much this node prefers a spool directory over another medium, from "
               "-254 to 254. Weighed against measured latency; the balance "
               "between the two is set once for the node, under Reachability.",
               minimum=-254, maximum=254),
        option("poll_interval", "float", _POLL,
               "How often the directory is re-read. This medium has no way to "
               "be woken, so the interval is the whole latency of the link — "
               "and the whole cost when nothing is moving.",
               minimum=0.005, maximum=60.0, unit="s"),
    )
    SETTINGS: dict = {}

    def __init__(self) -> None:
        super().__init__()
        self._session: str | None = None    # its directory
        self._out_name = self._in_name = ""
        self._out_fd: int | None = None
        # One record at a time, in the order they were sent. Each write runs in
        # its own thread, and an answer overtaken by the message it unlocks is
        # a message the other end cannot open and drops.
        self._writing = asyncio.Lock()
        self._fd_lock = threading.Lock()    # the descriptor, across threads
        self._offset = 0
        self._decoded: deque[Packet | SealedFrame] = deque()
        self._closed = False

    # -- role binding -----------------------------------------------------

    def _bind_client(self, session_dir: str) -> None:
        self._session, self._out_name, self._in_name = session_dir, _C2S, _S2C

    def _bind_server(self, session_dir: str) -> None:
        self._session, self._out_name, self._in_name = session_dir, _S2C, _C2S

    async def connect(self, address: str) -> None:
        os.makedirs(address, exist_ok=True)
        session_dir = os.path.join(address, "sess-" + secrets.token_hex(8))
        os.mkdir(session_dir)
        self._bind_client(session_dir)
        self._ensure_out()  # create c2s so the server accepts this session

    async def listen(self, address: str) -> None:
        # Single-connection point-to-point: bind as server to the first session.
        os.makedirs(address, exist_ok=True)
        while not self._closed:
            for name in sorted(os.listdir(address)):
                sd = os.path.join(address, name)
                if _announced(sd):
                    self._bind_server(sd)
                    self._ensure_out()
                    return
            await asyncio.sleep(SpoolTransport.setting("poll_interval"))

    # -- io ---------------------------------------------------------------

    def _ensure_out(self) -> None:
        if self._out_fd is None and self._session is not None:
            self._out_fd = _open(self._session, self._out_name,
                                 os.O_WRONLY | os.O_CREAT | os.O_APPEND)

    async def send(self, packet: Packet) -> None:
        if self._closed or self._session is None:
            raise ConnectionError("spool transport not connected")
        self._ensure_out()
        # Off the loop thread. The medium is a removable device or a shared
        # directory by design, so a write and an fsync here can stall for
        # seconds — and every other task on the node stalls with them
        # (gotchas §2: slow I/O is bounded, off the loop, and not joined).
        async with self._writing:
            payload = packet.pack()         # in its turn: it may be numbered
            record = _REC.pack(_REC_MAGIC, len(payload),
                               zlib.crc32(payload) & 0xFFFFFFFF) + payload
            await asyncio.to_thread(self._write_record, record)

    def _write_record(self, record: bytes) -> None:
        with self._fd_lock:
            fd = self._out_fd
            if fd is None:
                raise ConnectionError("spool transport closed")
            # os.write may write fewer bytes than it was given; a short write
            # here would split a record and the reader would resync past it.
            view = memoryview(record)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)

    def _close_out(self) -> None:
        with self._fd_lock:
            fd, self._out_fd = self._out_fd, None
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _read_new(self) -> tuple[list[bytes], int]:
        """The records that have arrived, and the bytes they took. Bounded: a
        file is as long as whoever writes it likes. Parsed here, off the loop,
        since bytes made to look like records cost a checksum each."""
        if self._session is None:
            return [], 0
        try:
            fd = _open(self._session, self._in_name, os.O_RDONLY)
        except FileNotFoundError:
            return [], 0
        with open(fd, "rb") as file:
            file.seek(self._offset)
            return _parse_records(file.read(_MAX_READ))

    async def receive(self) -> Packet | SealedFrame:
        while True:
            if self._decoded:
                return self._decoded.popleft()
            if self._closed:
                raise ConnectionError("spool transport closed")
            payloads, consumed = await asyncio.to_thread(self._read_new)
            self._offset += consumed
            for raw in payloads:
                try:
                    self._decoded.append(read_frame(raw))
                except Exception:
                    pass  # medium noise — skip, keep the link alive
            if not self._decoded:
                await asyncio.sleep(SpoolTransport.setting("poll_interval"))

    async def close(self) -> None:
        self._closed = True
        # Never under a write in progress: the number would be handed to the
        # next file this process opens, and the rest of the record with it. A
        # slow medium is not waited for either, its thread closes behind it.
        if self._writing.locked():
            asyncio.get_running_loop().run_in_executor(None, self._close_out)
        else:
            self._close_out()


class SpoolServer(BaseServer):
    """Accepts multiple clients: each ``connect`` drops a new ``sess-*`` subdir
    into the link directory; the server binds one transport per session."""

    def __init__(self) -> None:
        super().__init__()
        self._dir: str | None = None
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._live: list[SpoolTransport] = []
        self._task: asyncio.Task | None = None
        self._closed = False

    async def listen(self, address: str) -> None:
        self._dir = address
        os.makedirs(address, exist_ok=True)
        self._task = asyncio.create_task(self._accept_loop())

    async def _accept_loop(self) -> None:
        while not self._closed:
            try:
                names = await asyncio.to_thread(os.listdir, self._dir)
            except (FileNotFoundError, OSError):
                names = []
            self._live = [t for t in self._live if not t._closed]
            for name in sorted(names):
                sd = os.path.join(self._dir, name)
                if name in self._seen or not await asyncio.to_thread(
                        _announced, sd):
                    continue
                if len(self._live) >= _MAX_SESSIONS:
                    break     # full — come back when a link has gone
                self._seen[name] = None
                while len(self._seen) > _MAX_SEEN:
                    self._seen.popitem(last=False)
                transport = SpoolTransport()
                transport._bind_server(sd)
                try:
                    transport._ensure_out()
                except OSError:
                    continue
                self._live.append(transport)
                if self.on_new_connection is not None:
                    try:
                        await self.on_new_connection(transport)
                    except Exception:
                        pass
            await asyncio.sleep(SpoolTransport.setting("poll_interval"))

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

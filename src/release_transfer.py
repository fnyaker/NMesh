"""
Releases between linked nodes: who has which, and fetching one from several.

The messages, their limits and the reasons are in
``Docs/Architecture/updates.md`` ("Between nodes"). This module knows nothing of
the node: it is handed ``send``, ``peers`` and a clock, and is told what arrived
through :meth:`MeshSource.on_message`. ``src`` there must be the **authenticated
other end of the link**, never an address read in a packet: answers go to it.

Everything runs on one event loop. Hashing, signatures and the disk are done in
threads, so a transfer never holds up the links.
"""
from __future__ import annotations

import asyncio
import collections
import functools
import hashlib
import hmac
import os
import random
import stat
import struct
import threading
import time
from collections import OrderedDict, deque
from typing import NamedTuple

from . import safe_file
from .release_package import (MAX_ENVELOPE, PackageError, Release, _VERSION,
                              accepted_signers, check_piece, newer, parse)

ANNOUNCE = "announce"
ENVELOPE_ASK = "envelope?"
SLICE_ASK = "slice?"
ANSWER = "answer"                # to either: its number says to which
KINDS = (ANNOUNCE, ENVELOPE_ASK, SLICE_ASK, ANSWER)

OK, BUSY, NOT_HELD = 0, 1, 2

ID_LEN = 16
NO_ARTIFACT = bytes(32)
SLICE_LEN = 32 * 1024            # what we ask for: two to a 64 KiB piece
MAX_SLICE = 48 * 1024            # what we serve at most
_MAX_WAIT_MS = 60_000            # a "busy" asking for longer is taken for this
_ANNOUNCE = struct.Struct("!B32s32s")
_SLICE_ASK = struct.Struct("!16s32sII")

# What is remembered of releases.
KEPT = 4                         # by keys accepted here
STRANGERS = 8                    # by keys nobody here accepted, for a person to see
PER_STRANGER = 2                 # so that one of them does not fill that shelf
MAX_HELD = 3                     # artifacts served: published, what runs, what came last
_MAX_SEEN = 256                  # envelopes fetched once, not to be again
_MAX_WANTED = 256                # envelopes on their way
_MAX_TELLERS = 8                 # nodes to ask for one of them
_MAX_NODES = 256                 # nodes anything is remembered about
_NEWS_WINDOW = 600.0
_NEWS_PER_NODE = 12              # new envelopes one node may have us fetch per window
AGAIN = (60.0, 900.0)            # an announcement may be lost: said again, twice
_GREET_AFTER = 1.0

# Serving.
NODE_RATE = 4 * 1024 * 1024      # bytes a second for one node, as many at once
TOTAL_RATE = 8 * 1024 * 1024
_NODE_ANSWERS = 32               # answers on their way to one node, and in all
_TOTAL_ANSWERS = 256
_SEND_WAIT = 60.0

# Downloading.
MAX_SOURCES = 8
MAX_WINDOW = 16                  # slices asked of one source at once
_BUFFER = 8 * 1024 * 1024        # of pieces not complete yet
_FIRST_WAIT = 3.0                # for an answer, before one was ever timed
_MIN_WAIT, _LAST_WAIT = 0.25, 60.0
_REST = 0.5                      # after a link took nothing more
_REORDER = 3                     # later answers that make an earlier one late
_COPIES = 3                      # sources asked for one slice at once
_SOLO_WAIT = 2.0                 # for one source to give a whole piece again
STALL = 300.0                    # without one good piece, the download fails
NO_SOURCE = 60.0                 # with nobody to ask, too
_TICK = 0.05


class MessageError(ValueError):
    """Not a message of this protocol."""


class TransferError(Exception):
    """The artifact could not be had. The text says why."""


# -- the messages -------------------------------------------------------------

class Announce(NamedTuple):
    version: str
    envelope: bytes              # sha256
    artifact: bytes | None       # sha256 of the one the sender holds


def pack_announce(version: str, envelope: bytes, artifact: bytes | None) -> bytes:
    return (_ANNOUNCE.pack(artifact is not None, envelope, artifact or NO_ARTIFACT)
            + version.encode("ascii"))


def parse_announce(payload: bytes) -> Announce:
    if not _ANNOUNCE.size < len(payload) <= _ANNOUNCE.size + 64:
        raise MessageError("bad announcement")
    holds, envelope, artifact = _ANNOUNCE.unpack_from(payload)
    try:
        version = payload[_ANNOUNCE.size:].decode("ascii")
    except UnicodeDecodeError:
        raise MessageError("bad version") from None
    if holds > 1 or bool(holds) != (artifact != NO_ARTIFACT):
        raise MessageError("bad announcement")
    if not _VERSION.fullmatch(version):
        raise MessageError("bad version")
    return Announce(version, envelope, artifact if holds else None)


def parse_envelope_ask(payload: bytes) -> tuple[bytes, bytes]:
    """``(request number, sha256 of the envelope)``"""
    if len(payload) != ID_LEN + 32:
        raise MessageError("bad request")
    return payload[:ID_LEN], payload[ID_LEN:]


def parse_slice_ask(payload: bytes) -> tuple[bytes, bytes, int, int]:
    """``(request number, sha256 of the artifact, offset, length)``"""
    if len(payload) != _SLICE_ASK.size:
        raise MessageError("bad request")
    number, sha, offset, length = _SLICE_ASK.unpack(payload)
    if not 0 < length <= MAX_SLICE:
        raise MessageError("bad length")
    return number, sha, offset, length


def parse_answer(payload: bytes) -> tuple[bytes, int, object]:
    """``(request number, status, data)``; with BUSY, data is milliseconds."""
    if not ID_LEN < len(payload) <= ID_LEN + 1 + MAX_ENVELOPE:
        raise MessageError("bad answer")
    number, status, data = payload[:ID_LEN], payload[ID_LEN], payload[ID_LEN + 1:]
    if status == OK and data or status == NOT_HELD and not data:
        return number, status, data
    if status == BUSY and len(data) == 4:
        return number, status, min(int.from_bytes(data, "big"), _MAX_WAIT_MS)
    raise MessageError("bad answer")


# -- small parts --------------------------------------------------------------

class _File:
    """One open file, read and written by offset from any thread."""

    def __init__(self, path: str, write: bool = False) -> None:
        flags = (os.O_RDWR | os.O_CREAT if write else os.O_RDONLY)
        for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY", "O_CLOEXEC"):
            flags |= getattr(os, name, 0)
        self._handle = os.fdopen(os.open(path, flags, 0o600),
                                 "r+b" if write else "rb", buffering=0)
        self._lock = threading.Lock()
        if not stat.S_ISREG(self.stat().st_mode):
            self.close()
            raise OSError(f"{path} is not a regular file")

    def stat(self):
        return os.fstat(self._handle.fileno())

    def mark(self) -> tuple:
        found = self.stat()
        return found.st_size, found.st_mtime_ns

    def read(self, offset: int, length: int) -> bytes:
        with self._lock:
            self._handle.seek(offset)
            data = bytearray()
            while len(data) < length:
                more = self._handle.read(length - len(data))
                if not more:
                    break
                data += more
            return bytes(data)

    def write(self, offset: int, data: bytes) -> None:
        with self._lock:
            self._handle.seek(offset)
            safe_file.write_all(self._handle.fileno(), data)

    def resize(self, size: int) -> None:
        with self._lock:
            self._handle.truncate(size)

    def sync(self) -> None:
        os.fsync(self._handle.fileno())

    def is_the(self, size: int, sha256: str) -> bool:
        """Is this the file of that size and digest? Reads all of it."""
        if self.stat().st_size != size:
            return False
        digest = hashlib.sha256()
        for offset in range(0, size, 1 << 20):
            digest.update(self.read(offset, 1 << 20))
        return hmac.compare_digest(digest.hexdigest(), sha256)

    def close(self) -> None:
        with self._lock:
            self._handle.close()


class _Budget:
    """Bytes a second, and as many saved up at most."""

    def __init__(self, rate: int, now: float) -> None:
        self.rate, self.left, self.at = rate, float(rate), now

    def wait(self, size: int, now: float) -> float:
        """Seconds until ``size`` bytes may leave; 0 when they may now."""
        self.left = min(self.rate, self.left + (now - self.at) * self.rate)
        self.at = now
        return max(0.0, (size - self.left) / self.rate)


class _Known(NamedTuple):
    envelope: bytes
    digest: bytes
    release: Release


class _Held(NamedTuple):
    file: _File
    mark: tuple                  # size and time, as when it was checked
    release_id: str


def _bounded(table: OrderedDict, key, make, limit: int):
    if key not in table:
        while len(table) >= limit:
            table.popitem(last=False)
        table[key] = make()
    table.move_to_end(key)
    return table[key]


# -- the source ---------------------------------------------------------------

class MeshSource:
    """Releases from and for the linked nodes.

    ``send(node_id, kind, payload)`` is a coroutine that may fail or lose.
    ``peers()`` is the linked nodes that speak this. ``keys()`` is ``{public
    key: name}``, whose signature counts here, asked each time. ``verify`` is
    :func:`release_package.parse`'s. ``shows(node_id)`` says whether that node
    may learn what is here; one that may not is told nothing and served nothing. ``report(node_id, why)`` hears of a node
    that sent what cannot be an accident."""

    name, every = "mesh", 0.0           # for `update_service.py`: looking is free

    def __init__(self, send, peers, keys, verify, *, clock=time.monotonic,
                 report=None, shows=lambda node_id: True) -> None:
        self._raw_send, self._peers, self._keys = send, peers, keys
        self._verify, self.clock = verify, clock
        self.report, self._shows = report or (lambda node_id, why: None), shows
        self._book: list[_Known] = []                 # newest first, accepted first
        self._held: OrderedDict[bytes, _Held] = OrderedDict()
        self._holders: OrderedDict[bytes, deque] = OrderedDict()
        self._seen: OrderedDict[bytes, frozenset] = OrderedDict()
        self._wanted: dict[bytes, list] = {}          # envelope digest -> who has it
        self._news: OrderedDict[bytes, deque] = OrderedDict()
        self._greeting: set[bytes] = set()
        self._waiting: dict[bytes, tuple] = {}        # number -> node, callback
        self._budgets: OrderedDict[bytes, _Budget] = OrderedDict()
        self._total = _Budget(TOTAL_RATE, clock())
        self._answering: dict[bytes, int] = {}
        self._tasks: set[asyncio.Task] = set()
        self._download: _Download | None = None
        self.stopped = False

    def start(self) -> None:
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for held in self._held.values():
            held.file.close()
        self._held.clear()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def send(self, node: bytes, kind: str, payload: bytes) -> bool:
        try:
            await asyncio.wait_for(self._raw_send(node, kind, payload), _SEND_WAIT)
            return True
        except Exception:
            return False                              # as good as lost

    def linked(self) -> list[bytes]:
        return list(self._peers())

    # what arrives

    def on_message(self, src: bytes, kind: str, payload: bytes) -> bool:
        """Never blocks, never raises. False: not a message of this protocol."""
        if self.stopped or src not in self._peers():
            return True
        try:
            if kind == ANNOUNCE:
                self._on_announce(src, parse_announce(payload))
            elif kind == ENVELOPE_ASK:
                number, digest = parse_envelope_ask(payload)
                self._on_envelope_ask(src, number, digest)
            elif kind == SLICE_ASK:
                self._on_slice_ask(src, *parse_slice_ask(payload))
            elif kind == ANSWER:
                number, status, data = parse_answer(payload)
                node, callback = self._waiting.get(number, (None, None))
                # From the node that was asked, or it is somebody else talking.
                if node == src:
                    del self._waiting[number]
                    callback(status, data)
            else:
                return False
        except MessageError:
            return False
        return True

    def expect(self, node: bytes, callback) -> bytes:
        number = os.urandom(ID_LEN)
        self._waiting[number] = (node, callback)
        return number

    def forget(self, number: bytes) -> None:
        self._waiting.pop(number, None)

    # serving

    def _answer(self, src: bytes, number: bytes, size: int, read) -> None:
        """Send ``read()``, run in a thread, or say why not."""
        mine = self._answering.get(src, 0)
        total = sum(self._answering.values())
        if mine >= 2 * _NODE_ANSWERS or total >= 2 * _TOTAL_ANSWERS:
            return                                    # refusals have a cost too
        now, wait = self.clock(), 0.0
        if read is not None:
            budget = _bounded(self._budgets, src, lambda: _Budget(NODE_RATE, now),
                              _MAX_NODES)
            wait = max(budget.wait(size, now), self._total.wait(size, now))
            if mine >= _NODE_ANSWERS or total >= _TOTAL_ANSWERS:
                wait = max(wait, 0.25)
            if not wait:
                budget.left -= size
                self._total.left -= size

        async def reply():
            try:
                data = None
                if read is not None and not wait:
                    data = await asyncio.to_thread(read)
                if data:
                    body = bytes([OK]) + data
                elif wait:
                    body = bytes([BUSY]) + int(wait * 1000 + 1).to_bytes(4, "big")
                else:
                    body = bytes([NOT_HELD])
                await self.send(src, ANSWER, number + body)
            finally:
                self._answering[src] -= 1
                if not self._answering[src]:
                    del self._answering[src]

        # Counted here: a task cancelled before it starts never runs `finally`,
        # and then the whole source is stopping.
        self._answering[src] = mine + 1
        self._spawn(reply())

    def _on_envelope_ask(self, src: bytes, number: bytes, digest: bytes) -> None:
        known = next((k for k in self._book if k.digest == digest
                      and self._shows(src)), None)
        self._answer(src, number, len(known.envelope) if known else 0,
                     known and (lambda: known.envelope))

    def _on_slice_ask(self, src: bytes, number: bytes, sha: bytes, offset: int,
                      length: int) -> None:
        held = self._held.get(sha) if self._shows(src) else None
        if held is not None and offset + length > held.mark[0]:
            raise MessageError("past the end")

        def read():
            try:
                # Changed since it was checked: no longer what was verified.
                if held.file.mark() == held.mark:
                    return held.file.read(offset, length)
            except (OSError, ValueError):
                pass
            return None

        self._answer(src, number, length, read if held else None)

    def let_go(self, release_id: str) -> None:
        """Serve this release no more. Who took it has it."""
        for sha, held in list(self._held.items()):
            if held.release_id == release_id:
                del self._held[sha]
                held.file.close()
        self._book = [known for known in self._book if known.release.id != release_id]

    async def hold(self, envelope: bytes, artifact_path) -> str | None:
        """Serve and announce this release, and return its id. Raises PackageError unless the
        envelope is signed and the file is one of its artifacts."""
        release = await asyncio.to_thread(parse, bytes(envelope), self._verify)
        if not release.signers:
            raise PackageError("nobody signed this release")

        def check():
            file = _File(os.fspath(artifact_path))
            try:
                mark = file.mark()
                for info in release.artifacts:
                    if file.is_the(info.size, info.sha256) and file.mark() == mark:
                        return bytes.fromhex(info.sha256), _Held(file, mark, release.id)
                raise PackageError("this file is no artifact of this release")
            except BaseException:
                file.close()
                raise

        try:
            sha, held = await asyncio.to_thread(check)
        except OSError as exc:
            raise PackageError(f"the artifact cannot be read ({exc})") from None
        if self.stopped:
            return held.file.close()
        old = self._held.pop(sha, None)
        self._held[sha] = held
        gone = [old] if old else []
        while len(self._held) > MAX_HELD:
            gone.append(self._held.popitem(last=False)[1])
        for each in gone:
            each.file.close()
        self._offer(bytes(envelope), release)
        known = next(k for k in self._book if k.release.id == release.id)
        self._spawn(self._pass_on(known))
        return release.id

    # what releases there are

    def _accepted(self, release: Release) -> int:
        return len(accepted_signers(release, self._keys()))

    def _offer(self, envelope: bytes, release: Release) -> bool:
        """Put a verified envelope in the book. Was it worth keeping?"""
        known = _Known(envelope, hashlib.sha256(envelope).digest(), release)
        for index, other in enumerate(self._book):
            if other.release.id == release.id:
                # The same release: the envelope more of ours signed is the one.
                if self._accepted(release) <= self._accepted(other.release):
                    return False
                del self._book[index]
                break
        pinned = {held.release_id for held in self._held.values()}
        self._book.append(known)
        self._book.sort(key=functools.cmp_to_key(
            lambda a, b: newer(b.release.version, a.release.version)
            - newer(a.release.version, b.release.version)
            or self._accepted(b.release) - self._accepted(a.release)))
        # Two shelves: what strangers sign never pushes an accepted one out.
        room = {True: KEPT, False: STRANGERS}
        kept, stranger = [], collections.Counter()
        for each in self._book:
            shelf = self._accepted(each.release) > 0
            signers = each.release.signers
            if each.release.id in pinned:
                kept.append(each)
            elif not shelf and any(stranger[key] >= PER_STRANGER for key in signers):
                continue
            elif room[shelf]:
                if not shelf:
                    stranger.update(signers)
                room[shelf] -= 1
                kept.append(each)
        self._book = kept
        return known in kept

    def _worth(self, version: str) -> bool:
        """Could a release of this version, as announced, still be kept?"""
        for accepted, room in ((True, KEPT), (False, STRANGERS)):
            shelf = [k.release.version for k in self._book
                     if (self._accepted(k.release) > 0) is accepted]
            if len(shelf) < room or not newer(shelf[-1], version):
                return True
        return False

    async def latest(self) -> list[bytes]:
        """Every envelope known, what an accepted key signed first, then the
        newest. The caller checks who signed."""
        for _ in range(100):                          # one may be on its way
            if not self._wanted or self.stopped:
                break
            await asyncio.sleep(0.05)
        ranked = sorted(self._book, key=lambda k: not self._accepted(k.release))
        return [known.envelope for known in ranked]

    def _on_announce(self, src: bytes, said: Announce) -> None:
        if said.artifact:
            holds = _bounded(self._holders, src, lambda: deque(maxlen=4), _MAX_NODES)
            if said.artifact not in holds:
                holds.append(said.artifact)
            if self._download is not None:
                self._download.now_holds(src, said.artifact)
        if (any(k.digest == said.envelope for k in self._book)
                or self._seen.get(said.envelope) == frozenset(self._keys())
                or not self._worth(said.version)):
            return
        tellers = self._wanted.get(said.envelope)
        if tellers is not None:
            if src not in tellers and len(tellers) < _MAX_TELLERS:
                tellers.append(src)
            return
        now = self.clock()
        news = _bounded(self._news, src, lambda: deque(maxlen=_NEWS_PER_NODE), _MAX_NODES)
        if (len(news) == _NEWS_PER_NODE and now - news[0] < _NEWS_WINDOW
                or len(self._wanted) >= _MAX_WANTED):
            return
        news.append(now)
        self._wanted[said.envelope] = [src]
        self._spawn(self._fetch(said.envelope))

    async def _fetch(self, digest: bytes) -> None:
        """One envelope, from whoever announced it, read once and passed on once."""
        tellers = self._wanted[digest]
        try:
            for attempt in range(8):
                here = [node for node in tellers if node in self._peers()]
                if not here:
                    return
                node = here[attempt % len(here)]
                status, data = await self._ask_envelope(node, digest, 2.0 + 2 * attempt)
                if status == BUSY:
                    await asyncio.sleep(data / 1000 * random.uniform(1, 1.25))
                elif status == NOT_HELD:
                    tellers.remove(node)
                elif status == OK and hashlib.sha256(data).digest() != digest:
                    tellers.remove(node)
                    self.report(node, "an envelope that was not the one asked for")
                elif status == OK:
                    break
            else:
                return
            keys = frozenset(self._keys())
            try:
                release = await asyncio.to_thread(parse, data, self._verify)
            except PackageError:
                release = None
                self.report(node, "announced an envelope that is not valid")
            # Not for ever: with other keys, it may be one to keep.
            self._seen.pop(digest, None)
            _bounded(self._seen, digest, lambda: keys, _MAX_SEEN)
            if release is None or not release.signers or not self._offer(data, release):
                return
            if self._accepted(release):         # a stranger's goes no further
                known = next(k for k in self._book if k.digest == digest)
                self._spawn(self._pass_on(known, tellers))
        finally:
            del self._wanted[digest]

    async def _ask_envelope(self, node: bytes, digest: bytes, wait: float) -> tuple:
        answer = asyncio.get_running_loop().create_future()

        def heard(status, data):
            if not answer.done():
                answer.set_result((status, data))

        number = self.expect(node, heard)
        try:
            await self.send(node, ENVELOPE_ASK, number + digest)
            return await asyncio.wait_for(answer, wait)
        except asyncio.TimeoutError:
            return None, None
        finally:
            self.forget(number)

    # what others are told

    async def _pass_on(self, known: _Known, but=()) -> None:
        """Said when it is new here, twice more in case it was lost, and then no
        more: a node that comes later is told when its link comes up."""
        await self._tell([node for node in self.linked() if node not in but], [known])
        for wait in AGAIN:
            await asyncio.sleep(wait * random.uniform(0.8, 1.2))
            if known not in self._book:
                return
            await self._tell(self.linked(), [known])

    def _ours(self) -> list:
        """What we pass on: what we hold, and what a key accepted here signed."""
        held = {each.release_id for each in self._held.values()}
        return [k for k in self._book
                if k.release.id in held or self._accepted(k.release)]

    async def _tell(self, nodes: list, known: list) -> None:
        nodes, said = [node for node in nodes if self._shows(node)], []
        for each in known:
            sha = next((sha for sha, held in self._held.items()
                        if held.release_id == each.release.id), None)
            said.append(pack_announce(each.release.version, each.digest, sha))
        await asyncio.gather(*(self.send(node, ANNOUNCE, payload)
                               for node in nodes for payload in said))

    def on_link(self, node: bytes) -> None:
        """A link to this node is up and it speaks this: tell it what there is."""
        if self.stopped or node in self._greeting or len(self._greeting) >= _MAX_NODES:
            return
        self._greeting.add(node)

        async def greet():
            try:
                await asyncio.sleep(_GREET_AFTER)     # a burst of links is one
                await self._tell([node], self._ours())
            finally:
                self._greeting.discard(node)

        self._spawn(greet())

    # downloading

    def holds(self, node: bytes, sha: bytes) -> bool:
        return sha in self._holders.get(node, ())

    async def artifact(self, release: Release, info, dest_path, progress) -> None:
        """Fetch one artifact of ``release`` into ``dest_path``, checked.

        ``progress(done, total)`` counts verified bytes. What was fetched stays
        in ``<dest_path>.part`` when this fails, and the next call goes on from
        it. Raises :class:`TransferError`."""
        if info not in release.artifacts:
            raise TransferError("this artifact is not of this release")
        if self._download is not None:
            raise TransferError("another download is under way")
        self._download = _Download(self, info, os.fspath(dest_path), progress)
        try:
            await self._download.run()
        except (OSError, ValueError) as exc:
            raise TransferError(f"the package could not be written ({exc})") from None
        finally:
            self._download = None


# -- one download -------------------------------------------------------------

class _Ask:
    """One slice asked of one source."""
    __slots__ = ("number", "source", "piece", "slot", "at", "order", "late")

    def __init__(self, number, source, piece, slot, at) -> None:
        self.number, self.source, self.piece, self.slot = number, source, piece, slot
        self.at, self.late = at, False
        source.asked += 1
        self.order = source.asked


class _Source:
    """How one node has been answering, and how much to ask of it at once."""

    def __init__(self, node: bytes) -> None:
        self.node = node
        self.window = 2.0
        self.asked = 0
        self.rtt = self.spread = self.best = None
        self.fails = 0                                # waits run out in a row
        self.busy = 0                                 # "busy" said in a row
        self.not_before = 0.0
        self.shrunk = 0.0
        self.missing = False                          # says it does not hold it
        self.asks: dict[bytes, _Ask] = {}

    def patience(self) -> float:
        wait = _FIRST_WAIT if self.rtt is None else self.rtt + 4 * self.spread
        return min(_LAST_WAIT, max(_MIN_WAIT, wait) * 2 ** min(self.fails, 8))

    def free(self, now: float) -> bool:
        busy = sum(not ask.late for ask in self.asks.values())
        return now >= self.not_before and busy < int(self.window)

    def answered(self, took: float) -> None:
        self.fails = self.busy = 0
        if self.rtt is None:
            self.rtt, self.spread, self.best = took, took / 2, took
        else:
            self.spread += (abs(took - self.rtt) - self.spread) / 4
            self.rtt += (took - self.rtt) / 8
            self.best = min(self.best, took)
        # More at once until answers start to queue: a transfer that fills the
        # link's buffers delays everything else on it.
        if took < 2 * self.best + 0.05:
            self.window = min(MAX_WINDOW, self.window + 1)
        else:
            self.window = max(1.0, self.window - 0.5)

    def shrink(self, now: float, by: float) -> None:
        if now - self.shrunk >= (self.rtt or 0):      # one event, one step
            self.shrunk = now
            self.window = max(1.0, self.window * by)


class _Piece:
    def __init__(self, index: int, size: int) -> None:
        self.index, self.size = index, size
        self.single = False                           # all of it from one source
        self.suspects: list | None = None             # [(node, bytes)] of a bad one
        self.tried: set[bytes] = set()
        self.rounds = 0
        self.clear()

    def clear(self) -> None:
        count = -(-self.size // SLICE_LEN)
        self.data: list = [None] * count
        self.by: list = [None] * count
        self.asks: list[dict] = [{} for _ in range(count)]
        self.solo: bytes | None = None
        self.solo_until = 0.0
        self.checking = False

    def length(self, slot: int) -> int:
        return min(SLICE_LEN, self.size - slot * SLICE_LEN)


class _Download:
    def __init__(self, mesh: MeshSource, info, dest: str, progress) -> None:
        self.mesh, self.info, self.dest = mesh, info, dest
        self.sha = bytes.fromhex(info.sha256)
        self.progress = progress or (lambda done, total: None)
        self.sources: dict[bytes, _Source] = {}
        self.liars: set[bytes] = set()
        self.todo: deque[_Piece] = deque()
        self.open: list[_Piece] = []
        self.left = info.size
        self.error: Exception | None = None
        self.moved = asyncio.Event()
        self.tasks: set[asyncio.Task] = set()
        self.last_good = 0.0
        self.file: _File | None = None

    # the whole of it

    async def run(self) -> None:
        part = self.dest + ".part"
        opening = asyncio.ensure_future(asyncio.to_thread(self._resume, part))
        self._keep(opening)
        try:
            for index in await opening:
                size = min(self.info.piece, self.info.size - index * self.info.piece)
                self.todo.append(_Piece(index, size))
            self.left = sum(piece.size for piece in self.todo)
            self.progress(self.info.size - self.left, self.info.size)
            await self._fetch()
            if not await asyncio.to_thread(self._finish, part):
                raise TransferError("the pieces are the signed ones and the whole is not")
        finally:
            for source in self.sources.values():
                self._drop_asks(source)
            for task in self.tasks:
                task.cancel()
            # A thread writing cannot be cancelled; `_File` waits for it.
            if self.file is not None:
                self.file.close()

    def _resume(self, part: str) -> list[int]:
        """Open the file and say which pieces it lacks, each one checked."""
        self.file = _File(part, write=True)
        self.file.resize(self.info.size)
        missing = []
        for index in range(len(self.info.pieces)):
            data = self.file.read(index * self.info.piece, self.info.piece)
            try:
                check_piece(self.info, index, data)
            except PackageError:
                missing.append(index)
        return missing

    def _finish(self, part: str) -> bool:
        self.file.sync()
        if not self.file.is_the(self.info.size, self.info.sha256):
            os.unlink(part)
            return False
        os.replace(part, self.dest)
        safe_file.sync_directory(os.path.dirname(self.dest))
        return True

    async def _fetch(self) -> None:
        clock = self.mesh.clock
        self.last_good = had_source = clock()
        while self.left:
            now = clock()
            if self.error is not None:
                raise self.error
            if self.mesh.stopped:
                raise TransferError("stopped")
            usable = self._usable()
            if usable:
                had_source = now
            elif now - had_source > NO_SOURCE:
                raise TransferError("no linked node has this package")
            if now - self.last_good > STALL:
                raise TransferError("the nodes that have this package stopped sending it")
            self._expire(now)
            self._ask_more(usable, now)
            self.moved.clear()
            try:
                await asyncio.wait_for(self.moved.wait(), _TICK)
            except asyncio.TimeoutError:
                pass

    def _keep(self, task: asyncio.Task) -> None:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # who is asked

    def now_holds(self, node: bytes, sha: bytes) -> None:
        if sha == self.sha and node in self.sources:
            self.sources[node].missing = False

    def _usable(self) -> list[_Source]:
        linked = self.mesh.linked()
        for node in [n for n in self.sources if n not in linked]:
            self._drop_asks(self.sources.pop(node))
        # Those who said they hold it first; the others may, having said it to
        # somebody who restarted since, and one question settles it.
        nodes = [n for n in linked if n not in self.liars]
        nodes.sort(key=lambda n: not self.mesh.holds(n, self.sha))
        usable: list[_Source] = []
        for node in nodes:
            source = self.sources.get(node)
            if source is None:
                source = self.sources[node] = _Source(node)
            if not source.missing:
                usable.append(source)
        # The answering ones first, the quickest of them before the others. One
        # that is only ever busy does not keep its place from the next.
        usable.sort(key=lambda s: (s.fails, s.busy > 2 and s.busy, not self.mesh.holds(s.node, self.sha),
                                   s.rtt or 0))
        return usable[:MAX_SOURCES]

    def _ask_more(self, usable: list[_Source], now: float) -> None:
        for piece in self.open:
            # A source that was to give a whole piece has its time, then the
            # next one is tried, with more of it each time all have been.
            if (piece.solo is not None and not piece.checking
                    and (now > piece.solo_until or not any(
                        s.node == piece.solo and s.fails < 2 for s in usable))):
                piece.tried.add(piece.solo)
                self._clear(piece)
            if piece.single and piece.solo is None and usable and all(
                    source.node in piece.tried for source in usable):
                piece.tried.clear()
                piece.rounds += 1
        healthy = [source.node for source in usable if not source.fails]
        asking = True
        while asking:                                 # one each, in turn
            asking = False
            for source in usable:
                if source.free(now):
                    chosen = self._choose(source, now, healthy)
                    if chosen is not None:
                        self._ask(source, *chosen, now)
                        asking = True

    def _choose(self, source: _Source, now: float, healthy: list):
        """A slice for this source, or None.

        One that stopped answering while others do is only given what somebody
        else was asked too, so that it holds nothing up."""
        spare = bool(healthy) and source.fails > 0
        for piece in self.open:
            if piece.checking or not self._may(source, piece, spare, healthy):
                continue
            for slot, data in enumerate(piece.data):
                if data is None and all(ask.late for ask in piece.asks[slot].values()):
                    return piece, slot
        if (not spare and self.todo
                and (len(self.open) + 1) * self.info.piece <= _BUFFER):
            piece = self.todo.popleft()
            self.open.append(piece)
            return piece, 0
        # Nothing left to ask for: ask again for what is slow to come.
        patience = max(_MIN_WAIT, 2 * (source.rtt or 0))
        for piece in self.open:
            if piece.checking or piece.single:
                continue
            for slot, data in enumerate(piece.data):
                asks = piece.asks[slot]
                if (data is None and 0 < len(asks) < _COPIES and source.node not in asks
                        and now - min(ask.at for ask in asks.values()) > patience):
                    return piece, slot
        return None

    def _may(self, source: _Source, piece: _Piece, spare: bool, healthy: list) -> bool:
        if not piece.single:
            return not spare
        if piece.solo is None:
            return source.node not in piece.tried and (
                not spare or piece.tried.issuperset(healthy))
        return piece.solo == source.node

    # asking and hearing

    def _ask(self, source: _Source, piece: _Piece, slot: int, now: float) -> None:
        if piece.single and piece.solo is None:
            piece.solo = source.node
            piece.solo_until = now + _SOLO_WAIT * 2 ** min(piece.rounds, 6)
        number = self.mesh.expect(
            source.node, lambda status, data: self._heard(ask, status, data))
        again = piece.asks[slot].get(source.node)
        if again is not None:
            self._forget(again)
        ask = _Ask(number, source, piece, slot, now)
        source.asks[number] = piece.asks[slot][source.node] = ask
        request = _SLICE_ASK.pack(number, self.sha,
                                  piece.index * self.info.piece + slot * SLICE_LEN,
                                  piece.length(slot))

        async def send():
            if not await self.mesh.send(source.node, SLICE_ASK, request):
                # Not even sent, the link being full: no use waiting for it.
                self._forget(ask)
                source.not_before = self.mesh.clock() + _REST
                source.shrink(self.mesh.clock(), 0.5)

        self._keep(asyncio.ensure_future(send()))

    def _forget(self, ask: _Ask) -> None:
        self.mesh.forget(ask.number)
        ask.source.asks.pop(ask.number, None)
        if ask.piece.asks[ask.slot].get(ask.source.node) is ask:
            del ask.piece.asks[ask.slot][ask.source.node]

    def _drop_asks(self, source: _Source) -> None:
        for ask in list(source.asks.values()):
            self._forget(ask)

    def _clear(self, piece: _Piece) -> None:
        for slot in piece.asks:
            for ask in list(slot.values()):
                self._forget(ask)
        piece.clear()

    def _expire(self, now: float) -> None:
        for source in self.sources.values():
            wait = source.patience()
            late = [ask for ask in source.asks.values() if now - ask.at >= wait]
            for ask in late:
                self._forget(ask)
            if late:
                source.fails += 1
                source.shrink(now, 0.5)

    def _heard(self, ask: _Ask, status: int, data) -> None:
        source, piece, now = ask.source, ask.piece, self.mesh.clock()
        self._forget(ask)
        self.moved.set()
        if status == BUSY:
            source.busy += 1
            source.not_before = now + data / 1000 * random.uniform(1, 1.25)
            source.shrink(now, 0.5)
            return
        if status == NOT_HELD:
            source.missing = True
            return self._drop_asks(source)
        # Exactly what was asked for: one that answers a byte at a time would
        # answer in time, for months.
        if len(data) != piece.length(ask.slot):
            return self._liar(source.node, "a slice of another length")
        source.answered(now - ask.at)
        for other in source.asks.values():
            if not other.late and other.order + _REORDER < ask.order:
                other.late = True                     # free to be asked again
                source.shrink(now, 0.8)
        if piece.data[ask.slot] is None and not piece.checking:
            piece.data[ask.slot] = data
            piece.by[ask.slot] = source.node
            if None not in piece.data:
                piece.checking = True
                self._keep(asyncio.ensure_future(self._check(piece)))

    # what a piece turned out to be

    async def _check(self, piece: _Piece) -> None:
        data = b"".join(piece.data)

        def store() -> bool:
            try:
                check_piece(self.info, piece.index, data)
            except PackageError:
                return False
            self.file.write(piece.index * self.info.piece, data)
            return True

        try:
            good = await asyncio.to_thread(store)
        except (OSError, ValueError) as exc:
            self.error = exc
            return self.moved.set()
        givers = set(piece.by)
        if good:
            self.last_good = self.mesh.clock()
            self.open.remove(piece)
            for slot, (node, was) in enumerate(piece.suspects or ()):
                if was != piece.data[slot]:
                    self._liar(node, "a slice that was not in the package")
            self._clear(piece)
            self.left -= piece.size
            try:
                self.progress(self.info.size - self.left, self.info.size)
            except Exception as exc:
                self.error = exc
        elif len(givers) == 1:
            self._clear(piece)
            self._liar(givers.pop(), "a piece that was not in the package")
        else:
            # One of several lied. The whole piece from one source says who.
            piece.suspects = list(zip(piece.by, piece.data))
            piece.single = True
            self._clear(piece)
        self.moved.set()

    def _liar(self, node: bytes, why: str) -> None:
        """Nothing more from this node, and nothing it gave is kept."""
        if node in self.liars:
            return
        self.liars.add(node)
        source = self.sources.pop(node, None)
        if source is not None:
            self._drop_asks(source)
        for piece in self.open:
            if not piece.checking:
                for slot, giver in enumerate(piece.by):
                    if giver == node:
                        piece.data[slot] = piece.by[slot] = None
        self.mesh.report(node, why)
        self.moved.set()

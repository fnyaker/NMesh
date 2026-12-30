"""Releases between linked nodes, on a simulated mesh that loses, delays,
reorders and lies.

Docs/Architecture/updates.md, "Between nodes"."""
import asyncio
import gzip
import hashlib
import os
import random
import time

import pytest

from src import release_package as rp
from src import release_transfer as rt

MIB = 1024 * 1024
# One kind on the wire, told apart here by what its number asked for.
ENVELOPE, SLICE = "envelope", "slice"
OURS, OTHER, STRANGER = (bytes([n]) * rp.KEY_LEN for n in (1, 2, 3))


def _sig(message, key):
    return (hashlib.sha256(key + message).digest() * 104)[:rp.SIGNATURE_LEN]


def _verify(message, signature, key):
    return signature == _sig(message, key)


def _signed(manifest, *keys):
    envelope = manifest
    for key in keys:
        envelope = rp.sign(envelope, key, lambda m, key=key: _sig(m, key))
    return envelope if keys else rp._envelope(manifest, [])


def _artifact(version, size=0):
    """A package of ``size`` bytes or so, that does not compress."""
    files = [("src/version.py", b'__version__ = "%s"\n' % version.encode())]
    if size:
        files.append(("blob", random.Random(size).randbytes(size)))
    tar = b"".join(rp._header(path, len(body), False) + body + bytes(-len(body) % 512)
                   for path, body in files) + bytes(1024)
    return gzip.compress(tar, 1, mtime=0)


class Package:
    def __init__(self, tmp_path, version="1.2.3", size=0, keys=(OURS,)):
        self.bytes = _artifact(version, size)
        self.manifest = rp.build_manifest(version, "", {"any": self.bytes}, 1)
        self.envelope = _signed(self.manifest, *keys)
        self.release = rp.parse(self.envelope, _verify)
        self.info = self.release.artifacts[0]
        self.path = tmp_path / f"{version}.{self.release.id[:6]}.nmpkg"
        self.path.write_bytes(self.bytes)


class Mesh:
    """Full mesh of sources; every message takes a while, or never arrives."""

    def __init__(self, loss=0.0, delay=0.001, jitter=0.0, seed=1):
        self.loss, self.delay, self.jitter = loss, delay, jitter
        self.random = random.Random(seed)
        self.nodes, self.links = {}, {}
        self.lies = {}               # node -> f(kind, payload) -> payload or None
        self.slow = {}               # node -> more seconds for what it sends
        self.log = []                # (from, to, kind, payload)
        self.reports = []
        self.asked = {}              # request number -> ENVELOPE or SLICE

    def add(self, name, keys=(OURS,), **more):
        node = name.encode()

        async def send(to, kind, payload):
            number = payload[:rt.ID_LEN]
            if kind in (rt.ENVELOPE_ASK, rt.SLICE_ASK):
                self.asked[number] = ENVELOPE if kind == rt.ENVELOPE_ASK else SLICE
            elif kind == rt.ANSWER:
                kind = self.asked.get(number, SLICE)
            self.log.append((node, to, kind, payload))
            if node in self.lies:
                payload = self.lies[node](kind, payload)
            if payload is None or self.random.random() < self.loss:
                return
            wait = (self.delay + self.random.random() * self.jitter
                    + self.slow.get(node, 0))
            asyncio.get_running_loop().call_later(wait, self.deliver, node, to, kind,
                                                  payload)

        source = rt.MeshSource(
            send, lambda: self.links.get(node) or [n for n in self.nodes if n != node],
            lambda: dict.fromkeys(keys, "someone"), _verify,
            report=lambda who, why: self.reports.append((node, who, why)), **more)
        self.nodes[node] = source
        source.start()
        return source

    def deliver(self, node, to, kind, payload):
        if kind in (ENVELOPE, SLICE):
            kind = rt.ANSWER
        if to in self.nodes and not self.nodes[to].stopped:
            assert self.nodes[to].on_message(node, kind, payload), (node, kind)

    def sent(self, kind, by=None, to=None):
        return [payload for who, whom, what, payload in self.log
                if what == kind and by in (None, who) and to in (None, whom)]

    async def stop(self):
        for source in self.nodes.values():
            await source.stop()


@pytest.fixture
async def mesh():
    made = []

    def make(**conditions):
        made.append(Mesh(**conditions))
        return made[-1]
    yield make
    for each in made:
        await each.stop()


async def _until(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        await asyncio.sleep(0.01)


async def _get(source, package, dest, progress=None, seconds=60):
    started = time.monotonic()
    await asyncio.wait_for(
        source.artifact(package.release, package.info, dest, progress), seconds)
    assert dest.read_bytes() == package.bytes
    assert not os.path.exists(f"{dest}.part")
    return time.monotonic() - started


async def _holders(net, package, *names):
    for name in names:
        await net.add(name).hold(package.envelope, package.path)


def _lie(kind, payload):
    """Answers in time, of the right length, with other bytes."""
    if kind == SLICE and payload[rt.ID_LEN] == rt.OK:
        return payload[:-1] + bytes([payload[-1] ^ 1])
    return payload


# -- fetching -----------------------------------------------------------------

@pytest.mark.parametrize("sources", [1, 3])
async def test_three_mib_over_a_poor_network(mesh, tmp_path, sources):
    package = Package(tmp_path, size=3 * MIB)
    net = mesh(loss=0.1, delay=0.025)
    await _holders(net, package, *"abc"[:sources])
    took = await _get(net.add("me"), package, tmp_path / "got")
    print(f"\n3 MiB, 10 % loss, 50 ms round trip, {sources} source(s): {took:.2f} s")
    assert took < 20
    assert not net.reports


async def test_twenty_mib_with_loss_delay_and_reordering(mesh, tmp_path):
    package = Package(tmp_path, size=20 * MIB)
    net = mesh(loss=0.1, delay=0.005, jitter=0.03)
    await _holders(net, package, "a", "b", "c")
    seen, late = [], []

    async def pulse():
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.005)
            late.append(time.monotonic() - before - 0.005)

    beat = asyncio.ensure_future(pulse())
    took = await _get(net.add("me"), package, tmp_path / "got",
                      lambda done, total: seen.append((done, total)))
    beat.cancel()
    print(f"\n20 MiB, 10 % loss, reordered, 3 sources: {took:.2f} s; "
          f"loop held up {max(late) * 1000:.0f} ms at most")
    assert seen == sorted(seen) and seen[-1] == (len(package.bytes),) * 2
    assert not net.reports


async def test_a_dead_source_costs_nothing_but_its_share(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "good", "dead")
    net.lies[b"dead"] = lambda kind, payload: None if kind == SLICE else payload
    assert await _get(net.add("me"), package, tmp_path / "got") < 5


async def test_a_link_that_takes_nothing_is_not_waited_for(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "a")
    source, failed = net.add("me"), []
    through = source._raw_send

    async def full(to, kind, payload):
        if kind == rt.SLICE_ASK and len(failed) < 3:
            failed.append(payload)
            raise OSError("the queue of this link is full")
        await through(to, kind, payload)

    source._raw_send = full
    assert await _get(source, package, tmp_path / "got") < rt._FIRST_WAIT


async def test_a_source_that_drips_does_not_hold_the_rest_up(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "good", "slow")
    net.slow[b"slow"] = 6.0
    assert await _get(net.add("me"), package, tmp_path / "got") < rt._FIRST_WAIT


async def test_a_byte_at_a_time_is_no_answer(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "good", "drip")
    net.lies[b"drip"] = lambda kind, payload: (
        payload[:rt.ID_LEN + 2] if kind == SLICE else payload)
    await _get(net.add("me"), package, tmp_path / "got")
    assert net.reports == [(b"me", b"drip", "a slice of another length")]


async def test_the_one_that_lied_is_found_and_only_that_one(mesh, tmp_path):
    package = Package(tmp_path, size=2 * MIB)
    net = mesh(loss=0.05, delay=0.003, jitter=0.003)
    await _holders(net, package, "a", "b", "liar")
    net.lies[b"liar"] = _lie
    source = net.add("me")
    await _get(source, package, tmp_path / "got")
    assert {who for _me, who, _why in net.reports} == {b"liar"}
    # Once found it is asked nothing more.
    asked = len(net.sent(rt.SLICE_ASK, to=b"liar"))
    assert asked < 40


async def test_a_single_lie_is_traced_by_having_the_piece_from_one_source(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "a", "b", "once")
    told = []

    def lie_once(kind, payload):
        if kind == SLICE and not told:
            told.append(payload)
            return _lie(kind, payload)
        return payload

    net.lies[b"once"] = lie_once
    await _get(net.add("me"), package, tmp_path / "got")
    assert net.reports == [(b"me", b"once", "a slice that was not in the package")]


async def test_only_liars_is_a_failure_and_not_a_file(mesh, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "NO_SOURCE", 0.3)
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "a")
    net.lies[b"a"] = _lie
    with pytest.raises(rt.TransferError, match="no linked node"):
        await _get(net.add("me"), package, tmp_path / "got")
    assert not (tmp_path / "got").exists()


async def test_an_answer_from_somebody_else_counts_for_nothing(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh(delay=0.01)
    await _holders(net, package, "good")
    source = net.add("me")
    source._peers = lambda: [b"good", b"evil"]       # the second only talks
    asks = []

    def spoof(node, to, kind, payload, deliver=net.deliver):
        if kind == rt.SLICE_ASK and to == b"good":
            number = payload[:rt.ID_LEN]
            asks.append(number)
            assert source.on_message(
                b"evil", rt.ANSWER, number + bytes([rt.OK]) + bytes(rt.SLICE_LEN))
            assert number in source._waiting
        deliver(node, to, kind, payload)

    net.deliver = spoof
    await _get(source, package, tmp_path / "got")
    assert asks and not net.reports


async def test_request_numbers_are_never_used_twice(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh(loss=0.1)
    await _holders(net, package, "a", "b")
    await _get(net.add("me"), package, tmp_path / "got")
    numbers = [payload[:rt.ID_LEN] for payload in net.sent(rt.SLICE_ASK)]
    assert len(set(numbers)) == len(numbers) > 20


async def test_a_restart_goes_on_from_what_is_on_disk_checked_again(mesh, tmp_path):
    package = Package(tmp_path, size=3 * MIB)
    net = mesh(delay=0.005)
    await _holders(net, package, "a")
    first, dest = net.add("me"), tmp_path / "got"
    half = asyncio.Event()

    def progress(done, total):
        if done > total / 2:
            half.set()

    getting = asyncio.ensure_future(
        first.artifact(package.release, package.info, dest, progress))
    await asyncio.wait_for(half.wait(), 20)
    getting.cancel()
    await asyncio.gather(getting, return_exceptions=True)
    await first.stop()
    assert not dest.exists()
    # One of the pieces that were good is not any more.
    with open(f"{dest}.part", "r+b") as part:
        content = part.read()
        good = [i for i in range(len(package.info.pieces))
                if content[i * package.info.piece:(i + 1) * package.info.piece]
                == package.bytes[i * package.info.piece:(i + 1) * package.info.piece]]
        assert len(good) >= len(package.info.pieces) / 2
        part.seek(good[0] * package.info.piece)
        part.write(b"damaged")
    net.log.clear()
    steps = []
    await _get(net.add("me"), package, dest, lambda done, total: steps.append(done))
    assert steps[0] == (len(good) - 1) * package.info.piece
    asked = {rt.parse_slice_ask(ask)[2] // package.info.piece
             for ask in net.sent(rt.SLICE_ASK)}
    assert asked == set(range(len(package.info.pieces))) - set(good[1:])


async def test_nobody_to_ask_ends_and_so_does_silence(mesh, tmp_path, monkeypatch):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    source = net.add("me")
    net.add("empty")
    monkeypatch.setattr(rt, "NO_SOURCE", 0.3)
    with pytest.raises(rt.TransferError, match="no linked node"):
        await _get(source, package, tmp_path / "got", seconds=5)
    monkeypatch.setattr(rt, "STALL", 0.5)
    await _holders(net, package, "mute")
    net.lies[b"mute"] = lambda kind, payload: None
    with pytest.raises(rt.TransferError, match="stopped sending"):
        await _get(source, package, tmp_path / "got", seconds=5)


async def test_a_source_that_turns_up_during_the_download_is_used(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    source = net.add("me")
    late = net.add("late")
    getting = asyncio.ensure_future(_get(source, package, tmp_path / "got"))
    await _until(lambda: net.sent(SLICE, by=b"late"))     # it said it has nothing
    await late.hold(package.envelope, package.path)
    await getting


async def test_an_artifact_that_cannot_be_written_is_said(mesh, tmp_path):
    package = Package(tmp_path)
    net = mesh()
    await _holders(net, package, "a")
    source = net.add("me")
    with pytest.raises(rt.TransferError, match="could not be written"):
        await source.artifact(package.release, package.info,
                              tmp_path / "missing" / "got", None)
    os.symlink(tmp_path / "elsewhere", tmp_path / "got.part")
    with pytest.raises(rt.TransferError, match="could not be written"):
        await source.artifact(package.release, package.info, tmp_path / "got", None)
    assert not (tmp_path / "elsewhere").exists()


def test_the_window_grows_until_answers_queue_and_a_timeout_halves_it():
    source = rt._Source(b"a")
    for _ in range(40):
        source.answered(0.05)
    assert source.window == rt.MAX_WINDOW
    source.answered(0.5)
    assert source.window < rt.MAX_WINDOW
    before, source.window = source.window, 8.0
    source.shrink(100.0, 0.5)
    source.shrink(100.01, 0.5)                       # the same event
    assert source.window == 4.0 < before
    patient = source.patience()
    source.fails = 2
    assert source.patience() == 4 * patient
    source.fails = 50
    assert source.patience() == rt._LAST_WAIT
    source.not_before = 200.0
    assert not source.free(199.0) and source.free(200.0)


async def test_one_download_at_a_time_and_only_of_that_release(mesh, tmp_path):
    package, other = Package(tmp_path, size=MIB), Package(tmp_path, "1.2.4")
    net = mesh(delay=0.05)
    await _holders(net, package, "a")
    source = net.add("me")
    with pytest.raises(rt.TransferError, match="not of this release"):
        await source.artifact(package.release, other.info, tmp_path / "x", None)
    getting = asyncio.ensure_future(_get(source, package, tmp_path / "got"))
    await asyncio.sleep(0.02)
    with pytest.raises(rt.TransferError, match="another download"):
        await source.artifact(package.release, package.info, tmp_path / "x", None)
    await getting


# -- serving ------------------------------------------------------------------

def _ask(package, offset=0, length=rt.SLICE_LEN, sha=None):
    return rt._SLICE_ASK.pack(os.urandom(16), sha or bytes.fromhex(package.info.sha256),
                              offset, length)


async def test_over_its_budget_a_node_is_told_when_to_come_back(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net, now = mesh(), [0.0]
    source = net.add("a", clock=lambda: now[0])
    await source.hold(package.envelope, package.path)
    net.add("greedy"), net.add("other"), net.add("third")

    async def ask(who, count):
        net.log.clear()
        for _ in range(count):
            source.on_message(who, rt.SLICE_ASK, _ask(package, 0, rt.MAX_SLICE))
            await _until(lambda: not source._answering)
        return [rt.parse_answer(p)[1:] for p in net.sent(SLICE, to=who)]

    allowed = rt.NODE_RATE // rt.MAX_SLICE
    answers = await ask(b"greedy", allowed + 5)
    assert [status for status, _ in answers] == [rt.OK] * allowed + [rt.BUSY] * 5
    wait = answers[-1][1] / 1000
    assert 0 < wait <= rt.MAX_SLICE / rt.NODE_RATE + 0.01
    # The others have theirs, until all of it is gone.
    assert (await ask(b"other", 1))[0][0] == rt.OK
    await ask(b"other", allowed - 1)
    assert (await ask(b"third", 1))[0][0] == rt.BUSY
    now[0] += wait
    assert (await ask(b"greedy", 1))[0][0] == rt.OK


async def test_a_busy_source_is_left_alone_and_then_used(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    await _holders(net, package, "a")
    refused, asked = [], []

    def busy(kind, payload):
        if kind == SLICE and len(refused) < 2:
            refused.append(time.monotonic())
            return payload[:rt.ID_LEN] + bytes([rt.BUSY]) + (400).to_bytes(4, "big")
        return payload

    net.lies[b"a"] = busy
    net.lies[b"me"] = lambda kind, payload: asked.append(time.monotonic()) or payload
    await _get(net.add("me"), package, tmp_path / "got")
    assert min(at for at in asked if at > refused[-1] + 0.002) - refused[-1] >= 0.35


async def test_sources_that_are_only_ever_busy_leave_room(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    for index in range(rt.MAX_SOURCES):
        node = f"a{index}"
        await _holders(net, package, node)
        net.lies[node.encode()] = lambda kind, payload: (
            payload[:rt.ID_LEN] + bytes([rt.BUSY]) + (1).to_bytes(4, "big")
            if kind == SLICE else payload)
    await _holders(net, package, "z")
    await _get(net.add("me"), package, tmp_path / "got", seconds=20)


async def test_answers_under_way_are_bounded(mesh, tmp_path):
    package = Package(tmp_path)
    net = mesh()
    source = net.add("a")
    await source.hold(package.envelope, package.path)
    net.add("b")
    stuck = asyncio.Event()

    async def never(*_message):
        await stuck.wait()

    source._raw_send = never
    before = len(source._tasks)
    for _ in range(1000):
        source.on_message(b"b", rt.SLICE_ASK, _ask(package, 0, 1))
    assert len(source._tasks) - before == 2 * rt._NODE_ANSWERS


async def test_only_the_slice_asked_for_is_read(mesh, tmp_path, monkeypatch):
    package = Package(tmp_path, size=MIB)
    net = mesh()
    source = net.add("a")
    await source.hold(package.envelope, package.path)
    net.add("b")
    read, whole = [], rt._File.read

    def counted(self, offset, length):
        read.append((offset, length))
        return whole(self, offset, length)

    monkeypatch.setattr(rt._File, "read", counted)
    source.on_message(b"b", rt.SLICE_ASK, _ask(package, 70000, 1000))
    await _until(lambda: net.sent(SLICE))
    assert read == [(70000, 1000)]
    assert net.sent(SLICE)[0][17:] == package.bytes[70000:71000]


async def test_strangers_to_the_link_are_not_answered(mesh, tmp_path):
    """The sender is the far end of the link, or an answer goes to a victim."""
    package = Package(tmp_path)
    net = mesh()
    source = net.add("a")
    await source.hold(package.envelope, package.path)
    source.on_message(b"victim", rt.SLICE_ASK, _ask(package, 0, 10))
    source.on_message(b"victim", rt.ENVELOPE_ASK, bytes(48))
    await asyncio.sleep(0.05)
    assert not net.log


async def test_nothing_is_served_that_was_not_checked(mesh, tmp_path):
    package, other = Package(tmp_path), Package(tmp_path, "1.2.4", size=100)
    unsigned = Package(tmp_path, "1.2.5", keys=())
    net = mesh()
    source = net.add("a")
    net.add("b")
    for envelope, path in ((package.envelope, other.path),
                           (unsigned.envelope, unsigned.path),
                           (package.envelope[:-9], package.path),
                           (package.envelope, tmp_path / "nothing")):
        with pytest.raises(rp.PackageError):
            await source.hold(envelope, path)
    assert not source._held and not source._book and not net.log
    await source.hold(package.envelope, package.path)
    # The file changes under it: it is no longer what was verified.
    package.path.write_bytes(bytes(len(package.bytes)))
    os.utime(package.path, ns=(1, 1))
    source.on_message(b"b", rt.SLICE_ASK, _ask(package, 0, 10))
    await _until(lambda: net.sent(SLICE))
    assert rt.parse_answer(net.sent(SLICE)[0])[1] == rt.NOT_HELD


async def test_news_are_said_again_since_one_may_be_lost_and_then_no_more(
        mesh, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "AGAIN", (0.02, 0.04))
    package = Package(tmp_path)
    net = mesh()
    net.lies[b"a"] = lambda kind, payload: None
    source, other = net.add("a"), net.add("b")
    await source.hold(package.envelope, package.path)
    del net.lies[b"a"]                      # only the first was lost
    await _until(lambda: other._book)
    await _until(lambda: not source._tasks and not other._tasks)
    # One sentence, three times, and silence: not one message for ever.
    assert len(net.sent(rt.ANNOUNCE, by=b"a")) == 3
    assert len(net.sent(rt.ANNOUNCE, by=b"b")) == 2     # never back to who said it first


async def test_whom_it_is_not_shown_to_learns_nothing(mesh, tmp_path):
    package = Package(tmp_path)
    net = mesh()
    source = net.add("a", shows=lambda node: node == b"friend")
    net.add("friend"), net.add("other")
    await source.hold(package.envelope, package.path)
    source.on_link(b"other"), source.on_link(b"friend")
    await _until(lambda: net.nodes[b"friend"]._book)
    net.nodes[b"friend"].stopped = True     # or it would pass it on
    await asyncio.sleep(rt._GREET_AFTER + 0.1)
    assert not net.sent(rt.ANNOUNCE, by=b"a", to=b"other")
    # Nor by asking for it by name.
    number, sha = os.urandom(16), bytes.fromhex(package.info.sha256)
    source.on_message(b"other", rt.ENVELOPE_ASK,
                      number + hashlib.sha256(package.envelope).digest())
    source.on_message(b"other", rt.SLICE_ASK, rt._SLICE_ASK.pack(number, sha, 0, 64))
    await _until(lambda: not source._answering)
    said = [p for who, to, kind, p in net.log if (who, to) == (b"a", b"other")]
    assert said == [number + b"\2"] * 2


async def test_only_so_many_artifacts_are_held_open(mesh, tmp_path):
    source = mesh().add("a")
    packages = [Package(tmp_path, f"1.0.{n}") for n in range(4)]
    files = []
    for package in packages:
        await source.hold(package.envelope, package.path)
        files += [held.file for held in source._held.values() if held.file not in files]
    assert len(files) == 4 and len(source._held) == rt.MAX_HELD
    assert [file._handle.closed for file in files] == [True, False, False, False]


# -- announcements ------------------------------------------------------------

async def test_a_release_crosses_the_mesh_and_is_fetched_once_per_node(mesh, tmp_path):
    package = Package(tmp_path)
    net = mesh()
    names = "abcdef"
    for name in names:
        net.add(name)
    # A line, so it has to be passed on; and each end hears it from both sides.
    ids = [n.encode() for n in names]
    net.links = {node: [n for n in ids if abs(ids.index(n) - at) in (1, 2)]
                 for at, node in enumerate(ids)}
    await net.nodes[b"a"].hold(package.envelope, package.path)
    await _until(lambda: all(s._book for s in net.nodes.values()))
    await asyncio.sleep(0.1)
    for node in ids:
        assert await net.nodes[node].latest() == [package.envelope]
        assert len(net.sent(rt.ENVELOPE_ASK, by=node)) == (node != b"a")
        said = [rt.parse_announce(p) for p in net.sent(rt.ANNOUNCE, by=node)]
        assert len(said) <= len(net.links[node])
        # Only the one that has the artifact says so.
        assert all((s.artifact is not None) is (node == b"a") for s in said)


async def test_a_new_link_is_told_what_there_is(mesh, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "_GREET_AFTER", 0.01)
    package = Package(tmp_path)
    net = mesh()
    await _holders(net, package, "a")
    late = net.add("late")
    for _ in range(50):
        net.nodes[b"a"].on_link(b"late")
    await _until(lambda: late._book)
    assert len(net.sent(rt.ANNOUNCE, to=b"late")) == 1
    assert late.holds(b"a", bytes.fromhex(package.info.sha256))


async def test_an_envelope_is_had_despite_loss_and_a_liar(mesh, tmp_path):
    package = Package(tmp_path)
    net = mesh()
    source = net.add("me")
    await _holders(net, package, "liar", "good")
    net.lies[b"liar"] = lambda kind, payload: (
        payload[:-1] + b"?" if kind == ENVELOPE else payload)
    await _until(lambda: source._book)
    assert await source.latest() == [package.envelope]
    assert net.reports in ([], [
        (b"me", b"liar", "an envelope that was not the one asked for")])


async def test_a_bad_envelope_is_read_once(mesh, tmp_path):
    package = Package(tmp_path)
    forged = package.envelope.replace(b'1.2.3', b'1.2.4')
    digest = hashlib.sha256(forged).digest()
    net = mesh()
    source = net.add("me")
    net.add("a")
    net.lies[b"me"] = lambda kind, payload: None     # answered here instead
    for _ in range(3):
        source.on_message(b"a", rt.ANNOUNCE, rt.pack_announce("1.2.3", digest, None))
        await asyncio.sleep(0.02)
        for number in list(source._waiting):
            source.on_message(b"a", rt.ANSWER, number + b"\0" + forged)
        await _until(lambda: not source._wanted)
    assert len(net.sent(rt.ENVELOPE_ASK)) == 1
    assert not source._book and not net.sent(rt.ANNOUNCE)
    assert net.reports == [(b"me", b"a", "announced an envelope that is not valid")]


async def test_a_stranger_never_pushes_an_accepted_release_out(mesh, tmp_path):
    source = mesh().add("me")
    ours = [Package(tmp_path, f"1.0.{n}") for n in range(6)]
    theirs = [Package(tmp_path, f"9.0.{n}", keys=(STRANGER,)) for n in range(6)]
    for mine, foreign in zip(ours, theirs):
        source._offer(mine.envelope, mine.release)
        source._offer(foreign.envelope, foreign.release)
    kept = {known.release.version for known in source._book}
    assert kept == {"1.0.2", "1.0.3", "1.0.4", "1.0.5", "9.0.4", "9.0.5"}         # two of one stranger's
    assert (await source.latest())[0] == ours[-1].envelope
    # What could not be kept is not even fetched.
    assert not source._worth("1.0.1")
    assert source._worth("1.0.6")


async def test_no_stranger_fills_the_shelf_of_the_others(mesh, tmp_path):
    source, other = mesh().add("me"), CryptoIdentity()
    theirs = [Package(tmp_path, f"9.0.{n}", keys=(STRANGER,)) for n in range(4)]
    for package in (Package(tmp_path, "1.0.0", keys=(other,)), *theirs):
        source._offer(package.envelope, package.release)
    assert {known.release.version for known in source._book} == {"1.0.0", "9.0.2", "9.0.3"}


async def test_a_stranger_alone_is_shown_and_a_later_key_counts(mesh, tmp_path):
    foreign = Package(tmp_path, "9.0.0", keys=(STRANGER,))
    source = mesh().add("me")
    assert await source.latest() == []
    source._offer(foreign.envelope, foreign.release)
    assert await source.latest() == [foreign.envelope]


async def test_the_envelope_more_of_ours_signed_wins(mesh, tmp_path):
    package = Package(tmp_path)
    both = _signed(package.manifest, OURS, OTHER)
    padded = _signed(package.manifest, OURS, STRANGER)
    source = mesh().add("me", keys=(OURS, OTHER))
    for envelope, kept in ((package.envelope, True), (padded, False), (both, True),
                           (package.envelope, False)):
        assert source._offer(envelope, rp.parse(envelope, _verify)) is kept
    assert [known.envelope for known in source._book] == [both]


async def test_one_node_cannot_have_us_fetch_without_end(mesh):
    net = mesh()
    now = [0.0]
    source = net.add("me", clock=lambda: now[0])
    net.add("a"), net.add("b")

    def flood(who):
        for _ in range(100):
            source.on_message(who, rt.ANNOUNCE,
                              rt.pack_announce("9.9.9", os.urandom(32), None))
    flood(b"a")
    assert len(source._wanted) == rt._NEWS_PER_NODE
    flood(b"b")
    assert len(source._wanted) == 2 * rt._NEWS_PER_NODE
    now[0] += rt._NEWS_WINDOW + 1
    flood(b"a")
    assert len(source._wanted) == 3 * rt._NEWS_PER_NODE


async def test_a_strangers_goes_no_further(mesh, tmp_path):
    net = mesh()
    source = net.add("me")
    net.links[b"me"] = [b"a", b"b"]
    net.lies[b"me"] = lambda kind, payload: None
    packages = [Package(tmp_path, f"9.0.{n}", keys=(STRANGER,)) for n in range(4)]
    packages += [Package(tmp_path, f"1.0.{n}") for n in range(4)]
    for package in packages:
        digest = hashlib.sha256(package.envelope).digest()
        source.on_message(b"a", rt.ANNOUNCE,
                          rt.pack_announce(package.release.version, digest, None))
        await _until(lambda: source._waiting)
        for number in list(source._waiting):
            source.on_message(b"a", rt.ANSWER, number + b"\0" + package.envelope)
        await _until(lambda: not source._wanted)
    await asyncio.sleep(0.05)
    said = [rt.parse_announce(p).version for p in net.sent(rt.ANNOUNCE, to=b"b")]
    assert said == ["1.0.0", "1.0.1", "1.0.2", "1.0.3"]
    # Shown here all the same.
    assert "9.0.3" in [k.release.version for k in source._book]
    source.on_link(b"b")
    await asyncio.sleep(rt._GREET_AFTER + 0.1)
    said = [rt.parse_announce(p).version for p in net.sent(rt.ANNOUNCE, to=b"b")]
    assert not [version for version in said if version.startswith("9")]
    assert not net.sent(rt.ANNOUNCE, to=b"a")


# -- the messages -------------------------------------------------------------

def test_what_is_not_a_message_is_refused():
    sha, number = os.urandom(32), os.urandom(16)
    good = rt.pack_announce("1.2.3", sha, sha)
    assert rt.parse_announce(good) == ("1.2.3", sha, sha)
    assert rt.parse_announce(rt.pack_announce("1.2.3", sha, None))[2] is None
    for bad in (b"", good[:64], good[:65], b"\2" + good[1:], b"\0" + good[1:],
                good + b"\n", good + b"\xff", good + b"0" * 80, good[:65] + b"1.2",
                b"\1" + sha + bytes(32) + b"1.2.3"):
        with pytest.raises(rt.MessageError):
            rt.parse_announce(bad)
    for bad in (b"", number + sha[1:], number + sha + b"0"):
        with pytest.raises(rt.MessageError):
            rt.parse_envelope_ask(bad)
    for length in (0, rt.MAX_SLICE + 1, 2 ** 32 - 1):
        with pytest.raises(rt.MessageError):
            rt.parse_slice_ask(rt._SLICE_ASK.pack(number, sha, 0, length))
    for bad in (b"", number, number + b"\0", number + b"\1", number + b"\1\0\0\0",
                number + b"\2x", number + b"\3", number + b"\0" + bytes(rt.MAX_SLICE + 1)):
        with pytest.raises(rt.MessageError):
            rt.parse_answer(bad)
    assert rt.parse_answer(number + b"\1" + b"\xff" * 4)[2] == rt._MAX_WAIT_MS


async def test_a_message_that_is_not_one_is_said_to_the_caller(mesh, tmp_path):
    package = Package(tmp_path)
    net = mesh()
    source = net.add("a")
    net.add("b")
    await source.hold(package.envelope, package.path)
    for kind in rt.KINDS:
        assert source.on_message(b"b", kind, b"?") is False
    assert source.on_message(b"b", "other", b"") is False
    past = _ask(package, len(package.bytes) - 5, 10)
    assert source.on_message(b"b", rt.SLICE_ASK, past) is False


async def test_stopping_leaves_nothing_behind(mesh, tmp_path):
    package = Package(tmp_path, size=MIB)
    net = mesh(delay=0.05)
    await _holders(net, package, "a")
    source = net.add("me")
    getting = asyncio.ensure_future(
        source.artifact(package.release, package.info, tmp_path / "got", None))
    await asyncio.sleep(0.1)
    await source.stop()
    with pytest.raises(rt.TransferError, match="stopped"):
        await getting
    assert not source._tasks and not source._waiting

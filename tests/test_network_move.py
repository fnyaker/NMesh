"""
A laptop that changes network gets its nodes back by itself.

Each class is one way it used to stay away: a back-off nobody reset, a link that
looked alive for over a minute after its address had gone, one absent node
holding up all the others, a private address struck off because another network
uses it too, a slow name server stopping the whole node, a close that was
dropped, addresses lost with the process, and true addresses pushed out by
somebody else's false ones.
"""
import asyncio
import socket
import time

import pytest

from src import ip_utils
from src import node as node_module
from src.crypto import CryptoIdentity
from src.mesh import constants
from src.net_monitor import NetMonitor
from src.node import FOUND_NODE, PING, MeshNode, _Peer, _encode_entries
from src.node_id import NodeID
from src.packet import Packet
from src.routing import NodeEntry, RoutingTable
from src.uri import _MAX_ADDRESSES
from tests.conftest import FakeTransport, make_manager

TARGET = NodeID(b"\x11" * 20)
OTHER = NodeID(b"\x22" * 20)
HOME, AWAY = "192.0.2.10", "198.51.100.10"
PRIVATE = "fake://192.0.2.20:9000"        # not globally routable
PUBLIC = "fake://home.example:9000"


def _node() -> MeshNode:
    node = MeshNode(transport_manager=make_manager())
    node._running = True
    node._local_ips = [HOME]
    return node


class _Placed(FakeTransport):
    """A link that says which of our addresses it runs from."""

    def __init__(self, local: str, remote: str = "fake://203.0.113.9:1") -> None:
        super().__init__()
        self.ends = {"local": local, "remote": remote}
        self.closed = False

    def endpoints(self) -> dict:
        return self.ends

    async def close(self) -> None:
        self.closed = True


def _link(node: MeshNode, target: NodeID, transport=None) -> _Peer:
    peer = node._new_peer(transport or FakeTransport(), is_client_side=True)
    peer.authenticated_id = target
    peer.session = object()
    node._peers.append(peer)
    return peer


def _move(node: MeshNode, old=(HOME,), new=(AWAY,)) -> None:
    node._on_network_change({"local_ips": list(new)},
                            {"local_ips": (list(old), list(new))})


def _far_off(node: MeshNode, *ids: NodeID) -> None:
    """In the book, and as patient as it gets."""
    now = time.monotonic()
    for node_id in ids:
        node._reconnect[node_id] = (9, now + 290.0, now - 1.0)


async def _until(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.02)
    return True


class TestReconnectionWakes:
    async def test_a_new_address_makes_every_missing_node_due(self):
        node = _node()
        _far_off(node, TARGET, OTHER)
        node._neighbor_retry[TARGET] = (6, time.monotonic() + 60.0)
        node._reconnect_wakeup.clear()
        _move(node)
        for attempts, next_try, urgent_until in node._reconnect.values():
            assert attempts == 0 and next_try <= time.monotonic()
            assert urgent_until > time.monotonic() + 60.0
        assert node._reconnect_wakeup.is_set() and node._neighbor_wakeup.is_set()
        assert not node._neighbor_retry

    async def test_so_does_another_default_route_and_another_public_address(self):
        node = _node()
        node._local_ips = [HOME, AWAY]
        _far_off(node, TARGET)
        _move(node, old=(HOME, AWAY), new=(AWAY, HOME))
        assert node._reconnect[TARGET][0] == 0
        _far_off(node, TARGET)
        node._on_network_change(
            {}, {"public_ip": ("203.0.113.1", "203.0.113.2")})
        assert node._reconnect[TARGET][0] == 0

    async def test_what_is_not_a_move_changes_no_schedule(self):
        """The monitor's first look, the first public address, a flag."""
        node = _node()
        _far_off(node, TARGET)
        _move(node, old=(), new=(HOME,))
        node._on_network_change({}, {"public_ip": (None, "203.0.113.1")})
        node._on_network_change({}, {"internet": (None, True)})
        assert node._reconnect[TARGET][0] == 9

    async def test_waking_from_sleep_does_it_too(self, monkeypatch):
        node = _node()
        _far_off(node, TARGET)
        node._slept_mark = 1000.0
        monkeypatch.setattr(node_module, "_slept_total", lambda: 1000.0 + 3600.0)
        node._check_slept()
        assert node._reconnect[TARGET][0] == 0

    async def test_a_dial_from_the_old_address_is_made_again(self):
        node = _node()
        starts = []

        async def _hangs(node_id, timeout=None):
            starts.append(node_id)
            await asyncio.Event().wait()

        node._ensure_route_to = _hangs
        _far_off(node, TARGET)
        node._reconnect[TARGET] = (0, time.monotonic(), time.monotonic() + 60)
        node._ensure_reconnect()
        try:
            assert await _until(lambda: len(starts) == 1, 2.0)
            _move(node)
            assert await _until(lambda: len(starts) == 2, 2.0)
            assert len(node._reconnect_dials) == 1
        finally:
            await node._stop_reconnect()
        assert not node._reconnect_dials


    async def test_a_dial_dropped_before_it_began_frees_its_place(self):
        node = _node()
        seen = []

        async def _route(node_id, timeout=None):
            seen.append(node_id)

        node._ensure_route_to = _route
        node._reconnect[TARGET] = (0, time.monotonic(), time.monotonic() + 60)
        first = node._reconnect_pass()
        _move(node)                          # the task has not taken a step yet
        await first
        await asyncio.sleep(0)
        await node._reconnect_pass()
        assert seen == [TARGET]


class TestTheMonitorSeesIt:
    async def test_a_route_that_moves_is_told_before_the_slow_probes(self):
        """The cheap check ran every 15 s, and what it found was only told once
        the public-address probes had finished — or timed out."""
        route, told = [HOME], []

        async def _slow():
            await asyncio.sleep(30.0)

        async def _none():
            return None

        monitor = NetMonitor(lambda: list(route), _none, _none,
                             lambda status, changes: told.append(dict(changes)),
                             probe_route=lambda: list(route), route_interval=0.05,
                             min_full_gap=0.0, min_urgent_gap=0.0)
        monitor.start()
        try:
            assert await _until(lambda: any("local_ips" in c for c in told), 2.0)
            monitor._probe_public_ip = _slow
            told.clear()
            route[:] = [AWAY]
            assert await _until(lambda: told, 2.0)
            assert told[0]["local_ips"] == ([HOME], [AWAY])
        finally:
            await monitor.stop()

    async def test_a_broken_route_probe_does_not_end_the_loop(self):
        async def _none():
            return None

        def _broken():
            raise OSError("no")

        monitor = NetMonitor(lambda: [HOME], _none, _none, probe_route=_broken,
                             route_interval=0.01, check_interval=0.05)
        monitor.start()
        try:
            assert await _until(lambda: monitor.checks >= 3, 2.0)
        finally:
            await monitor.stop()


class TestLinksWhoseAddressIsGone:
    @pytest.fixture(autouse=True)
    def _addresses(self, monkeypatch):
        self.held = {HOME}
        self.towards = HOME
        monkeypatch.setattr(ip_utils, "is_local_address",
                            lambda ip: ip in self.held, raising=False)
        monkeypatch.setattr(ip_utils, "_source_towards",
                            lambda host: self.towards, raising=False)

    async def test_it_is_ended_and_the_node_is_due_at_once(self):
        node = _node()
        transport = _Placed(f"fake://{HOME}:40000")
        peer = _link(node, TARGET, transport)
        self.held = {AWAY}
        _move(node)
        assert peer not in node._peers
        assert node._reconnect[TARGET][1] <= time.monotonic()
        assert await _until(lambda: transport.closed, 2.0)

    async def test_a_link_that_still_works_is_left_alone(self):
        node = _node()
        kept = [_link(node, TARGET, _Placed(f"fake://{HOME}:40000")),
                _link(node, OTHER)]          # …and a medium with no address
        self.held = {HOME, AWAY}
        self.towards = AWAY
        _move(node, new=(AWAY, HOME))
        assert node._peers == kept

    async def test_a_socket_bound_to_every_address_is_judged_on_its_route(self):
        """It has no address of its own: what counts is where its packets leave
        from, which is what the far end knows the link by."""
        node = _node()
        peer = _link(node, TARGET, _Placed("fake://0.0.0.0:9000"))
        self.held = {HOME, AWAY}
        _move(node, new=(HOME, AWAY))
        assert node._peers == [peer]
        self.towards = None                  # no route is not an answer
        _move(node, old=(HOME, AWAY), new=(HOME,))
        assert node._peers == [peer]
        self.towards = AWAY
        _move(node, new=(AWAY, HOME))
        assert node._peers == []


class TestTheAddressQuestions:
    def test_what_this_machine_holds(self):
        assert ip_utils.is_local_address("127.0.0.1")
        assert not ip_utils.is_local_address("203.0.113.77")

    def test_a_name_is_never_resolved(self, monkeypatch):
        def _no(*_a, **_k):
            raise AssertionError("opened a socket for a name")

        monkeypatch.setattr(ip_utils.socket, "socket", _no)
        assert ip_utils.is_local_address("host.example")
        assert ip_utils._source_towards("host.example") is None
        assert ip_utils.link_source({"local": "fake://host.example:1",
                                     "remote": None}) is None

    def test_a_mapped_address_is_the_one_it_maps(self):
        assert ip_utils.link_source(
            {"local": "fake://[::ffff:192.0.2.10]:1", "remote": None}) == HOME

    def test_which_addresses_belong_to_a_network(self):
        assert ip_utils.is_network_bound(PRIVATE)
        assert not ip_utils.is_network_bound("fake://8.8.8.8:1")
        assert not ip_utils.is_network_bound(PUBLIC)
        assert not ip_utils.is_network_bound("fake://aabbcc")
        assert ip_utils.on_a_network_of(PRIVATE, [HOME])
        assert not ip_utils.on_a_network_of(PRIVATE, [AWAY])
        assert ip_utils.on_a_network_of(PUBLIC, [AWAY])


class TestAnAbsentNodeHoldsNobodyUp:
    async def test_the_others_go_on_being_dialled(self):
        """The pass waited for every dial it had started, and a node that is
        switched off takes over a minute to give up on."""
        node = _node()
        tries: dict[NodeID, int] = {}

        async def _route(node_id, timeout=None):
            tries[node_id] = tries.get(node_id, 0) + 1
            if node_id == TARGET:
                await asyncio.Event().wait()     # switched off
            if tries[node_id] < 3:
                return None
            return _link(node, node_id)

        node._ensure_route_to = _route
        now = time.monotonic()
        for node_id in (TARGET, OTHER):
            node._reconnect[node_id] = (0, now, now + 60)
        node._ensure_reconnect()
        try:
            assert await _until(lambda: OTHER not in node._reconnect, 5.0)
            assert tries == {TARGET: 1, OTHER: 3}      # and never twice at once
        finally:
            await node._stop_reconnect()

    async def test_the_cap_holds_and_the_freshest_goes_first(self):
        node = _node()

        async def _hangs(node_id, timeout=None):
            await asyncio.Event().wait()

        node._ensure_route_to = _hangs
        now = time.monotonic()
        absent = [NodeID(bytes([50 + i]) * 20) for i in range(12)]
        for node_id in absent:
            node._reconnect[node_id] = (5, now, now + 60)
        node._reconnect[TARGET] = (0, now, now + 60)
        node._reconnect_pass()
        node._reconnect_pass()
        try:
            assert len(node._reconnect_dials) == node_module._RECONNECT_MAX_IN_FLIGHT
            assert TARGET in node._reconnect_dials
            # Full: nothing to do before one ends, so no tick meanwhile.
            assert node._reconnect_wait() == node_module._RECONNECT_PATIENT_MAX
        finally:
            await node._stop_reconnect()

    async def test_waiting_for_a_punch_does_not_eat_the_whole_budget(self):
        node = _node()
        node._routing.add(TARGET, [])
        asked = []

        async def _punch(target, timeout):
            asked.append(timeout)

        node._punch_route_to = _punch
        await node._ensure_route_to(TARGET, node_module._RECOVERY_TIMEOUT)
        assert asked and asked[0] <= 10.0

    async def test_after_a_move_the_plausible_address_goes_first_and_briefly(self):
        node = _node()
        node._routing.add(TARGET, [PRIVATE, PUBLIC])
        assert node._known_addresses(TARGET) == [PRIVATE, PUBLIC]
        dialled = []

        async def _dial(node_id, uri, timeout, **_):
            dialled.append((uri, timeout))

        node._dial_uri = _dial
        _move(node)
        await node._connect_routing(TARGET, asyncio.get_running_loop().time() + 64)
        assert [uri for uri, _ in dialled] == [PUBLIC, PRIVATE]
        assert all(timeout <= 3.0 for _, timeout in dialled)
        node._moved_at -= 60.0
        dialled.clear()
        await node._connect_routing(TARGET, asyncio.get_running_loop().time() + 64)
        assert dialled[0] == (PRIVATE, node_module._RETRY_DIAL_TIMEOUT)


class TestAPrivateAddressOnAnotherNetwork:
    def test_it_is_kept_and_not_dialled_until_we_move(self):
        node = _node()
        node._routing.add(TARGET, [PRIVATE, PUBLIC])
        node._routing.note_wrong_address(TARGET, PRIVATE, OTHER)
        assert PRIVATE in node._routing.get(TARGET).addresses
        assert node._known_addresses(TARGET) == [PUBLIC]
        node._routing.add(TARGET, [PRIVATE])          # said again: still held off
        assert node._known_addresses(TARGET) == [PUBLIC]
        _move(node)
        assert PRIVATE in node._known_addresses(TARGET)

    def test_a_public_one_keeps_its_record_across_a_move(self):
        node = _node()
        node._routing.add(TARGET, [PRIVATE, PUBLIC])
        node._routing.note_wrong_address(TARGET, PUBLIC, OTHER)
        _move(node)
        assert PUBLIC not in node._routing.get(TARGET).addresses
        assert node._routing.wrong_address(TARGET, PUBLIC) == OTHER.raw

    def test_repeated_answers_on_one_network_are_still_held_longer(self):
        table = RoutingTable(NodeID(b"\x01" * 20))
        for _ in range(3):
            table.note_wrong_address(TARGET, PRIVATE, OTHER)
        [row] = table.wrong_addresses()
        assert row["for_seconds"] > 2000


class TestASlowNameServer:
    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch):
        monkeypatch.setattr(ip_utils, "_named_addresses", set(), raising=False)

    async def test_the_loop_goes_on(self, monkeypatch):
        def _slow(*_a, **_k):
            time.sleep(1.0)
            raise socket.gaierror("late")

        monkeypatch.setattr(socket, "getaddrinfo", _slow)
        node = MeshNode(transport_manager=make_manager())
        gaps, stop = [], False

        async def _watch():
            last = time.monotonic()
            while not stop:
                await asyncio.sleep(0.01)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        watcher = asyncio.create_task(_watch())
        await asyncio.sleep(0.05)

        async def _none():
            return None

        node.discover_public_ip = _none
        try:
            await node.start([])
            await node.add_listen("fake://here:1")
        finally:
            await asyncio.sleep(0.05)
            stop = True
            await watcher
            await node.stop()
        assert max(gaps) < 0.6

    async def test_no_answer_does_not_read_as_a_change(self, monkeypatch):
        monkeypatch.setattr(ip_utils, "route_addresses", lambda: [HOME])
        monkeypatch.setattr(ip_utils, "is_local_address", lambda ip: ip != AWAY)
        monkeypatch.setattr(
            socket, "getaddrinfo",
            lambda *_a, **_k: [(0, 0, 0, "", (ip, 0))
                               for ip in (HOME, AWAY, "203.0.113.5")])
        assert await ip_utils.probe_local_ip_addresses() == [
            HOME, AWAY, "203.0.113.5"]

        def _late(*_a, **_k):
            time.sleep(0.3)
            return []

        monkeypatch.setattr(socket, "getaddrinfo", _late)
        # AWAY went meanwhile, and that much is known without a name server.
        assert await ip_utils.probe_local_ip_addresses(timeout=0.05) == [
            HOME, "203.0.113.5"]


class TestClosingIsNeverRefused:
    async def test_with_every_detached_slot_taken(self):
        node = _node()
        gate = asyncio.Event()
        for _ in range(node_module._MAX_DETACHED + 5):
            node._spawn_bounded(gate.wait())
        assert len(node._detached) == node_module._MAX_DETACHED
        transports = [_Placed(f"fake://{HOME}:{i}") for i in range(3)]
        links = [_link(node, NodeID(bytes([i + 1]) * 20), t)
                 for i, t in enumerate(transports)]
        node._end_link(links[0], "gone")
        node._drop_failed_peer(links[1])
        node._spawn_closing(node._reap_peer(links[2]))
        try:
            assert await _until(lambda: all(t.closed for t in transports), 2.0)
        finally:
            gate.set()

    async def test_closes_leave_the_other_slots_alone_and_end(self, monkeypatch):
        monkeypatch.setattr(node_module, "_LINK_CLOSE_TIMEOUT", 0.1)
        node = _node()
        for _ in range(node_module._MAX_PEERS):
            node._spawn_closing(asyncio.Event().wait())     # media that hang
        ran = asyncio.Event()

        async def _work():
            ran.set()

        node._spawn_bounded(_work())
        await asyncio.wait_for(ran.wait(), 1.0)
        late = _Placed("fake://203.0.113.4:1")
        await node._on_new_transport(late)       # that many pending: no more in
        assert late.closed and not node._peers
        assert await _until(lambda: not node._closing, 2.0)


class TestLearntAddressesAreSaved:
    class _Store:
        def __init__(self):
            self.saved = []

        def save(self, *args):
            self.saved.append(args[-1])

    async def _ping(self, node, peer, uris):
        await node._handle_ping(peer, Packet.create(
            PING, peer.authenticated_id.raw, node.id.raw,
            node_module._encode_addresses(uris)))

    async def test_promptly_and_without_a_storm(self, monkeypatch):
        monkeypatch.setattr(node_module, "_STATE_WRITE_INTERVAL", 0.01)
        monkeypatch.setattr(node_module, "_ADDRESS_SAVE_INTERVAL", 0.5)
        node = _node()
        node._session_store = store = self._Store()
        identity = CryptoIdentity()
        peer = _link(node, NodeID.from_public_key(identity.dsa_public_key))
        peer.dsa_pub = identity.dsa_public_key
        try:
            await self._ping(node, peer, ["fake://a:1"])
            assert await _until(lambda: store.saved, 1.0)
            assert store.saved[-1][0]["addresses"] == ["fake://a:1"]
            await asyncio.sleep(0.05)
            count = len(store.saved)
            await self._ping(node, peer, ["fake://a:1"])     # nothing new
            assert not node._state_dirty
            for i in range(30):
                await self._ping(node, peer, [f"fake://b:{i}"])
                await asyncio.sleep(0.005)
            assert len(store.saved) == count                 # not yet…
            assert await _until(lambda: len(store.saved) > count, 2.0)
            assert "fake://b:29" in store.saved[-1][0]["addresses"]
            assert len(store.saved) == count + 1             # …and once
        finally:
            node._running = False
            await node._stop_state_writer()

    async def test_a_clean_stop_does_not_wait_for_the_timer(self):
        node = _node()
        node._session_store = store = self._Store()
        node._address_save_at = time.monotonic() + 60.0
        node._save_addresses_soon()
        await node._stop_state_writer()
        assert len(store.saved) == 1 and node._address_save_timer is None


class TestHearsayDoesNotEvict:
    LIES = [f"fake://lie{i}:1" for i in range(_MAX_ADDRESSES)]

    def _table(self) -> RoutingTable:
        return RoutingTable(NodeID(b"\x01" * 20))

    def test_what_we_proved_stays(self):
        table = self._table()
        table.add(TARGET, ["fake://true:1"], verified=True)
        for liar in range(20):
            table.add(TARGET, [f"fake://lie{liar}-{i}:1" for i in range(8)],
                      source=bytes([liar]) * 20)
        entry = table.get(TARGET)
        assert entry.addresses[0] == "fake://true:1"
        assert len(entry.addresses) == _MAX_ADDRESSES

    def test_what_the_node_says_of_itself_keeps_all_but_the_reserve(self):
        table = self._table()
        own = [f"fake://own{i}:1" for i in range(_MAX_ADDRESSES)]
        table.add(TARGET, own)
        table.add(TARGET, self.LIES, source=b"liar")
        held = table.get(TARGET).addresses
        assert held[:6] == own[:6] and len(held) == _MAX_ADDRESSES

    def test_sources_share_the_room(self):
        table = self._table()
        table.add(TARGET, ["fake://true:1", "fake://true:2"], source=b"honest")
        for _ in range(5):
            table.add(TARGET, self.LIES, source=b"liar")
        assert {"fake://true:1", "fake://true:2"} <= set(table.get(TARGET).addresses)
        # Repeating an honest address does not make it the liar's to drop.
        table.add(TARGET, ["fake://true:1"], source=b"liar")
        table.add(TARGET, self.LIES, source=b"liar")
        assert "fake://true:1" in table.get(TARGET).addresses

    def test_a_node_only_heard_of_is_still_learnt_whole(self):
        table = self._table()
        table.add(TARGET, self.LIES, source=b"a")
        assert table.get(TARGET).addresses == self.LIES

    async def test_an_answer_from_the_network_is_its_sender_s_word(self):
        """The wiring: what a routing answer says of a third node is hearsay,
        what it says of the one answering is not."""
        teller, third = CryptoIdentity(), CryptoIdentity()
        node = _node()
        node._session_store = TestLearntAddressesAreSaved._Store()
        entries = []
        for identity in (third, teller):
            subject = NodeID.from_public_key(identity.dsa_public_key)
            cert = node._identity.issue_cert(subject, identity.dsa_public_key)
            entries.append(NodeEntry(subject, self.LIES, b"",
                                     [cert, node._identity.self_signed_cert()]))
        third_id, teller_id = (entry.node_id for entry in entries)
        truth = [f"fake://true{i}:1" for i in range(4)]
        for entry in entries:
            node._routing.add(entry.node_id, truth)
        peer = _link(node, teller_id)
        node._pending_finds[b"\0" * 8] = asyncio.get_running_loop().create_future()
        await node._handle_found_node(peer, Packet.create(
            FOUND_NODE, teller_id.raw, node.id.raw,
            b"\0" * 8 + _encode_entries(entries)))
        assert set(truth) <= set(node._routing.get(third_id).addresses)
        assert set(node._routing.get(third_id).heard.values()) == {teller_id.raw}
        assert node._routing.get(teller_id).addresses == self.LIES
        assert node._state_dirty             # …and it is on its way to the disk
        node._running = False
        await node._stop_state_writer()

    def test_newer_proof_replaces_the_oldest(self):
        table = self._table()
        for i in range(constants._ADDRESSES_VERIFIED_MAX + 3):
            table.add(TARGET, [f"fake://p{i}:1"], verified=True)
        entry = table.get(TARGET)
        assert len(entry.verified) == constants._ADDRESSES_VERIFIED_MAX
        assert entry.verified[0] == "fake://p6:1"
        table.drop_address(TARGET, "fake://p6:1")
        assert "fake://p6:1" not in table.get(TARGET).verified

    def test_the_mark_survives_a_restart_both_ways(self):
        pub = CryptoIdentity().dsa_public_key
        node_id = NodeID.from_public_key(pub)
        table = self._table()
        table.add(node_id, ["fake://own:1"], pub)
        table.add(node_id, ["fake://heard:1"], source=b"x")
        table.add(node_id, ["fake://true:1"], verified=True)
        [row] = rows = table.export_entries()
        # What a build that knows neither mark reads.
        assert set(row["addresses"]) == {"fake://own:1", "fake://heard:1",
                                         "fake://true:1"}
        again = self._table()
        again.import_entries(rows)
        assert again.export_entries() == rows
        assert again.get(node_id).verified == ("fake://true:1",)
        assert list(again.get(node_id).heard) == ["fake://heard:1"]
        # What such a build wrote.
        old = self._table()
        old.import_entries([{k: row[k] for k in ("id", "addresses", "dsa_pub")}])
        assert old.get(node_id).addresses == row["addresses"]
        assert old.get(node_id).verified == ()

    @pytest.mark.parametrize("mark", [None, 5, "fake://own:1", [None, 3, {}],
                                      ["fake://never-listed:1"], [["x"]] * 99])
    def test_a_damaged_mark_costs_the_mark_and_nothing_else(self, mark):
        pub = CryptoIdentity().dsa_public_key
        table = self._table()
        table.import_entries([{"id": NodeID.from_public_key(pub).raw.hex(),
                               "addresses": ["fake://own:1"],
                               "dsa_pub": pub.hex(),
                               "verified": mark, "heard": mark}])
        entry = table.get(NodeID.from_public_key(pub))
        assert entry.addresses == ["fake://own:1"] and entry.verified == ()

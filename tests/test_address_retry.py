"""
Redialling an address: by hand, or on its own.

A node advertising four addresses of which only one works is the normal case on
a real network. Two mechanisms follow from that, and this file holds them:

* **the button** — replay one precise address, or all of them, and *say* what
  each one did;
* **the loop** — retry periodically, at the cadence the *medium* declares
  (`retry_interval`), never at one the core imposes.

The thread running through them: none of this may become a flood, and a hostile
input (an unknown id, a URI that is not this node's) dials nothing.
"""
import asyncio
import time
from dataclasses import replace

import pytest

from src.mesh import keeping, links
from src.node import NodeID, _RETRY_MAX_PER_PASS
from src.tcp_transport import TCPTransport
from src.transport import BaseTransport
from src.udp_transport import UDPTransport
from tests.conftest import FakeTransport, dial_due, make_manager


def _node():
    from src.node import MeshNode
    return MeshNode(transport_manager=make_manager())


def _peer_id(seed: int) -> NodeID:
    return NodeID(bytes([seed]) * 20)


class TestTheMediumOwnsTheCadence:
    """The core has no opinion on the frequency: a radio that costs a battery
    per attempt and an Ethernet do not share a number."""

    def test_tcp_and_udp_both_declare_it_and_it_is_off_by_default(self):
        for cls in (TCPTransport, UDPTransport):
            field = next(f for f in cls.OPTIONS if f["name"] == "retry_interval")
            assert field["default"] == 0.0, cls
            assert field["min"] == 0.0 and field["max"] == 3600.0

    def test_a_transport_that_declares_nothing_is_never_retried(self):
        """`fake://` declares no option: the loop must leave it alone, not
        assume a value."""
        node = _node()
        assert node._retry_interval("fake://somewhere") == 0.0

    def test_the_value_in_force_is_the_one_the_medium_was_given(self):
        node = _node()
        node._transport_manager.register("tcp", TCPTransport, _server_of(TCPTransport))
        try:
            TCPTransport.configure({"retry_interval": 30.0})
            assert node._retry_interval("tcp://10.0.0.1:9000") == 30.0
        finally:
            TCPTransport.SETTINGS = {}

    def test_a_broken_uri_is_not_a_retry(self):
        node = _node()
        node._transport_manager.register("tcp", TCPTransport, _server_of(TCPTransport))
        try:
            TCPTransport.configure({"retry_interval": 30.0})
            assert node._retry_interval("tcp://a:1") == 30.0
            for rubbish in ("", "://", "no-scheme", "tcp:/x", "\x00tcp://a"):
                assert node._retry_interval(rubbish) == 0.0, rubbish
        finally:
            TCPTransport.SETTINGS = {}


def _server_of(cls):
    from src.tcp_transport import TCPServer
    from src.udp_transport import UDPServer
    return TCPServer if cls is TCPTransport else UDPServer


class TestTheManualRetry:
    """The button. It reports back, and it dials only what the node already
    knows of that identity."""

    @pytest.mark.asyncio
    async def test_an_unknown_id_is_refused_without_dialling(self):
        node = _node()
        for bad in ("", "zz", "00" * 19, "nonsense"):
            result = await node.console_retry_addresses(bad)
            assert result["ok"] is False

    @pytest.mark.asyncio
    async def test_our_own_id_is_refused(self):
        node = _node()
        result = await node.console_retry_addresses(node._id.raw.hex())
        assert result == {"ok": False, "error": "self"}

    @pytest.mark.asyncio
    async def test_a_node_with_no_known_address_says_so(self):
        node = _node()
        result = await node.console_retry_addresses(_peer_id(7).raw.hex())
        assert result["ok"] is False and "no known address" in result["error"]

    @pytest.mark.asyncio
    async def test_an_address_that_is_not_that_nodes_is_refused(self):
        """The console is authenticated, but "type an address and the node
        connects to it" is a different feature, with a different threat model.
        Here we dial only what we already know of it."""
        node = _node()
        target = _peer_id(8)
        node._routing.add(target, ["fake://known-1"])
        dialled = []

        async def _spy(node_id, uri, timeout, **_):
            dialled.append(uri)
            return None
        node._dial_uri = _spy
        result = await node.console_retry_addresses(target.raw.hex(),
                                                    "fake://evil.example:1")
        assert result["ok"] is False
        assert dialled == []

    @pytest.mark.asyncio
    async def test_every_address_is_reported_with_what_it_did(self):
        node = _node()
        target = _peer_id(9)
        node._routing.add(target, ["fake://a-1", "fake://b-2"])

        async def _fail(node_id, uri, timeout, **_):
            node._note_dial(node_id.raw.hex(), uri, "refused", "ConnectionRefusedError")
            return None
        node._dial_uri = _fail
        result = await node.console_retry_addresses(target.raw.hex())
        assert result["ok"] is True and result["connected"] is False
        assert [row["uri"] for row in result["results"]] == ["fake://a-1", "fake://b-2"]
        assert all(row["outcome"] == "refused" for row in result["results"])
        assert all(row["detail"] == "ConnectionRefusedError" for row in result["results"])

    @pytest.mark.asyncio
    async def test_it_stops_at_the_first_address_that_works(self):
        """Trying them all again means "give me a link back", not "open four"."""
        node = _node()
        target = _peer_id(10)
        node._routing.add(target, ["fake://a-1", "fake://b-2", "fake://c-3"])
        tried = []

        async def _first_wins(node_id, uri, timeout, **_):
            tried.append(uri)
            node._note_dial(node_id.raw.hex(), uri, "connected")
            return object()
        node._dial_uri = _first_wins
        result = await node.console_retry_addresses(target.raw.hex())
        assert len(tried) == 1
        assert result["connected"] is True

    @pytest.mark.asyncio
    async def test_one_named_address_dials_only_that_one(self):
        node = _node()
        target = _peer_id(11)
        node._routing.add(target, ["fake://a-1", "fake://b-2"])
        tried = []

        async def _spy(node_id, uri, timeout, **_):
            tried.append(uri)
            return None
        node._dial_uri = _spy
        await node.console_retry_addresses(target.raw.hex(), "fake://b-2")
        assert tried == ["fake://b-2"]


class TestThePeriodicRetry:
    """The loop. What is fixed here is that it cannot flood."""

    @pytest.mark.asyncio
    async def test_nothing_is_dialled_while_every_medium_says_zero(self):
        node = _node()
        node._routing.add(_peer_id(1), ["fake://a-1"])
        node._dial_uri = _never_called
        assert await dial_due(node) == 0

    @pytest.mark.asyncio
    async def test_a_pass_is_capped_however_many_nodes_are_waiting(self):
        node = _node()
        for seed in range(2, 40):
            node._routing.add(_peer_id(seed), [f"fake://host{seed}:1"])
        node._retry_interval = lambda uri: 10.0
        dialled = []

        async def _spy(node_id, uri, timeout, **_):
            dialled.append(uri)
            return None
        node._dial_uri = _spy
        assert await dial_due(node) == _RETRY_MAX_PER_PASS
        assert len(dialled) == _RETRY_MAX_PER_PASS

    @pytest.mark.asyncio
    async def test_an_address_tried_recently_is_left_alone(self):
        node = _node()
        target = _peer_id(3)
        node._routing.add(target, ["fake://a-1"])
        node._retry_interval = lambda uri: 300.0
        node._note_dial(target.raw.hex(), "fake://a-1", "timeout")
        node._dial_uri = _never_called
        assert await dial_due(node) == 0

    @pytest.mark.asyncio
    async def test_it_is_dialled_again_once_the_interval_has_passed(self):
        node = _node()
        target = _peer_id(4)
        node._routing.add(target, ["fake://a-1"])
        node._retry_interval = lambda uri: 1.0
        node._note_dial(target.raw.hex(), "fake://a-1", "timeout")
        node._dial_log[target.raw.hex()]["fake://a-1"]["at"] = time.monotonic() - 5
        dialled = []

        async def _spy(node_id, uri, timeout, **_):
            dialled.append(uri)
            return None
        node._dial_uri = _spy
        assert await dial_due(node) == 1
        assert dialled == ["fake://a-1"]

    @pytest.mark.asyncio
    async def test_a_node_already_linked_is_never_dialled(self):
        node = _node()
        target = _peer_id(5)
        node._routing.add(target, ["fake://a-1"])
        node._retry_interval = lambda uri: 1.0
        fake = FakeTransport()
        peer = await node._inject_peer(fake)
        peer.authenticated_id = target
        peer.session = object()
        node._dial_uri = _never_called
        assert await dial_due(node) == 0

    @pytest.mark.asyncio
    async def test_the_loop_survives_a_dial_that_explodes(self, monkeypatch):
        """Zero crash: a recovery loop that dies is a silent loss of recovery.
        We really run it, several times, with a medium that raises on every
        call."""
        monkeypatch.setattr(keeping, "_RETRY_TICK", 0.01)
        monkeypatch.setitem(links.RULES, links.MEDIUM,
                            replace(links.RULES[links.MEDIUM], gap=0.01))
        node = _node()
        node._routing.add(_peer_id(6), ["fake://a-1"])
        node._retry_interval = lambda uri: 0.0001
        calls = []

        async def _boom(node_id, uri, timeout):
            calls.append(uri)
            raise RuntimeError("the medium exploded")
        node._dial_uri = _boom
        node._running = True
        task = asyncio.create_task(node._links_loop())
        try:
            for _ in range(200):
                await asyncio.sleep(0.01)
                if len(calls) >= 3:
                    break
            assert len(calls) >= 3, calls
            assert not task.done()
        finally:
            node._running = False
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


async def _never_called(*args, **kwargs):
    raise AssertionError("nothing should have been dialled")


class TestPriorityAndBalance:
    """Choosing between a node's addresses: what the *medium* is worth (a
    priority the operator sets) and what the *address* measures, weighed by a
    single slider. One rule, in one place."""

    def test_the_shipped_priorities_are_the_ones_advertised(self):
        """TCP is the default preference. UDP is what reaches a node no
        listener can be opened to, which is worth having — but a datagram path
        loses where a stream does not, and a link losing probes is a link
        somebody ends up reconnecting by hand."""
        assert TCPTransport.setting("priority") == 0
        assert UDPTransport.setting("priority") == -10
        from src.spool_transport import SpoolTransport
        assert SpoolTransport.setting("priority") == -50
        assert (SpoolTransport.setting("priority")
                < UDPTransport.setting("priority")
                < TCPTransport.setting("priority"))

    def test_a_priority_is_bounded_both_ways(self):
        field = next(f for f in TCPTransport.OPTIONS if f["name"] == "priority")
        assert (field["min"], field["max"]) == (-254, 254)
        result = TCPTransport.configure({"priority": 900})
        assert "priority" in result["rejected"]
        assert TCPTransport.setting("priority") == 0

    def test_an_unknown_scheme_scores_last_rather_than_crashing(self):
        node = _node()
        assert node._transport_priority("nope://x:1") == 0
        assert node._transport_priority("not a uri") == -254

    def test_the_balance_is_refused_outside_zero_to_a_hundred(self):
        node = _node()
        for bad in (-1, 101, "half", None, 3.7e9):
            with pytest.raises(ValueError):
                node.set_transport_balance(bad)
        assert node.transport_balance == 50

    def test_at_zero_only_latency_counts(self):
        """The slider hard left: the medium's priority must change nothing at
        all, even between two very different transports."""
        node = _node()
        node.set_transport_balance(0)
        node._transport_priority = lambda uri: 254 if "fast" in uri else -254
        assert node._address_score("fast://a:1", 100.0) < node._address_score("slow://b:1", 5.0)

    def test_at_a_hundred_only_priority_counts(self):
        node = _node()
        node.set_transport_balance(100)
        node._transport_priority = lambda uri: 254 if "good" in uri else -254
        assert node._address_score("good://a:1", 900.0) > node._address_score("bad://b:1", 1.0)

    def test_an_address_never_measured_sits_in_the_middle(self):
        """"Never tried" is neither good news nor bad news."""
        node = _node()
        node.set_transport_balance(0)
        never = node._address_score("fake://a-1", None)
        assert node._address_score("fake://a-1", 1.0) > never
        assert node._address_score("fake://a-1", 500.0) < never

    def test_latency_curves_so_one_absurd_number_flattens_nothing(self):
        """A linear scale would let one 4 s reading crush every real difference
        between 5 and 50 ms."""
        node = _node()
        node.set_transport_balance(0)
        near = node._address_score("fake://a-1", 5.0) - node._address_score("fake://a-1", 50.0)
        far = node._address_score("fake://a-1", 4000.0) - node._address_score("fake://a-1", 4050.0)
        assert near > far * 50

    @pytest.mark.asyncio
    async def test_the_dial_order_follows_the_balance(self):
        node = _node()
        target = _peer_id(40)
        addresses = ["slow://a:1", "fast://b:2"]
        node._transport_priority = lambda uri: 200 if uri.startswith("slow") else 0
        node._note_dial(target.raw.hex(), "slow://a:1", "connected", elapsed=0.400)
        node._note_dial(target.raw.hex(), "fast://b:2", "connected", elapsed=0.004)
        node.set_transport_balance(0)
        assert node._preferred(addresses, target.raw.hex())[0] == "fast://b:2"
        node.set_transport_balance(100)
        assert node._preferred(addresses, target.raw.hex())[0] == "slow://a:1"

    def test_global_ipv6_still_breaks_a_tie(self):
        """The historical tie-break is not lost: at equal score, a global IPv6
        address stays reachable end to end."""
        node = _node()
        ordered = node._preferred(["fake://10.0.0.1:1", "fake://[2a01::1]:1"])
        assert ordered[0] == "fake://[2a01::1]:1"

    def test_the_scheme_order_shown_to_the_operator_is_the_real_one(self):
        """The console displays the order computed here, not a second
        implementation of the rule in JavaScript."""
        from src.tcp_transport import TCPServer, TCPTransport as T
        from src.udp_transport import UDPServer, UDPTransport as U
        from src.node import MeshNode
        from src.transport_manager import TransportManager
        manager = TransportManager()
        manager.register("tcp", T, TCPServer)
        manager.register("udp", U, UDPServer)
        node = MeshNode(transport_manager=manager)
        order = [entry["scheme"] for entry in node.transport_preference()]
        assert order == ["tcp", "udp"]          # 0 against -10
        try:
            U.configure({"priority": 200})
            assert [e["scheme"] for e in node.transport_preference()] == ["udp", "tcp"]
        finally:
            U.SETTINGS = {}

    @pytest.mark.asyncio
    async def test_a_manager_that_cannot_answer_never_stops_a_dial(self):
        """Zero crash: a third-party transport manager that does not implement
        `setting()` must score neutral, not take the dial down with it."""
        class Mute:
            def is_supported(self, scheme):
                return True

            def schemes(self):
                raise RuntimeError("no idea")
        node = _node()
        node._transport_manager = Mute()
        assert node._transport_priority("fake://a-1") == 0
        assert node._preferred(["fake://a-1", "fake://b-2"])
        assert node.transport_preference() == []

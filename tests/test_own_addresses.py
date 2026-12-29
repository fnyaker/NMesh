"""
Which addresses this node believes are its own, proves, and hands out.

An address used to be a string in a list and its proof a flag beside it. So the
proof vanished when STUN answered from another port and survived a change of
listening port; one peer could fill the list, or put its own address in it; and
a listener that never started was announced as if it had.

Each class below is one of those, seen from outside: what is announced, what an
invitation points at, what the node says about its listeners.
"""
import asyncio
import importlib.util
import os
import re
import socket
import struct

import pytest

from src import config, join_ticket
from src.net_monitor import NetMonitor
from src.node import (CHALLENGE, OBSERVED_ADDR, PUNCH_RELAY, REACH_PROBE,
                      REACH_PROBE_ACK, MeshNode, NodeID, _Peer)
from src.own_addresses import (HTTP, PEER, STUN, OwnAddresses,
                               decode_reach_answer, encode_reach_answer,
                               family_of, network_of, on_our_site,
                               parse_configured, plain_ip)
from src.packet import Packet
from src.mesh.codecs import _encode_punch_relay
from src.mesh.constants import (_CONFIGURED_ADDRS_MAX, _MAX_EXTRA_ADDRS,
                                _OWN_ADDR_NEWS_GAP, _OWN_ADDR_TTL, _PROOF_TTL,
                                _PROOFS_MAX)
from src.transports.manager import TransportManager
from src.transports.tcp import TCPServer, TCPTransport
from src.transports.udp import UDPServer, UDPTransport
from tests.conftest import FakeTransport, FakeUDPServer
from tests.integration import free_port

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OURS = "93.184.216.33"                 # what our own probes say we are
OUR_URI = f"tcp://{OURS}:9000"
V6 = "2606:2800:220:1::5"              # an interface of ours
V6_NEIGHBOUR = "2606:2800:220:1::9"    # the laptop beside us


class _Remote(FakeTransport):
    def __init__(self, ip) -> None:
        super().__init__()
        self.ip = ip

    def remote_ip(self):
        return self.ip


def _manager() -> TransportManager:
    manager = TransportManager()
    manager.register("tcp", TCPTransport, TCPServer)
    manager.register("udp", UDPTransport, UDPServer)
    return manager


def _node(listen=("tcp://0.0.0.0:9000",), local=("192.168.1.20",)) -> MeshNode:
    """A node that listens as far as it knows, with no socket behind it."""
    node = MeshNode(_manager())
    node._addresses = list(listen)
    node._local_ips = list(local)
    node._transport_manager.listening_uris = lambda: sorted(
        u for u in node._addresses if not u.startswith("udp"))
    node._transport_manager.reachability = lambda ctx: [
        row for u in node._addresses if u.startswith("tcp")
        for row in TCPServer().reachability(u, ctx)]
    return node


def _link(node, ip, number=0x11, uri="tcp://a:1") -> _Peer:
    peer = _Peer(_Remote(ip), is_client_side=True)
    peer.authenticated_id = NodeID(bytes([number]) * 20)
    peer.session = object()
    peer.remote_addr = uri
    node._peers.append(peer)
    return peer


def _probe_says(node, ip) -> None:
    """Our own HTTPS probe found this address."""
    node._on_network_change({"local_ips": node._local_ips, "public_ip": ip},
                            {"public_ip": (None, ip)})


def _proved(node) -> MeshNode:
    _probe_says(node, OURS)
    node._note_public_scheme("tcp")
    assert OUR_URI in node.advertised_uris()
    return node


async def _answer(node, peer, ok, scheme=b"tcp", tail=b"") -> None:
    node._note_reach_probe(peer.authenticated_id, scheme.decode())
    await node._handle_reach_probe_ack(peer, Packet.create(
        REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
        struct.pack("!BB", len(scheme), ok) + scheme + tail))


async def _observed(node, peer, ip) -> None:
    await node._handle_observed_addr(peer, Packet.create(
        OBSERVED_ADDR, peer.authenticated_id.raw, node.id.raw, ip.encode()))


def _tail(port, ip) -> bytes:
    return struct.pack("!H", port) + ip.encode("latin-1")


class TestNoiseDoesNotEraseTheProof:
    """I1, K2."""

    def test_a_stun_answer_from_another_port(self):
        node = _proved(_node())
        node._on_network_change({"local_ips": node._local_ips},
                                {"stun_addr": ((OURS, 1111), (OURS, 2222))})
        assert OUR_URI in node.advertised_uris()

    def test_a_check_that_only_found_the_internet_again(self):
        node = _proved(_node())
        node._on_network_change({"local_ips": node._local_ips},
                                {"internet": (False, True)})
        assert OUR_URI in node.advertised_uris()

    def test_a_container_bridge_coming_up(self):
        node = _proved(_node())
        after = ["192.168.1.20", "172.18.0.1"]
        node._on_network_change({"local_ips": after},
                                {"local_ips": (["192.168.1.20"], after)})
        assert OUR_URI in node.advertised_uris()

    async def test_the_monitor_reports_no_change_for_a_new_stun_port(self):
        ports = iter(range(40000, 50000))
        seen = []

        async def public_ip():
            return OURS

        async def stun():
            return OURS, next(ports)

        monitor = NetMonitor(lambda: ["192.168.1.20"], public_ip, stun,
                             lambda _status, changes: seen.append(set(changes)))
        await monitor._check()
        monitor._last_full_mono -= 10_000
        await monitor._check()
        assert monitor.full_checks == 2
        # What this machine holds is told first, before the slower probes run.
        assert seen == [{"local_ips"}, {"public_ip", "stun_addr", "internet"}]
        assert monitor.stun_addr == (OURS, 40001)


class TestARealMoveDropsIt:
    async def test_the_public_address_changed(self):
        node = _proved(_node())
        # Two peers still name the old one: they repeat what was true before.
        await _observed(node, _link(node, "93.184.216.44"), OURS)
        await _observed(node, _link(node, "1.1.1.1", 0x22), OURS)
        _probe_says(node, "93.184.216.99")
        uris = node.advertised_uris()
        assert OUR_URI not in uris and "tcp://93.184.216.99:9000" not in uris

    def test_the_interface_the_router_forwards_to_is_gone(self):
        node = _proved(_node())
        node._on_network_change({"local_ips": ["192.168.1.77"]},
                                {"local_ips": (["192.168.1.20"], ["192.168.1.77"])})
        assert OUR_URI not in node.advertised_uris()

    async def test_the_listening_port_changed(self):
        """K9: the proof was about the old port."""
        node = _proved(_node())
        await node.remove_listen("tcp://0.0.0.0:9000")
        node._addresses = ["tcp://0.0.0.0:9100"]
        assert f"tcp://{OURS}:9100" not in node.advertised_uris()
        node._addresses = ["tcp://0.0.0.0:9000"]
        assert OUR_URI not in node.advertised_uris()


class TestTheNeighbourIsNotTheInternet:
    """I2."""

    def test_a_global_ipv6_address_of_our_own_site(self):
        node = _node(local=["192.168.1.20", V6])
        assert node._off_our_networks(_link(node, V6_NEIGHBOUR)) is False
        assert node._off_our_networks(_link(node, "2606:4700:10::1")) is True

    def test_our_own_public_address_coming_back_to_us(self):
        node = _node()
        _probe_says(node, OURS)
        assert node._off_our_networks(_link(node, OURS)) is False
        assert node._off_our_networks(_link(node, "93.184.216.44")) is True

    async def test_one_peer_cannot_make_a_stranger_a_neighbour(self):
        node = _node()
        await _observed(node, _link(node, "93.184.216.44"), "93.184.216.55")
        assert node._off_our_networks(_link(node, "93.184.216.55", 0x22)) is True

    async def test_a_proof_over_ipv6_says_nothing_about_ipv4(self):
        node = _node(listen=["tcp://0.0.0.0:9000", "tcp://[::]:9000"],
                     local=["192.168.1.20", V6])
        _probe_says(node, OURS)
        peer = _link(node, "2606:4700:10::1")
        node._note_reach_probe(peer.authenticated_id, "tcp")
        node._note_inbound(peer)
        await node._handle_reach_probe_ack(peer, Packet.create(
            REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
            b"\x03\x01tcp"))
        assert OUR_URI not in node.advertised_uris()
        assert f"tcp://[{V6}]:9000" in node.public_endpoints()
        assert OUR_URI not in node.public_endpoints()


class TestAnAnswerToOurQuestion:
    """`REACH_PROBE_ACK`, spoiled one way at a time. The first case is the whole
    one, or the others would prove nothing."""

    ASKED = 9000

    @pytest.mark.parametrize("spoil, believed", [
        ("nothing", True), ("another port", False), ("too late", False),
        ("nobody asked", False), ("a medium we lack", False),
        ("cut short", False), ("not authenticated", False),
    ])
    async def test_only_the_answer_to_it_is_believed(self, spoil, believed):
        node = _node()
        node._inbound_schemes.clear()
        peer = _link(node, "93.184.216.44")
        scheme = b"ble" if spoil == "a medium we lack" else b"tcp"
        key = (peer.authenticated_id.raw, scheme.decode())
        node._note_reach_probe(peer.authenticated_id, scheme.decode())
        expiry, _port, at = node._reach_pending[key]
        node._reach_pending[key] = (0.0 if spoil == "too late" else expiry,
                                    self.ASKED, at)
        if spoil == "nobody asked":
            node._reach_pending.clear()
        payload = struct.pack("!BB", 3, 1) + scheme + _tail(
            9001 if spoil == "another port" else self.ASKED, OURS)
        packet = Packet.create(REACH_PROBE_ACK, peer.authenticated_id.raw,
                               node.id.raw,
                               payload[:1] if spoil == "cut short" else payload)
        if spoil == "not authenticated":
            peer.authenticated_id = None
        await node._handle_reach_probe_ack(peer, packet)
        assert bool(node._inbound_schemes) is believed

    @pytest.mark.parametrize("asker, may", [("93.184.216.44", True),
                                            ("192.168.1.9", False)])
    async def test_only_somebody_outside_may_say_we_are_unreachable(
            self, asker, may):
        node = _node()
        peer, denied = _link(node, asker), []
        node._own.deny = lambda *args, **kwargs: denied.append(args)
        node._note_reach_probe(peer.authenticated_id, "tcp")
        key = (peer.authenticated_id.raw, "tcp")
        expiry, _port, at = node._reach_pending[key]
        node._reach_pending[key] = (expiry, self.ASKED, at)
        await node._handle_reach_probe_ack(peer, Packet.create(
            REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
            struct.pack("!BB", 3, 0) + b"tcp"))
        assert bool(denied) is may

    @pytest.mark.parametrize("named", [True, False])
    async def test_the_address_it_dialled_is_learnt_as_its_word(self, named):
        node = _node()
        peer = _link(node, "93.184.216.44")
        node._note_reach_probe(peer.authenticated_id, "tcp")
        node._inbound_at["tcp"] = (float("inf"),) * 2
        await node._handle_reach_probe_ack(peer, Packet.create(
            REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
            struct.pack("!BB", 3, 1) + b"tcp"
            + (_tail(9000, OURS) if named else b"")))
        assert (OURS in node._own.external()) is named

    async def test_an_address_of_our_own_machine_is_no_news(self):
        node = _node(local=["192.168.1.20", OURS])
        await _observed(node, _link(node, "93.184.216.44"), OURS)
        assert not node._own.knows(OURS)


class TestWhoAnswersTheDialBack:
    """I3: two nodes behind one router share an address."""

    async def _asked_by(self, answering: MeshNode, asking: NodeID, port: int):
        """What a node says when ``asking`` wants ``port`` tried and it is
        ``answering`` that listens there."""
        tester = MeshNode(_manager())
        await answering.start([f"tcp://127.0.0.1:{port}"])
        peer = _link(tester, "127.0.0.1")
        peer.authenticated_id = asking
        try:
            await tester._handle_reach_probe(peer, Packet.create(
                REACH_PROBE, asking.raw, tester.id.raw,
                struct.pack("!BH", 3, port) + b"tcp"))
            for _ in range(500):
                if peer.transport.sent:
                    break
                await asyncio.sleep(0.01)
            return peer.transport.sent[0].payload
        finally:
            await tester.stop()
            await answering.stop()

    async def test_the_neighbour_answering_is_not_us_answering(self):
        neighbour = MeshNode(_manager())
        payload = await self._asked_by(neighbour, NodeID(b"\x42" * 20), free_port())
        assert payload[:5] == b"\x03\x00tcp"

    async def test_we_answer_and_it_says_so_in_a_form_older_nodes_read(self):
        node, port = MeshNode(_manager()), free_port()
        payload = await self._asked_by(node, node.id, port)
        assert payload[:5] == b"\x03\x01tcp"
        assert payload[5:] == _tail(port, "127.0.0.1")

    async def test_the_same_question_works_over_udp(self):
        node, tester = MeshNode(_manager()), MeshNode(_manager())
        await node.start([])
        await node.start_udp(0, "127.0.0.1")
        try:
            assert await tester._dial_back(
                "udp", "127.0.0.1", node.udp_port()) == node.id.raw
        finally:
            await tester.stop()
            await node.stop()

    async def test_an_older_node_saying_yes_is_held_against_our_listener(self):
        """It says yes when anybody picks up. If it was us, we saw it come in."""
        node = _node()
        _probe_says(node, OURS)
        peer = _link(node, "93.184.216.44")
        await _answer(node, peer, 1)
        assert OUR_URI not in node.advertised_uris()

    async def test_and_believed_when_it_did_come_in(self):
        node = _node()
        _probe_says(node, OURS)
        peer = _link(node, "93.184.216.44")
        node._note_reach_probe(peer.authenticated_id, "tcp")
        node._note_inbound(peer)
        await node._handle_reach_probe_ack(peer, Packet.create(
            REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
            b"\x03\x01tcp"))
        assert OUR_URI in node.advertised_uris()

    async def test_a_newer_node_lying_about_an_address_moves_nothing(self):
        """It really dialled us and claims it was at somebody else's address."""
        node = _node()
        _probe_says(node, OURS)
        peer = _link(node, "93.184.216.44")
        node._note_reach_probe(peer.authenticated_id, "tcp", 9000)
        node._note_inbound(peer)
        await node._handle_reach_probe_ack(peer, Packet.create(
            REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
            b"\x03\x01tcp" + _tail(9000, "93.184.216.77")))
        assert "tcp://93.184.216.77:9000" not in node.advertised_uris()
        assert node._autonat_due() is True       # …and we go on asking others


class TestMoreThanOneWitness:
    """S63, K9."""

    async def test_the_same_peer_is_not_asked_twice_running(self):
        node = _node()
        first, second = _link(node, "93.184.216.44"), _link(
            node, "1.2.3.4", 0x22)
        await node._autonat_round()
        await node._autonat_round()
        await node._autonat_round()
        asked = [sum(p.type == REACH_PROBE for p in peer.transport.sent)
                 for peer in (first, second)]
        assert sorted(asked) == [1, 2]

    async def test_two_failures_from_two_places_withdraw_the_address(self):
        node = _proved(_node())
        await _answer_no(node, _link(node, "93.184.216.44"))
        assert OUR_URI in node.advertised_uris()         # one node's word
        await _answer_no(node, _link(node, "1.1.1.1", 0x22))
        assert OUR_URI not in node.advertised_uris()

    async def test_two_identities_in_one_place_are_one_witness(self):
        node = _proved(_node())
        await _answer_no(node, _link(node, "93.184.216.44"))
        await _answer_no(node, _link(node, "93.184.216.45", 0x22))
        assert OUR_URI in node.advertised_uris()

    def test_a_proof_nobody_renews_expires(self, monkeypatch):
        import time as clock
        node = _proved(_node())
        now = clock.monotonic()
        monkeypatch.setattr("time.monotonic", lambda: now + 3 * 3600)
        node._own._clock = clock.monotonic
        assert OUR_URI not in node.advertised_uris()


async def _answer_no(node, peer) -> None:
    node._note_reach_probe(peer.authenticated_id, "tcp", 9000)
    await node._handle_reach_probe_ack(peer, Packet.create(
        REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw, b"\x03\x00tcp"))


class TestAPeersWordIsOnePeersWord:
    """S30, K1, F1, TB3, V2."""

    async def test_after_a_punch_the_other_nodes_address_is_not_ours(self):
        node = _node()
        node._udp_server = FakeUDPServer()
        peer = _link(node, "93.184.216.44")
        await node._handle_punch_relay(peer, Packet.create(
            PUNCH_RELAY, peer.authenticated_id.raw, node.id.raw,
            _encode_punch_relay(b"\x66" * 20, "", "93.184.216.77")))
        assert node._punch_pending                      # the punch did start
        node._note_public_scheme("tcp")
        assert not any("93.184.216.77" in u for u in node.advertised_uris())
        assert "93.184.216.77" not in node._own.external()

    async def test_eight_invented_addresses_do_not_push_ours_out(self):
        node = _node()
        liar = _link(node, "93.184.216.44")
        for n in range(100, 110):
            await _observed(node, liar, f"93.184.216.{n}")
        _probe_says(node, OURS)
        node._note_public_scheme("tcp")
        assert node.advertised_uris() == ["tcp://192.168.1.20:9000", OUR_URI]

    async def test_it_takes_two_networks_to_name_our_address(self):
        node = _node()
        node._note_public_scheme("tcp")
        await _observed(node, _link(node, "93.184.216.44"), OURS)
        await _observed(node, _link(node, "93.184.216.45", 0x22), OURS)
        assert OUR_URI not in node.advertised_uris()
        await _observed(node, _link(node, "1.1.1.1", 0x33), OURS)
        assert OUR_URI in node.advertised_uris()

    @pytest.mark.parametrize("ip", ["127.0.0.1", "0.0.0.0", "ff0e::1",
                                    "10.0.0.1", "169.254.1.1", "::1"])
    async def test_an_address_that_is_nobodys_is_refused(self, ip):
        node = _node()
        await _observed(node, _link(node, "93.184.216.44"), ip)
        assert node._own.external() == []

    async def test_inventing_addresses_does_not_keep_us_probing(self):
        """Each re-check is a request to services outside the mesh."""
        node = _node()
        pokes = []
        node._poke_net = lambda reason, **_kw: pokes.append(reason)
        liar = _link(node, "93.184.216.44")
        for n in range(100, 110):
            await _observed(node, liar, f"93.184.216.{n}")
        assert len(pokes) == 1


class TestWhichRelayAnInvitationNames:
    """I5, K8."""

    def _relay(self, node, number, uris, dialled="tcp://a:1"):
        peer = _link(node, "93.184.216.44", number, dialled)
        node._book[peer.authenticated_id] = list(uris)
        return peer

    def _with_book(self):
        node = _node()
        node._book = {}
        node._known_addresses = lambda node_id: node._book.get(node_id, [])
        node.peer_announces = lambda *_a: True
        return node

    def test_a_docker_address_in_front_does_not_hide_the_public_one(self):
        node = self._with_book()
        self._relay(node, 0x21, ["tcp://172.17.0.2:9000", OUR_URI])
        assert [row[1:] for row in node._rendezvous_candidates()] == [(OURS, "9000")]

    def test_a_private_relay_is_not_offered_beside_a_public_one(self):
        node = self._with_book()
        self._relay(node, 0x21, ["tcp://172.17.0.2:9000"])
        self._relay(node, 0x22, [OUR_URI])
        assert [row[1:] for row in node._rendezvous_candidates()] == [(OURS, "9000")]

    def test_the_address_we_did_reach_it_at_comes_first(self):
        node = self._with_book()
        works = "tcp://93.184.216.50:9000"
        self._relay(node, 0x21, [OUR_URI, works], dialled=works)
        assert [row[1] for row in node._rendezvous_candidates()] == ["93.184.216.50"]

    def test_a_lan_only_network_still_has_its_relay(self):
        node = self._with_book()
        self._relay(node, 0x21, ["tcp://192.168.1.7:9000"])
        assert [row[1] for row in node._rendezvous_candidates()] == ["192.168.1.7"]


class TestTheFirstNodeOfAServer:
    """F2: nobody is there to prove anything yet."""

    async def test_an_address_our_own_interface_holds_is_offered_untried(self):
        node = _node(local=[OURS, "172.17.0.1"])
        ticket = await node.issue_join_ticket(600)
        assert join_ticket.decode(ticket["ticket"])["uri"] == OUR_URI
        assert ticket["scope"] == "world" and ticket["confirmed"] is False

    async def test_before_a_bridge_the_laptop_beside_us_proved(self):
        node = _node(local=[OURS, "172.17.0.1"])
        node._inbound_schemes.add("tcp")
        assert (await node.issue_join_ticket(600))["uri"] == OUR_URI

    async def test_an_address_we_only_heard_of_is_still_not(self):
        node = _node()
        _probe_says(node, OURS)
        ticket = await node.issue_join_ticket(600)
        assert ticket["uri"] == "tcp://192.168.1.20:9000"
        assert ticket["scope"] == "lan" and ticket["confirmed"] is False


class TestTheOperatorsWord:
    """I6."""

    async def test_it_is_announced_and_offered_as_untried(self):
        node = _node(local=["172.17.0.2"],
                     listen=["tcp://0.0.0.0:9000", "udp://0.0.0.0:9001"])
        node.set_public_addresses(OURS)
        uris = node.advertised_uris()
        assert OUR_URI in uris and f"udp://{OURS}:9001" in uris
        assert node.public_endpoints() == []            # nobody has dialled it
        ticket = await node.issue_join_ticket(600)
        assert ticket["uri"] == OUR_URI and ticket["confirmed"] is False
        row = next(r for r in node.reachability() if r["address"] == OUR_URI)
        assert row["source"] == "configured" and row["scope"] == "world"

    async def test_the_outside_port_is_what_gets_proved(self):
        node = _node(local=["172.17.0.2"])
        node.set_public_addresses(f"{OURS}:19000")
        assert f"tcp://{OURS}:19000" in node.advertised_uris()
        peer = _link(node, "93.184.216.144")
        await node.probe_reachability()
        probe = next(p for p in peer.transport.sent if p.type == REACH_PROBE)
        assert struct.unpack("!H", probe.payload[1:3]) == (19000,)
        node._note_inbound(peer)
        await node._handle_reach_probe_ack(peer, Packet.create(
            REACH_PROBE_ACK, peer.authenticated_id.raw, node.id.raw,
            b"\x03\x01tcp" + _tail(19000, OURS)))
        assert node.public_endpoints() == [f"tcp://{OURS}:19000"]

    async def test_a_lan_address_serves_a_lan(self):
        node = _node(local=["172.17.0.2"])
        node.set_public_addresses("192.168.1.5")
        ticket = await node.issue_join_ticket(600)
        assert ticket["uri"] == "tcp://192.168.1.5:9000" and ticket["scope"] == "lan"

    @pytest.mark.parametrize("raw, kept", [
        ("", ""), ("203.0.113.5", "203.0.113.5"),
        (" 203.0.113.5:9443 , Node.Example.org ", "203.0.113.5:9443, node.example.org"),
        ("[2001:db8::1]:9000", "[2001:db8::1]:9000"),
        ("2001:db8::1", "2001:db8::1"), ("[2001:db8::1]", "2001:db8::1"),
        ("node.example.org:443", "node.example.org:443"),
    ])
    def test_what_the_setting_takes(self, raw, kept):
        value = config.validate("public_address", raw)
        assert value == kept
        assert config.validate("public_address", value) == kept
        node = _node()
        assert ", ".join(node.set_public_addresses(value)) == kept

    @pytest.mark.parametrize("raw", [
        "127.0.0.1", "0.0.0.0", "::", "::1", "ff0e::1", "169.254.1.1",
        "fe80::1", "203.0.113.5:0", "203.0.113.5:99999", "203.0.113.5:x",
        "300.1.1.1", "tcp://203.0.113.5:9000", "a b", "-x.org", "[203.0.113.5",
        "localhost", "host_name", ",".join(f"203.0.113.{n}" for n in range(9)),
    ])
    def test_what_it_refuses(self, raw):
        with pytest.raises(config.ConfigError):
            config.validate("public_address", raw)

    def test_the_two_bounds_agree(self):
        assert config.MAX_PUBLIC_ADDRESSES == _CONFIGURED_ADDRS_MAX

    def test_docker_publishes_udp_and_passes_the_address_on(self):
        def read(name):
            with open(os.path.join(ROOT, "docker", name), encoding="utf-8") as f:
                return f.read()
        assert re.search(r'^\s+- "9001:9001/udp"', read("docker-compose.yml"), re.M)
        assert "NMESH_PUBLIC_ADDRESS" in read("docker-compose.yml")
        assert '--public-address "$NMESH_PUBLIC_ADDRESS"' in read("entrypoint.sh")
        assert "9001/udp" in read("Dockerfile")


class TestOnlyFamiliesWeListenOn:
    """I24."""

    def test_an_ipv4_listener_announces_no_ipv6_address(self):
        node = _node(local=["192.168.1.20", V6])
        assert node.advertised_uris() == ["tcp://192.168.1.20:9000"]
        assert all("[" not in r["address"] for r in node.reachability())

    def test_an_ipv6_listener_announces_no_ipv4_address(self):
        node = _node(listen=["tcp://[::]:9000"], local=["192.168.1.20", V6])
        assert node.advertised_uris() == [f"tcp://[{V6}]:9000"]


class TestAListenerThatDidNotStart:
    """I20, K11, C2, C3, T12."""

    def _taken(self, kind):
        held = socket.socket(socket.AF_INET, kind)
        held.bind(("127.0.0.1", 0))
        if kind == socket.SOCK_STREAM:
            held.listen()
        return held, held.getsockname()[1]

    def _launcher(self):
        spec = importlib.util.spec_from_file_location(
            "nmesh_node_module_own", os.path.join(ROOT, "scripts", "nmesh_node.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    async def test_a_taken_tcp_port_is_reported_and_can_be_retried(self):
        held, port = self._taken(socket.SOCK_STREAM)
        uri, free = f"tcp://127.0.0.1:{port}", f"tcp://127.0.0.1:{free_port()}"
        node = MeshNode(_manager())
        try:
            await node.start([uri, free])
            snap = await node.console_snapshot()
            assert snap["running"] and snap["listening"] == [free]
            assert uri not in snap["advertised"]
            (failure,) = snap["listen_failures"]
            assert failure["uri"] == uri and "in use" in failure["reason"]
            assert any(uri in a["summary"] for a in snap["alerts"]["alerts"])
            banner = "\n".join(self._launcher()._listener_lines(node))
            assert f"Listening     : {free}" in banner
            assert f"Listening     : {uri}" not in banner
            assert f"NOT LISTENING : {uri}" in banner

            assert await node.retry_listeners() == 0
            held.close()
            assert await node.retry_listeners() == 1
            assert node.listen_failures() == []
            assert uri in node.advertised_uris()
        finally:
            held.close()
            await node.stop()

    async def test_the_node_retries_by_itself(self, monkeypatch):
        monkeypatch.setattr("src.node._LISTEN_RETRY_MIN", 0.02, raising=False)
        held, port = self._taken(socket.SOCK_STREAM)
        uri = f"tcp://127.0.0.1:{port}"
        node = MeshNode(_manager())
        try:
            await node.start([uri])
            held.close()
            for _ in range(300):
                if uri in node.listening_uris():
                    break
                await asyncio.sleep(0.02)
            assert uri in node.listening_uris()
        finally:
            held.close()
            await node.stop()

    async def test_a_taken_udp_port_neither_stops_the_node_nor_blocks_a_retry(self):
        held, port = self._taken(socket.SOCK_DGRAM)
        node = MeshNode(_manager())
        await node.start([])
        try:
            with pytest.raises(OSError):
                await node.start_udp(port, "127.0.0.1")
            assert node._udp_server is None
            with pytest.raises(ValueError, match=str(port)):
                node_start = node.start_udp
                node.start_udp = lambda p: node_start(p, "127.0.0.1")
                await node.console_start_udp(port)
            node.start_udp = node_start
            held.close()
            await node.start_udp(port, "127.0.0.1")
            assert node.udp_port() == port
        finally:
            held.close()
            await node.stop()

    async def test_the_launcher_starts_a_node_whose_udp_port_is_taken(self):
        held = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        held.bind(("0.0.0.0", 0))
        port = held.getsockname()[1]
        node = MeshNode(_manager())
        launcher = self._launcher()
        await node.start([])
        try:
            await launcher._start_udp(node, port)
            banner = "\n".join(launcher._listener_lines(node))
            assert f"NOT LISTENING : udp://0.0.0.0:{port}" in banner
            assert "nothing" in banner
            assert not any(u.startswith("udp") for u in node.advertised_uris())
            assert (await node.console_snapshot())["listen_failures"]
        finally:
            held.close()
            await node.stop()

    async def test_a_listener_nobody_wants_any_more_is_forgotten(self):
        held, port = self._taken(socket.SOCK_STREAM)
        uri = f"tcp://127.0.0.1:{port}"
        node = MeshNode(_manager())
        try:
            await node.start([uri])
            assert await node.remove_listen(uri) is True
            assert node.listen_failures() == []
        finally:
            held.close()
            await node.stop()


class TestTheUdpProof:
    """A datagram gets through our NAT to where we have been sending."""

    def test_a_peer_we_talk_udp_with_is_not_asked_about_udp(self):
        node = _node(listen=[])
        node._udp_server, node._udp_listen_uri = FakeUDPServer(), "udp://0.0.0.0:9001"
        node._addresses = ["udp://0.0.0.0:9001"]
        over_udp = _link(node, "93.184.216.44", uri="udp://93.184.216.44:9001")
        assert node._autonat_targets(over_udp) == []
        over_tcp = _link(node, "93.184.216.55", 0x22)
        assert node._autonat_targets(over_tcp) == [("udp", 9001)]


class TestTheAnswerOnTheWire:
    def test_both_forms_are_read(self):
        assert decode_reach_answer(b"\x03\x01tcp") == ("tcp", True, 0, "")
        raw = encode_reach_answer("tcp", True, 9000, OURS)
        assert decode_reach_answer(raw) == ("tcp", True, 9000, OURS)
        # What an older node does with ours.
        assert raw[2:2 + raw[0]] == b"tcp" and raw[1] == 1

    @pytest.mark.parametrize("raw", [b"", b"\x03", b"\x03\x01", b"\x09\x01tcp",
                                     b"\x00\x01", b"\x03\x01\xff\xfe\xfd"])
    def test_nonsense_is_nothing(self, raw):
        assert decode_reach_answer(raw) is None


def test_every_table_is_bounded():
    own = OwnAddresses()
    own.learn(OURS, HTTP)
    for n in range(200):
        own.learn(f"93.184.216.{n}", PEER, by=bytes([n]) * 20, network=str(n))
        own.prove("tcp", n, 4, ip=OURS)
    assert len(own.external()) <= _MAX_EXTRA_ADDRS + 1
    assert own.external()[0] == OURS
    assert len(own._proofs) == _PROOFS_MAX


# -- the table itself, on a clock of its own --------------------------------

ELSEWHERE = "93.184.216.99"
THIRD = "93.184.216.77"
OTHER_V6 = "2606:4700:10::1"
A, B = b"\xaa" * 20, b"\xbb" * 20
TCP4 = ("tcp", 9000, 4)


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def own(clock):
    return OwnAddresses(clock)


def _held(own) -> list:
    """``(scheme, port, address)`` of every proof, oldest first."""
    return [(k[0], k[1], k[3]) for k in own._proofs]


@pytest.mark.parametrize("text, ip, family, network", [
    (OURS, OURS, 4, "93.184.216.0/24"),
    ("::ffff:" + OURS, OURS, 4, "93.184.216.0/24"),
    (f"[{V6}]", V6, 6, "2606:2800:220::/48"),
    ("192.168.1.20", "192.168.1.20", 4, "local"),
    ("fe80::1%eth0", "fe80::1", 6, "local"),
    (OURS + "%" + "z" * (63 - len(OURS)), OURS, 4, "93.184.216.0/24"),   # 64 long
    (OURS + "%" + "z" * (64 - len(OURS)), "", 0, "local"),               # 65
    ("nobody", "", 0, "local"), ("", "", 0, "local"), (None, "", 0, "local"),
])
def test_reading_one_address(text, ip, family, network):
    assert plain_ip(text) == ip
    assert family_of(ip) == family
    assert network_of(text) == network


@pytest.mark.parametrize("ip, local, external, ours", [
    (OURS, [], [OURS], True),
    (OURS, [OURS], [], True),
    (OURS, ["192.168.1.20"], [ELSEWHERE], False),
    (V6_NEIGHBOUR, ["not an address", "192.168.1.20", V6], [], True),
    (V6_NEIGHBOUR, ["not an address", "192.168.1.20", OTHER_V6], [], False),
])
def test_what_is_on_our_site(ip, local, external, ours):
    assert on_our_site(ip, local, external) is ours


@pytest.mark.parametrize("raw, answer", [
    (b"\x01\x01t", ("t", True, 0, "")),                     # the shortest there is
    (b"\x03\x02tcp", ("tcp", False, 0, "")),                # only 1 is a yes
    (b"\x00\x01tcp", None),
    (b"\x10\x01" + b"s" * 16, ("s" * 16, True, 0, "")),
    (b"\x11\x01" + b"s" * 17, None),
    (b"\x03\x01tcp\x23", ("tcp", True, 0, "")),
    (b"\x03\x01tcp" + _tail(9000, ""), ("tcp", True, 0, "")),
    (b"\x03\x01tcp" + _tail(9000, "x"), ("tcp", True, 0, "")),
    (b"\x03\x01tcp" + _tail(9000, "1::"), ("tcp", True, 9000, "1::")),
    (b"\x03\x01tcp" + _tail(9000, "nobody"), ("tcp", True, 0, "")),
    (b"\x03\x01tcp" + _tail(9000, "::ffff:" + OURS), ("tcp", True, 9000, OURS)),
    (b"\x03\x01tcp" + _tail(9000, "\xff"), None),
    (b"\x03\x01tcp" + _tail(9000, OURS + "%" + "z" * (44 - len(OURS))),
     ("tcp", True, 9000, OURS)),                            # 45 of text: the most
    (b"\x03\x01tcp" + _tail(9000, OURS + "%" + "z" * (45 - len(OURS))),
     ("tcp", True, 0, "")),
])
def test_what_a_peers_answer_says(raw, answer):
    assert decode_reach_answer(raw) == answer


@pytest.mark.parametrize("text, entries", [
    (None, []), ("", []), (" , ,", []), (":9000", []),
    ("::FFFF:203.0.113.5", [("203.0.113.5", None)]),
    ("2001:DB8:0::1", [("2001:db8::1", None)]),
    ("[2001:DB8:0::1]:9000", [("2001:db8::1", 9000)]),
    ("[2001:DB8:0::1]", [("2001:db8::1", None)]),
    ("node.example.org", [("node.example.org", None)]),
    ("node.example.org:65535,node.example.org:1",
     [("node.example.org", 65535), ("node.example.org", 1)]),
    ("203.0.113.5,203.0.113.5,203.0.113.5:80",
     [("203.0.113.5", None), ("203.0.113.5", 80)]),
    # A port that is not one drops its entry, never the others.
    *((f"203.0.113.5:{port},203.0.113.6", [("203.0.113.6", None)])
      for port in ("0", "65536", "", "x", "-1", "\u00b2", "\u0661", "9" * 5000)),
    (",".join(f"203.0.113.{n}" for n in range(20)),
     [(f"203.0.113.{n}", None) for n in range(_CONFIGURED_ADDRS_MAX)]),
])
def test_the_setting_is_read_entry_by_entry(text, entries):
    assert parse_configured(text) == entries


class TestWhatIsNews:
    """`learn` says when an address deserves a check, and moves the revision
    when an answer may have changed, not otherwise."""

    @pytest.mark.parametrize("steps", [
        # (seconds later, address, source, by, news)
        [(0, "192.168.1.20", HTTP, b"", False), (0, "nobody", PEER, A, False)],
        [(0, OURS, HTTP, b"", True), (1, ELSEWHERE, HTTP, b"", True)],
        [(0, OURS, PEER, A, True), (1, OURS, PEER, B, False)],
        # One peer is heard once per gap, counted from what was news.
        [(0, OURS, PEER, A, True), (_OWN_ADDR_NEWS_GAP - 1, ELSEWHERE, PEER, A, False),
         (1, THIRD, PEER, A, True), (1, OURS, PEER, A, False)],
        # What expired is news again.
        [(0, OURS, HTTP, b"", True), (_OWN_ADDR_TTL, OURS, HTTP, b"", True)],
    ])
    def test_news(self, own, clock, steps):
        for later, ip, source, by, news in steps:
            clock.now += later
            assert own.learn(ip, source, by=by) is news

    @pytest.mark.parametrize("ip, network, moves", [
        (OURS, "one", False), (OURS, "two", True), (ELSEWHERE, "one", True)])
    def test_the_revision(self, own, ip, network, moves):
        own.learn(OURS, PEER, by=A, network="one")
        before = own.revision
        own.learn(ip, PEER, by=A, network=network)
        assert (own.revision != before) is moves

    def test_a_witness_that_moved_network_counts_from_where_it_is(self, own):
        own.learn(OURS, PEER, by=A, network="one")
        own.learn(OURS, PEER, by=B, network="one")
        assert not own.vouched(OURS)
        own.learn(OURS, PEER, by=B, network="two")
        assert own.vouched(OURS)

    def test_our_own_probes_come_first_and_each_address_once(self, own):
        own.learn(ELSEWHERE, PEER, by=A)
        own.learn(OURS, HTTP)
        own.learn(OURS, STUN)
        assert own.external() == [OURS, ELSEWHERE]
        assert own.seen_by(A) == ELSEWHERE and own.seen_by(B) == ""


class TestAMove:
    def _settled(self, own):
        """Proofs about the old address, another one, and IPv6 unbound."""
        own.prove("tcp", 9000, 6)
        own.learn(OURS, HTTP, network="one")
        own.learn(OURS, STUN)
        own.learn(OURS, PEER, by=A)
        own.learn(THIRD, PEER, by=B)
        own.prove(*TCP4, ip=OURS)
        own.prove(*TCP4, ip=THIRD)

    @pytest.mark.parametrize("ip, source, by, external, proofs", [
        (ELSEWHERE, HTTP, b"", [ELSEWHERE, THIRD], ["", THIRD]),
        # A peer changing its mind is no move of ours; nor is one address
        # repeated by a probe that came another way.
        (ELSEWHERE, PEER, A, [OURS, THIRD, ELSEWHERE], ["", OURS, THIRD]),
        (OURS, HTTP, b"", [OURS, THIRD], ["", OURS, THIRD]),
    ])
    def test_what_a_move_takes_with_it(self, own, ip, source, by, external, proofs):
        self._settled(own)
        own.learn(ip, source, by=by, network="two")
        assert own.external() == external
        assert [address for _s, _p, address in _held(own)] == proofs

    @pytest.mark.parametrize("before, after, fell", [
        (["192.168.1.20"], [], True),              # where the path ended
        ([OURS], [], True),                        # the address proved
        (["172.18.0.1"], [], False), ([], ["172.18.0.1"], False),
        ([V6], [], False), ([""], [], False),
    ])
    def test_an_interface_gone(self, own, before, after, fell):
        own.learn(OURS, HTTP)
        own.learn(OURS, PEER, by=A)
        own.prove(*TCP4, ip=OURS, local_ips=[V6, "192.168.1.20"])
        own.prove("tcp", 9001, 4, ip=ELSEWHERE)    # rests on nothing we hold
        revision = own.revision
        assert own.interfaces_changed(before, after) is fell
        assert (own.revision != revision) is fell
        assert own.external() == [OURS]            # our probe's word stays
        assert own.seen_by(A) == ("" if fell else OURS)
        assert (("tcp", 9000, OURS) in _held(own)) is not fell
        assert ("tcp", 9001, ELSEWHERE) in _held(own)


class TestWhatAProofIsAbout:
    @pytest.mark.parametrize("configured, seen, local, bound", [
        ([], [], [], ""),
        ([], [(OURS, HTTP, b"")], [], OURS),
        ([], [(OURS, PEER, A)], [], ""),                      # one peer's word
        ([], [(V6, HTTP, b""), (OURS, HTTP, b"")], [], OURS),
        ([], [(OURS, HTTP, b"")], [V6, "192.168.1.20", ELSEWHERE], ELSEWHERE),
        ([(V6, None), ("192.168.1.20", None), (THIRD, 80)],
         [(OURS, HTTP, b"")], [ELSEWHERE], THIRD),
        ([(V6, None), ("192.168.1.20", None)], [(OURS, HTTP, b"")], [], OURS),
    ])
    def test_unsaid_it_is_the_address_a_stranger_would_dial(
            self, own, configured, seen, local, bound):
        own.configure(configured)
        for ip, source, by in seen:
            own.learn(ip, source, by=by)
        own.prove(*TCP4, local_ips=local)
        assert _held(own) == [("tcp", 9000, bound)]

    def test_one_that_came_first_takes_the_address_of_its_family(self, own):
        own.prove(*TCP4)
        own.prove("tcp", 9000, 6)
        own.learn(OURS, HTTP)
        assert sorted(_held(own)) == [("tcp", 9000, ""), ("tcp", 9000, OURS)]
        assert own.is_proved("tcp", 9000, OURS)
        own.learn(V6, HTTP)
        assert not own.is_proved("udp", 9000, V6)
        assert _held(own) == [("tcp", 9000, OURS), ("tcp", 9000, V6)]

    def test_only_the_address_it_names_is_proved(self, own):
        own.configure([(OURS, None), (ELSEWHERE, None), ("", None)])
        own.prove(*TCP4, ip=ELSEWHERE)
        assert own.is_proved("tcp", 9000, ELSEWHERE)
        assert not own.is_proved("tcp", 9000, OURS)
        assert own.is_proved("tcp", 9000, "nobody") is False
        assert not own.is_proved("tcp", 9001, ELSEWHERE)

    def test_naming_none_it_covers_the_best_alone(self, own):
        own.prove(*TCP4)
        own.configure([(OURS, None), (ELSEWHERE, None), ("", None)])
        assert own.is_proved("tcp", 9000, OURS)
        assert not own.is_proved("tcp", 9000, ELSEWHERE)
        assert own.is_proved("tcp", 9000, "nobody") is False

    def test_its_age_counts_for_its_own_listener_when_vouched_for(self, own, clock):
        own.prove(*TCP4, ip=OURS)
        clock.now += 5
        assert own.proof_age(*TCP4) is None
        assert own.proof_age(*TCP4, local_ips=[OURS]) == 5
        own.learn(OURS, HTTP)
        assert own.proof_age(*TCP4) == 5
        for other in (("udp", 9000, 4), ("tcp", 9001, 4), ("tcp", 9000, 6)):
            assert own.proof_age(*other) is None

    @pytest.mark.parametrize("asked, ip, falls", [
        (TCP4, OURS, True), (TCP4, "", True), (TCP4, ELSEWHERE, False),
        (("tcp", 9001, 4), OURS, False), (("udp", 9000, 4), "", False),
        (("tcp", 9000, 6), "", False),
    ])
    def test_a_refusal_is_about_what_was_tried(self, own, asked, ip, falls):
        own.prove(*TCP4, ip=OURS)
        revision = own.revision
        assert own.deny(*asked, ip=ip, network="one") is False
        assert own.deny(*asked, ip=ip, network="two") is falls
        assert _held(own) == ([] if falls else [("tcp", 9000, OURS)])
        assert (own.revision != revision) is falls

    def test_a_refusal_naming_an_address_reaches_a_proof_naming_none(self, own):
        own.prove(*TCP4)
        assert [own.deny(*TCP4, ip=OURS, network=n) for n in "ab"] == [False, True]

    def test_proving_again_renews_it(self, own):
        for port in range(_PROOFS_MAX):
            assert own.prove("tcp", port, 4, ip=OURS) is True
        own.deny("tcp", 1, 4, network="one")
        assert own.prove("tcp", 1, 4, ip=OURS) is False
        assert len(_held(own)) == _PROOFS_MAX           # pushed nobody out
        assert own.deny("tcp", 1, 4, network="two") is False
        own.prove("tcp", _PROOFS_MAX, 4, ip=OURS)
        assert [port for _s, port, _ip in _held(own)] == [
            *range(2, _PROOFS_MAX), 1, _PROOFS_MAX]     # the oldest goes first

    @pytest.mark.parametrize("wanted, kept", [
        ([("tcp", 9000), ("udp", 1)], True), ([("tcp", 9001)], False)])
    def test_a_listener_that_is_gone(self, own, wanted, kept):
        own.prove(*TCP4, ip=OURS)
        revision = own.revision
        own.keep_only(wanted)
        assert bool(_held(own)) is kept
        assert (own.revision == revision) is kept


class TestWhatExpires:
    """Every reader lets go at the very moment, whoever asks first."""

    @pytest.mark.parametrize("read, during, after", [
        (lambda own: own.external(), [ELSEWHERE], []),
        (lambda own: own.seen_by(A), ELSEWHERE, ""),
        (lambda own: own.knows(ELSEWHERE), True, False),
        (lambda own: len(own.describe()), 2, 1),
    ])
    def test_an_address(self, own, clock, read, during, after):
        own.configure([(OURS, None)])
        own.learn(ELSEWHERE, PEER, by=A)
        clock.now += _OWN_ADDR_TTL - 1
        assert read(own) == during
        clock.now += 1
        assert read(own) == after
        assert own.knows(OURS)

    @pytest.mark.parametrize("read, during, after", [
        (lambda own: own.is_proved("tcp", 9000, OURS), True, False),
        (lambda own: own.proof_age(*TCP4), _PROOF_TTL - 1, None),
        (lambda own: len(own.describe()[0]["proofs"]), 1, 0),
    ])
    def test_a_proof(self, own, clock, read, during, after):
        own.configure([(OURS, None)])
        own.prove(*TCP4, ip=OURS)
        clock.now += _PROOF_TTL - 1
        assert read(own) == during
        clock.now += 1
        assert read(own) == after

    @pytest.mark.parametrize("act, live, expired", [
        (lambda own: own.prove(*TCP4, ip=OURS), False, True),
        (lambda own: own.deny(*TCP4, network="two"), True, False),
    ])
    @pytest.mark.parametrize("late", [False, True])
    def test_acting_on_one(self, own, clock, act, live, expired, late):
        own.prove(*TCP4, ip=OURS)
        own.deny(*TCP4, network="one")
        clock.now += _PROOF_TTL if late else 1
        assert act(own) is (expired if late else live)

    @pytest.mark.parametrize("renew, ttl", [
        (lambda own: own.learn(OURS, HTTP), _OWN_ADDR_TTL),
        (lambda own: own.prove(*TCP4, ip=OURS), _PROOF_TTL),
    ])
    def test_renewed_nothing_changes_until_its_new_term(self, own, clock, renew, ttl):
        renew(own)
        revision = own.revision
        clock.now += ttl / 2
        renew(own)
        clock.now += ttl / 2
        assert own.revision == own.revision == revision
        clock.now += ttl / 2
        assert own.revision != revision


def test_what_the_operator_wrote_is_spelt_for_each_listener(own):
    revision = own.revision
    own.configure([(OURS, None), (V6, 19000)])
    assert own.revision != revision
    assert own.configured_uris("tcp", 9000) == [OUR_URI, f"tcp://[{V6}]:19000"]
    assert own.configured_uris("udp", 9001) == [f"udp://{OURS}:9001"]
    assert own.configured_port("tcp") == 19000
    assert own.configured_port("udp") is None
    own.configure([(OURS, None)])
    assert own.configured_port("tcp") is None


def test_the_table_a_person_reads(own, clock):
    own.configure([(ELSEWHERE, 19000)])
    own.learn(OURS, HTTP)
    own.learn(THIRD, PEER, by=A)
    own.prove(*TCP4, ip=OURS, by=B)
    clock.now += 7
    proof = {"scheme": "tcp", "port": 9000, "age": 7.0, "by": B.hex()}
    keys = ("address", "port", "source", "by", "vouched", "proofs")
    assert [tuple(row[k] for k in keys) for row in own.describe()] == [
        (ELSEWHERE, 19000, "configured", "", True, []),
        (OURS, None, "http", "", True, [proof]),
        (THIRD, None, "peer", A.hex(), False, []),
    ]

"""
Transport-agnostic reachability model (step 1).

Reachability is how the core learns, without knowing any concrete transport,
whether a node can serve as a relay and by which audience. Each transport
classifies its own addresses into descriptors (transport/scope/anchor); the
core only aggregates. These tests cover the IP classifier (the anchor that
separates two identical LAN ranges behind different public IPs), the passive
"someone reached us" confirmation signal, and the relay-capable derivation.
Pure observability — no network behaviour changes.
"""
import json

import pytest

from src.ip_utils import ip_reachability, _is_global_ip
from src.node import MeshNode
from src.node_id import NodeID
from src.crypto import SessionKey
from tests.conftest import make_manager, make_node
from tests.network_kit import v1_link


class TestIPClassifier:
    def test_public_ip_is_world(self):
        descs = ip_reachability("tcp", "tcp://0.0.0.0:9000",
                                local_ips=["8.8.8.8"], public_addrs=[],
                                confirmed=True)
        assert len(descs) == 1
        d = descs[0]
        assert d["scope"] == "world" and d["transport"] == "tcp"
        assert d["address"] == "tcp://8.8.8.8:9000"
        assert d["confirmed"] is True

    def test_discovered_public_addr_is_world(self):
        descs = ip_reachability("udp", "udp://0.0.0.0:9001",
                                local_ips=["192.168.1.5"],
                                public_addrs=["1.1.1.1"], confirmed=False)
        scopes = {d["scope"] for d in descs}
        assert scopes == {"world", "lan"}
        world = next(d for d in descs if d["scope"] == "world")
        assert world["address"] == "udp://1.1.1.1:9001"

    def test_lan_is_anchored_by_public_ip(self):
        # The crux: an identical 192.168.x range behind a DIFFERENT public IP is
        # a DIFFERENT audience — the anchor carries the public IP.
        mine = ip_reachability("tcp", "tcp://0.0.0.0:9000",
                               local_ips=["192.168.0.10"],
                               public_addrs=["8.8.8.8"], confirmed=False)
        neigh = ip_reachability("tcp", "tcp://0.0.0.0:9000",
                                local_ips=["192.168.0.10"],
                                public_addrs=["1.1.1.1"], confirmed=False)
        lan_mine = next(d for d in mine if d["scope"] == "lan")
        lan_neigh = next(d for d in neigh if d["scope"] == "lan")
        assert lan_mine["anchor"] == "8.8.8.8"
        assert lan_neigh["anchor"] == "1.1.1.1"
        assert lan_mine["anchor"] != lan_neigh["anchor"]  # distinct audiences

    def test_private_without_public_has_empty_anchor(self):
        descs = ip_reachability("tcp", "tcp://0.0.0.0:9000",
                                local_ips=["10.0.0.2"], public_addrs=[],
                                confirmed=False)
        assert descs[0]["scope"] == "lan" and descs[0]["anchor"] == ""

    def test_loopback_is_lan_not_world(self):
        descs = ip_reachability("tcp", "tcp://127.0.0.1:9000",
                                local_ips=["127.0.0.1"], public_addrs=[],
                                confirmed=False)
        assert all(d["scope"] != "world" for d in descs)

    def test_link_local_is_no_audience(self):
        """The rule the listener's expansion already followed: without this
        machine's zone id, nobody can dial a link-local address."""
        descs = ip_reachability("tcp", "tcp://0.0.0.0:9000",
                                local_ips=["fe80::1", "169.254.7.7", "10.0.0.2"],
                                public_addrs=[], confirmed=True)
        assert [d["address"] for d in descs] == ["tcp://10.0.0.2:9000"]

    def test_bad_uri_yields_nothing(self):
        assert ip_reachability("tcp", "garbage", ["8.8.8.8"], [], True) == []

    def test_is_global_ip(self):
        assert _is_global_ip("8.8.8.8") is True
        assert _is_global_ip("192.168.1.1") is False
        assert _is_global_ip("10.0.0.1") is False
        assert _is_global_ip("127.0.0.1") is False
        assert _is_global_ip("not-an-ip") is False


class TestNodeReachability:
    async def test_default_manager_has_no_reachability(self):
        # the "fake" test transport doesn't implement reachability()
        node = MeshNode(transport_manager=make_manager())
        assert node.reachability() == []
        assert node.relay_capable() is False

    async def test_snapshot_exposes_reachability(self):
        node = MeshNode(transport_manager=make_manager())
        snap = await node.console_snapshot()
        assert "reachability" in snap and isinstance(snap["reachability"], list)
        assert "relay_capable" in snap and snap["relay_capable"] is False
        json.dumps(snap)

    async def test_tcp_listener_reports_reachability(self):
        from src.transport_manager import TransportManager
        from src.tcp_transport import TCPTransport, TCPServer
        m = TransportManager()
        m.register("tcp", TCPTransport, TCPServer)
        node = MeshNode(transport_manager=m)
        await node.start(["tcp://0.0.0.0:0"])
        try:
            node._local_ips = ["192.168.1.5"]
            node._own.learn("1.1.1.1", "http")
            descs = node.reachability()
            scopes = {d["scope"] for d in descs}
            assert "world" in scopes and "lan" in scopes
            assert all(d["transport"] == "tcp" for d in descs)
        finally:
            await node.stop()

    async def test_what_leaves_for_the_lan_is_dialable_and_primary_first(self):
        """An invitation for the local network reads these addresses. They
        carried link-local addresses, and — kept to eight — the Docker bridges
        that sorted ahead of the real LAN address."""
        from src.transport_manager import TransportManager
        from src.tcp_transport import TCPTransport, TCPServer
        m = TransportManager()
        m.register("tcp", TCPTransport, TCPServer)
        node = MeshNode(transport_manager=m)
        await node.start(["tcp://0.0.0.0:0"])
        try:
            node._local_ips = (["192.168.1.20"]
                               + [f"172.{n}.0.1" for n in range(17, 30)]
                               + ["fe80::1"])
            node._inbound_schemes.add("tcp")
            _host, found, _proved = node._local_host()
            assert found[0].startswith("tcp://192.168.1.20:")
            assert not any("fe80" in uri for uri in found)
        finally:
            await node.stop()

    async def test_a_lan_inbound_does_not_make_us_a_relay_for_the_world(self):
        """Two audiences, two proofs. An inbound link says the listener works,
        which is what a `lan` descriptor claims. A `world` descriptor claims
        the NAT in front of it forwards — and only a connection from off our
        own networks can say that. Stamping one proof onto both is how a NATted
        node announced itself reachable by everybody and became a black hole
        for whoever routed through it."""
        from src.transport_manager import TransportManager
        from src.tcp_transport import TCPTransport, TCPServer
        m = TransportManager()
        m.register("tcp", TCPTransport, TCPServer)
        node = MeshNode(transport_manager=m)
        await node.start(["tcp://0.0.0.0:0"])
        try:
            node._local_ips = ["192.168.1.5"]
            node._own.learn("1.1.1.1", "http")
            assert node.relay_capable() is False  # not yet confirmed
            node._inbound_schemes.add("tcp")      # …the laptop next to us
            assert node.relay_capable() is False
            lan = [d for d in node.reachability() if d["scope"] == "lan"]
            assert lan and all(d["confirmed"] for d in lan)
            world = [d for d in node.reachability() if d["scope"] == "world"]
            assert world and not any(d["confirmed"] for d in world)

            node._note_public_scheme("tcp")       # …somebody on the internet
            assert node.relay_capable() is True
            world = [d for d in node.reachability() if d["scope"] == "world"]
            assert world and all(d["confirmed"] for d in world)
        finally:
            await node.stop()

    async def test_inbound_scheme_recorded_on_server_handshake(self):
        # a server-side peer that authenticates records its transport scheme
        dialler, dialled = await make_node(), await make_node()
        for (node, _fake), client_side in ((dialler, True), (dialled, False)):
            node._peers[0].is_client_side = client_side
            node._peers[0].remote_addr = "fake://other:1"
        try:
            await v1_link(*dialler, *dialled)
            assert dialled[0]._inbound_schemes == {"fake"}
            # Dialling out proves nothing about being reached.
            assert dialler[0]._inbound_schemes == set()
        finally:
            await dialler[0].stop()
            await dialled[0].stop()

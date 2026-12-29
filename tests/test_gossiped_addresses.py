"""
Where a peer can make this node knock (`MeshNode._where_to_dial`): whoever names
an address chooses it, so it is judged before the dial — and only there, for an
address of no use to us may be the one the next node needs.
"""
import pytest

from src import ip_utils
from src.node import MeshNode
from src.node_id import NodeID
from src.transports import resolve
from tests.conftest import make_manager

THEM = NodeID(b"\x07" * 20)
INSIDE = "tcp://192.168.44.1:9000"


@pytest.fixture
def node(monkeypatch):
    monkeypatch.setattr(ip_utils, "local_networks",
                        lambda: [{"cidr": "192.168.7.0/24"}])
    manager = make_manager()
    node = MeshNode(manager)
    node.dialled = []

    async def connect(uri):
        node.dialled.append(uri)
        raise ConnectionError("nobody")

    manager.connect = connect
    manager.is_supported = manager.dialable_from_gossip = lambda uri: True
    return node


async def test_an_address_of_another_network_is_not_dialled(node):
    for uri in (INSIDE, "tcp://127.0.0.1:9000", "tcp://203.0.113.4:22"):
        node._routing.add(THEM, [uri])
        assert await node._dial_uri(THEM, uri, 1.0) is None
        assert node._dial_log[THEM.raw.hex()][uri]["outcome"] == "local only"
    assert node.dialled == []
    for uri in ("tcp://192.168.7.9:9000", "tcp://203.0.113.4:9000"):
        await node._dial_uri(THEM, uri, 1.0)
    assert len(node.dialled) == 2


async def test_one_we_reached_or_a_person_chose_is(node):
    node._routing.add(THEM, [INSIDE], verified=True)
    await node._dial_uri(THEM, INSIDE, 1.0)
    assert node.dialled == [INSIDE]
    other = "tcp://192.168.45.1:9000"
    node._routing.add(THEM, [other])
    await node.console_retry_addresses(THEM.raw.hex(), other)
    assert node.dialled == [INSIDE, other]


async def test_a_machine_we_reached_it_on_is_its_own_by_every_medium(node):
    node._routing.add(THEM, [INSIDE], verified=True)
    beside = INSIDE.replace("tcp", "udp").replace("9000", "9001")
    assert await node._where_to_dial(THEM, beside) == beside
    assert await node._where_to_dial(NodeID(b"\x08" * 20), beside) is None
    assert await node._where_to_dial(THEM, "tcp://192.168.44.1:22") is None


async def test_a_name_is_judged_each_time_even_one_we_reached(node, monkeypatch):
    leads_to = "203.0.113.9"

    async def looked_up(host, port, **_):
        return [(2, (leads_to, int(port)))]

    monkeypatch.setattr(resolve, "resolve", looked_up)
    uri = "tcp://node.example.org:9000"
    node._routing.add(THEM, [uri], verified=True)
    await node._dial_uri(THEM, uri, 1.0)
    assert node.dialled == ["tcp://203.0.113.9:9000"]
    leads_to = "192.168.44.1"
    await node._dial_uri(THEM, uri, 1.0)
    assert len(node.dialled) == 1


async def test_a_node_that_listens_on_loopback_meets_others_there(node):
    uri = "tcp://127.0.0.1:9001"
    assert await node._where_to_dial(THEM, uri) is None
    node._addresses = ["tcp://127.0.0.1:9000"]
    assert await node._where_to_dial(THEM, uri) == uri


async def test_moving_to_another_network_moves_what_may_be_dialled(node, monkeypatch):
    assert await node._where_to_dial(THEM, INSIDE) is None
    monkeypatch.setattr(ip_utils, "local_networks",
                        lambda: [{"cidr": "192.168.44.0/24"}])
    node._local_ips = ["192.168.44.7"]
    assert await node._where_to_dial(THEM, INSIDE) == INSIDE

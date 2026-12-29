"""Two real nodes, two real links, one bundle.

The unit tests decide each rule on its own. This one proves the rules add up
over sockets: two nodes that hold both a TCP and a UDP link to each other
negotiate a cadence, probe fast enough to measure both links, form a bundle,
and then actually send down both of them.

The one thing here that no unit test can show is the part that goes wrong
quietly. A bundle is formed from *measurements*, and measurements come from
probes matched to their own answers — so if the token, the accord, the fast
cadence or the recent window is broken in any way, a bundle simply never forms
and everything goes on working at half the throughput with nothing anywhere
saying why.

Excluded from the default suite (see the pyproject addopts): it observes real
time, because a cadence is a thing that only exists in real time.
"""
import asyncio

import pytest

from src import MeshNode
from src import mlo
from src.mesh.links import SECOND
from src.transport_manager import TransportManager
from src.tcp_transport import TCPTransport, TCPServer
from src.udp_transport import UDPTransport, UDPServer
from tests.network_kit import join


@pytest.fixture(autouse=True)
def _settings_put_back(monkeypatch):
    """The settings sit on the class: what a test turns on below would stay on
    for every test after it in the same process."""
    for transport in (TCPTransport, UDPTransport):
        monkeypatch.setattr(transport, "SETTINGS", transport.SETTINGS)


def make_node() -> MeshNode:
    manager = TransportManager()
    manager.register("tcp", TCPTransport, TCPServer)
    manager.register("udp", UDPTransport, UDPServer)
    return MeshNode(manager)


async def _wait(condition, timeout: float = 30.0, step: float = 0.05):
    """Poll an observable condition rather than sleeping at a guess."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if condition():
            return True
        await asyncio.sleep(step)
    return False


async def _two_linked_nodes(tcp_addr: str, udp_addr: str):
    """A pair holding a TCP link and a UDP link to each other.

    Both media are marked MLO ready and both nodes are held awake, which is
    what an operator ticking two boxes does."""
    for transport in (TCPTransport, UDPTransport):
        transport.SETTINGS = dict(transport.SETTINGS, mlo=True)
    host, guest = make_node(), make_node()
    await host.start([f"tcp://{tcp_addr}", f"udp://{udp_addr}"])
    await join(guest, host, f"tcp://{tcp_addr}")
    # A second link over the other medium, to the same identity.
    await guest._dial_uri(host.id, f"udp://{udp_addr}", 10.0)
    for node in (host, guest):
        node.set_mlo_always(True)
    return host, guest


async def _one_linked_pair(tcp_addr: str, udp_addr: str):
    """A pair holding exactly **one** link — the state every pair starts in.

    The same two boxes ticked, and nothing dialled by hand: what happens next
    is the node's to decide."""
    for transport in (TCPTransport, UDPTransport):
        transport.SETTINGS = dict(transport.SETTINGS, mlo=True)
    host, guest = make_node(), make_node()
    await host.start([f"tcp://{tcp_addr}", f"udp://{udp_addr}"])
    await guest.start([])
    await join(guest, host, f"tcp://{tcp_addr}")
    for node in (host, guest):
        node.set_mlo_always(True)
    return host, guest


def _links_to(node: MeshNode, target) -> list:
    return [peer for peer in node._peers
            if peer.authenticated_id == target and peer.session is not None]


@pytest.mark.asyncio
class TestABundleOverRealSockets:
    async def test_two_links_negotiate_probe_and_bundle(self):
        host, guest = await _two_linked_nodes("127.0.0.1:19461", "127.0.0.1:19462")
        try:
            assert await _wait(lambda: len(_links_to(guest, host.id)) >= 2), \
                "the pair never held two links"

            # Both ends proposed a window, and both computed the same accord.
            assert await _wait(lambda: all(peer.ka_accord is not None
                                           for peer in _links_to(guest, host.id)))
            accords = {peer.ka_accord for peer in _links_to(guest, host.id)}
            assert accords == {mlo.accord(guest.keepalive_bounds(),
                                          host.keepalive_bounds())}
            assert all(agreed.fast_ok for agreed in accords)

            # Candidacy buys the fast cadence, and the fast cadence is what
            # fills the window a bundle is judged on.
            guest._update_bundles()
            fast = mlo.accord(guest.keepalive_bounds(),
                              host.keepalive_bounds()).fast_ms
            assert all(peer.ka_wanted_ms == fast
                       for peer in _links_to(guest, host.id))
            assert await _wait(
                lambda: all(peer.quality.recent_probes() >= mlo.MIN_PROBES
                            for peer in _links_to(guest, host.id)),
                timeout=30.0)

            guest._update_bundles()
            bundle = guest._bundles.get(host.id)
            assert bundle is not None and bundle.active, guest.mlo_status()
            assert guest.reorder_budget_ms(host.id) == pytest.approx(
                2 * bundle.skew_ms)

            # …and the traffic really goes down both of them.
            leads = {guest._route_candidates(host.id)[0] for _ in range(6)}
            assert len(leads) == 2, "one link carried everything"
        finally:
            await guest.stop()
            await host.stop()

    async def test_a_sleeping_node_holds_no_bundle_and_probes_slowly(self):
        """The trade an operator is agreeing to: a node nobody is using goes
        back to one probe per link every twenty seconds."""
        host, guest = await _two_linked_nodes("127.0.0.1:19463", "127.0.0.1:19464")
        try:
            assert await _wait(lambda: len(_links_to(guest, host.id)) >= 2)
            guest.set_mlo_always(False)
            guest._awake_since.clear()
            guest._awake_holds.clear()
            guest._update_bundles()
            assert guest._bundles == {}
            assert all(peer.ka_wanted_ms is None
                       for peer in _links_to(guest, host.id))
            assert all(guest._keepalive_interval(peer) == 20.0
                       for peer in _links_to(guest, host.id))
        finally:
            await guest.stop()
            await host.stop()


@pytest.mark.asyncio
class TestNotSpendingSomebodyElsesBattery:
    """The declaration is binding, over real sockets, and in both directions.

    The unit tests prove the arithmetic. What this adds is that the numbers
    actually travel: a node whose four bounds say "2 to 5 seconds is my idea of
    fast, and leave me a minute when nothing is happening" is left alone by a
    peer that would otherwise probe it ten times a second."""

    async def test_a_peer_that_declared_it_is_frugal_is_left_alone(self):
        host, guest = await _two_linked_nodes("127.0.0.1:19465", "127.0.0.1:19466")
        try:
            assert await _wait(lambda: len(_links_to(guest, host.id)) >= 2)
            # The host announces a phone's bounds. The re-proposal leaves
            # before anything probes at a new cadence, by construction.
            host.set_keepalive_bounds(fast_min_ms=2000, fast_max_ms=5000,
                                      slow_min_ms=60000, slow_max_ms=300000)
            assert await _wait(
                lambda: all(peer.ka_window is not None
                            and peer.ka_window.fast_min == 2000
                            for peer in _links_to(guest, host.id)))

            guest._update_bundles()
            # No cadence both call fast → no striping at that peer at all,
            # rather than the phone paying for the server's idea of it.
            assert guest._bundles == {}, guest.mlo_status()
            for peer in _links_to(guest, host.id):
                agreed = guest._accord_with(peer)
                assert not agreed.fast_ok
                assert agreed.slow_ms == 60000       # the frugal floor wins
                assert peer.ka_wanted_ms is None
        finally:
            await guest.stop()
            await host.stop()


@pytest.mark.asyncio
class TestTheSecondLinkOpensItself:
    """The half that used to be an accident.

    Everything above starts from a pair that already holds two links, and every
    one of those pairs got its second link because this test file dialled it —
    which is what an operator pressing "retry every address" was doing. A node
    holds one link to a peer and nothing in it ever opened another: the routing
    walk stops at the first address that answers and the retry loop skips a node
    it is already linked to. So MLO asks."""

    async def test_a_pair_that_starts_with_one_link_ends_up_bundled(self):
        host, guest = await _one_linked_pair("127.0.0.1:19467", "127.0.0.1:19468")
        try:
            assert len(_links_to(guest, host.id)) == 1
            # The address the second link will be made of is one the host
            # announced; nothing here tells the guest about it.
            assert await _wait(lambda: any(
                uri.startswith("udp://")
                for uri in guest._known_addresses(host.id))), \
                "the guest never learned the host's other address"

            # The keepalive sweep is what notices and it runs every twenty
            # seconds; everything after this line is the node's own doing.
            guest._update_bundles()
            assert guest._link_book.wanted(SECOND) == [host.id]
            guest._links_wakeup.set()

            # A sweep plus the first backoff: the first dial may be lost.
            assert await _wait(lambda: len(_links_to(guest, host.id)) >= 2,
                               timeout=45.0), (
                "the node never opened the second link itself: "
                f"dials {dict(guest._dial_log.get(host.id.hex(), {}))}, "
                f"known {guest._known_addresses(host.id)}, "
                f"short {guest._link_book.wanted(SECOND)}, mlo {guest.mlo_status()}")
            assert {peer.remote_addr.split("://")[0]
                    for peer in _links_to(guest, host.id)} == {"tcp", "udp"}

            assert await _wait(
                lambda: all(peer.quality.recent_probes() >= mlo.MIN_PROBES
                            for peer in _links_to(guest, host.id)),
                timeout=30.0)
            guest._update_bundles()
            bundle = guest._bundles.get(host.id)
            assert bundle is not None and bundle.active, guest.mlo_status()
        finally:
            await guest.stop()
            await host.stop()

    async def test_a_first_dial_that_fails_is_tried_again(self):
        """One lost handshake used to cost a minute of backoff, and a pair that
        lost its first try stayed unbundled for it (BUGSVULNS 73)."""
        host, guest = await _one_linked_pair("127.0.0.1:19471", "127.0.0.1:19472")
        real_dial, failed = guest._dial_uri, []

        async def lose_the_first(node_id, uri, timeout=None):
            if not failed:
                failed.append(uri)
                return None
            return await real_dial(node_id, uri, timeout)

        guest._dial_uri = lose_the_first
        try:
            assert await _wait(lambda: any(
                uri.startswith("udp://")
                for uri in guest._known_addresses(host.id)))
            guest._update_bundles()
            guest._links_wakeup.set()
            assert await _wait(lambda: len(_links_to(guest, host.id)) >= 2,
                               timeout=45.0), dict(
                guest._dial_log.get(host.id.hex(), {}))
            assert failed
        finally:
            await guest.stop()
            await host.stop()

    async def test_a_sleeping_node_opens_nothing(self):
        """The trade, in the direction that costs: the second link exists to be
        probed ten times a second, so a node nobody is using does not open it."""
        host, guest = await _one_linked_pair("127.0.0.1:19469", "127.0.0.1:19470")
        try:
            guest.set_mlo_always(False)
            guest._awake_since.clear()
            guest._awake_holds.clear()
            guest._update_bundles()
            assert not guest._link_book.wanted(SECOND)
            guest._links_wakeup.set()
            await asyncio.sleep(0.5)
            assert len(_links_to(guest, host.id)) == 1
        finally:
            await guest.stop()
            await host.stop()

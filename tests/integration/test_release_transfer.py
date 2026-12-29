"""
A signed version passing between real nodes.

`tests/test_release_transfer.py` proves the transfer itself, on a simulated
mesh. Here it crosses real links: the messages, the feature each node says it
speaks, and the greeting when a link comes up.

Excluded from the default suite (see the pyproject addopts); run it explicitly:
    pytest tests/integration/test_release_transfer.py -q
"""
import asyncio
import contextlib

from src import features
from src import release_package as rp
from src.crypto import CryptoIdentity
from src.mesh import sealing
from src.mesh.messages import (RELEASE2_ANNOUNCE, RELEASE2_ANSWER, RELEASE2_ASK,
                               RELEASE2_SLICE)
from src.node import MeshNode
from src.tcp_transport import TCPServer, TCPTransport
from src.transport_manager import TransportManager
from tests.integration import free_port
from tests.network_kit import join, until
from tests.test_release_transfer import _artifact

SIZE = 1024 * 1024
_TYPES = {RELEASE2_ANNOUNCE, RELEASE2_ASK, RELEASE2_SLICE, RELEASE2_ANSWER}


def _node() -> MeshNode:
    mgr = TransportManager()
    mgr.register("tcp", TCPTransport, TCPServer)
    return MeshNode(mgr)


@contextlib.asynccontextmanager
async def _pair(uri):
    holder, asker = _node(), _node()
    try:
        await holder.start([uri])
        yield holder, asker
    finally:
        await asker.stop()
        await holder.stop()


async def _hold(node, path, publisher) -> tuple:
    data = _artifact("9.0.0", SIZE)
    path.write_bytes(data)
    envelope = rp.sign(rp.build_manifest("9.0.0", "", {"any": data}, 1),
                       publisher.dsa_public_key, publisher.sign)
    await node.releases.hold(envelope, path)
    return data, envelope


async def test_a_new_neighbour_is_told_and_fetches_it(tmp_path):
    port = free_port()
    uri = f"tcp://127.0.0.1:{port}"
    async with _pair(uri) as (holder, asker):
        publisher = CryptoIdentity()
        data, envelope = await _hold(holder, tmp_path / "held", publisher)
        asker.update_keys = lambda: {publisher.dsa_public_key: "me"}
        # Held before the link existed: the link coming up is what tells it.
        await join(asker, holder, uri)
        await until(lambda: asker.releases._book, what="the envelope")
        assert await asker.releases.latest() == envelope

        release = rp.parse(envelope, asker._identity.verify)
        said = []
        await asyncio.wait_for(asker.releases.artifact(
            release, release.artifacts[0], tmp_path / "got",
            lambda done, total: said.append((done, total))), 60)
        assert (tmp_path / "got").read_bytes() == data
        assert said[-1] == (len(data), len(data))


async def test_a_node_that_does_not_speak_it_is_told_nothing(tmp_path, monkeypatch):
    port = free_port()
    uri = f"tcp://127.0.0.1:{port}"
    async with _pair(uri) as (holder, older):
        # Said once, inside the exchange that makes the link (`sealing.py`).
        monkeypatch.setattr(sealing.features, "agree",
                            lambda theirs, _real=features.agree:
                            _real(theirs) - {features.RELEASE2})
        heard = []
        handle = older._handle_packet

        async def listen(peer, packet):
            heard.append(packet.type)
            await handle(peer, packet)

        monkeypatch.setattr(older, "_handle_packet", listen)
        await join(older, holder, uri)
        await _hold(holder, tmp_path / "held", CryptoIdentity())
        await asyncio.sleep(2)                  # past the greeting
        assert heard and not _TYPES & set(heard)

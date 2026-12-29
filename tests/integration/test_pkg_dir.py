"""
The package directory across a real mesh: publish an app here, find it there by
name.

Nothing is listed. A publisher files a signed record under its own id, under
the release and under its name's prefixes, and a reader asks a question: *this*
name, or *that* node. What comes back carries the key that signed, so pinning it
is a confirmation rather than a transcription.

Excluded from the default suite (see the pyproject addopts); run it explicitly:
    pytest tests/integration/test_pkg_dir.py -q
"""
import io
import tarfile

import pytest

from src import pkg_dir
from src.node import MeshNode
from src.tcp_transport import TCPServer, TCPTransport
from src.transport_manager import TransportManager
from tests.integration import free_port
from tests.network_kit import join

FILES = {"main.py": b"print('draw')\n", "README.md": b"one publisher's words\n"}


def _mgr() -> TransportManager:
    mgr = TransportManager()
    mgr.register("tcp", TCPTransport, TCPServer)
    return mgr


@pytest.fixture
async def pair():
    """Two joined nodes: the one that publishes, the one that reads."""
    publisher, node = MeshNode(_mgr()), MeshNode(_mgr())
    try:
        uri = f"tcp://127.0.0.1:{free_port()}"
        await publisher.start([uri])
        await join(node, publisher, uri)
        await publisher.bootstrap()
        await node.bootstrap()
        yield publisher, node
    finally:
        await node.stop()
        await publisher.stop()


async def _publish(node, version="2.0.0", files=FILES, notes="draws things"):
    await node.publish_store_app("Sketchpad", version, files, notes=notes)
    await node._publish_package_records()


class TestFindingAPackage:
    async def test_a_name_half_typed_finds_it_and_it_installs(self, pair):
        publisher, node = pair
        await _publish(publisher)
        # The reader has never heard of this key.
        entry, = await node.search_packages("ske")
        assert (entry["name"], entry["version"], entry["kind"]) == (
            "Sketchpad", "2.0.0", "app")
        assert entry["notes"] == "draws things"
        assert entry["trusted"] is False            # found is not trusted
        # The record carries the key, checked against what it signed.
        pinned = node.trust_package_signer(entry["id"])
        assert pinned["key"] == publisher._identity.dsa_public_key.hex()

        installed = await node.install_package(entry["id"])
        assert node._installed.is_installed(installed["app_id"])
        # Whoever installed it is somewhere the next node can get it.
        ours, = await node.packages_of(node.id, wide=False)
        assert ours["release"] == entry["release"] and ours["published"] is False
        await node._publish_package_records()
        assert await publisher.package_holders(
            bytes.fromhex(entry["release"])) == [node.id]

    async def test_a_node_id_says_what_that_node_offers(self, pair):
        publisher, node = pair
        await _publish(publisher)
        offered, = await node.packages_of(publisher.id)
        assert offered["node_id"] == publisher.id.raw.hex()
        assert offered["published"] is True
        assert await node.package_holders(
            bytes.fromhex(offered["release"])) == [publisher.id]

    async def test_a_package_can_be_downloaded_whole(self, pair):
        publisher, node = pair
        await _publish(publisher)
        entry, = await node.search_packages("sketchpad")
        _entry, blob, name = await node.fetch_package(entry["id"])
        assert name == "Sketchpad-2.0.0.tar.gz"
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            assert {m.name: tar.extractfile(m).read() for m in tar} == FILES


class TestAnAppThatUpdatesItself:
    async def test_the_new_version_is_found_and_installed(self, pair):
        """Watched once, then asked for by name at each sweep."""
        publisher, node = pair
        await _publish(publisher)
        entry, = await node.search_packages("sketchpad")
        node.trust_package_signer(entry["id"])
        node.subscribe_package(entry["id"], auto=True)
        await node._subscribed_install_pass()

        files, later = {"main.py": b"print('more')\n"}, entry["ts"] + 60
        info = await publisher.publish_signed_app("Sketchpad", "2.1.0", files, later)
        publisher.sign_package_record(
            pkg_dir.KIND_APP, "Sketchpad", "2.1.0", bytes.fromhex(info["release_id"]),
            pkg_dir.source_digest(files), signer=publisher._identity, ts=later)
        await node._subscription_pass()
        await node._subscribed_install_pass()
        assert [app["version"] for app in node.installed_list()] == ["2.1.0"]


class TestCorroboration:
    """Two keys that built the same code agree, even when their documentation
    differs, and nothing is downloaded to compare them."""

    @pytest.mark.parametrize("files,agree", [
        ({**FILES, "README.md": b"a completely different readme\n"}, 2),
        ({**FILES, "main.py": b"print('something else')\n"}, 1),
    ], ids=["other documentation", "other code"])
    async def test_agreement_is_about_the_code(self, pair, files, agree):
        publisher, node = pair
        await _publish(publisher)
        await _publish(node, files=files, notes="from the second")
        theirs = next(row for row in await node.search_packages("sketchpad")
                      if row["node_id"] == publisher.id.raw.hex())
        assert theirs["attesters"] == agree
        for row in node.find_packages("sketchpad"):
            node.trust_package_signer(row["id"], endorsed=True)
        node.subscribe_package(theirs["id"], quorum=2)
        assert node.subscriptions()[0]["agreeing"] == agree

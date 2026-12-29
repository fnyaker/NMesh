"""
Releases over the mesh: publishing, gossip, and what may install what.

The unit half (`test_core_release.py`) proves the format refuses what it should.
This half proves the node does: that publishing really puts a verifiable tree on
the DHT, that an announce propagates once and stops, that an unpinned publisher
gets nothing installed however valid its signature, and that a release cannot
walk a node backwards or sideways.

A release replaces the node's own code — of everything the mesh carries, this is
the payload with the most authority — so most of these tests are refusals.
"""
import asyncio
import json
import os
import tempfile
import time

import pytest

from src import core_release as cr
from src import updater
from src.node import MeshNode, RELEASE_ANNOUNCE
from src.node_id import NodeID
from src.packet import Packet
from tests.conftest import make_manager, settle


def _tree(root, version="9.9.9", extra=None):
    """The smallest thing `read_tree` accepts as a node."""
    os.makedirs(os.path.join(root, "src"), exist_ok=True)
    with open(os.path.join(root, "src", "version.py"), "w") as handle:
        handle.write(f'__version__ = "{version}"\n')
    with open(os.path.join(root, "src", "node.py"), "w") as handle:
        handle.write("# the code\n")
    with open(os.path.join(root, "start.sh"), "w") as handle:
        handle.write("#!/bin/sh\necho hi\n")
    for path, content in (extra or {}).items():
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as handle:
            handle.write(content)
    return root


class _FakePeer:
    """An authenticated peer that records what the node sends it."""

    def __init__(self):
        self.authenticated_id = NodeID(os.urandom(20))
        self.session = object()
        self.sent = []
        self.tarpit_until = 0.0    # served, like any peer nothing is held against
        # Never announced anything, which means "the classic set" — an old
        # peer must keep receiving exactly what it received before.
        self.features = None
        self.agreed = None

    async def send(self, packet):
        self.sent.append(packet)

    def post(self, packet):
        self.sent.append(packet)
        return True

    async def pass_on(self, packet, came_by=None):
        return self.post(packet)

    async def stop(self):
        pass


def _somebody_holds(entry):
    """Somebody else's record saying they hold this release and will serve it.
    Returns ``(raw, their node id)`` — the id follows from the key that signed
    it, so it is handed back rather than chosen."""
    from src.crypto import CryptoIdentity
    from src import pkg_dir
    identity = CryptoIdentity()
    raw = pkg_dir.build_record(pkg_dir.KIND_CORE, "NMesh", entry["version"],
                               entry["key"], b"\x00" * 32,
                               identity.dsa_public_key, identity.sign)
    return raw, NodeID(pkg_dir.identity_id(identity.dsa_public_key))


def _running_version_is(node, version):
    """Make this node think it is running ``version`` for one call, and hand
    back the undo."""
    import src.node as node_module
    original = node_module._running_version
    node_module._running_version = lambda: version
    return lambda: setattr(node_module, "_running_version", original)


def _ten_seconds_on():
    """A clock a little ahead of this one, for a test that needs two publishes
    to carry different timestamps."""
    ahead = time.time() + 10
    return lambda: ahead


def _node(release_dir=None):
    return MeshNode(transport_manager=make_manager(), release_dir=release_dir)


class TestPublishing:
    async def test_a_published_tree_comes_back_byte_for_byte(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)),
                                              notes="first cut")
            assert info["version"] == "9.9.9"
            node.trust_publisher(node._identity.dsa_public_key.hex(), "me")
            fetched = await node.fetch_release(info["release"])
            assert fetched is not None
            entry, files = fetched
            assert entry["notes"] == "first cut"
            assert files["src/node.py"] == b"# the code\n"
            assert cr.version_of(files) == "9.9.9"
        finally:
            await node.stop()

    async def test_publishing_something_that_is_not_a_node_is_refused(self, tmp_path):
        node = _node()
        try:
            (tmp_path / "README.md").write_text("hello")
            with pytest.raises(cr.ReleaseError):
                await node.publish_release(str(tmp_path))
        finally:
            await node.stop()

    async def test_a_tree_whose_version_is_unreadable_is_refused(self, tmp_path):
        node = _node()
        try:
            root = _tree(str(tmp_path))
            (tmp_path / "src" / "version.py").write_text("# no version here\n")
            with pytest.raises(cr.ReleaseError):
                await node.publish_release(root)
        finally:
            await node.stop()

    async def test_publishing_announces_to_our_own_view(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            listed = node.release_overview()["releases"]
            assert [entry["version"] for entry in listed] == ["9.9.9"]
            assert listed[0]["publisher_id"] == info["publisher_id"]
        finally:
            await node.stop()

    async def test_our_own_release_is_untrusted_until_we_pin_ourselves(self, tmp_path):
        """Publishing is not trusting. A node that signs a release still has to
        be told that this key is one it accepts code from."""
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            assert node.release_overview()["releases"][0]["trusted"] is False
            node.trust_publisher(node._identity.dsa_public_key.hex())
            assert node.release_overview()["releases"][0]["trusted"] is True
        finally:
            await node.stop()

    async def test_the_version_we_run_says_so_rather_than_unpinned(self, tmp_path):
        """A node that had just published its own code was told "publisher not
        pinned" about the very version it was executing. True, and about the
        wrong thing: there is nothing to install and no trust to decide."""
        from src.version import __version__ as running
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path), version=running))
            entry = node.release_overview()["releases"][0]
            assert entry["state"] == "running"
            assert entry["action"] is None      # and still offers nothing
        finally:
            await node.stop()

    async def test_saying_it_runs_here_does_not_claim_the_key_is_pinned(self, tmp_path):
        """`trusted` used to be read off the state word, so any state other than
        "untrusted" painted a green *pinned* badge — and the reordering above
        would have made a release claim a key nobody had pinned. It is asked of
        the pins."""
        from src.version import __version__ as running
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path), version=running))
            entry = node.release_overview()["releases"][0]
            assert entry["state"] == "running"
            assert entry["trusted"] is False
        finally:
            await node.stop()

    async def test_our_own_release_is_marked_as_ours(self, tmp_path):
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            assert node.release_overview()["releases"][0]["mine"] is True
        finally:
            await node.stop()

    async def test_somebody_else_s_release_is_not_ours(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            node._releases.offer(blob, node._identity.verify,
                                 node._trusts_publisher)
            entry = node.release_overview()["releases"][0]
            assert entry["mine"] is False
            assert entry["trusted"] is False
        finally:
            await publisher.stop()
            await node.stop()


class TestADetachedPublisherKey:
    """`publish_release(key_path=…)` signs the release with a key that is not
    the node's identity. Everything downstream has to name **that** key.

    It did not: the directory record was signed with the node identity while
    the descriptor carried the publisher key, so the card said one thing and
    the release another — an operator pinned the node, and the install then
    refused the very release they were looking at."""

    def _key(self, path):
        from src import publisher_key
        from src.crypto import CryptoIdentity
        identity = CryptoIdentity()
        publisher_key.save(path, identity.dsa_public_key,
                           identity._signer.export_secret_key(), "pass",
                           n=2 ** 8, r=8, p=1)
        return identity.dsa_public_key

    async def test_the_record_names_the_key_that_signed_the_release(
            self, tmp_path):
        node = _node()
        try:
            path = str(tmp_path / "publisher.key")
            public = self._key(path)
            info = await node.publish_release(_tree(str(tmp_path / "tree")),
                                              key_path=path, passphrase="pass")
            rows = node.find_packages("nmesh")
            assert [row["signer_id"] for row in rows] == [info["publisher_id"]]
            assert rows[0]["signer"] == public.hex()
            assert rows[0]["published"] is True
            # …and it is still recognisably ours, though it is not our identity.
            assert rows[0]["mine"] is True
        finally:
            await node.stop()

    async def test_pinning_from_the_card_pins_the_publisher(self, tmp_path,
                                                            monkeypatch):
        node = _node()
        try:
            path = str(tmp_path / "publisher.key")
            public = self._key(path)
            await node.publish_release(_tree(str(tmp_path / "tree")),
                                       key_path=path, passphrase="pass")
            record_id = node.find_packages("nmesh")[0]["id"]
            pinned = node.trust_package_signer(record_id)
            assert pinned["key"] == public.hex()

            # And the install then goes through, which is the whole point: the
            # key that was pinned is the key the release is checked against.
            applied = {}

            async def fake_apply(files, version, **kwargs):
                applied.update({"version": version})
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", fake_apply)
            result = await node.install_package(record_id)
            assert result["version"] == "9.9.9" and applied["version"] == "9.9.9"
        finally:
            await node.stop()


class TestARleaseIsBytesAndASignature:
    """Nothing on the way to an install may name the publisher as a *machine*
    or use it as an *index*.

    Two bugs lived there. The fetch ended at ``NodeID(publisher_id(key))`` —
    which names nobody when the key is detached or shared, and when it does name
    the signing node it makes one machine the network's last resort. And the
    install resolved a publisher id through the catalogue, which holds one entry
    per key: click a release, install whatever that key signed most recently.
    """

    def _key(self, path):
        from src import publisher_key
        from src.crypto import CryptoIdentity
        identity = CryptoIdentity()
        publisher_key.save(path, identity.dsa_public_key,
                           identity._signer.export_secret_key(), "pass",
                           n=2 ** 8, r=8, p=1)
        return identity.dsa_public_key

    async def test_the_publisher_is_never_one_of_the_sources(self, tmp_path):
        """A detached key is not a node id. Asking it is a routed lookup for a
        machine that does not exist."""
        node = _node()
        try:
            path = str(tmp_path / "publisher.key")
            public = self._key(path)
            info = await node.publish_release(_tree(str(tmp_path / "tree")),
                                              key_path=path, passphrase="pass")
            entry = node._releases.get(info["release"])
            assert entry is not None
            sources = await node._release_sources_for(entry)
            assert NodeID(cr.publisher_id(public)) not in sources
            # Nor the node that signed it: what it holds is said with the
            # `have` byte, like every other holder.
            assert node._id not in sources
        finally:
            await node.stop()

    async def test_a_holder_is_asked_before_any_peer(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            entry = node._releases.get(info["release"])
            peer = _FakePeer()
            node._peers.append(peer)
            holder = NodeID(os.urandom(20))
            node._note_release_source(entry["release_id"].hex(), holder)
            sources = await node._release_sources_for(entry)
            assert sources[0] == holder
            assert peer.authenticated_id in sources
        finally:
            await node.stop()

    async def test_peers_are_asked_when_nobody_claimed_to_hold_it(self, tmp_path):
        """The swarm is whoever we can reach. With the publisher gone from the
        list, a node with no hint used to have nowhere left to ask."""
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            entry = node._releases.get(info["release"])
            peers = [_FakePeer() for _ in range(3)]
            node._peers.extend(peers)
            sources = await node._release_sources_for(entry)
            assert {p.authenticated_id for p in peers} <= set(sources)
        finally:
            await node.stop()

    async def test_the_number_of_nodes_one_fetch_asks_is_bounded(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            entry = node._releases.get(info["release"])
            node._peers.extend(_FakePeer() for _ in range(60))
            from src.node import _RELEASE_ASK_MAX
            assert len(await node._release_sources_for(entry)) <= _RELEASE_ASK_MAX
        finally:
            await node.stop()

    async def test_installing_installs_the_descriptor_in_hand(
            self, tmp_path, monkeypatch):
        """The one that bites. Two releases from one key: the catalogue keeps
        the newer, so resolving an install by publisher id installed the newer
        one — whatever descriptor the operator was actually looking at."""
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path / "a"),
                                             version="9.9.9"))
            record_id = node.find_packages("nmesh")[0]["id"]
            described = await node.package_descriptor(record_id)
            release = await node.package_release(record_id)
            assert described["version"] == "9.9.9"

            # Ten seconds on, or both descriptors carry one timestamp and the
            # catalogue keeps the first — the anti-rollback rule doing its job,
            # not the thing under test.
            monkeypatch.setattr(cr.time, "time", _ten_seconds_on())
            await node.publish_release(_tree(str(tmp_path / "b"),
                                             version="9.9.10"))
            # The book holds both releases now, which is the point; what it
            # must not do is decide which one an install means.
            assert {row["version"] for row in node._releases.list()} == {
                "9.9.9", "9.9.10"}

            node.trust_publisher(node._identity.dsa_public_key.hex(), "me")
            applied = {}

            async def fake_apply(files, version, **kwargs):
                applied["version"] = version
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", fake_apply)
            result = await node.install_release_entry(release)
            assert result["version"] == "9.9.9"
            assert applied["version"] == "9.9.9"
        finally:
            await node.stop()

    async def test_the_install_path_does_not_consult_the_publisher_index(
            self, tmp_path, monkeypatch):
        """A release found by name in the directory was never gossiped at us,
        so the catalogue may hold nothing for that key at all. It used to be
        "no such release"; the signature was in hand the whole time."""
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            record_id = node.find_packages("nmesh")[0]["id"]
            node.trust_publisher(node._identity.dsa_public_key.hex(), "me")

            async def fake_apply(files, version, **kwargs):
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", fake_apply)
            monkeypatch.setattr(node._releases, "get",
                                lambda key_id: pytest.fail(
                                    "the install asked the publisher index"))
            result = await node.install_package(record_id)
            assert result["version"] == "9.9.9"
        finally:
            await node.stop()

    async def test_an_unpinned_key_is_still_refused_by_the_descriptor_path(
            self, tmp_path):
        """Dropping the publisher *index* must not drop the publisher *gate*:
        what is checked is the signature, and a signature nobody pinned buys
        nothing."""
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            record_id = node.find_packages("nmesh")[0]["id"]
            release = await node.package_release(record_id)
            with pytest.raises(cr.ReleaseError):
                await node.install_release_entry(release)
        finally:
            await node.stop()


class TestWhatAPageMayRead:
    """`package_descriptor` answers a **page**, so every value in it has to
    survive `json.dumps`. It did not: it carried the installer's entry, which
    is raw bytes, and the console handler died mid-response — no status, no
    body, the socket closed. The package page had already drawn its skeleton,
    so it drew nothing else, for ever."""

    async def test_a_descriptor_is_json(self, tmp_path):
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            record_id = node.find_packages("nmesh")[0]["id"]
            described = await node.package_descriptor(record_id)
            assert described is not None
            json.dumps(described)          # raises if anything here is bytes
        finally:
            await node.stop()

    async def test_the_whole_package_row_is_json(self, tmp_path):
        """What the route actually sends: the record and the descriptor
        together, which is where the bytes ended up."""
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            record_id = node.find_packages("nmesh")[0]["id"]
            entry = node.package_entry(record_id)
            described = await node.package_descriptor(record_id)
            json.dumps({**entry, "descriptor": described})
        finally:
            await node.stop()

    async def test_an_app_descriptor_is_json_too(self, tmp_path):
        node = _node()
        try:
            await node.publish_store_app("Sketchpad", "1.0.0",
                                         {"main.py": b"print(1)\n"})
            record_id = node.find_packages("sketch")[0]["id"]
            described = await node.package_descriptor(record_id)
            json.dumps({**node.package_entry(record_id),
                        "descriptor": described})
        finally:
            await node.stop()

    async def test_the_installer_still_gets_its_bytes(self, tmp_path,
                                                      monkeypatch):
        """The other half: splitting the two must not leave the install path
        without the entry it runs on."""
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            record_id = node.find_packages("nmesh")[0]["id"]
            release = await node.package_release(record_id)
            assert release is not None
            assert release["key"] == bytes.fromhex(info["release"])

            node.trust_publisher(node._identity.dsa_public_key.hex(), "me")

            async def fake_apply(files, version, **kwargs):
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", fake_apply)
            assert (await node.install_package(record_id))["version"] == "9.9.9"
        finally:
            await node.stop()

    async def test_an_app_has_no_release_entry(self, tmp_path):
        node = _node()
        try:
            await node.publish_store_app("Sketchpad", "1.0.0",
                                         {"main.py": b"print(1)\n"})
            record_id = node.find_packages("sketch")[0]["id"]
            assert await node.package_release(record_id) is None
        finally:
            await node.stop()


class TestRecommendingIsHolding:
    """A node signs one sentence about itself — "I hold this release and I
    serve it" — and everything else is read off it. Publishing is that sentence
    plus a proof that this node also holds the key the release was signed with.
    """

    def _key(self, path):
        from src import publisher_key
        from src.crypto import CryptoIdentity
        identity = CryptoIdentity()
        publisher_key.save(path, identity.dsa_public_key,
                           identity._signer.export_secret_key(), "pass",
                           n=2 ** 8, r=8, p=1)
        return identity.dsa_public_key

    async def test_a_record_is_the_nodes_own_sentence(self, tmp_path):
        node = _node()
        try:
            await node.publish_release(_tree(str(tmp_path)))
            row = node.find_packages("nmesh")[0]
            assert row["node_id"] == node.id.raw.hex()
            assert row["published"] is True
            assert row["signer"] == node._identity.dsa_public_key.hex()
        finally:
            await node.stop()

    async def test_a_detached_key_needs_no_second_artefact(self, tmp_path):
        """It took a two-halved pairing, because records were filed under the
        publisher key — which names a machine by coincidence, and names nothing
        at all once the key is detached."""
        node = _node()
        try:
            path = str(tmp_path / "publisher.key")
            public = self._key(path)
            await node.publish_release(_tree(str(tmp_path / "tree")),
                                       key_path=path, passphrase="pass")
            row = node.find_packages("nmesh")[0]
            assert row["node_id"] == node.id.raw.hex()      # this machine…
            assert row["signer"] == public.hex()            # …that key
            assert row["published"] is True
        finally:
            await node.stop()

    async def test_a_record_is_filed_under_the_release_it_holds(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            entry = node._package_book.entry(
                bytes.fromhex(node.find_packages("nmesh")[0]["id"]))
            assert entry["release"] == bytes.fromhex(info["release"])
            assert node._package_book.holders(entry["release"]) == [entry]
        finally:
            await node.stop()

    async def test_only_a_published_record_offers_a_key_to_pin(self, tmp_path):
        """A node serving a copy is a mirror, and pinning a mirror would hand
        the machine to whoever handed you the bytes."""
        publisher, node = _node(), _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            descriptor = publisher._releases.get(info["release"])["release"]
            node._releases.offer(descriptor, node._identity.verify,
                                 node._trusts_publisher)
            # A mirror: it holds the bytes, as everything that recommends must.
            entry = node._releases.get(info["release"])
            node._packages.put(info["release_id"],
                               publisher._packages.get(info["release_id"]),
                               entry["sha256"])
            node._recommend_version = True
            monkey = _running_version_is(node, info["version"])
            await node._recommend_pass()
            monkey()
            row = node.find_packages("nmesh")[0]
            assert row["published"] is False and row["signer"] is None
            with pytest.raises(cr.ReleaseError, match="did not sign"):
                node.trust_package_signer(row["id"])
        finally:
            await node.stop(); await publisher.stop()

    async def test_a_release_nobody_here_can_point_at_is_not_recommended(
            self, tmp_path):
        """A record whose pointer resolves to nothing is a source that wastes
        everybody's round trip."""
        node = _node()
        try:
            node._recommend_version = True
            await node._recommend_pass()
            assert node.find_packages("nmesh") == []
        finally:
            await node.stop()

    async def test_the_holders_are_where_a_fetch_looks(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            from src import pkg_dir
            entry = node._releases.get(info["release"])
            raw, holder = _somebody_holds(entry)
            node._package_book.offer(
                pkg_dir.parse_record(raw, node._identity.verify), raw)
            assert holder in await node._release_sources_for(entry)
        finally:
            await node.stop()


class TestPublishingTouchesNothing:
    """Publishing is signing and announcing. The first cut of this pushed the
    tree onto the DHT as ~120 chunks, a Kademlia lookup each, paid up front for
    nodes that may never ask — which is what made publishing take minutes on a
    real mesh. Nothing goes anywhere now until somebody wants it."""

    async def test_publishing_makes_no_lookups_at_all(self, tmp_path):
        node = _node()
        try:
            lookups = []

            async def counted(node_id, *args, **kwargs):
                lookups.append(node_id)
                return []

            node.kad_lookup = counted
            await node.publish_release(_tree(str(tmp_path)))
            assert lookups == []
        finally:
            await node.stop()

    async def test_a_publisher_with_no_peers_still_publishes(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            assert info["version"] == "9.9.9"
            # And it holds the package, so it can answer whoever turns up.
            assert node._packages.has(info["release_id"])
        finally:
            await node.stop()

    async def test_the_package_is_kept_to_be_served(self, tmp_path):
        node = _node()
        try:
            info = await node.publish_release(_tree(str(tmp_path)))
            package = node._packages.get(info["release_id"])
            assert package is not None
            assert cr.open_package(package)["src/node.py"] == b"# the code\n"
            assert info["package_bytes"] == len(package)
            # (Whether the package is smaller than the tree depends on the
            # tree: tar headers dominate a three-file fixture. The real one is
            # measured in tests/integration/test_release.py.)
        finally:
            await node.stop()


class TestGossip:
    async def _release_from(self, publisher, tmp_path, version="9.9.9"):
        info = await publisher.publish_release(_tree(str(tmp_path), version))
        return (publisher._releases.get(info["release"])["release"],
                info["release"])

    async def test_an_announce_is_learned_and_passed_on_once(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            blob, release_key = await self._release_from(publisher, tmp_path)
            ingress, downstream = _FakePeer(), _FakePeer()
            node._peers = [ingress, downstream]
            packet = Packet.create(RELEASE_ANNOUNCE,
                                   ingress.authenticated_id.raw,
                                   b"\xff" * 20, b"\x00" + blob)
            await node._handle_release_announce(ingress, packet)
            await settle(node)
            assert node._releases.get(release_key) is not None
            assert any(p.type == RELEASE_ANNOUNCE for p in downstream.sent)
            assert ingress.sent == []          # never back where it came from

            downstream.sent.clear()
            await node._handle_release_announce(ingress, packet)
            await settle(node)
            assert downstream.sent == []       # the epidemic terminates
        finally:
            await publisher.stop(); await node.stop()

    async def test_an_untrusted_publisher_is_still_relayed(self, tmp_path):
        """Refusing to carry what we would not install would break discovery
        for every other operator."""
        publisher, node = _node(), _node()
        try:
            blob, release_key = await self._release_from(publisher, tmp_path)
            ingress, downstream = _FakePeer(), _FakePeer()
            node._peers = [ingress, downstream]
            await node._handle_release_announce(
                ingress, Packet.create(RELEASE_ANNOUNCE,
                                       ingress.authenticated_id.raw,
                                       b"\xff" * 20, b"\x00" + blob))
            await settle(node)
            assert any(p.type == RELEASE_ANNOUNCE for p in downstream.sent)
            listed = node.release_overview()["releases"][0]
            assert listed["trusted"] is False and listed["state"] == "untrusted"
            assert listed["action"] is None
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_forged_announce_is_dropped_and_not_relayed(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            blob, _ = await self._release_from(publisher, tmp_path)
            ingress, downstream = _FakePeer(), _FakePeer()
            node._peers = [ingress, downstream]
            for payload in (b"", b"garbage", os.urandom(300),
                            bytearray(blob[:-4] + b"0000")):
                await node._handle_release_announce(
                    ingress, Packet.create(RELEASE_ANNOUNCE,
                                           ingress.authenticated_id.raw,
                                           b"\xff" * 20, b"\x00" + bytes(payload)))
            assert len(node._releases) == 0
            assert downstream.sent == []
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_flood_of_announces_is_rate_limited(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            blob, _ = await self._release_from(publisher, tmp_path)
            ingress = _FakePeer()
            node._peers = [ingress]
            packet = Packet.create(RELEASE_ANNOUNCE,
                                   ingress.authenticated_id.raw,
                                   b"\xff" * 20, b"\x00" + blob)
            for _ in range(500):
                await node._handle_release_announce(ingress, packet)
                await settle(node)
            from src.node import _RELEASE_RATE_MAX
            # Keyed on the peer's identity, not on id(peer): the object's
            # address is reused after collection, and these tables are pruned
            # by window expiry rather than by peer lifetime.
            key = node._rate_key(ingress)
            assert node._release_rate[key][0] <= _RELEASE_RATE_MAX
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_new_peer_is_caught_up_on_what_we_know(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            blob, _ = await self._release_from(publisher, tmp_path)
            node._releases.offer(blob, node._identity.verify)
            peer = _FakePeer()
            await node._send_missing(peer, {})
            assert any(p.type == RELEASE_ANNOUNCE for p in peer.sent)
        finally:
            await publisher.stop(); await node.stop()

    async def test_replaying_an_older_release_does_not_walk_us_back(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            old_root = _tree(str(tmp_path / "old"), "1.0.0")
            new_root = _tree(str(tmp_path / "new"), "2.0.0")
            old = await publisher.publish_release(old_root, ts=1000)
            old_descriptor = publisher._releases.get(old["release"])["release"]
            new = await publisher.publish_release(new_root, ts=2000)
            old_blob = old_descriptor
            new_blob = publisher._releases.get(new["release"])["release"]
            ingress = _FakePeer()
            node._peers = [ingress]
            for blob in (new_blob, old_blob):
                await node._handle_release_announce(
                    ingress, Packet.create(RELEASE_ANNOUNCE,
                                           ingress.authenticated_id.raw,
                                           b"\xff" * 20, b"\x00" + blob))
            assert node._releases.get(new["release"])["version"] == "2.0.0"
        finally:
            await publisher.stop(); await node.stop()


class TestWhatMayBeInstalled:
    async def _offer(self, node, publisher, tmp_path, version="9.9.9", ts=None):
        info = await publisher.publish_release(_tree(str(tmp_path), version),
                                               ts=ts)
        blob = publisher._releases.get(info["release"])["release"]
        node._releases.offer(blob, node._identity.verify,
                             node._trusts_publisher)
        # The package lives with the publisher; in a two-node test with no link
        # between them, hand the node that store so the fetch is real.
        node._packages = publisher._packages
        return info

    async def test_an_unpinned_publisher_installs_nothing(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            info = await self._offer(node, publisher, tmp_path)
            with pytest.raises(cr.ReleaseError, match="not trusted"):
                await node.install_release(info["release"])
        finally:
            await publisher.stop(); await node.stop()

    async def test_pinning_the_publisher_makes_it_installable(self, tmp_path,
                                                              monkeypatch):
        publisher, node = _node(), _node()
        try:
            info = await self._offer(node, publisher, tmp_path)
            node.trust_publisher(publisher._identity.dsa_public_key.hex(), "them")
            overview = node.release_overview()["releases"][0]
            assert overview["state"] == "available" and overview["action"] == "install"

            applied = {}
            async def fake_apply(files, version, **kwargs):
                applied.update({"files": files, "version": version})
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", fake_apply)
            result = await node.install_release(info["release"])
            assert result["version"] == "9.9.9"
            assert applied["files"]["src/node.py"] == b"# the code\n"
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_version_that_is_not_newer_is_refused(self, tmp_path,
                                                          monkeypatch):
        """Anti-rollback at the point it matters: the catalogue orders by
        signed time, but what gets installed is ordered by version."""
        publisher, node = _node(), _node()
        try:
            monkeypatch.setattr("src.version.__version__", "5.0.0")
            info = await self._offer(node, publisher, tmp_path, version="1.0.0")
            node.trust_publisher(publisher._identity.dsa_public_key.hex())
            assert node.release_overview()["releases"][0]["state"] == "older"
            with pytest.raises(cr.ReleaseError, match="not newer"):
                await node.install_release(info["release"])
        finally:
            await publisher.stop(); await node.stop()

    async def test_the_version_we_already_run_is_not_offered(self, tmp_path,
                                                             monkeypatch):
        publisher, node = _node(), _node()
        try:
            monkeypatch.setattr("src.version.__version__", "9.9.9")
            await self._offer(node, publisher, tmp_path, version="9.9.9")
            node.trust_publisher(publisher._identity.dsa_public_key.hex())
            entry = node.release_overview()["releases"][0]
            assert entry["state"] == "running" and entry["action"] is None
        finally:
            await publisher.stop(); await node.stop()

    async def test_an_unknown_release_is_refused(self, tmp_path):
        node = _node()
        try:
            for bad in ("", "zz", "aa" * 20, "not hex"):
                with pytest.raises(cr.ReleaseError):
                    await node.install_release(bad)
        finally:
            await node.stop()

    async def test_content_that_does_not_match_the_signed_root_is_refused(
            self, tmp_path, monkeypatch):
        """The descriptor names a root; if what comes back off the DHT is not
        that tree, nothing is installed. Content addressing does the work —
        this checks we actually act on it."""
        publisher, node = _node(), _node()
        try:
            info = await self._offer(node, publisher, tmp_path)
            node.trust_publisher(publisher._identity.dsa_public_key.hex())

            # A package that is a valid tree but not the version signed for.
            monkeypatch.setattr(
                node._packages, "get",
                lambda ident: cr.build_package(
                    {"src/version.py": b'__version__ = "6.6.6"\n',
                     "start.sh": b"#!/bin/sh\n"}))
            with pytest.raises(cr.ReleaseError, match="announces"):
                await node.install_release(info["release"])
        finally:
            await publisher.stop(); await node.stop()

    async def test_content_that_cannot_be_fetched_installs_nothing(
            self, tmp_path, monkeypatch):
        publisher, node = _node(), _node()
        try:
            info = await self._offer(node, publisher, tmp_path)
            node.trust_publisher(publisher._identity.dsa_public_key.hex())

            monkeypatch.setattr(node._packages, "get", lambda ident: None)
            async def _nowhere(entry):
                return []

            monkeypatch.setattr(node, "_release_sources_for", _nowhere)
            with pytest.raises(cr.ReleaseError, match="could not be fetched"):
                await node.install_release(info["release"])
        finally:
            await publisher.stop(); await node.stop()


class TestPinsOnTheNode:
    async def test_a_pin_survives_a_restart(self, tmp_path):
        publisher = _node()
        try:
            key = publisher._identity.dsa_public_key.hex()
            first = _node(str(tmp_path))
            first.trust_publisher(key, "them", auto=True)
            await first.stop()
            again = _node(str(tmp_path))
            try:
                assert again._publishers.pinned(bytes.fromhex(key))
                assert again.release_overview()["publishers"][0]["auto"] is True
            finally:
                await again.stop()
        finally:
            await publisher.stop()

    async def test_pinning_applies_to_what_we_already_heard(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            node._releases.offer(blob, node._identity.verify,
                                 node._trusts_publisher)
            assert node.release_overview()["releases"][0]["trusted"] is False
            node.trust_publisher(publisher._identity.dsa_public_key.hex())
            assert node.release_overview()["releases"][0]["trusted"] is True
        finally:
            await publisher.stop(); await node.stop()

    async def test_unpinning_takes_the_offer_away_again(self, tmp_path):
        publisher, node = _node(), _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            node._releases.offer(blob, node._identity.verify,
                                 node._trusts_publisher)
            entry = node.trust_publisher(
                publisher._identity.dsa_public_key.hex())
            assert node.release_overview()["releases"][0]["state"] == "available"
            assert node.untrust_publisher(entry["id"]) is True
            assert node.release_overview()["releases"][0]["state"] == "untrusted"
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_stale_trusted_flag_never_authorises_an_install(self, tmp_path):
        """The flag on a catalogue entry is for display. What authorises an
        install is the pin, read at the moment it is asked."""
        publisher, node = _node(), _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            node.trust_publisher(publisher._identity.dsa_public_key.hex())
            node._releases.offer(blob, node._identity.verify,
                                 node._trusts_publisher)
            entry = node._releases.get(info["release"])
            assert entry["trusted"] is True

            # Drop the pin behind the catalogue's back, leaving the flag set.
            node._publishers.remove(cr.publisher_id(
                publisher._identity.dsa_public_key).hex())
            assert entry["trusted"] is True
            with pytest.raises(cr.ReleaseError, match="not trusted"):
                await node.install_release(info["release"])
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_key_that_is_not_a_key_is_refused(self):
        node = _node()
        try:
            for bad in ("", "zz", "not hex"):
                with pytest.raises(cr.ReleaseError):
                    node.trust_publisher(bad)
        finally:
            await node.stop()


class TestTheRestartGuard:
    """An automatic install ends in a restart, so it has to be able to give up.

    The dangerous shape is not a bad release — it is a release that installs
    cleanly and never becomes the running version: without a record that
    outlives the exit, the node would install it and restart into it for ever,
    on a machine nobody is watching."""

    async def _armed(self, tmp_path, monkeypatch, state_dir, installed):
        """A node on ``state_dir`` that is offered 9.9.9 by an auto publisher."""
        publisher = _node()
        info = await publisher.publish_release(_tree(str(tmp_path / "tree")))
        blob = publisher._releases.get(info["release"])["release"]
        node = _node(str(state_dir))
        node._packages = publisher._packages
        node.trust_publisher(publisher._identity.dsa_public_key.hex(), "them",
                             auto=True)
        node._releases.offer(blob, node._identity.verify, node._trusts_publisher)

        async def fake_apply(files, version, **kwargs):
            installed.append(version)
            return {"applied": version, "restart_required": True}

        monkeypatch.setattr(updater, "apply_files", fake_apply)
        return publisher, node, info

    async def test_an_install_that_never_takes_is_abandoned(self, tmp_path,
                                                            monkeypatch):
        state = tmp_path / "state"
        installed, restarts, outcomes = [], [], []
        for _boot in range(cr.MAX_AUTO_ATTEMPTS + 1):
            # Each iteration is one boot of the same node: same state directory,
            # and a running version that is still not the one installed.
            publisher, node, _info = await self._armed(tmp_path, monkeypatch,
                                                       state, installed)
            node.set_restart_hook(lambda: restarts.append(1) or True)
            try:
                await node._release_pass()
                outcomes.append(node.release_overview()["log"][-1]["outcome"])
            finally:
                await publisher.stop(); await node.stop()
        assert installed == ["9.9.9"] * cr.MAX_AUTO_ATTEMPTS
        assert len(restarts) == cr.MAX_AUTO_ATTEMPTS
        # And the last boot says so: an update that has given up looks exactly
        # like one that never started unless the log distinguishes them.
        assert outcomes[-1] == "abandoned"

    async def test_coming_back_on_the_old_code_is_said_out_loud(self, tmp_path,
                                                                monkeypatch):
        state = tmp_path / "state"
        installed = []
        publisher, node, _info = await self._armed(tmp_path, monkeypatch, state,
                                                   installed)
        node.set_restart_hook(lambda: True)
        try:
            await node._release_pass()
        finally:
            await publisher.stop(); await node.stop()
        again = _node(str(state))
        try:
            entry = again.release_overview()["log"][-1]
            assert entry["version"] == "9.9.9" and entry["outcome"] == "did not take"
        finally:
            await again.stop()

    async def test_an_install_that_took_leaves_no_record(self, tmp_path,
                                                          monkeypatch):
        """The journal is a guard, not a history: a release that became the
        running version is forgotten, so a later one is judged on its own."""
        state = tmp_path / "state"
        installed = []
        publisher, node, _info = await self._armed(tmp_path, monkeypatch, state,
                                                   installed)
        node.set_restart_hook(lambda: True)
        try:
            await node._release_pass()
        finally:
            await publisher.stop(); await node.stop()
        journal = cr.AutoInstallJournal(str(state / "autoinstall.json"))
        assert len(journal) == 1
        assert journal.settle("9.9.9") == []
        assert len(cr.AutoInstallJournal(str(state / "autoinstall.json"))) == 0

    async def test_an_operator_installing_by_hand_clears_the_guard(
            self, tmp_path, monkeypatch):
        """A deliberate act is a fresh start — otherwise an abandoned release
        could never be retried at all."""
        state = tmp_path / "state"
        installed = []
        publisher, node, info = await self._armed(tmp_path, monkeypatch, state,
                                                  installed)
        node.set_restart_hook(lambda: True)
        try:
            await node._release_pass()
            release_id = node._releases.get(info["release"])["release_id"]
            assert node._auto_journal.attempts(release_id.hex()) == 1
            await node.install_release(info["release"])
            assert node._auto_journal.attempts(release_id.hex()) == 0
        finally:
            await publisher.stop(); await node.stop()


class TestAutomaticInstall:
    async def _ready(self, tmp_path, monkeypatch, auto=True):
        publisher, node = _node(), _node()
        info = await publisher.publish_release(_tree(str(tmp_path)))
        blob = publisher._releases.get(info["release"])["release"]
        node._packages = publisher._packages
        entry = node.trust_publisher(
            publisher._identity.dsa_public_key.hex(), "them", auto=auto)
        node._releases.offer(blob, node._identity.verify, node._trusts_publisher)
        installed = []

        async def fake_apply(files, version, **kwargs):
            installed.append(version)
            return {"applied": version, "restart_required": True}

        monkeypatch.setattr(updater, "apply_files", fake_apply)
        return publisher, node, info, entry, installed

    async def test_a_pass_installs_what_auto_was_asked_for(self, tmp_path,
                                                           monkeypatch):
        publisher, node, _info, _entry, installed = await self._ready(
            tmp_path, monkeypatch)
        try:
            assert await node._release_pass() == "9.9.9"
            assert installed == ["9.9.9"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_trusting_without_auto_installs_nothing(self, tmp_path,
                                                          monkeypatch):
        """Two decisions: whose code we accept, and whether they get to install
        it while nobody is watching."""
        publisher, node, _info, _entry, installed = await self._ready(
            tmp_path, monkeypatch, auto=False)
        try:
            assert await node._release_pass() is None
            assert installed == []
        finally:
            await publisher.stop(); await node.stop()

    async def test_the_same_release_is_not_retried_in_a_loop(self, tmp_path,
                                                             monkeypatch):
        publisher, node, _info, _entry, installed = await self._ready(
            tmp_path, monkeypatch)
        try:
            await node._release_pass()
            assert await node._release_pass() is None
            assert installed == ["9.9.9"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_failing_release_is_recorded_and_not_retried_at_once(
            self, tmp_path, monkeypatch):
        publisher, node, _info, _entry, _installed = await self._ready(
            tmp_path, monkeypatch)
        try:
            async def boom(files, version, **kwargs):
                raise updater.UpdateError("disk full")

            monkeypatch.setattr(updater, "apply_files", boom)
            assert await node._release_pass() is None
            assert node.release_overview()["log"][-1]["outcome"] == "failed"
            assert await node._release_pass() is None
        finally:
            await publisher.stop(); await node.stop()

    async def test_an_install_restarts_the_node_onto_it(self, tmp_path,
                                                        monkeypatch):
        """A tree written and never started is an update that did not happen."""
        publisher, node, _info, _entry, installed = await self._ready(
            tmp_path, monkeypatch)
        restarts = []
        node.set_restart_hook(lambda: restarts.append(1) or True)
        try:
            assert await node._release_pass() == "9.9.9"
            assert installed == ["9.9.9"] and len(restarts) == 1
            assert node.release_overview()["log"][-1]["detail"] == "restarting onto it"
        finally:
            await publisher.stop(); await node.stop()

    async def test_with_nothing_to_bring_it_back_it_stays_up_and_says_so(
            self, tmp_path, monkeypatch):
        """Exiting with no service manager is worse than running the old code.
        The hook decides that, and the operator is told either way."""
        publisher, node, _info, _entry, _installed = await self._ready(
            tmp_path, monkeypatch)
        node.set_restart_hook(lambda: False)
        try:
            assert await node._release_pass() == "9.9.9"
            assert "no service manager" in \
                node.release_overview()["log"][-1]["detail"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_restart_hook_that_explodes_does_not_kill_the_pass(
            self, tmp_path, monkeypatch):
        publisher, node, _info, _entry, _installed = await self._ready(
            tmp_path, monkeypatch)

        def boom():
            raise RuntimeError("no")

        node.set_restart_hook(boom)
        try:
            assert await node._release_pass() == "9.9.9"
            assert "restart failed" in node.release_overview()["log"][-1]["detail"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_an_announce_wakes_the_pass_instead_of_waiting_a_sweep(
            self, tmp_path, monkeypatch):
        """Five minutes between an operator publishing and a node taking it is
        the difference between "it works" and "it does not"."""
        publisher = _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            node = _node()
            node.trust_publisher(publisher._identity.dsa_public_key.hex(),
                                 "them", auto=True)
            try:
                peer = _FakePeer()
                packet = Packet.create(RELEASE_ANNOUNCE, publisher.id.raw,
                                       node.id.raw, b"\x01" + blob)
                await node._handle_release_announce(peer, packet)
                assert node._release_wake.is_set()
            finally:
                await node.stop()
        finally:
            await publisher.stop()

    async def test_an_unpinned_publisher_cannot_make_us_wake(self, tmp_path):
        """Arrival must not be a lever a stranger can pull."""
        publisher = _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            node = _node()
            try:
                await node._handle_release_announce(
                    _FakePeer(), Packet.create(RELEASE_ANNOUNCE,
                                               publisher.id.raw, node.id.raw,
                                               b"\x01" + blob))
                assert not node._release_wake.is_set()
                # Pinned, but not for automatic installation: still no wake.
                node.trust_publisher(publisher._identity.dsa_public_key.hex(),
                                     "them", auto=False)
                node._releases = cr.ReleaseBook()
                await node._handle_release_announce(
                    _FakePeer(), Packet.create(RELEASE_ANNOUNCE,
                                               publisher.id.raw, node.id.raw,
                                               b"\x01" + blob))
                assert not node._release_wake.is_set()
            finally:
                await node.stop()
        finally:
            await publisher.stop()

    async def test_the_loop_survives_a_pass_that_explodes(self, tmp_path,
                                                          monkeypatch):
        """Zero crash: this loop dying would silently stop the updates an
        operator asked for."""
        import asyncio
        monkeypatch.setattr("src.node._RELEASE_FIRST_TICK", 0.01)
        monkeypatch.setattr("src.node._RELEASE_SETTLE", 0.0)
        node = _node()
        node._release_sweep_delay = lambda: 0.01
        node._running = True
        calls = []

        async def explode():
            calls.append(1)
            raise RuntimeError("boom")

        node._release_pass = explode
        task = asyncio.create_task(node._release_loop())
        try:
            for _ in range(50):
                await asyncio.sleep(0.01)
                if len(calls) >= 3:
                    break
            assert len(calls) >= 3 and not task.done()
        finally:
            node._running = False
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await node.stop()


class TestPublishingItselfWhenAsked:
    """Off unless somebody asked. A release is the one payload that replaces
    another node's program, and this signs one with the identity the node keeps
    unlocked for as long as it runs — so the default is the only safe one, and
    what the setting buys is a node that updates itself and then stops sitting
    on the new version because nobody pressed a button."""

    def _tree_at_running_version(self, tmp_path):
        from src.version import __version__ as running
        return _tree(str(tmp_path), running), running

    async def test_it_publishes_nothing_by_default(self, tmp_path):
        node = _node()
        try:
            assert await node._auto_publish_pass() is None
            assert node.release_overview()["releases"] == []
        finally:
            await node.stop()

    async def test_it_offers_the_running_version_when_switched_on(self, tmp_path, monkeypatch):
        _root, running = self._tree_at_running_version(tmp_path)
        node = _node()
        node._release_auto_publish = True
        monkeypatch.setattr("src.updater.install_root", lambda: str(tmp_path))
        try:
            assert await node._auto_publish_pass() == running
            listed = node.release_overview()["releases"]
            assert [entry["version"] for entry in listed] == [running]
            assert listed[0]["mine"] is True
        finally:
            await node.stop()

    async def test_a_second_pass_publishes_nothing_new(self, tmp_path, monkeypatch):
        """Idempotent by asking whether *our* key already offers this exact
        version, so a restart or a re-announce costs nothing."""
        self._tree_at_running_version(tmp_path)
        node = _node()
        node._release_auto_publish = True
        monkeypatch.setattr("src.updater.install_root", lambda: str(tmp_path))
        try:
            assert await node._auto_publish_pass() is not None
            assert await node._auto_publish_pass() is None
            assert len(node.release_overview()["releases"]) == 1
        finally:
            await node.stop()

    async def test_a_tree_it_cannot_publish_is_not_retried_at_once(self, tmp_path, monkeypatch):
        """Reading and hashing a tree is not free, and a tree that will not
        publish does not become publishable because we asked again a second
        later."""
        node = _node()
        node._release_auto_publish = True
        tries = []

        async def _refuses(*a, **k):
            tries.append(1)
            raise cr.ReleaseError("no")

        node.publish_release = _refuses
        try:
            assert await node._auto_publish_pass() is None
            assert await node._auto_publish_pass() is None
            assert len(tries) == 1
        finally:
            await node.stop()


class TestWatchingAPackage:
    """What a page reads back about a package it watches.

    A subscription names a **package**; a directory record names **a node
    holding one**. Both ids are twenty bytes of hex, so nothing about either
    says which it is — and every bug below is one of the two being handed to
    something that wanted the other. The card asked for its subscription under
    the record id and was told there was none, so the box never stayed ticked
    and the two settings beside it stayed disabled with no way to reach them.
    The watching table then offered an **Open** button carrying the subscription
    id, and the package page could only answer "package not found" about a
    package this very node holds."""

    async def _watched(self, tmp_path, **flags):
        node = _node()
        await node.publish_release(_tree(str(tmp_path / "tree")))
        record_id = node.find_packages("nmesh")[0]["id"]
        node.subscribe_package(record_id, **flags)
        return node, record_id

    async def test_the_record_it_was_pressed_on_says_it_is_watched(self, tmp_path):
        node, record_id = await self._watched(tmp_path, auto=True, quorum=2)
        try:
            subscription = node.package_entry(record_id)["subscription"]
            assert subscription is not None
            assert subscription["auto"] is True and subscription["quorum"] == 2
        finally:
            await node.stop()

    async def test_so_does_somebody_else_s_copy_of_the_same_package(self, tmp_path):
        """The point of naming a package rather than a record: the toggle is on
        whatever copy is open, and there is one answer for all of them."""
        from src import pkg_dir
        node, record_id = await self._watched(tmp_path)
        try:
            release = node._package_book.entry(bytes.fromhex(record_id))
            raw, _their_id = _somebody_holds({"version": release["version"],
                                              "key": release["release"]})
            mirror = pkg_dir.parse_record(raw, node._identity.verify)
            node._package_book.offer(mirror, raw)
            other = pkg_dir.entry_key(mirror).hex()
            assert other != record_id
            assert node.package_entry(other)["subscription"] is not None
        finally:
            await node.stop()

    async def test_the_row_points_at_a_record_a_page_can_open(self, tmp_path):
        node, record_id = await self._watched(tmp_path)
        try:
            row = node.subscriptions()[0]
            assert row["package"]["id"] == record_id
            assert node.package_entry(row["package"]["id"]) is not None
            # And the row's own id names the subscription, which the package
            # directory knows nothing about. Handing it to a page that reads
            # records is what printed "package not found".
            assert row["id"] != record_id
            assert node.package_entry(row["id"]) is None
        finally:
            await node.stop()

    async def test_stopping_works_under_either_name(self, tmp_path):
        node, record_id = await self._watched(tmp_path)
        try:
            assert node.unsubscribe_package(record_id) is True
            node.subscribe_package(record_id)
            assert node.unsubscribe_package(
                node.subscriptions()[0]["id"]) is True
            assert node.subscriptions() == []
        finally:
            await node.stop()

    async def test_a_quorum_of_one_is_met_by_the_key_that_signed_it(self, tmp_path):
        """One means *install what it finds*, and it can only mean that if the
        offer in front of the operator counts. It is still an offer they pinned:
        with no pin nothing is counted and the install is held."""
        node, record_id = await self._watched(tmp_path, auto=True)
        try:
            record = node._package_book.entry(bytes.fromhex(record_id))
            assert node._package_agreement(record) == (0, 1)
            node.trust_package_signer(record_id, auto=True)
            assert node._package_agreement(record) == (1, 1)
        finally:
            await node.stop()

    async def test_a_quorum_of_two_still_waits_for_a_second_party(self, tmp_path):
        node, record_id = await self._watched(tmp_path, auto=True, quorum=2)
        try:
            node.trust_package_signer(record_id, auto=True, endorsed=True)
            record = node._package_book.entry(bytes.fromhex(record_id))
            assert node._package_agreement(record) == (1, 2)
            installs = []
            node.install_release_entry = lambda *a, **k: installs.append(a)
            await node._subscribed_install_pass()
            assert installs == []
        finally:
            await node.stop()

    async def test_the_card_counts_the_publishers_of_this_package(self, tmp_path):
        """A fork published under another name is another package, and it must
        not turn up in the number printed beside this one — the same rule the
        quorum already followed, and now the same expression of it."""
        from src.crypto import CryptoIdentity
        from src import pkg_dir
        node, record_id = await self._watched(tmp_path)
        try:
            mine = node._package_book.entry(bytes.fromhex(record_id))
            stranger = CryptoIdentity()
            raw = pkg_dir.build_record(
                pkg_dir.KIND_CORE, "NMeshy", mine["version"], mine["release"],
                mine["src"], stranger.dsa_public_key, stranger.sign,
                signer_pub=stranger.dsa_public_key,
                signer_sign=stranger.sign)
            fork = pkg_dir.parse_record(raw, node._identity.verify)
            node._package_book.offer(fork, raw)
            assert node.package_entry(record_id)["attesters"] == 1
        finally:
            await node.stop()

    async def test_installing_it_marks_the_version_as_seen(self, tmp_path,
                                                           monkeypatch):
        """Written under the package, like the subscription itself. Under the
        record id it wrote nothing, so every sweep announced a version this
        machine had already installed."""
        node, record_id = await self._watched(tmp_path)
        try:
            node.trust_publisher(node._identity.dsa_public_key.hex(), "me")

            async def fake_apply(files, version, **kwargs):
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", fake_apply)
            await node.install_package(record_id)
            assert node.subscriptions()[0]["version_seen"] == "9.9.9"
        finally:
            await node.stop()

    def _stranger_publishes(self, node, name, version, src=None):
        """Somebody nobody pinned, filing a record under a watched name a
        moment later. Costs them one signature."""
        from src.crypto import CryptoIdentity
        from src import pkg_dir
        stranger = CryptoIdentity()
        raw = pkg_dir.build_record(
            pkg_dir.KIND_CORE, name, version, os.urandom(20),
            src if src is not None else os.urandom(32),
            stranger.dsa_public_key, stranger.sign,
            signer_pub=stranger.dsa_public_key, signer_sign=stranger.sign,
            ts=int(time.time()) + 60)
        record = pkg_dir.parse_record(raw, node._identity.verify)
        node._package_book.offer(record, raw)
        return record

    async def test_a_record_that_read_nothing_agrees_with_nothing(self, tmp_path):
        """A publication carrying no source digest says nothing about the code,
        so pinning its key buys it no place in a quorum."""
        from src import pkg_dir
        node, record_id = await self._watched(tmp_path, auto=True)
        try:
            record = self._stranger_publishes(node, "NMesh", "9.9.10",
                                              src=b"\x00" * 32)
            node.trust_publisher(record["signer"].hex(), "them", auto=True)
            held = node._package_book.entry(pkg_dir.entry_key(record))
            assert node._package_agreement(held) == (0, 1)
        finally:
            await node.stop()

    async def test_a_stranger_signing_last_does_not_take_the_row(self, tmp_path):
        """A name is not owned: anybody may file a record under one. Ranking a
        watched package by *newest* alone would hand every unattended install,
        and the key the row names, to whoever signed a second later."""
        node, record_id = await self._watched(tmp_path, auto=True)
        try:
            node.trust_package_signer(record_id, auto=True)
            self._stranger_publishes(node, "NMesh", "9.9.10")
            row = node.subscriptions()[0]
            assert row["package"]["id"] == record_id
            assert row["package"]["version"] == "9.9.9"
        finally:
            await node.stop()


class TestPinningFromAnAppsPage:
    """The same button on two kinds of record, and it must not mean the same
    thing twice.

    Installing an app by hand needs no pin — a person pressed it. The pin is for
    the other half, a version landing on its own, and it is offered on an app's
    card for exactly that. What it must never do is put the app's author on the
    list of keys allowed to replace the program this node runs: that list is one
    list, and an app author is not somebody an operator decided to take a
    program from."""

    async def _published_app(self):
        node = _node()
        await node.publish_store_app("Sketchpad", "1.0.0",
                                     {"main.py": b"print(1)\n"})
        return node, node.find_packages("sketch")[0]["id"]

    async def test_the_key_is_pinned_but_not_for_this_node_s_code(self):
        node, record_id = await self._published_app()
        try:
            signer = bytes.fromhex(node.package_entry(record_id)["signer"])
            node.trust_package_signer(record_id)
            assert node._publishers.pinned(signer) is True
            assert node._publishers.may_install_code(signer) is False
        finally:
            await node.stop()

    async def test_it_still_counts_as_the_party_a_quorum_asks_for(self):
        """Which is what the button is for: with the author's key chosen, a
        watched app may install a new version on its own."""
        node, record_id = await self._published_app()
        try:
            node.subscribe_package(record_id, auto=True)
            record = node._package_book.entry(bytes.fromhex(record_id))
            assert node._package_agreement(record) == (0, 1)
            node.trust_package_signer(record_id)
            assert node._package_agreement(record) == (1, 1)
        finally:
            await node.stop()

    async def test_a_release_signed_by_that_key_is_still_refused(self, tmp_path):
        """The half that would be a vulnerability rather than a gap: the same
        key signing node software gets nothing from having been pinned here."""
        node, record_id = await self._published_app()
        try:
            node.trust_package_signer(record_id)
            info = await node.publish_release(_tree(str(tmp_path)))
            release = node._releases.get(info["release"])
            # Published by this node's own identity — the very key just pinned
            # from the app — and it is still not a key that may replace code.
            assert release["publisher"] == node._identity.dsa_public_key
            assert node._trusts_publisher(release["publisher"]) is False
            with pytest.raises(cr.ReleaseError):
                await node.install_release_entry(release)
        finally:
            await node.stop()


class TestUnattendedUpdatesThatHoldUp:
    """An update the operator asked to take on its own has to land on a mesh
    that flaps, and must never cost them the machine.

    Each test here is a way it used to fail: tried once and never again after a
    link dropped mid-download, one restart per version for a node back after a
    week away, a tree that would not start installed again and again, and an
    update that undid itself without a word."""

    async def _ready(self, tmp_path, monkeypatch, versions=("9.9.9",),
                     state=None):
        publisher, node = _node(), _node(str(state) if state else None)
        infos = []
        for index, version in enumerate(versions):
            infos.append(await publisher.publish_release(
                _tree(str(tmp_path / f"tree{index}"), version),
                ts=int(time.time()) + index))
        node._packages = publisher._packages
        node.trust_publisher(publisher._identity.dsa_public_key.hex(), "them",
                             auto=True)
        for info in infos:
            node._releases.offer(publisher._releases.get(info["release"])["release"],
                                 node._identity.verify, node._trusts_publisher)
        installed = []

        async def fake_apply(files, version, **kwargs):
            installed.append(version)
            return {"applied": version, "restart_required": True}

        monkeypatch.setattr(updater, "apply_files", fake_apply)
        node.set_restart_hook(lambda: True)
        return publisher, node, infos, installed

    async def test_a_failed_install_is_tried_again_rather_than_never(
            self, tmp_path, monkeypatch):
        publisher, node, infos, installed = await self._ready(tmp_path, monkeypatch)
        try:
            calls = []

            async def flaky(files, version, **kwargs):
                calls.append(version)
                if len(calls) == 1:
                    raise updater.UpdateError("nobody holding it answered")
                installed.append(version)
                return {"applied": version, "restart_required": True}

            monkeypatch.setattr(updater, "apply_files", flaky)
            assert await node._release_pass() is None
            assert "trying again" in node.release_overview()["log"][-1]["detail"]
            # Not at once: a mesh that just failed is given a minute.
            assert await node._release_pass() is None and len(calls) == 1
            assert 0 < node._release_retry_delay() <= 60.0
            monkeypatch.setattr("src.node._RELEASE_RETRY_MIN", 0.0)
            rid = node._releases.get(infos[0]["release"])["release_id"]
            node._release_tried[rid] = (1, 0.0)
            assert await node._release_pass() == "9.9.9"
            assert installed == ["9.9.9"]
            # Installed: not again in this process, and nothing left to retry.
            assert await node._release_pass() is None
            assert node._release_retry_delay() is None
        finally:
            await publisher.stop(); await node.stop()

    async def test_the_wait_doubles_and_stops_growing(self, tmp_path, monkeypatch):
        publisher, node, infos, _installed = await self._ready(tmp_path, monkeypatch)
        try:
            async def boom(files, version, **kwargs):
                raise updater.UpdateError("disk full")

            monkeypatch.setattr(updater, "apply_files", boom)
            entry = node._releases.get(infos[0]["release"])
            waits = []
            for _ in range(10):
                await node._install_unattended(entry)
                failures, until = node._release_tried[entry["release_id"]]
                waits.append(round(until - time.monotonic()))
            assert waits[:3] == [60, 120, 240]
            assert max(waits) == 3600 and waits[-1] == 3600
        finally:
            await publisher.stop(); await node.stop()

    async def test_the_newest_release_is_the_one_installed(self, tmp_path,
                                                           monkeypatch):
        """A node back after a week has heard of every version published since;
        oldest first is one restart per version."""
        publisher, node, _infos, installed = await self._ready(
            tmp_path, monkeypatch, versions=("9.9.9", "9.9.11", "9.9.10"))
        try:
            assert await node._release_pass() == "9.9.11"
            assert installed == ["9.9.11"]
        finally:
            await publisher.stop(); await node.stop()

    async def test_a_tree_that_would_not_start_uses_up_its_attempts(
            self, tmp_path, monkeypatch):
        state = tmp_path / "state"
        publisher, node, infos, _installed = await self._ready(
            tmp_path, monkeypatch, state=state)
        try:
            async def refuses(files, version, **kwargs):
                raise updater.PreflightError("the new version would not start: x")

            monkeypatch.setattr(updater, "apply_files", refuses)
            monkeypatch.setattr("src.node._RELEASE_RETRY_MIN", 0.0)
            rid = node._releases.get(infos[0]["release"])["release_id"]
            for _ in range(cr.MAX_AUTO_ATTEMPTS):
                node._release_tried.pop(rid, None)
                assert await node._release_pass() is None
            assert node._auto_journal.exhausted(rid.hex())
            node._release_tried.pop(rid, None)
            assert await node._release_pass() is None
            assert node.release_overview()["log"][-1]["outcome"] == "abandoned"
        finally:
            await publisher.stop(); await node.stop()
        # Nothing restarted, so the next start does not report it as an install
        # that "did not take".
        again = _node(str(state))
        try:
            assert all(row["outcome"] != "did not take"
                       for row in again.release_overview()["log"])
        finally:
            await again.stop()

    async def test_a_rollback_is_said_and_the_release_given_up(self, tmp_path,
                                                               monkeypatch):
        state = tmp_path / "state"
        publisher, node, infos, _installed = await self._ready(
            tmp_path, monkeypatch, state=state)
        try:
            rid = node._releases.get(infos[0]["release"])["release_id"]
            node._auto_journal.record(rid.hex(), "9.9.9")
            node.note_rollback({"version": "9.9.9", "previous": "0.0.1",
                                "restored": True,
                                "reason": "started 3 times without staying up"})
            assert node._auto_journal.exhausted(rid.hex())
            row = node.release_overview()["log"][-1]
            assert row["outcome"] == "rolled back" and "0.0.1" in row["detail"]
            summaries = [a["summary"] for a in node.alerts.alerts()]
            assert any("rolled back" in text for text in summaries)
            assert await node._release_pass() is None
        finally:
            await publisher.stop(); await node.stop()

    async def test_the_sweep_goes_looking_for_what_a_pinned_key_published(
            self, tmp_path):
        """An announce is gossip and can miss a node entirely. A key pinned for
        automatic install is a subscription to this software in all but name,
        so the directory is asked."""
        from src import pkg_dir
        publisher, node = _node(), _node()
        try:
            info = await publisher.publish_release(_tree(str(tmp_path)))
            blob = publisher._releases.get(info["release"])["release"]
            # What a directory answer would leave behind: the record, and the
            # descriptor it points at. Nothing was announced.
            for raw in publisher._package_records.values():
                node._package_book.offer(
                    pkg_dir.parse_record(raw, node._identity.verify), raw)
            node._dht_store.put(bytes.fromhex(info["release"]), blob)
            assert await node._seek_pinned_releases() == 0     # nothing pinned
            node.trust_publisher(publisher._identity.dsa_public_key.hex(),
                                 "them", auto=False)
            assert await node._seek_pinned_releases() == 0     # pinned, not auto
            node.trust_publisher(publisher._identity.dsa_public_key.hex(),
                                 "them", auto=True)
            assert node._releases.get(info["release"]) is None
            assert await node._seek_pinned_releases() == 1
            assert node._releases.get(info["release"]) is not None
            assert node._release_wake.is_set()
            # Already in the book: not fetched again.
            assert await node._seek_pinned_releases() == 0
        finally:
            await publisher.stop(); await node.stop()

    async def test_the_loop_runs_every_pass(self, tmp_path, monkeypatch):
        """The subscription and recommendation passes existed, were tested, and
        were never called by anything but the tests."""
        monkeypatch.setattr("src.node._RELEASE_FIRST_TICK", 0.01)
        monkeypatch.setattr("src.node._RELEASE_SETTLE", 0.0)
        node = _node()
        node._release_sweep_delay = lambda: 0.01
        node._running = True
        ran = []
        for name in ("_auto_publish_pass", "_recommend_pass",
                     "_subscription_pass", "_release_pass",
                     "_subscribed_install_pass"):
            async def record(name=name):
                ran.append(name)
            setattr(node, name, record)
        task = asyncio.create_task(node._release_loop())
        try:
            for _ in range(100):
                await asyncio.sleep(0.01)
                if len(set(ran)) == 5:
                    break
            assert set(ran) == {"_auto_publish_pass", "_recommend_pass",
                                "_subscription_pass", "_release_pass",
                                "_subscribed_install_pass"}
        finally:
            node._running = False
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await node.stop()


class TestServingWhatItRuns:
    """A node is meant to carry the mesh's updates onward, not leave every
    download to whoever published. One that fetched its release holds it; one
    that updated any other way packs the tree it runs, and if that is exactly
    what a signed descriptor names, it holds that release too."""

    async def _runs(self, tmp_path, monkeypatch, tree, publisher_tree=None):
        publisher, node = _node(), _node()
        info = await publisher.publish_release(publisher_tree or tree)
        node._releases.offer(publisher._releases.get(info["release"])["release"],
                             node._identity.verify, node._trusts_publisher)
        monkeypatch.setattr(updater, "install_root", lambda: tree)
        node._recommend_version = True
        undo = _running_version_is(node, info["version"])
        return publisher, node, info, undo

    async def test_it_is_on_unless_an_operator_turns_it_off(self):
        from src import config
        assert config.defaults()["recommend_version"] is True

    async def test_a_node_that_never_fetched_its_release_serves_it_anyway(
            self, tmp_path, monkeypatch):
        tree = _tree(str(tmp_path / "running"))
        publisher, node, info, undo = await self._runs(tmp_path, monkeypatch,
                                                       tree)
        try:
            assert not node._packages.has(info["release_id"])
            await node._recommend_pass()
            assert node._packages.has(info["release_id"])
            row = node.find_packages("nmesh")[0]
            assert row["release"] == info["release"]
            assert row["published"] is False          # a mirror, not a signer
            # Once per version: the tree is not read again.
            node._own_tree = None
            await node._recommend_pass()
            assert node._own_tree is None
        finally:
            undo(); await publisher.stop(); await node.stop()

    async def test_a_tree_that_packs_to_other_bytes_is_not_vouched_for(
            self, tmp_path, monkeypatch):
        """Same version number, different code: offering it would be a record
        whose bytes nobody signed."""
        signed = _tree(str(tmp_path / "signed"))
        running = _tree(str(tmp_path / "running"),
                        extra={"src/patched.py": "# local change\n"})
        publisher, node, info, undo = await self._runs(
            tmp_path, monkeypatch, running, publisher_tree=signed)
        try:
            await node._recommend_pass()
            assert not node._packages.has(info["release_id"])
            assert node.find_packages("nmesh") == []
            assert node._recommended == ""
        finally:
            undo(); await publisher.stop(); await node.stop()


class TestADescriptorIsAskedOfWhoeverHoldsIt:
    """A package listed on a node's page that could not be fetched.

    Publishing keeps the descriptor in the publisher's own store and nowhere
    else until the directory sweep replicates it, a quarter of an hour later.
    The record pointing at it travels at once — so another node saw the
    package, asked the DHT for its descriptor, and the DHT asked the nodes
    closest to the key: never the one that had just signed "I hold this and I
    serve it"."""

    async def _seen_elsewhere(self, tmp_path):
        from src.node import _pkg_parse
        publisher, reader = _node(), _node()
        await publisher.publish_release(_tree(str(tmp_path)))
        raw = publisher._package_book.records()[0]
        reader._package_book.offer(_pkg_parse(raw, reader._identity.verify), raw)
        record_id = reader.find_packages("nmesh")[0]["id"]
        return publisher, reader, record_id

    async def test_the_holder_is_asked_before_the_dht(self, tmp_path):
        publisher, reader, record_id = await self._seen_elsewhere(tmp_path)
        try:
            asked = []

            async def find_value_at(node_id, key):
                asked.append(node_id)
                return publisher._dht_store.get(key) \
                    if node_id == publisher.id else None

            async def no_dht(key):
                pytest.fail("the DHT was asked although the holder answered")

            reader._dht_find_value_at = find_value_at
            reader.dht_get = no_dht
            described = await reader.package_descriptor(record_id)
            assert described is not None and described["version"] == "9.9.9"
            assert asked == [publisher.id]
            # Kept, so the next read — and a download — costs nothing.
            assert reader._dht_store.get(
                bytes.fromhex(reader.package_entry(record_id)["release"]))
        finally:
            await publisher.stop()
            await reader.stop()

    async def test_a_holder_handing_back_something_else_is_not_believed(
            self, tmp_path):
        publisher, reader, record_id = await self._seen_elsewhere(tmp_path)
        try:
            fell_back = []

            async def lying(node_id, key):
                return b"not the descriptor"

            async def dht(key):
                fell_back.append(key)
                return None

            reader._dht_find_value_at = lying
            reader.dht_get = dht
            assert await reader.package_descriptor(record_id) is None
            assert fell_back          # and the DHT was still asked
        finally:
            await publisher.stop()
            await reader.stop()

    async def test_the_holders_asked_are_bounded(self, tmp_path):
        from src.node import _DESCRIPTOR_HOLDERS_ASKED, _pkg_parse
        publisher, reader, record_id = await self._seen_elsewhere(tmp_path)
        try:
            entry = publisher._releases.get(
                publisher._releases.list()[0]["key"])
            for _ in range(8):
                raw, _holder = _somebody_holds(entry)
                reader._package_book.offer(
                    _pkg_parse(raw, reader._identity.verify), raw)
            asked = []

            async def silent(node_id, key):
                asked.append(node_id)
                return None

            async def dht(key):
                return None

            reader._dht_find_value_at = silent
            reader.dht_get = dht
            await reader.package_descriptor(record_id)
            assert len(asked) == _DESCRIPTOR_HOLDERS_ASKED
            assert asked[0] == publisher.id     # the record's own node first
        finally:
            await publisher.stop()
            await reader.stop()

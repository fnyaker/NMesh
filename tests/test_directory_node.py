"""
The node's side of the public directories: what it hands the books, how it asks
the network, and what a restart leaves of it.
"""
import asyncio
import os
import time

from src import MeshNode, dht, pkg_dir
from src.crypto import CryptoIdentity
from src.mesh import constants
from src.node import PSEUDO_ANNOUNCE, STORE
from src.node_id import NodeID
from src.packet import Packet
from src.pseudo_dir import build_claim, encode_claims, parse_claim
from tests.conftest import make_manager
from tests.test_pseudo_mesh import _FakePeer


def _node(path=None, **options):
    if path is not None:
        options.update(identity_path=str(path / "node.key"),
                       package_store_path=str(path / "node.packages"),
                       content_dir=str(path / "node.content"),
                       app_store_dir=str(path / "appstore"))
    return MeshNode(transport_manager=make_manager(), **options)


def _claim(pseudo, ts=1):
    identity = CryptoIdentity()
    return identity, build_claim(pseudo, identity.dsa_public_key,
                                 identity.sign, ts)


def _asks(node, monkeypatch, answers, attribute="_dir_find_at", closer=()):
    """Have the node ask these: ``{NodeID: reply}``, ``None`` never answering."""
    async def find(nid, key):
        if answers[nid] is None:
            await asyncio.sleep(60)
        return answers[nid]

    async def lookup(key, rounds=3):
        if closer is None:
            await asyncio.sleep(60)
        return list(closer)
    monkeypatch.setattr(node, attribute, find)
    monkeypatch.setattr(node, "_dir_targets_now", lambda key: list(answers))
    monkeypatch.setattr(node, "_dir_targets", lookup)


async def test_a_mute_node_and_a_stuck_lookup_lose_no_answer(monkeypatch):
    monkeypatch.setattr("src.node._DIR_LOOKUP_BUDGET", 0.3)
    node = _node()
    _, raw = _claim("Alice")
    _asks(node, monkeypatch, {NodeID(b"m" * 20): None,
                              NodeID(b"a" * 20): encode_claims([raw])}, closer=None)
    try:
        assert [r["pseudo"] for r in await node.lookup_pseudo("alice")] == ["Alice"]
        assert [r["pseudo"] for r in node.find_pseudo("ali")] == ["Alice"]
    finally:
        await node.stop()


async def test_nor_does_it_for_a_package(monkeypatch):
    monkeypatch.setattr("src.node._DIR_LOOKUP_BUDGET", 0.3)
    node, author = _node(), CryptoIdentity()
    raw = pkg_dir.build_record(pkg_dir.KIND_APP, "Chat", "1", b"r" * 20,
                               b"s" * 32, author.dsa_public_key, author.sign)
    _asks(node, monkeypatch, {NodeID(b"m" * 20): None, NodeID(b"a" * 20):
                              pkg_dir.encode_records([raw])},
          "_pkg_find_at", closer=None)
    try:
        assert [r["name"] for r in await node.search_packages("chat")] == ["Chat"]
    finally:
        await node.stop()


async def test_the_newest_name_wins_whoever_answers_last(monkeypatch):
    node, identity = _node(), CryptoIdentity()
    old, new = (build_claim(name, identity.dsa_public_key, identity.sign, ts)
                for name, ts in (("alice old", 1), ("alice new", 2)))
    _asks(node, monkeypatch, {NodeID(b"a" * 20): encode_claims([new]),
                              NodeID(b"b" * 20): encode_claims([old])})
    try:
        assert [r["pseudo"] for r in await node.lookup_pseudo("alice")] == [
            "alice new"]
    finally:
        await node.stop()


async def test_a_link_storing_without_end_leaves_what_we_published():
    node, peer = _node(dht_max_bytes=100_000), _FakePeer()
    try:
        ours = [await node.dht_put(os.urandom(1000)) for _ in range(40)]
        node._store_allowed = lambda peer: True
        for _ in range(300):
            value = os.urandom(1000)
            key = dht.content_key(value)
            await node._handle_store(peer, Packet.create(
                STORE, peer.authenticated_id.raw, node.id.raw, key + value))
        assert all(key in node._dht_store for key in ours)
    finally:
        await node.stop()


async def test_a_published_app_is_served_and_listed_after_a_restart(tmp_path):
    node = _node(tmp_path)
    info = await node.publish_store_app("Chat", "1.0", {"main.py": b"x" * 90_000})
    await node.stop()
    again = _node(tmp_path)
    try:
        meta, files = await again.fetch_signed_app(bytes.fromhex(info["release_id"]))
        assert files == {"main.py": b"x" * 90_000}
        assert [p["name"] for p in again.find_packages("chat")] == ["Chat"]
        assert len(again._package_records) == 1          # and filed again
    finally:
        await again.stop()


async def test_an_app_no_longer_held_is_not_offered_after_a_restart(tmp_path):
    node = _node(tmp_path)
    await node.publish_store_app("Chat", "1.0", {"main.py": b"x"})
    await node.stop()
    for kept in (tmp_path / "node.content").iterdir():
        kept.unlink()
    again = _node(tmp_path)
    try:
        assert not again._package_records and not again.find_packages("chat")
    finally:
        await again.stop()


async def test_an_installed_app_is_served_after_a_restart(tmp_path):
    author, node = _node(), _node(tmp_path)
    info = await author.publish_store_app("Chat", "1.0", {"main.py": b"x"})
    node.dht_get = author.dht_get
    release = await author.dht_get(bytes.fromhex(info["release_id"]))
    node._catalog.offer(release, node._identity.verify)
    assert await node.install_app(info["app_id"])
    await author.stop()
    await node.stop()
    again = _node(tmp_path)
    try:
        assert await again.fetch_signed_app(bytes.fromhex(info["release_id"]))
    finally:
        await again.stop()


async def test_a_new_link_is_sent_no_more_names_than_it_takes():
    node, peer = _node(pseudo="Alice"), _FakePeer()
    try:
        for i in range(60):
            _, raw = _claim(f"n{i}")
            node._pseudo_book.offer(parse_claim(raw, node._identity.verify), raw)
        await node._send_missing(peer, {})
        sent = [p.payload for p in peer.sent if p.type == PSEUDO_ANNOUNCE]
        assert len(sent) == constants._CATCH_UP_BATCH < constants._PSEUDO_RATE_MAX
        assert sent[0] == node._pseudo_claim
    finally:
        await node.stop()


async def test_a_member_is_known_without_a_certificate_chain():
    """A version 2 member has none."""
    node, member, banned = _node(), os.urandom(32), os.urandom(32)
    try:
        def entry(kh):
            return {"node_id": kh[:20], "signer": None}
        assert node._rank_name(entry(member)) == dht.STRANGER
        assert node._rank_package(entry(member)) == dht.STRANGER
        node._registry.known_keys = lambda: {member, banned}
        node._registry.banned_ids = lambda: frozenset({banned[:20]})
        node._standing_until = 0.0
        for kh in (member, banned):
            known = node._may_be_v2_member(kh[:20])     # one answer, asked twice
            assert known == (kh is member)
            assert node._rank_name(entry(kh)) == node._rank_package(entry(kh)) == (
                dht.KNOWN if known else dht.STRANGER)
        assert node._rank_name(entry(node.id.raw)) == dht.CHOSEN
    finally:
        await node.stop()


async def test_publishing_twice_in_a_second_is_no_contradiction():
    node = _node()
    try:
        started = int(time.time())
        for version in ("1", "2"):
            node.sign_package_record(pkg_dir.KIND_APP, "Chat", version,
                                     os.urandom(20), b"s" * 32)
        (held,) = node._package_book.of_node(node.id.raw)
        assert held["version"] == "2" and held["ts"] > started
        assert node._package_book.equivocated(node.id.raw) is None
    finally:
        await node.stop()


async def test_version_1s_own_releases_stay_out(monkeypatch):
    node, author = _node(), CryptoIdentity()
    raw = pkg_dir.build_record(pkg_dir.KIND_CORE, "NMesh", "1", b"r" * 20,
                               b"s" * 32, author.dsa_public_key, author.sign)
    _asks(node, monkeypatch, {NodeID(b"a" * 20): pkg_dir.encode_records([raw])},
          "_pkg_find_at")
    try:
        assert await node.search_packages("nmesh") == []
        node._restore_packages([raw])
        assert len(node._package_book) == 0
    finally:
        await node.stop()


async def test_a_name_given_up_is_not_found_again(monkeypatch):
    """The newer claim is filed under the new name: nothing under the old one
    contradicts a holder that kept what it had."""
    node = _node()
    identity, old = _claim("Alice", 1)
    new = build_claim("Bob", identity.dsa_public_key, identity.sign, 2)
    node._pseudo_book.offer(parse_claim(new, node._identity.verify), new)
    _asks(node, monkeypatch, {NodeID(b"a" * 20): encode_claims([old])})
    try:
        assert await node.lookup_pseudo("alice") == []
        assert [r["pseudo"] for r in await node.lookup_pseudo("bob")] == ["Bob"]
    finally:
        await node.stop()


async def _install(node, publisher, name, files, ts):
    info = await publisher.publish_store_app(name, str(ts), files, ts=ts)
    for held in publisher._dht_store._held.values():
        for key, value in held.items():
            node._dht_store.put(key, value)
    raw = publisher._dht_store.get(bytes.fromhex(info["release_id"]))
    assert node._catalog.offer(raw, node._identity.verify)
    meta = await node.install_app(info["app_id"])
    node.sign_package_record(pkg_dir.KIND_APP, name, str(ts),
                             bytes.fromhex(meta["release_id"]), bytes(32))
    return info


async def test_an_app_removed_is_neither_offered_nor_kept(tmp_path):
    publisher, node = _node(), _node(tmp_path)
    try:
        shared = os.urandom(900)
        chat = await _install(node, publisher, "Chat",
                              {"a": b"chat only", "same": shared}, 1000)
        draw = await _install(node, publisher, "Draw",
                              {"b": b"draw only", "same": shared}, 1000)
        kept = node._dht_store._kept
        both = len(kept)
        assert node.uninstall_app(chat["app_id"])
        assert [r["name"] for r in node.find_packages("draw")] == ["Draw"]
        assert not node.find_packages("chat") and len(node._package_records) == 1
        assert bytes.fromhex(chat["release_id"]) not in kept
        assert dht.content_key(b"chat only") not in kept
        assert dht.content_key(shared) in kept           # Draw is made of it too
        await _install(node, publisher, "Draw", {"b": b"new draw"}, 2000)
        assert dht.content_key(b"draw only") not in kept and both > len(kept) > 0
        assert node.uninstall_app(draw["app_id"]) and not kept
        assert not node.uninstall_app(draw["app_id"])
    finally:
        await node.stop(); await publisher.stop()


async def test_a_version_replaced_is_no_longer_kept(tmp_path):
    node = _node(tmp_path)
    try:
        for version in range(3):
            await node.publish_store_app("Chat", str(version),
                                         {"a": b"version %d" % version}, ts=version + 1)
        kept = node._dht_store._kept
        assert [dht.content_key(b"version %d" % v) in kept
                for v in range(3)] == [False, False, True]
        info = node.catalog_list()[0]
        assert await node.install_app(info["app_id"])
        assert node.uninstall_app(info["app_id"])        # published here: it stays
        assert dht.content_key(b"version 2") in kept and node._package_records
    finally:
        await node.stop()

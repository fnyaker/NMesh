"""How the network's documents reach everybody: compared, then only what is missing."""
import os
import time

import pytest

from src.crypto import CryptoIdentity
from src.proto2 import documents as docs
from src.proto2.wire import key_hash
from tests.air import Air
from tests.network_kit import connect, enrol, linked, until

ONE, ROOT = "93.184.216.1", "93.184.216.9"


@pytest.fixture
async def air():
    air = Air()
    yield air
    await air.stop()


def _now() -> int:
    return int(time.time())


class _Heard:
    """What two nodes say to each other in GOV, from now on."""

    def __init__(self, *nodes) -> None:
        self.messages = []
        for node in nodes:
            self._listen(node, node._send_gov)

    def _listen(self, node, send) -> None:
        async def saying(peer, message):
            self.messages.append((node, message))
            await send(peer, message)
        node._send_gov = saying

    @property
    def size(self) -> int:
        return sum(len(message.encode()) for _node, message in self.messages)


def _member(root) -> docs.Member:
    return docs.Member.make(
        root._identity, net=root._registry.net, issuer=root._registry.net,
        subject=os.urandom(32), invite_id=os.urandom(16), issued_at=_now(),
        expires_at=_now() + 86400)


def _tell(node, *members) -> None:
    """Known to this node alone: nothing is passed on."""
    for member in members:
        assert node._registry.absorb(docs.MEMBER, member.raw, _now()).new
    node._network_changed()


def _same(one, two) -> bool:
    return all(set(one._registry.have(kind)) == set(two._registry.have(kind))
               for kind in (docs.MEMBER, docs.AUTHORITY, docs.BAN, docs.COMMIT))


async def _pair(air):
    root, one = air.node(ROOT), air.node(ONE)
    await air.start()
    enrol(root, one)
    await connect(one, root)
    # Quiet: the first comparison is over and the one it may ask for is not due.
    await until(lambda: linked(root, one) and _same(root, one), what="the first lists")
    for node in (root, one):
        node._gov_next = time.monotonic() + 3600
        for peer in node._peers:
            peer.gov_asked_at = None
    return root, one


def _link(node, other):
    return next(p for p in node._peers if p.authenticated_id == other.id)


async def test_two_nodes_that_agree_say_so_in_a_few_bytes(air):
    root, one = await _pair(air)
    crowd = [_member(root) for _ in range(100)]
    _tell(root, *crowd)
    _tell(one, *crowd)
    heard = _Heard(root, one)
    await root._gov_have(_link(root, one))
    await until(lambda: len(heard.messages) >= 6, what="the comparison")
    assert not any(isinstance(message, docs.Put) for _node, message in heard.messages)
    assert heard.size < 200                 # the names of the members alone: 800


async def test_one_comparison_repairs_both_ends(air):
    root, one = await _pair(air)
    crowd = [_member(root) for _ in range(200)]         # in eight parts
    _tell(root, *crowd, *(mine := [_member(root), _member(root)]))
    _tell(one, *crowd, his := _member(root))
    heard = _Heard(root, one)
    root._ask_again = one._ask_again = lambda _peer: None   # by this one alone
    await one._gov_have(_link(one, root))
    await until(lambda: _same(root, one), what="the same lists")
    given = [message.document for _node, message in heard.messages
             if isinstance(message, docs.Put)]
    assert sorted(given) == sorted(m.raw for m in [*mine, his])


async def test_a_node_of_no_network_yet_compares_nothing_but_the_authority(air):
    root, one = air.node(ROOT), air.node(ONE)
    await air.start()
    enrol(root)
    for message in (docs.Sum(docs.MEMBER, (bytes(16),)), docs.Have(docs.BAN, ())):
        assert one._on_gov([128.0, 0.0], message.encode(), None) == []
    asked = one._on_gov([128.0, 0.0], root._names_of(docs.AUTHORITY).opening().encode(),
                        None)
    assert [type(message) for message in asked] == [docs.Have]


async def test_the_names_follow_every_change(air):
    """Cut up once for each change: a stale one would call equal what is not."""
    root, _one = await _pair(air)
    before = root._names_of(docs.BAN).sum()
    assert root._names_of(docs.BAN) is root._names_of(docs.BAN)
    await root.ban_member(key_hash(CryptoIdentity().dsa_public_key).hex())
    after = root._names_of(docs.BAN)
    assert after.names and after.sum() != before


async def test_before_signing_the_answer_is_one_round_trip_away(air):
    """A restored backup signs under a number everybody has seen, and is ignored,
    when the later word comes after it has signed."""
    root, one = await _pair(air)
    both = [_member(root) for _ in range(5)]
    _tell(root, *both)
    _tell(one, *both, *(_member(root) for _ in range(5)))
    heard = _Heard(root, one)
    root._ask_again = one._ask_again = lambda _peer: None
    await root._latest_word()
    assert _same(root, one)
    assert not any(isinstance(message, docs.Sum) for _node, message in heard.messages)

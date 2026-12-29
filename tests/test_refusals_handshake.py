"""
Handshakes of version 1 that must not open a session, each wrong in exactly one way.

Four messages authenticate a node: HANDSHAKE and its ACK for a link, and the
same pair end to end. A FOUND_NODE introduces one. Every test here takes a
message those handlers accept (the first test proves it) and spoils a single
field, so the check that field belongs to is the only thing that can refuse it.
"""
import pytest

from tests.refusal_kit import (BAD_CHAINS, CARRIERS, SIGNED_CARRIERS,
                               Handshake, HandshakeAck, World, spoil)


@pytest.fixture(scope="module")
def world():
    return World()


every_carrier = pytest.mark.parametrize("carrier", CARRIERS.values(),
                                        ids=CARRIERS)
every_signed_carrier = pytest.mark.parametrize(
    "carrier", SIGNED_CARRIERS.values(), ids=SIGNED_CARRIERS)


class TestTheMessageItself:
    """The controls: without these, every refusal below could be an accident."""

    @every_carrier
    async def test_a_member_is_accepted(self, world, carrier):
        sent = await carrier().deliver(world, world.member, world.member_chain)
        assert sent.accepted
        assert sent.reasons == []

    @every_carrier
    async def test_a_member_two_hands_from_the_root_is_accepted(self, world,
                                                                carrier):
        sent = await carrier().deliver(world, world.deep, world.deep_chain)
        assert sent.accepted


class TestTheSignature:
    @every_signed_carrier
    @pytest.mark.parametrize("at", [0, -1])
    async def test_one_byte_changed_is_refused(self, world, carrier, at):
        sent = await carrier().deliver(world, world.member, world.member_chain,
                                       signature=lambda s: spoil(s, at))
        assert sent.untouched

    @every_signed_carrier
    async def test_made_with_another_key_is_refused(self, world, carrier):
        """Anyone can copy a member's key and chain. Only the member can sign."""
        sent = await carrier().deliver(world, world.member, world.member_chain,
                                       signer=world.stranger)
        assert sent.untouched

    @pytest.mark.parametrize("carrier, reason", [
        (Handshake, "the signature did not match our challenge"),
        (HandshakeAck, "the answer's signature did not match our challenge"),
    ], ids=["Handshake", "HandshakeAck"])
    async def test_made_over_another_challenge_is_refused(self, world, carrier,
                                                          reason):
        """A handshake recorded on one link and replayed on another."""
        replay = carrier()
        replay.replayed_challenge = True
        sent = await replay.deliver(world, world.member, world.member_chain)
        assert sent.untouched
        assert sent.reasons == [reason]


class TestTheIdentity:
    @every_signed_carrier
    async def test_an_id_that_is_not_the_key_presented_is_refused(self, world,
                                                                  carrier):
        """The stranger claims the member's id and shows the member's chain,
        which is public, over its own key and a good signature."""
        sent = await carrier().deliver(world, world.stranger,
                                       world.member_chain, src=world.member.id)
        assert sent.untouched

    @every_signed_carrier
    async def test_a_member_signing_as_another_is_refused(self, world, carrier):
        """Everything it shows is its own and holds. Only the id in the header
        is somebody else's, so only that comparison can refuse it."""
        sent = await carrier().deliver(world, world.member, world.member_chain,
                                       src=world.third.id)
        assert sent.untouched

    async def test_an_entry_carrying_another_node_s_chain_is_refused(self, world):
        """TD9. The chain is good and is not the entry's: believed, it would
        file the member's key under an id of the sender's choosing."""
        sent = await CARRIERS["FoundNode"]().deliver(
            world, world.stranger, world.member_chain)
        assert sent.untouched


class TestTheChain:
    @every_carrier
    @pytest.mark.parametrize("make", BAD_CHAINS.values(), ids=BAD_CHAINS)
    async def test_one_that_does_not_hold_is_refused(self, world, carrier, make):
        sent = await carrier().deliver(world, world.member, make(world))
        assert sent.untouched

    @every_signed_carrier
    @pytest.mark.parametrize("borrowed", [
        pytest.param(lambda w: w.member_chain, id="a member's chain"),
        pytest.param(lambda w: [w.root_cert], id="the root's certificate"),
    ])
    async def test_somebody_else_s_is_refused(self, world, carrier, borrowed):
        """A stranger with a fresh key, its own id, its own good signature, and
        a chain it copied off the wire."""
        sent = await carrier().deliver(world, world.stranger, borrowed(world))
        assert sent.untouched

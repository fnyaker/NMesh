"""
What a member, or somebody in the middle, tries against a node of version 2.

Each of these worked once: they are the findings of the review that came before
version 2 was merged (`Docs/Architecture/gotchas.md`, "A verdict that came too
early").
"""
import asyncio
import os
import time

import pytest

from src.crypto import CryptoIdentity
from src.mesh import codecs
from src.mesh import network as network_module
from src.mesh.constants import _MAX_DETACHED, V2_INIT_PER_SOURCE
from src.mesh.messages import (CHALLENGE, DATA, E2E_HANDSHAKE, E2E_HANDSHAKE_ACK,
                               HANDSHAKE, HANDSHAKE_ACK, LINK2)
from src.node_id import NodeID
from src.packet import Packet, read_frame
from src.proto2 import documents as docs
from src.proto2.registry import NotAllowed, Registry
from src.proto2.wire import key_hash
from tests.air import Air, stores
from tests.network_kit import (connect, designate, enrol, found, linked, talking,
                               until, v1_members)

ONE, TWO, THREE, ROOT = ("93.184.216.%d" % n for n in (1, 2, 3, 9))


@pytest.fixture
async def air():
    air = Air()
    yield air
    await air.stop()


def _now() -> int:
    return int(time.time())


def _still_v1(root, *nodes) -> None:
    root._registry.sign_authority(root._identity, _now(), network_name="n",
                                  legacy_allowed=True)
    enrol(root, *nodes)
    v1_members(root, *nodes)


async def _sent_by(node, call) -> list:
    """What ``call`` makes the node send, which is then not sent."""
    out, real = [], node._route_outbound

    async def keep(packet, **_how):
        out.append(packet)
    node._route_outbound = keep
    try:
        await call()
    finally:
        node._route_outbound = real
    return out


class _From:
    """The link a routed packet came by."""
    transport = None

    def __init__(self, node) -> None:
        self.authenticated_id = node.id


def _v1_hello(sender, to, nonce: bytes, kem_pub: bytes) -> Packet:
    identity = sender._identity
    return Packet.create(E2E_HANDSHAKE, sender.id.raw, to.id.raw,
                         codecs._encode_e2e_handshake(
                             nonce, kem_pub, identity.dsa_public_key,
                             sender._cert_store.get_chain_to_root(sender.id),
                             identity.sign(nonce + kem_pub + identity.dsa_public_key)))


class TestPassingForAnother:
    """Version 1 signs a link's answer and a session's alike, so a member can
    have the one made for the other. COMMIT and bans are what closes that."""

    async def _borrowed(self, member, victim, challenge, kem_pub) -> Packet:
        hello = _v1_hello(member, victim, challenge, kem_pub)
        out = await _sent_by(victim, lambda: victim._handle_e2e_handshake(
            _From(member), hello))
        ack = next(p for p in out if p.type == E2E_HANDSHAKE_ACK)
        _nonce, ct, pub, chain, sig = codecs._split_e2e(ack.payload)
        return Packet.create(HANDSHAKE_ACK, victim.id.raw, b"\xff" * 20,
                             codecs._encode_handshake_ack(
                                 ct, pub, codecs._decode_chain(chain), None, sig))

    async def _set_up(self, air):
        dialler, member, victim, root = (air.node(ip) for ip in
                                         (ONE, TWO, THREE, ROOT))
        await air.start()
        _still_v1(root, dialler, member, victim)
        return dialler, member, victim, root

    def _answers_as(self, member, victim, challenge) -> asyncio.Event:
        done, real = asyncio.Event(), member._handle_packet

        async def answer(peer, packet):
            if packet.type != HANDSHAKE:
                return await real(peer, packet)
            kem_pub = codecs._split_handshake(packet.payload)[0]
            await peer.send(await self._borrowed(member, victim, challenge, kem_pub))
            done.set()
        member._handle_packet = answer
        return done

    @pytest.mark.parametrize("how", ["committed", "banned"])
    async def test_a_dial_of_nobody_in_particular_refuses_whom_v1_is_refused_with(
            self, air, how):
        dialler, member, victim, root = await self._set_up(air)
        if how == "committed":
            doc = victim._registry.sign_commit(victim._identity, _now())
            dialler._registry.absorb(docs.COMMIT, doc.raw, _now())
        else:
            doc = root._registry.sign_ban(root._identity, victim._registry.own, _now())
            dialler._registry.absorb(docs.BAN, doc.raw, _now())
        challenge = os.urandom(32)

        def tap(link, data):
            if data[:1] != b"\x02" and link.side == "server" \
                    and read_frame(data).type == CHALLENGE:
                return [Packet.create(CHALLENGE, victim.id.raw, b"\xff" * 20,
                                      challenge).pack()]
            return [data]
        air.tap = tap
        done = self._answers_as(member, victim, challenge)
        dial = asyncio.create_task(dialler._open_dial(None, "", member.air_uri, 3,
                                                      False))
        await asyncio.wait_for(done.wait(), 5)
        await asyncio.sleep(0.2)
        assert not linked(dialler, victim)
        dial.cancel()

    async def test_a_sealed_link_is_never_made_anybody_elses(self, air):
        dialler, member, victim, _root = await self._set_up(air)
        challenge = os.urandom(32)
        done = self._answers_as(member, victim, challenge)
        await connect(dialler, member, member.air_uri)
        link = next(p for p in member._peers if p.authenticated_id == dialler.id)
        await link.send(Packet.create(CHALLENGE, member.id.raw, b"\xff" * 20,
                                      challenge))
        await asyncio.sleep(0.3)
        assert not done.is_set(), "version 1 was started over a sealed link"
        assert linked(dialler, member) and not linked(dialler, victim)


async def test_a_recorded_v1_hello_opens_no_session(air):
    one, other, relay, root = (air.node(ip) for ip in (ONE, TWO, THREE, ROOT))
    await air.start()
    _still_v1(root, one, other, relay)
    copy = _v1_hello(other, one, os.urandom(32),
                     other._identity.generate_kem_keypair()[0])
    await _sent_by(one, lambda: one._handle_e2e_handshake(_From(relay), copy))
    assert one._e2e_rekey_get(other.id) is not None, "it is still answered"
    assert not one._has_session(other.id)
    said = []

    async def send():
        said.append(await one._send_application(other.id, b"important"))
    out = await _sent_by(one, send)
    assert said == [False] and not [p for p in out if p.type == DATA]


async def test_a_ban_that_comes_during_the_exchange_counts(air):
    """The other end chooses when WELCOME leaves, so when it is judged."""
    one, out, root = (air.node(ip) for ip in (ONE, TWO, ROOT))
    await air.start()
    enrol(root, one, out)
    held = []

    def tap(link, data):
        if link.side == "server" and data[:1] == b"\x02":
            held.append((link, data))
            return []
        return [data]
    air.tap = tap
    dial = asyncio.create_task(one._open_dial(out.id, out.id.raw.hex(), out.air_uri,
                                              4, False))
    await until(lambda: held, what="WELCOME")
    ban = root._registry.sign_ban(root._identity, out._registry.own, _now())
    one._registry.absorb(docs.BAN, ban.raw, _now())
    one._judge_again_soon()
    await asyncio.sleep(0.1)
    air.tap = air.untouched
    for link, data in held:
        link.other.queue.put_nowait(data)
    assert await dial is None
    assert not linked(one, out)


async def test_junk_under_an_address_does_not_spend_its_allowance():
    """Forging a source costs nothing where a datagram opens a link."""
    air = Air(ordered=False)
    one, server = air.node(ONE), air.node(TWO)
    await air.start()
    enrol(server, one)
    try:
        junk = await one._transport_manager.connect(server.air_uri)
        await until(lambda: any(p.pending_challenge for p in server._peers))
        for number in range(V2_INIT_PER_SOURCE):
            await junk.send(Packet.create(LINK2, bytes(20), bytes(20),
                                          b"\x01" + bytes([number]), ttl=1))
        await asyncio.sleep(0.2)
        assert await one._open_dial(server.id, server.id.raw.hex(), server.air_uri,
                                    4, False)
    finally:
        await air.stop()


async def _network(air, *ips, **kept):
    root, *others = air.node(ROOT, **kept), *(air.node(ip) for ip in ips)
    await air.start()
    enrol(root, *others)
    for node in others:
        await connect(node, root, root.air_uri)
    return root, *others


class TestJudgingAgain:
    async def test_it_is_not_dropped_when_the_node_is_busy(self, air):
        """One dropped pass was the last there ever was: every later ban was
        known, and cut nobody."""
        root, one, out = await _network(air, ONE, TWO)
        await connect(out, one, one.air_uri)
        full = asyncio.Event()
        for _ in range(_MAX_DETACHED):
            one._spawn_bounded(full.wait())
        ban = root._registry.sign_ban(root._identity, out._registry.own, _now())
        one._on_gov([128.0, time.monotonic()], docs.Put(docs.BAN, ban.raw).encode(),
                    None)
        await until(lambda: not linked(one, out), what="the end of the link")
        full.set()

    async def test_a_flood_of_lists_makes_one_task_and_few_answers(self, air):
        root, one = await _network(air, ONE)
        link = next(p for p in root._peers if p.authenticated_id == one.id)
        await until(lambda: not link.gov_answering, what="the first lists")
        stuck = asyncio.Event()

        async def never(_peer, _message):
            await stuck.wait()
        root._send_gov = never
        before = len(root._detached)
        ask = Packet.create(0x36, one.id.raw, b"\xff" * 20,
                            docs.Have(docs.MEMBER, ()).encode(), ttl=1)
        for _ in range(100):
            await root._handle_gov(link, ask)
        assert len(root._detached) == before + 1
        assert len(link.gov_answers) <= 6
        del root._send_gov
        stuck.set()
        await until(lambda: not link.gov_answering, what="the answers")

    async def test_a_session_ends_with_the_credential_it_rests_on(self, air, monkeypatch):
        one, two, relay = air.node(ONE), air.node(TWO), air.node(ROOT)
        await air.start()
        enrol(relay, one, two)
        for node, other in ((one, two), (two, one)):
            await connect(node, relay)
            node._routing.remove(other.id)
            node._known_addresses = lambda _node: []
        await talking(one, two)
        assert not linked(one, two)
        monkeypatch.setattr(network_module, "_now", lambda: _now() + 370 * 86400)
        await until(lambda: not one._sessions2.has(two.id.raw),
                    what="the end of the session")


async def test_those_let_in_on_a_hosts_word_are_shown_with_the_host(air):
    root, host, inviter = await _network(air, ONE, TWO)
    await designate(root, inviter)
    ghost, reg = CryptoIdentity(), root._registry
    grant = docs.Grant.make(inviter._identity, net=reg.net,
                            issuer=inviter._registry.own, invite_id=os.urandom(16),
                            issued_at=_now(), expires_at=_now() + 3600,
                            hosts=(host._registry.own,))
    admit = docs.Admit.make(host._identity, net=reg.net, grant=grant.name,
                            host_pub=host._identity.dsa_public_key,
                            subject=key_hash(ghost.dsa_public_key),
                            admitted_at=_now(), joiner_mac=bytes(32))
    assert root._judge(ghost.dsa_public_key, docs.Credential(
        docs.PROVISIONAL, reg.authority, grant=grant, admit=admit).encode()).ok
    rows = [row for row in root.network_status()["members"]
            if row["role"] == "provisional"]
    assert [row["key"] for row in rows] == [key_hash(ghost.dsa_public_key).hex()]
    assert rows[0]["host"] in (host.id.raw.hex(), root.pseudo_of(host.id))
    assert rows[0]["expires_at"]
    await root.ban_member(rows[0]["key"])
    assert not [row for row in root.network_status()["members"]
                if row["role"] == "provisional"]


class TestMachinesToRecognise:
    async def test_only_those_whose_chain_led_here_and_keys_do_not_push_them_out(
            self, air):
        root, = await _network(air)
        old, stranger = CryptoIdentity(), CryptoIdentity()
        old_id = NodeID.from_public_key(old.dsa_public_key)
        cert = root._identity.issue_cert(old_id, old.dsa_public_key)
        chain = [cert, *(root._cert_store.get_chain_to_root(root.id) or [])]

        def shown(identity, chain):
            class Who:
                pub = identity.dsa_public_key
                credential = docs.Credential(
                    docs.LEGACY, chain=codecs._encode_chain(chain)).encode()
            return Who
        root._note_unrecognised(shown(old, chain), "192.0.2.7")
        for _ in range(3):
            root._note_unrecognised(shown(CryptoIdentity(), chain))   # not its chain
        root._note_unrecognised(shown(stranger, []))
        listed = root.network_status()["unrecognised"]
        assert [row["address"] for row in listed] == ["192.0.2.7"]


class TestTheDisk:
    async def test_a_change_during_the_write_is_not_a_refusal(self, air, tmp_path):
        root = air.node(ROOT, **stores(tmp_path, "root"))
        await air.start()
        await found(root)
        writing = asyncio.create_task(root._keep_network())
        await asyncio.sleep(0)
        root._network_changed()
        assert await writing

    async def test_a_membership_leaves_after_the_disk_has_it(self, air, tmp_path):
        """One key for an invitation, for ever: a power cut must not undo it."""
        root = air.node(ROOT, **stores(tmp_path, "root"))
        await air.start()
        await found(root)
        member = root._registry.sign_member(root._identity, os.urandom(32), _now())
        root._network_changed()
        said, passed = [], []
        root._pass_on = lambda *what: passed.append(what)

        async def reply(message):
            said.append(message)

        def full(_parts):
            raise OSError("no space left")
        works, root._network_store.save = root._network_store.save, full
        await root._spread_member(member, True, reply)
        assert not said and not passed
        root._network_store.save = works
        await root._spread_member(member, True, reply)
        assert len(said) == len(passed) == 1

    async def test_an_older_copy_never_lands_on_a_newer_one(self, air, tmp_path):
        root = air.node(ROOT, **stores(tmp_path, "root"))
        await air.start()
        await found(root)
        saved, real = [], root._network_store.save
        root._network_store.save = lambda parts: (saved.append(parts["notes"]),
                                                  real(parts))
        root._network_notes["n"] = 1
        root._network_changed()
        older = root._network_taken()
        root._network_notes["n"] = 2
        root._network_changed()
        assert root._write_network_now(root._network_taken())
        assert root._write_network_now(older), "what it holds is on disk"
        assert len(saved) == 1 and b"2" in saved[0]

    def test_full_tables_fit_in_the_file(self):
        """From documents of the longest kind and the bounds of each table."""
        from src import network_store
        from src.mesh import constants as c
        root, now = CryptoIdentity(), _now()
        kh = key_hash(root.dsa_public_key)
        reg = Registry(root.dsa_public_key)
        reg.sign_authority(root, now, network_name="n" * 32)
        member = reg.sign_member(root, os.urandom(32), now)
        ban = reg.sign_ban(root, os.urandom(32), now)
        lifts = reg.sign_lift(root, ban.subject, now)
        commit = reg.sign_commit(root, now)
        grant = docs.Grant.make(root, net=kh, issuer=kh, invite_id=os.urandom(16),
                                issued_at=now, expires_at=now + 60,
                                hosts=tuple(os.urandom(32) for _ in range(16)))
        admit = docs.Admit.make(root, net=kh, grant=grant.name,
                                host_pub=root.dsa_public_key, subject=os.urandom(32),
                                admitted_at=now, joiner_mac=bytes(32))
        lift = max(len(doc.raw) for _kind, doc in lifts)
        most = (c.V2_MEMBERS * len(member.raw) + c.V2_BANS * len(ban.raw)
                + c.V2_LIFTS * lift + c.V2_COMMITS * len(commit.raw)
                + c.V2_ADMITS * len(docs.pack_admission(grant, admit)))
        assert most * 1.1 < network_store.MAX_FILE


class TestClosingVersion1:
    async def test_a_machine_whose_membership_ran_out_is_named(self, air):
        root, deputy = await _network(air, ONE)
        reg = root._registry
        await root.change_authority(legacy_allowed=True,
                                    designate=[deputy.id.raw.hex()])
        old = CryptoIdentity()
        node = NodeID.from_public_key(old.dsa_public_key)
        root._cert_add(root._identity.issue_cert(node, old.dsa_public_key))
        kh = key_hash(old.dsa_public_key)
        reg._members[kh, reg.own] = docs.Member.make(
            root._identity, net=reg.net, issuer=reg.own, subject=kh,
            invite_id=bytes(16), issued_at=_now() - 86400, expires_at=_now() - 1)
        late = [k.hex() for k in reg.not_ready(_now())]
        with pytest.raises(NotAllowed) as refusal:
            await root.change_authority(legacy_allowed=False, given_up=late)
        assert refusal.value.why == "cuts_off"
        await root.change_authority(legacy_allowed=False,
                                    given_up=[*late, node.raw.hex()])
        assert not reg.legacy_allowed

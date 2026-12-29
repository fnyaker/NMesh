"""
Inviting and joining, between whole nodes with public addresses (§8).

The codes and the books have tests of their own (``test_proto2_codes.py``,
``test_proto2_invitations.py``). Here an operator makes an invitation and another
one uses it, on an internet in memory where hosts die, clocks drift, disks fill,
links are cut half way and somebody else has the code too.

What version 1's invitations promised and still holds is here as well: one
machine per invitation, a second try after a cut, a refusal that says why, a
join on the disk before anything is said, and nothing left behind by one that
failed.
"""
import asyncio
import time

import pytest

import src.mesh.invites as invites
from src.mesh.constants import V2_INIT_PER_SOURCE, V2_PROBES_PER_MINUTE
from src.mesh.invites import CannotInvite
from src.node import LINK2
from src.packet import read_frame
from src.proto2 import codes
from src.proto2 import documents as docs
from src.proto2 import exchange as x
from src.proto2 import invitations as inv
from src.proto2.registry import NotAllowed
from tests.air import Air, stores
from tests.network_kit import (connect, designate, enrol, linked, talking, until,
                               v1_members)

ROOT, WITNESS, THIRD, GUEST, OTHER = (
    "93.184.216.%d" % n for n in (1, 2, 3, 4, 5))


@pytest.fixture
async def air():
    air = Air()
    yield air
    await air.stop()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The key derivation of a short code is slow on purpose, and tested where
    it lives; an address nobody answers at is given up on sooner."""
    monkeypatch.setattr(invites, "_JOIN_DIAL_SECONDS", 4.0)


async def _network(air, *, witness=True, on_disk=None):
    """A root, and a member that can look at its address: ``witness="called"``
    when the link was opened the other way round, so that it never dialled it."""
    root = air.node(ROOT, **(stores(on_disk, "root") if on_disk else {}))
    seen_by = air.node(WITNESS)
    await air.start()
    enrol(root, seen_by)
    if witness == "called":
        await connect(root, seen_by, seen_by.air_uri)
    elif witness:
        await connect(seen_by, root, root.air_uri)
    return root, seen_by


async def _guest(air, ip=GUEST, **kept):
    guest = air.node(ip, listen=False, **kept)
    await air.start(guest)
    return guest


async def _used(root):
    await until(lambda: root.invitations()[-1]["status"] == "completed",
                what="the inviter hearing of it")


async def _behind_a_router(node) -> None:
    """It listens nowhere the Internet can see."""
    await node._transport_manager.stop_listen(node.air_uri)
    node._addresses.clear()


def _member(node) -> bool:
    return node._registry.own_credential(int(time.time())) is not None


def _untouched(node) -> bool:
    """Nothing of an attempt that failed."""
    return (node._registry.authority is None and not node._peers
            and not node.network_status()["offers"])


class TestAnInvitationWorks:
    @pytest.mark.parametrize("form", ["short", "long"])
    async def test_from_the_making_to_the_lasting_membership(self, air, form):
        root, witness = await _network(air)
        made = await root.create_invitation(form, label="the laptop")
        assert made["hosts"][0]["checked"] is True
        assert made["hosts"][0]["addresses"] == [root.air_uri]
        assert root.invitations()[0]["status"] == "placed"

        guest = await _guest(air)
        status = await guest.join_and_wait(made["text"], timeout=30)
        assert status["ok"], status
        assert status["network"] == "test network"
        assert status["mark"] == made["mark"] == guest.network_status()["mark"]
        assert status["node"] == root.id.raw.hex()
        await _used(root)
        [row] = root.invitations()
        assert row["label"] == "the laptop"
        assert row["subject"] == guest.id.raw.hex()
        now = int(time.time())
        await until(lambda: guest._registry.own_credential(now).kind != docs.PROVISIONAL,
                    what="the lasting membership")
        assert linked(root, guest) and linked(guest, root)
        # And the others know it: it can talk to them with no other word said.
        await until(lambda: any(m.subject == guest._registry.own
                                for m in witness._registry.members(now)),
                    what="the others hearing of it")
        await talking(guest, witness)

    async def test_what_is_typed_by_hand(self, air):
        """Case, spaces and dashes are how people copy; one wrong character is
        put right, and shown before it is used."""
        root, _ = await _network(air)
        text = (await root.create_invitation("short"))["text"]
        guest = await _guest(air)
        wrong = list(text)
        place = next(i for i in range(len(wrong) - 1, 0, -1) if wrong[i].isalnum())
        wrong[place] = "A" if wrong[place] != "A" else "B"
        started = guest.join_network("".join(wrong))
        assert (started["ok"], started["why"]) == (False, "confirm")
        assert started["text"].replace("-", "") == text.replace("-", "")
        assert started["address"] == f"{ROOT}:443"
        assert guest._join_task is None and not guest._peers
        status = await guest.join_and_wait("".join(wrong).lower().replace("-", " "),
                                           confirmed=True, timeout=30)
        assert status["ok"], status

    async def test_one_host_dead_and_one_alive(self, air):
        root, second = await _network(air)
        await designate(root, second)
        await until(lambda: second.air_uri in root._known_addresses(second.id)
                    or _learn(root, second), what="its address")
        made = await root.create_invitation("long")
        assert len(made["hosts"]) == 2
        air.dead.add(ROOT)
        guest = await _guest(air)
        status = await guest.join_and_wait(made["text"], timeout=40)
        assert status["ok"], status
        assert status["node"] == second.id.raw.hex()
        assert [row["why"] for row in status["tried"]] == ["unreachable"]
        # The one that made it hears of it from the host.
        await _used(root)

    async def test_a_second_machine_of_the_same_operator_needs_a_second_one(self, air):
        root, _ = await _network(air)
        for ip in (GUEST, OTHER):
            made = await root.create_invitation("long")
            status = await (await _guest(air, ip)).join_and_wait(made["text"], timeout=30)
            assert status["ok"], status
        assert len(root._registry.members(int(time.time()))) == 3


def _learn(root, node) -> bool:
    root._routing.add(node.id, [node.air_uri], node._identity.dsa_public_key,
                      verified=True)
    return False


class TestARefusalSaysWhy:
    async def _made(self, air, form="long"):
        root, _ = await _network(air)
        return root, (await root.create_invitation(form))["text"]

    async def _refused(self, guest, text, why, **kw):
        status = await guest.join_and_wait(text, timeout=40, **kw)
        assert not status["ok"]
        assert status["why"] == why, status
        assert _untouched(guest), "it left something behind"
        return status

    async def test_used_by_another_machine(self, air):
        root, text = await self._made(air)
        assert (await (await _guest(air)).join_and_wait(text, timeout=30))["ok"]
        await self._refused(await _guest(air, OTHER), text, "used")
        assert len(root._registry.members(int(time.time()))) == 2

    async def test_withdrawn(self, air):
        root, text = await self._made(air)
        assert root.withdraw_invitation(root.invitations()[0]["id"]) is True
        assert root.invitations()[0]["status"] == "withdrawn"
        await self._refused(await _guest(air), text, "no_invitation")

    async def test_too_late_to_withdraw(self, air):
        root, text = await self._made(air)
        guest = await _guest(air)
        assert (await guest.join_and_wait(text, timeout=30))["ok"]
        await _used(root)
        assert root.withdraw_invitation(root.invitations()[0]["id"]) is False
        assert linked(root, guest)

    async def test_expired(self, air, monkeypatch):
        root, text = await self._made(air)
        later = invites._now() + 2 * 86400
        monkeypatch.setattr(invites, "_now", lambda: later)
        guest = await _guest(air)
        await self._refused(guest, text, "no_invitation")

    async def test_a_wrong_code(self, air):
        """Right in its form and its address, wrong in its secret."""
        root, text = await self._made(air, "short")
        good = codes.classify(text)
        wrong = codes.make_short(good.slot, good.ip, good.port, good.secret ^ 1)
        guest = await _guest(air)
        status = await guest.join_and_wait(wrong, timeout=40)
        assert (status["ok"], status["why"]) == (False, "refused"), status
        assert _untouched(guest)
        said = [read_frame(d) for _s, d in air.passed if d[:1] != b"\x02"]
        steps = [p.payload[0] for p in said if p.type == LINK2]
        assert x.S_FIN not in steps[-2:], "we said who we are to a host with no proof"
        # Nobody took the invitation, and it still works.
        assert (await (await _guest(air, OTHER)).join_and_wait(text, timeout=30))["ok"]

    async def test_banned(self, air):
        root, text = await self._made(air)
        guest = await _guest(air)
        root._registry.sign_ban(root._identity, guest._registry.own, int(time.time()))
        await self._refused(guest, text, "banned")
        assert root.invitations()[0]["status"] == "placed"

    async def test_made_by_somebody_who_no_longer_may(self, air):
        root, deputy = await _network(air)
        await designate(root, deputy)
        _learn(deputy, root)
        text = (await deputy.create_invitation("long"))["text"]
        await root.change_authority(remove=[deputy.id.raw.hex()])
        await self._refused(await _guest(air), text, "no_invitation")

    async def test_another_node_at_the_address(self, air):
        root, text = await self._made(air)
        await root._transport_manager.stop_listen(root.air_uri)
        thief = air.node(ROOT)
        await air.start(thief)
        await self._refused(await _guest(air), text, "somebody_else")

    async def test_nobody_at_the_address(self, air):
        root, text = await self._made(air)
        air.dead.add(ROOT)
        guest = await _guest(air)
        status = await guest.join_and_wait(text, timeout=30)
        assert not status["ok"]
        assert [row["why"] for row in status["tried"]] == ["unreachable"]
        assert _untouched(guest)

    async def test_what_is_not_an_invitation(self, air):
        guest = await _guest(air)
        for text in ("", "hello", "nmesh2:AAAA;", "nmesh9:AAAA;", "x" * 300_000):
            status = guest.join_network(text)
            assert status["ok"] is False and status["why"]
            assert guest._join_task is None

    async def test_a_machine_that_has_a_network_already(self, air):
        root, text = await self._made(air)
        member = await _guest(air)
        enrol(member)
        status = member.join_network(text)
        assert (status["why"], status["network"]) == ("has_network", "test network")
        old, head = await _guest(air, OTHER), air.node(THIRD)
        v1_members(head, old)
        assert old.join_network(text)["why"] == "has_network"
        member.forget_network()
        assert (await member.join_and_wait(text, timeout=30))["ok"]

    async def test_a_member_that_joins_again_is_still_one(self, air):
        """Pasting the invitation twice is not an error to a person."""
        root, text = await self._made(air)
        guest = await _guest(air)
        assert (await guest.join_and_wait(text, timeout=30))["ok"]
        status = await guest.join_and_wait(text, timeout=30)
        assert status["ok"], status


class TestCutInTheMiddle:
    """A cut at any point costs nothing: the same machine tries again."""

    async def _cut_at(self, air, seen):
        """Break the guest's link the first time ``seen(side, data)``."""
        done = []

        def tap(link, data):
            if not done and seen(link, data):
                done.append(data)
                for end in (link, link.other):
                    end.closed = True
                    end.queue.put_nowait(None)
                return []
            return [data]
        air.tap = tap
        return done

    @pytest.mark.parametrize("where", ["resp", "fin", "welcome", "joined"])
    async def test_the_same_machine_gets_in_the_next_time(self, air, where):
        root, _ = await _network(air)
        text = (await root.create_invitation("long"))["text"]
        guest = await _guest(air)
        step = {"resp": x.S_RESP, "fin": x.S_FIN}.get(where)

        def seen(link, data):
            if GUEST not in (link.ip, link.other.ip):
                return False
            if step is not None:
                return data[:1] != b"\x02" and read_frame(data).payload[:1] == bytes([step])
            return data[:1] == b"\x02" and link.side == (
                "server" if where == "welcome" else "client")
        done = await self._cut_at(air, seen)
        status = await guest.join_and_wait(text, timeout=40)
        if not status["ok"]:
            status = await guest.join_and_wait(text, timeout=40)
        assert done and status["ok"], status
        await until(_all_done(root, guest), what="the link")
        if where != "joined":                       # that one is just below
            await until(lambda: len(root._registry.members(int(time.time()))) == 2,
                        what="its membership")
        # Nobody else may take its place meanwhile or after.
        late = await (await _guest(air, OTHER)).join_and_wait(text, timeout=40)
        assert late["why"] == "used"

    async def test_the_inviter_learns_it_from_the_link_when_joined_is_lost(self, air):
        """The machine is in and comes back with the proof of it. Until the
        inviter takes note, its operator sees a free invitation, and is told
        that withdrawing it kept everybody out."""
        root, _ = await _network(air)
        text = (await root.create_invitation("long"))["text"]
        guest = await _guest(air)
        done = await self._cut_at(air, lambda link, data: (
            link.ip == GUEST and data[:1] == b"\x02"))
        await guest.join_and_wait(text, timeout=40)
        await until(_all_done(root, guest), what="the link back")
        assert done
        assert guest._registry.own in root._registry.known_keys()
        await _used(root)
        assert root.withdraw_invitation(root.invitations()[0]["id"]) is False

    async def test_a_reservation_outlives_the_host_s_power(self, air, tmp_path):
        """The host is cut right after WELCOME left. Come back, it still knows
        whose the invitation is."""
        root, _ = await _network(air, on_disk=tmp_path)
        text = (await root.create_invitation("long"))["text"]
        guest = await _guest(air)
        kept = root._keep_network
        order = []

        async def keep():
            order.append("disk")
            return await kept()
        root._keep_network = keep
        sent = []

        def seen(link, data):
            if link.side == "server" and data[:1] == b"\x02" and link.other.ip == GUEST:
                sent.append(list(order))
                return True
            return False
        await self._cut_at(air, seen)
        guest._join_rounds = _one_round(guest)
        assert not (await guest.join_and_wait(text, timeout=30))["ok"]
        assert sent[0] == ["disk"], "WELCOME left before the reservation was kept"

        air.tap = air.untouched
        again = air.node(ROOT, **stores(tmp_path, "root"))   # no clean stop
        await root._transport_manager.stop_listen(root.air_uri)
        await air.start(again)
        late = await (await _guest(air, OTHER)).join_and_wait(text, timeout=30)
        assert late["why"] == "used", late
        del guest._join_rounds
        assert (await guest.join_and_wait(text, timeout=30))["ok"]


def _one_round(guest):
    async def once(targets, turn, status):
        await guest._join_one(*targets[0], status)
    return once


def _all_done(root, guest):
    return lambda: linked(root, guest) and linked(guest, root) and _member(guest)


class TestTheDisk:
    async def test_the_guest_has_it_on_disk_before_it_says_so(self, air, tmp_path):
        root, _ = await _network(air)
        text = (await root.create_invitation("long"))["text"]
        guest = await _guest(air, **stores(tmp_path, "guest"))
        step, kept = guest._step_packet, []

        def look(payload):
            if payload == x.JOINED:
                again = air.node(GUEST, listen=False, **stores(tmp_path, "guest"))
                kept.append((again.id == guest.id, _member(again)))
            return step(payload)
        guest._step_packet = look
        assert (await guest.join_and_wait(text, timeout=30))["ok"]
        assert kept == [(True, True)]

    async def test_a_guest_whose_disk_refuses_is_not_in(self, air, tmp_path):
        root, _ = await _network(air)
        text = (await root.create_invitation("long"))["text"]
        guest = await _guest(air, **stores(tmp_path, "guest"))
        save = guest._network_store.save

        def full(*_a):
            raise OSError(28, "No space left on device")
        guest._network_store.save = full
        status = await guest.join_and_wait(text, timeout=40)
        assert not status["ok"] and "disk" in status["detail"], status
        assert guest._registry.authority is None
        assert root.invitations()[0]["status"] == "placed"
        guest._network_store.save = save                # room was made: same code
        assert (await guest.join_and_wait(text, timeout=30))["ok"]

    async def test_a_host_whose_disk_refuses_lets_nobody_in(self, air, tmp_path):
        root, _ = await _network(air, on_disk=tmp_path)
        text = (await root.create_invitation("long"))["text"]
        save = root._network_store.save

        def full(*_a):
            raise OSError(28, "No space left on device")
        root._network_store.save = full
        guest = await _guest(air)
        status = await guest.join_and_wait(text, timeout=40)
        assert (status["ok"], status["why"]) == (False, "busy"), status
        assert not linked(root, guest) and not _member(guest)
        root._network_store.save = save
        assert (await guest.join_and_wait(text, timeout=30))["ok"]

    async def test_an_invitation_the_disk_refused_is_never_shown(self, air, tmp_path):
        root, _ = await _network(air, on_disk=tmp_path)

        def full(*_a):
            raise OSError(28, "No space left on device")
        root._network_store.save = full
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation("long")
        assert said.value.why == "disk"

    async def test_invitations_outlive_a_restart(self, air, tmp_path):
        root, _ = await _network(air, on_disk=tmp_path)
        text = (await root.create_invitation("long", label="kept"))["text"]
        rows = root.invitations()
        await root.stop()
        again = air.node(ROOT, **stores(tmp_path, "root"))
        await air.start(again)
        assert again.invitations() == rows and rows[0]["label"] == "kept"
        assert (await (await _guest(air)).join_and_wait(text, timeout=30))["ok"]


class TestWhoHosts:
    async def test_an_address_nobody_could_check(self, air):
        """No witness: a short code would lead nowhere and is refused, a long
        invitation says that nobody looked."""
        root, _ = await _network(air, witness=False)
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation("short")
        assert said.value.why == "no_witness"
        made = await root.create_invitation("long")
        assert made["hosts"][0]["checked"] is False

    @pytest.mark.parametrize("form", ["short", "long"])
    async def test_an_address_that_does_not_answer_is_not_shown(self, air, form):
        """A closed port is what an operator with a router has, and what used to
        be found out by the person invited."""
        root, _ = await _network(air, witness="called")
        air.dead.add(ROOT)
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation(form)
        assert said.value.why == "no_host"
        assert root.invitations() == [] and not root._hosted.entries(0)

    async def test_a_stranger_at_our_address_does_not_pass_for_us(self, air):
        root, _ = await _network(air, witness="called")
        await root._transport_manager.stop_listen(root.air_uri)
        await air.start(air.node(ROOT))
        root._transport_manager.reachability = lambda ctx: [
            {"address": root.air_uri, "scope": "world", "transport": "tcp"}]
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation("short")
        assert said.value.why == "no_host"

    async def test_a_member_that_may_not_invite(self, air):
        root, one = await _network(air)
        with pytest.raises(CannotInvite) as said:
            await one.create_invitation("long")
        assert said.value.why == "not_allowed"
        with pytest.raises(CannotInvite) as said:
            await (await _guest(air)).create_invitation("long")
        assert said.value.why == "no_network"

    @pytest.mark.parametrize("form, seconds", [
        ("short", 59), ("short", 3601), ("long", 30 * 86400 + 1), ("long", -5)])
    async def test_a_duration_out_of_bounds(self, air, form, seconds):
        root, _ = await _network(air, witness=False)
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation(form, seconds=seconds)
        assert said.value.why == "duration"

    async def test_behind_a_router_a_node_in_office_hosts_for_us(self, air):
        root, deputy = await _network(air)
        await designate(root, deputy)
        # The deputy invites with the root as host: it listens nowhere itself.
        _learn(deputy, root)
        await _behind_a_router(deputy)
        made = await deputy.create_invitation("short")
        assert [h["node"] for h in made["hosts"]] == [root.id.raw.hex()]
        guest = await _guest(air)
        status = await guest.join_and_wait(made["text"], timeout=30)
        assert status["ok"] and status["node"] == root.id.raw.hex()
        await _used(deputy)
        assert guest._registry.own_credential(int(time.time())) is not None

    async def test_a_plain_member_hosts_only_when_ticked_and_never_a_short_one(
            self, air):
        root, one = await _network(air)
        _learn(root, one)
        keys = {h["node"] for h in (await root.create_invitation("long"))["hosts"]}
        assert keys == {root.id.raw.hex()}
        root.set_invitation_hosts([one._registry.own.hex()])
        rows = {r["node"]: r for r in root.invitation_hosts()}
        assert rows[one.id.raw.hex()]["ticked"] and not rows[one.id.raw.hex()]["office"]
        keys = {h["node"] for h in (await root.create_invitation("long"))["hosts"]}
        assert keys == {root.id.raw.hex(), one.id.raw.hex()}
        keys = {h["node"] for h in (await root.create_invitation("short"))["hosts"]}
        assert keys == {root.id.raw.hex()}

    async def test_a_host_whose_clock_is_off_says_so(self, air, monkeypatch):
        """Its own clock or ours: either way the operator is told it is a clock,
        not that nobody answers."""
        root, deputy = await _network(air)
        await designate(root, deputy)
        _learn(deputy, root)
        await _behind_a_router(deputy)
        place = root._hosted.place
        monkeypatch.setattr(root._hosted, "place", lambda *a, now, **kw: place(
            *a, now=now + 3600, **kw))
        with pytest.raises(CannotInvite) as said:
            await deputy.create_invitation("short")
        assert said.value.why == "clock"
        assert deputy.invitations() == []

    async def test_on_the_local_network_only(self, air):
        root, _ = await _network(air, witness=False)
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation("long", lan=True)
        assert said.value.why == "no_lan"
        root = air.node("192.168.1.20")
        await air.start(root)
        enrol(root)
        made = await root.create_invitation("short", lan=True)
        assert made["lan"] and made["hosts"][0]["checked"] is False
        assert made["hosts"][0]["addresses"] == ["tcp://192.168.1.20:443"]
        guest = await _guest(air, "192.168.1.21")
        assert guest.read_invitation(made["text"])["lan"] is True
        assert (await guest.join_and_wait(made["text"], timeout=30))["ok"]

    async def test_short_codes_run_out_and_say_it(self, air):
        root, _ = await _network(air)
        for _ in range(7):
            await root.create_invitation("short")
        with pytest.raises(CannotInvite) as said:
            await root.create_invitation("short")
        assert said.value.why == "host_full"
        assert root.withdraw_invitation(root.invitations()[0]["id"])
        await root.create_invitation("short")


class TestTheWitness:
    async def test_it_dials_only_for_somebody_in_office(self, air):
        """Otherwise any member could have it knock at any address it likes."""
        root, one = await _network(air)
        target = air.node(THIRD)
        await air.start(target)
        enrol(root, target)
        before = len(air.dialled)
        await talking(one, root)
        got = await one._ask_node(root.id, inv.Probe(
            b"t" * 8, target.id.raw, target.air_uri), b"t" * 8, 5)
        assert got.result == inv.ProbeResult.REFUSED
        assert len(air.dialled) == before
        got = await root._ask_node(one.id, inv.Probe(
            b"u" * 8, target.id.raw, target.air_uri), b"u" * 8, 5)
        assert got.result == inv.ProbeResult.PROVED

    @pytest.mark.parametrize("uri", ["tcp://192.168.1.1:443", "tcp://127.0.0.1:443",
                                     "tcp://169.254.169.254:80"])
    async def test_it_never_dials_inside_its_own_network(self, air, uri):
        root, one = await _network(air)
        before = len(air.dialled)
        got = await root._ask_node(one.id, inv.Probe(
            b"t" * 8, root.id.raw, uri), b"t" * 8, 5)
        assert got.result == inv.ProbeResult.REFUSED
        assert len(air.dialled) == before

    async def test_it_does_so_many_a_minute(self, air):
        root, one = await _network(air)
        results = []
        for n in range(V2_PROBES_PER_MINUTE + 3):
            token = bytes([n]) * 8
            got = await root._ask_node(one.id, inv.Probe(
                token, root.id.raw, f"tcp://{THIRD}:{1000 + n}"), token, 5)
            results.append(got.result)
        assert results.count(inv.ProbeResult.UNREACHABLE) == V2_PROBES_PER_MINUTE
        assert results[V2_PROBES_PER_MINUTE:] == [inv.ProbeResult.REFUSED] * 3

    async def test_it_does_not_say_who_it_is(self, air):
        root, one = await _network(air)
        target = air.node(THIRD)
        await air.start(target)
        enrol(root, target)
        air.passed.clear()
        assert await one._prove_address(target.id, target.air_uri) \
            == inv.ProbeResult.PROVED
        steps = [read_frame(d).payload[0] for _s, d in air.passed
                 if d[:1] != b"\x02" and read_frame(d).type == LINK2]
        assert steps == [x.S_INIT, x.S_RESP]
        await until(lambda: not target._peers, what="the check leaving no link")
        assert not any(p.proof for p in one._peers)


class TestGuessing:
    async def test_one_source_gets_so_many_tries(self, air):
        """Fifty bits and one try per exchange, so many exchanges at a time."""
        root, _ = await _network(air)
        good = codes.classify((await root.create_invitation("short"))["text"])
        guest = await _guest(air)
        k_inv, _ = codes.short_keys(good.secret ^ 1, good.ip, good.port)
        answered = 0
        for _ in range(V2_INIT_PER_SOURCE + 3):
            peer = guest._new_peer(await guest._transport_manager.connect(root.air_uri),
                                   is_client_side=True)
            peer.invitation = invites.Joining(bytes([good.slot]), k_inv, bytes(32), None)
            guest._peers.append(peer)
            before = len(air.passed)
            await peer.start(guest._handle_packet)
            await until(lambda: peer not in guest._peers
                        or peer.transport.closed, 5, "its end")
            answered += any(
                side == "server" and d[:1] != b"\x02" and read_frame(d).type == LINK2
                for side, d in air.passed[before:])
        assert answered == V2_INIT_PER_SOURCE
        assert root.invitations()[0]["status"] == "placed"
        assert root._hosted.entries(0)[0].holder == b""


class TestNewsForAnAbsentNode:
    async def test_the_inviter_hears_of_it_when_it_is_back(self, air):
        """The host let somebody in while the node that invited was away."""
        root, deputy = await _network(air)
        await designate(root, deputy)
        _learn(deputy, root)
        await _behind_a_router(deputy)
        made = await deputy.create_invitation("long")
        assert [h["node"] for h in made["hosts"]] == [root.id.raw.hex()]
        air.cut(deputy)
        air.dead.add(WITNESS)
        await until(lambda: not linked(root, deputy), what="the cut")
        deputy._link_book.forget(root.id)
        root._sessions2.forget(deputy.id.raw)
        deputy._known_addresses = lambda node: []
        guest = await _guest(air)
        assert (await guest.join_and_wait(made["text"], timeout=30))["ok"]
        assert deputy.invitations()[0]["status"] == "placed"
        assert deputy.id in root._mail
        assert _member(guest), "it has to wait for the one that invited it"

        air.dead.clear()
        root._mail_next = 0.0
        await connect(deputy, root, root.air_uri)
        await _used(deputy)

    async def test_what_is_kept_has_bounds(self, air):
        root, _ = await _network(air, witness=False)
        for n in range(300):
            root._tell(bytes([n % 256, n // 256]) * 16, inv.Withdraw(bytes(16)))
        assert len(root._mail) == invites._MAILBOXES
        for _ in range(200):
            root._tell(b"\7" * 32, inv.Withdraw(bytes(16)))
        assert max(map(len, root._mail.values())) == invites._MAILBOX

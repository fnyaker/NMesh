"""
Questions that stop waiting, and endings that keep being said.

Both are about a machine that is off. It never answers, and that used to be
invisible in one direction ("in progress", for ever) and lost in the other (a
revocation it never heard of). The versions this one still talks to are part of
the test: what they send and what they ignore is written out here by hand.
"""
import asyncio
import json
import time

import pytest

from src.apps import fleet, fleet_provision, fleet_requests, fleet_state
from src.apps.fleet import (
    CommandResult, Failure, NodeAdopted, Revoked,
)
from src.apps.fleet_state import FleetState
from src.mesh.invites import CannotInvite
from tests.test_fleet import Peer, deliver, enrol, settle
from tests.test_fleet_state import MemoryStore, PUB

NODE = "ab" * 20


@pytest.fixture
def operator():
    return Peer()


@pytest.fixture
def agent():
    return Peer()


@pytest.fixture
def clock(monkeypatch):
    """Time that moves when the test says so, for the app and nothing else."""
    class _Time:
        def __init__(self):
            self.ahead = 0.0

        def __getattr__(self, name):
            return getattr(time, name)

        def monotonic(self):
            return time.monotonic() + self.ahead

        def time(self):
            return time.time() + self.ahead

    moved = _Time()
    for module in (fleet, fleet_requests, fleet_state):
        monkeypatch.setattr(module, "time", moved)
    return moved


def _reply(app, src, kind, document):
    app._dispatch(src.id, bytes([kind]) + json.dumps(document).encode())


def _failures(peer):
    return [event for event in peer.drain_events() if isinstance(event, Failure)]


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------

class TestAQuestionNobodyAnswers:
    async def test_it_ends_in_no_answer_once(self, operator, agent, clock):
        rid = await operator.app.request_status(agent.id)
        operator.app._say_overdue()
        assert _failures(operator) == []
        clock.ahead = 46
        operator.app._say_overdue()
        operator.app._say_overdue()
        failure, = _failures(operator)
        assert (failure.rid, failure.code) == (rid, "no_answer")

    async def test_an_answer_that_comes_late_is_still_the_answer(
            self, operator, agent, clock):
        await enrol(operator, agent, caps=["update"])
        rid = await operator.app.request_update(agent.id)
        clock.ahead = 200
        operator.app._say_overdue()
        assert len(_failures(operator)) == 1
        _reply(operator.app, agent, fleet.UPDATE_RESULT, {"rid": rid, "ok": True})
        assert [event.ok for event in operator.drain_events()
                if isinstance(event, CommandResult)] == [True]

    async def test_it_is_forgotten_in_the_end(self, operator, agent, clock):
        await operator.app.request_status(agent.id)
        clock.ahead = 46
        operator.app._say_overdue()
        clock.ahead += fleet_requests.LATE + 1
        operator.app._say_overdue()
        assert len(operator.app._inflight) == 0

    async def test_an_update_that_speaks_is_given_its_time(
            self, operator, agent, clock):
        rid = await operator.app.request_update(agent.id)
        clock.ahead = 100
        _reply(operator.app, agent, fleet.UPDATE_OUTPUT, {"rid": rid, "text": "x"})
        clock.ahead = 100 + fleet.UPDATE_TIMEOUT      # one step may take this long
        operator.app._say_overdue()
        assert _failures(operator) == []

    async def test_links_nobody_is_waiting_on_end_in_silence(
            self, operator, agent, clock):
        await operator.app.follow_links(agent.id)
        clock.ahead = 46
        operator.app._say_overdue()
        assert _failures(operator) == []

    async def test_the_watch_loop_is_what_says_it(self, operator, agent, clock,
                                                  monkeypatch):
        monkeypatch.setattr(fleet, "WATCH_EVERY", 0.01)
        await operator.app.start()
        try:
            await operator.app.request_status(agent.id)
            clock.ahead = 46
            async with asyncio.timeout(5):
                while not isinstance(await operator.app.next_event(), Failure):
                    pass
        finally:
            await operator.app.stop()


class TestAnUpdateIsNotForgottenForAnotherMachine:
    """The links of a machine that is off are asked for every twelve seconds
    while a map is open. Sixty-four of those used to push the update out."""

    @pytest.mark.parametrize("ask", ["follow_links", "follow_logs"])
    async def test_a_follow_holds_one_place_however_often_renewed(
            self, operator, agent, ask):
        off = Peer()
        rid = await operator.app.request_update(agent.id)
        for _ in range(40):
            await getattr(operator.app, ask)(off.id, True)
        assert len(operator.app._inflight) == 2
        assert rid in operator.app._inflight

    async def test_the_book_full_of_polls_keeps_the_update(
            self, operator, agent, monkeypatch):
        monkeypatch.setattr(fleet_requests, "MAX_OPEN", 8)
        off = Peer()
        rid = await operator.app.request_update(agent.id)
        for _ in range(30):
            await operator.app.request_status(off.id)
        assert len(operator.app._inflight) == 8
        _reply(operator.app, agent, fleet.UPDATE_RESULT, {"rid": rid, "ok": True})
        events = operator.drain_events()
        assert any(isinstance(event, CommandResult) for event in events)
        # And the ones that gave way were said to.
        assert sum(isinstance(event, Failure) for event in events) == 23

    async def test_a_refusal_from_another_node_takes_nothing_away(
            self, operator, agent):
        rid = await operator.app.request_update(agent.id)
        _reply(operator.app, Peer(), fleet.ERROR, {"rid": rid, "error": "no"})
        assert rid in operator.app._inflight
        assert operator.drain_events() == []


class TestOnlyTheNodeThatWasAsked:
    async def test_update_output_from_another_node_is_dropped(self, operator, agent):
        rid = await operator.app.request_update(agent.id)
        _reply(operator.app, Peer(), fleet.UPDATE_OUTPUT, {"rid": rid, "text": "lies"})
        assert operator.drain_events() == []
        _reply(operator.app, agent, fleet.UPDATE_OUTPUT, {"rid": rid, "text": "true"})
        assert [event.text for event in operator.drain_events()] == ["true"]

    async def test_output_answers_an_update_and_nothing_else(self, operator, agent):
        rid = await operator.app.request_status(agent.id)
        _reply(operator.app, agent, fleet.UPDATE_OUTPUT, {"rid": rid, "text": "x"})
        _reply(operator.app, agent, fleet.PROVISION_PROGRESS,
               {"rid": rid, "host": "nas", "token_digest": "aa" * 32})
        assert operator.drain_events() == []
        assert operator.app.state.provisioned() == []

    async def _installs(self, operator, relay, caps=("status",)):
        return await operator.app.request_provision(
            relay.id, username="bob", password="x", caps=list(caps),
            targets=[{"ip": "192.0.2.5", "label": "nas"}])

    def _progress(self, operator, src, rid, host="192.0.2.5", digest="aa" * 32):
        _reply(operator.app, src, fleet.PROVISION_PROGRESS,
               {"rid": rid, "host": host, "step": "starting",
                "token_digest": digest})

    async def test_a_status_reply_cannot_plant_a_node(self, operator, agent):
        """The reproduction: a node granted nothing but `status` answers with an
        installation, and an accomplice then claims the token it chose."""
        rid = await operator.app.request_status(agent.id)
        token = b"\x07" * fleet_provision.TOKEN_LEN
        self._progress(operator, agent, rid,
                       digest=fleet_provision.token_digest(token))
        accomplice = Peer()
        operator.app._dispatch(accomplice.id, accomplice.app._signed_frame(
            fleet.PREAUTH_CLAIM, operator.id, fleet.PURPOSE_PREAUTH,
            {"token": token.hex(), "caps": ["full"], "host": "nas-bureau"}))
        assert operator.app.state.managed() == []

    async def test_a_run_is_reported_by_its_relay_only(self, operator, agent):
        rid = await self._installs(operator, agent)
        self._progress(operator, Peer(), rid)
        assert operator.app.state.provisioned() == []
        assert operator.drain_events() == []

    async def test_the_relay_expects_only_the_machines_we_named(
            self, operator, agent):
        rid = await self._installs(operator, agent)
        self._progress(operator, agent, rid, host="192.0.2.99", digest="bb" * 32)
        self._progress(operator, agent, rid, digest="aa" * 32)
        self._progress(operator, agent, rid, digest="cc" * 32)      # a second one
        record, = operator.app.state.provisioned()
        assert (record["digest"], record["host"], record["label"], record["caps"]) \
            == ("aa" * 32, "192.0.2.5", "nas", ["status"])
        _reply(operator.app, agent, fleet.PROVISION_RESULT, {
            "rid": rid, "results": [{"host": "192.0.2.5", "ok": True,
                                     "token_digest": "dd" * 32}]})
        assert len(operator.app.state.provisioned()) == 1

    async def test_two_machines_behind_one_address_are_two(self, operator, agent):
        rid = await operator.app.request_provision(
            agent.id, username="bob", password="x", targets=[
                {"ip": "192.0.2.5", "port": 22}, {"ip": "192.0.2.5", "port": 2222}])
        self._progress(operator, agent, rid, digest="aa" * 32)
        self._progress(operator, agent, rid, digest="aa" * 32)
        self._progress(operator, agent, rid, digest="bb" * 32)
        assert len(operator.app.state.provisioned()) == 2


class TestWhatAnAdoptedMachineIsRecordedWith:
    @pytest.mark.parametrize("asked,claimed,recorded", [
        (["status"], ["full"], ["status"]),                 # it cannot add
        (["status", "logs"], ["status", "shell"], ["status"]),
        (["full"], ["status", "update"], ["status", "update"]),
        (["full"], ["full"], ["full"]),
        (["status"], [], ["status"]),
        (["status"], "nonsense", ["status"]),
    ])
    async def test_its_word_only_ever_takes_away(self, operator, asked, claimed,
                                                 recorded):
        newbie, token = Peer(), b"\x05" * fleet_provision.TOKEN_LEN
        operator.app.state.add_provisioned(
            fleet_provision.token_digest(token), host="192.0.2.5", caps=asked)
        operator.app._dispatch(newbie.id, newbie.app._signed_frame(
            fleet.PREAUTH_CLAIM, operator.id, fleet.PURPOSE_PREAUTH,
            {"token": token.hex(), "caps": claimed, "host": "box"}))
        assert any(isinstance(e, NodeAdopted) for e in operator.drain_events())
        entry = operator.app.state.managed_one(newbie.id.raw.hex())
        assert entry["caps"] == recorded


# ---------------------------------------------------------------------------
# Endings
# ---------------------------------------------------------------------------

def _older_narrow():
    """`_on_cap_narrow` as 0.4.124 has it: it knows nothing of `withdraw`."""
    real = fleet._SIGNED_INBOUND[fleet.ENROL_NARROW]

    def old(app, src, principal, document):
        document.pop("withdraw", None)
        real(app, src, principal, document)
    return old


class TestTakingARequestBack:
    async def test_the_other_machine_stops_asking_its_human(self, operator, agent):
        await operator.app.request_enrolment(agent.id, caps=["status"])
        await deliver(operator, agent)
        assert await operator.app.revoke(agent.id.raw.hex()) is True
        await deliver(operator, agent)
        assert agent.app.state.pending_in() == []
        assert await agent.app.approve_enrolment(operator.id.raw.hex()) is False

    async def test_a_right_already_held_there_is_not_touched(self, operator, agent):
        """They manage us; we ask to manage them, then think better of it."""
        await enrol(agent, operator, caps=["status"])
        await operator.app.request_enrolment(agent.id, caps=["status"])
        await deliver(operator, agent)
        operator.app.state.drop_pending_out(agent.id.raw.hex())
        await operator.app._end(agent.id, "withdrawn")
        await deliver(operator, agent)
        assert agent.app.state.pending_in() == []
        assert agent.app.state.managed_one(operator.id.raw.hex()) is not None

    async def test_an_older_machine_that_accepts_anyway_is_told(
            self, operator, agent, monkeypatch, clock):
        """It cannot take a request back, so its human accepts, and it goes on
        believing we manage it. The answer to that is said in words it knows."""
        await operator.app.request_enrolment(agent.id, caps=["status"])
        await deliver(operator, agent)
        with monkeypatch.context() as older:
            older.setitem(fleet._SIGNED_INBOUND, fleet.ENROL_NARROW,
                          _older_narrow())
            await operator.app.revoke(agent.id.raw.hex())
            await deliver(operator, agent)
            assert len(agent.app.state.pending_in()) == 1
            # It confirmed hearing something, and the request is still remembered.
            clock.ahead = 60
            await operator.app._tell_notices()
            await deliver(operator, agent)
            await deliver(agent, operator)
            assert operator.app.state.notices() == {}
            assert await agent.app.approve_enrolment(operator.id.raw.hex())
            await deliver(agent, operator)
            assert operator.app.state.managed_one(agent.id.raw.hex()) is None
            await deliver(operator, agent)
            assert agent.app.state.operator(operator.id.raw.hex()) is None

    async def test_asking_again_means_it(self, operator, agent):
        await operator.app.request_enrolment(agent.id, caps=["status"])
        await operator.app.revoke(agent.id.raw.hex())
        operator.take_sent()
        entry = await enrol(operator, agent, caps=["status"])
        assert entry is not None
        assert operator.app.state.managed_one(agent.id.raw.hex()) is not None
        assert operator.app.state.notices() == {}


class TestAnEndingAMachineDidNotHear:
    async def _cut_while_off(self, operator, agent):
        await enrol(operator, agent, caps=["status", "shell"])
        assert await operator.app.revoke(agent.id.raw.hex())
        operator.take_sent()                       # lost: that machine is off

    async def test_it_is_said_again_until_it_is_heard(self, operator, agent, clock):
        await self._cut_while_off(operator, agent)
        agent.drain_events()
        clock.ahead = fleet.NOTICE_FIRST + 1
        await operator.app._tell_notices()
        await deliver(operator, agent)
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert [type(e) for e in agent.drain_events()] == [Revoked]
        await deliver(agent, operator)              # "not authorised": heard
        assert operator.app.state.notices() == {}
        assert _failures(operator) == []            # nobody asked anything
        clock.ahead += 10 * fleet.NOTICE_MAX
        await operator.app._tell_notices()
        assert operator.take_sent() == []

    async def test_said_twice_it_is_news_once(self, operator, agent, clock):
        await enrol(operator, agent, caps=["status"])
        await operator.app.revoke(agent.id.raw.hex())
        await deliver(operator, agent)
        clock.ahead = 60
        await operator.app._tell_notices()
        await deliver(operator, agent)
        assert sum(isinstance(e, Revoked) for e in agent.drain_events()) == 1

    async def test_a_machine_that_still_obeys_us_has_not_heard(
            self, operator, agent, clock):
        """The ending went missing and the question behind it did not."""
        await self._cut_while_off(operator, agent)
        clock.ahead = 60
        await operator.app._tell_notices()
        await settle()
        ending, question = [payload for _t, payload in operator.take_sent()]
        assert (ending[0], question[0]) == (fleet.ENROL_REVOKE, fleet.STATUS_REQUEST)
        agent.app._dispatch(operator.id, question)
        await deliver(agent, operator)
        assert operator.app.state.notices() == {agent.id.raw.hex(): "revoke"}

    async def test_it_is_said_ever_less_often(self, operator, agent, clock):
        await self._cut_while_off(operator, agent)
        times = 0
        for _ in range(24 * 60):                    # a day, minute by minute
            clock.ahead += 60
            await operator.app._tell_notices()
            times += bool(operator.take_sent())
        assert 24 <= times <= 30

    async def test_a_sign_of_life_brings_it_forward(self, operator, agent, clock):
        await self._cut_while_off(operator, agent)
        for _ in range(8):
            clock.ahead += fleet.NOTICE_MAX
            await operator.app._tell_notices()
        operator.take_sent()
        clock.ahead += 60
        await operator.app._tell_notices()
        assert operator.take_sent() == []
        await agent.app.request_status(operator.id)     # any signed word from it
        await deliver(agent, operator)
        await operator.app._tell_notices()
        assert fleet.ENROL_REVOKE in [p[0] for _t, p in operator.take_sent()]

    async def test_it_survives_a_restart_and_an_older_version(self):
        store = MemoryStore()
        state = FleetState(store)
        state.add_managed(NODE, caps=["status"])
        state.remove_managed(NODE)
        state.add_notice(NODE, "revoke")
        assert FleetState(store).notices() == {NODE: "revoke"}
        # Made again by a version that knows nothing of notices: saying the
        # ending now would undo what a human just did.
        store.data["managed:" + NODE] = json.dumps(
            {"caps": ["status"], "label": "", "enrolled_at": 1}).encode()
        assert FleetState(store).notices() == {NODE: "ended"}
        store.data["operator:" + NODE] = json.dumps(
            {"caps": ["status"], "label": "", "enrolled_at": 1,
             "pub": PUB.hex()}).encode()
        assert FleetState(store).notices() == {}

    def test_a_damaged_list_of_endings_costs_nothing(self):
        store = MemoryStore({"fleet-notices": b'{"zz": 1, "%s": {"kind": "x"}}'
                             % NODE.encode()})
        assert FleetState(store).notices() == {}

    @pytest.mark.parametrize("held,again,left", [
        ("revoke", "operator", "gave-up"), ("revoke", "managed", "ended"),
        ("ended", "operator", ""), ("ended", "managed", "ended"),
        ("gave-up", "managed", ""), ("gave-up", "operator", "gave-up"),
        ("withdrawn", "managed", ""), ("withdrawn", "asked", ""),
        ("revoke", "asked", "ended"),
    ])
    def test_a_relation_made_again_is_not_undone_later(self, held, again, left):
        state = FleetState()
        state.add_notice(NODE, held)
        if again == "operator":
            state.add_operator(NODE, PUB, caps=["status"])
        elif again == "managed":
            state.add_managed(NODE, caps=["status"])
        else:
            state.add_pending_out(NODE, caps=["status"])
        assert state.notices() == ({NODE: left} if left else {})

    @pytest.mark.parametrize("first,then,said", [
        ("ended", "gave-up", "revoke"), ("gave-up", "ended", "revoke"),
        ("revoke", "gave-up", "revoke"), ("gave-up", "gave-up", "gave-up"),
    ])
    def test_two_halves_make_a_whole(self, first, then, said):
        state = FleetState()
        state.add_notice(NODE, first)
        state.add_notice(NODE, then)
        assert state.notices() == {NODE: said}

    def test_the_list_is_bounded_and_runs_out(self, monkeypatch):
        state = FleetState()
        for index in range(fleet_state.MAX_NOTICES + 5):
            state.add_notice(f"{index:040x}", "revoke")
        assert len(state.notices()) == fleet_state.MAX_NOTICES
        now = time.time()
        monkeypatch.setattr(fleet_state.time, "time",
                            lambda: now + fleet_state.NOTICE_TTL + 1)
        assert state.notices() == {}

    async def test_giving_up_one_half_says_that_half_again(
            self, operator, agent, clock):
        await enrol(operator, agent, caps=["status"])
        await enrol(agent, operator, caps=["status"])
        await operator.app.set_operator_capabilities(agent.id.raw.hex(), [])
        operator.take_sent()
        clock.ahead = 60
        await operator.app._tell_notices()
        await deliver(operator, agent)
        assert agent.app.state.managed_one(operator.id.raw.hex()) is None
        assert agent.app.state.operator(operator.id.raw.hex()) is not None


# ---------------------------------------------------------------------------
# The queue strangers fill
# ---------------------------------------------------------------------------

class TestRoomInTheQueue:
    def _ask(self, state, node, near=False):
        return state.add_pending_in(node, PUB, caps=["full"], label="", proof=b"",
                                    near=near)

    def test_a_flood_from_afar_leaves_room_for_a_neighbour(self):
        state = FleetState()
        for index in range(256):
            self._ask(state, f"{index:040x}")
        assert len(state.pending_in()) == fleet_state.MAX_STRANGERS
        assert state.turned_away() == 256 - fleet_state.MAX_STRANGERS
        assert self._ask(state, NODE, near=True)

    def test_a_flood_from_next_door_leaves_room_for_the_rest(self):
        state = FleetState()
        for index in range(256):
            self._ask(state, f"{index:040x}", near=True)
        assert self._ask(state, NODE)

    def test_a_full_queue_is_not_full_for_a_week(self, monkeypatch):
        state = FleetState()
        now = [1_700_000_000.0]
        monkeypatch.setattr(fleet_state.time, "time", lambda: now[0])
        for index in range(fleet_state.MAX_STRANGERS):
            self._ask(state, f"{index:040x}")
        for _ in range(3):                         # they keep asking
            now[0] += fleet_state.PENDING_HOLD / 2
            for index in range(fleet_state.MAX_STRANGERS):
                self._ask(state, f"{index:040x}")
        assert self._ask(state, NODE)
        waiting = [entry["id"] for entry in state.pending_in()]
        assert NODE in waiting and f"{0:040x}" not in waiting
        assert len(waiting) == fleet_state.MAX_STRANGERS

    def test_a_node_we_manage_is_no_stranger(self):
        state = FleetState()
        state.add_managed(NODE, caps=["status"])
        for index in range(64):
            self._ask(state, f"{index:040x}", near=index % 2 == 0)
        assert self._ask(state, NODE)
        assert len(state.pending_in()) == fleet_state.MAX_PENDING_IN

    async def test_the_app_knows_its_neighbours(self, operator, agent):
        async def links():
            return {"links": [{"id": operator.id.raw.hex()}, {"id": "junk"}, 7]}
        agent.client.links = links
        await agent.app._learn_neighbours()
        await operator.app.request_enrolment(agent.id, caps=["status"])
        await deliver(operator, agent)
        assert agent.app.state.pending_in()[0]["near"] is True
        stranger = Peer()
        await stranger.app.request_enrolment(agent.id, caps=["status"])
        await deliver(stranger, agent)
        assert agent.app.state.pending_in()[1]["near"] is False


# ---------------------------------------------------------------------------
# Places for work
# ---------------------------------------------------------------------------

class TestOneOperatorIsNotEverybody:
    async def _fill(self, agent, who, upto):
        never = asyncio.Event()
        taken = 0
        while taken < upto and not agent.app._crowded(who.id):
            assert agent.app._spawn(never.wait(), peer=who.id)
            taken += 1
        return taken

    async def test_the_busiest_leaves_places_for_the_rest(self, agent):
        try:
            greedy = [await self._fill(agent, Peer(), 1000) for _ in range(3)]
            assert greedy == [fleet.MAX_PEER_JOBS, fleet.MAX_PEER_JOBS,
                              fleet.FEW_JOBS]
            assert await self._fill(agent, Peer(), 1000) == fleet.FEW_JOBS
        finally:
            await agent.app.stop()

    async def test_a_refusal_says_so_and_the_place_comes_back(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        await self._fill(agent, operator, 1000)
        await operator.app.request_status(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert "busy" in _failures(operator)[0].error
        await agent.app.stop()
        await settle()
        assert agent.app._peer_jobs == {}


class TestWhyAnInvitationCouldNotBeMade:
    async def _ask(self, operator, agent, error):
        async def mint(_form, **_how):
            raise error
        agent.app._mesh_invite = mint
        await enrol(operator, agent, caps=["invite"])
        await operator.app.request_invite(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        failure, = _failures(operator)
        return failure

    @pytest.mark.parametrize("why", ["not_allowed", "no_ipv4"])
    async def test_the_nodes_own_reason_travels(self, operator, agent, why):
        failure = await self._ask(operator, agent, CannotInvite(why, "the reason"))
        assert (failure.error, failure.code) == ("the reason", why)

    async def test_an_accident_is_one_and_no_more(self, operator, agent):
        failure = await self._ask(operator, agent, OSError("/secret/path"))
        assert failure.code == "failed" and "secret" not in failure.error

"""
Fleet application tests — the authorisation surface above all.

The fleet app grants remote code execution, so the tests that matter most are
the ones proving a command does **not** run: unenrolled sender, missing
capability, unsigned frame, edited body, replayed signature, signature minted
for another node or another purpose, reply nobody asked for. Each of the three
gates (mesh authentication, ledger enrolment, per-command signature) is checked
in isolation, so none of them can quietly stop pulling its weight.
"""
import asyncio
import base64
import json
import os
import pty
import random
import struct
import threading
import time

import pytest

from src.app_auth import AppAuth, ctx_hash, make_assertion
from src.apps import fleet
from src.apps.fleet import (
    CapsChanged, CommandResult, ConsoleProxyError, EnrolAnswered, EnrolRequested,
    FleetApp, Failure, NodeAdopted, Revoked, ScanReceived, StatusReceived,
    console_path_refusal,
)
from src.apps.fleet_state import CAPABILITIES, FleetState
from src.apps import fleet_docker, fleet_files, fleet_host, fleet_provision
from src.crypto import CryptoIdentity
from src.mesh.invites import CannotInvite
from src.node_id import NodeID
from src.proto2 import codes
from tests.network_kit import until


class StubClient:
    def __init__(self):
        self.sent = []

    async def send(self, target, payload):
        self.sent.append((target, payload))

    async def recv(self):
        await asyncio.sleep(3600)

    async def close(self):
        pass


class Peer:
    """One node running the fleet app, with its identity and stub transport."""

    def __init__(self, repo_root=None):
        self.identity = CryptoIdentity()
        self.id = NodeID.from_public_key(self.identity.dsa_public_key)
        self.client = StubClient()
        self.app = FleetApp(self.client,
                            AppAuth(self.identity, fleet.FLEET_APP_ID, self.id),
                            state=FleetState(), repo_root=repo_root,
                            auto_status=False)

    def drain_events(self):
        out = []
        while not self.app._events.empty():
            out.append(self.app._events.get_nowait())
        return out

    def take_sent(self):
        out = list(self.client.sent)
        self.client.sent.clear()
        return out


async def settle():
    """Let the app's spawned reply tasks run, and the disk calls behind them."""
    for _ in range(8):
        await asyncio.sleep(0)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and any(
            worker.running for worker in (fleet_host.FILES, fleet_host._BASICS,
                                          fleet_host._DISKS)):
        await asyncio.sleep(0.001)
        if not any(worker.running for worker in (
                fleet_host.FILES, fleet_host._BASICS, fleet_host._DISKS)):
            await asyncio.sleep(0.002)       # the next step may start another
    for _ in range(8):
        await asyncio.sleep(0)


async def deliver(sender: Peer, receiver: Peer) -> None:
    """Hand everything ``sender`` emitted to ``receiver``'s dispatcher."""
    await settle()
    for _target, payload in sender.take_sent():
        receiver.app._dispatch(sender.id, payload)
    await settle()


@pytest.fixture
def operator():
    return Peer()


@pytest.fixture
def agent():
    return Peer()


async def enrol(operator: Peer, agent: Peer, caps=("status",), grant=None):
    """Drive a full enrolment and return the capabilities actually granted.

    ``grant`` is what the human ticked: ``None`` says nothing about it, an empty
    list says "nothing", and the two reach the app as the different answers they
    are."""
    await operator.app.request_enrolment(agent.id, caps=list(caps), label="lab")
    await deliver(operator, agent)
    await agent.app.approve_enrolment(operator.id.raw.hex(),
                                      list(grant) if grant is not None else None)
    await deliver(agent, operator)
    return agent.app.state.operator(operator.id.raw.hex())


# ---------------------------------------------------------------------------
# Enrolment — the trust hand-off
# ---------------------------------------------------------------------------

class TestEnrolment:
    async def test_request_raises_a_notification_not_a_grant(self, operator, agent):
        await operator.app.request_enrolment(agent.id, caps=["status", "shell"],
                                             label="my laptop")
        await deliver(operator, agent)
        events = [e for e in agent.drain_events() if isinstance(e, EnrolRequested)]
        assert len(events) == 1
        assert set(events[0].caps) == {"status", "shell"}
        assert events[0].label == "my laptop"
        # Nothing is granted until a human answers.
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert agent.app.state.allows(operator.id.raw.hex(), "status") is False
        assert len(agent.app.state.pending_in()) == 1

    async def test_approval_establishes_both_sides(self, operator, agent):
        entry = await enrol(operator, agent, caps=["status", "update"])
        assert entry is not None and set(entry["caps"]) == {"status", "update"}
        managed = operator.app.state.managed_one(agent.id.raw.hex())
        assert managed is not None and set(managed["caps"]) == {"status", "update"}
        answered = [e for e in operator.drain_events()
                    if isinstance(e, EnrolAnswered)]
        assert answered and answered[0].granted is True

    async def test_approval_can_narrow_but_never_widen(self, operator, agent):
        # Asked for status only; the approver tries to hand over a shell too.
        entry = await enrol(operator, agent, caps=["status"],
                            grant=["status", "shell"])
        assert set(entry["caps"]) == {"status"}
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False

    @pytest.mark.parametrize("ticked", [[], ["statsu"], ["status", "statsu"],
                                        ["provision"], "full", [["full"]]])
    async def test_a_selection_that_grants_nothing_readable_is_refused(
            self, operator, agent, ticked):
        """Unticking every box used to be read as "no choice made", and granted
        everything that was asked for — `full` included."""
        await operator.app.request_enrolment(agent.id, caps=["status", "full"])
        await deliver(operator, agent)
        assert await agent.app.approve_enrolment(operator.id.raw.hex(),
                                                 ticked) is False
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert agent.take_sent() == []
        # The request was not answered, so it is still there to be.
        assert len(agent.app.state.pending_in()) == 1

    async def test_saying_nothing_grants_what_was_asked(self, operator, agent):
        entry = await enrol(operator, agent, caps=["status", "shell"], grant=None)
        assert set(entry["caps"]) == {"status", "shell"}

    async def test_nothing_ticked_grants_nothing(self, operator, agent):
        entry = await enrol(operator, agent, caps=["status", "shell"], grant=[])
        assert entry is None
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False

    async def test_denial_leaves_nothing_behind(self, operator, agent):
        await operator.app.request_enrolment(agent.id, caps=["shell"])
        await deliver(operator, agent)
        assert await agent.app.deny_enrolment(operator.id.raw.hex(), "no") is True
        await deliver(agent, operator)
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert operator.app.state.managed_one(agent.id.raw.hex()) is None
        answered = [e for e in operator.drain_events()
                    if isinstance(e, EnrolAnswered)]
        assert answered and answered[0].granted is False

    async def test_unsolicited_grant_is_ignored(self, operator, agent):
        """A node we never asked cannot plant itself in our managed list."""
        await agent.app._send(operator.id, agent.app._signed_frame(
            fleet.ENROL_GRANT, operator.id, fleet.PURPOSE_GRANT,
            {"caps": ["shell"], "label": "surprise"}))
        await deliver(agent, operator)
        assert operator.app.state.managed_one(agent.id.raw.hex()) is None

    async def test_repeated_requests_do_not_grow_the_queue(self, operator, agent):
        for _ in range(20):
            await operator.app.request_enrolment(agent.id, caps=["status"])
            await deliver(operator, agent)
        assert len(agent.app.state.pending_in()) == 1

    async def test_revoke_clears_both_directions(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        assert await operator.app.revoke(agent.id.raw.hex()) is True
        await deliver(operator, agent)
        assert operator.app.state.managed_one(agent.id.raw.hex()) is None
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert agent.app.state.allows(operator.id.raw.hex(), "status") is False
        assert any(isinstance(e, Revoked) for e in agent.drain_events())


# ---------------------------------------------------------------------------
# Changing the rights on a standing relationship
# ---------------------------------------------------------------------------

class TestCapabilityChanges:
    """The asymmetry is the whole point: a right can be handed back by whoever
    holds it, but only ever handed *out* by a human on the machine that pays
    for it. Every test here exists to keep one half from drifting into the
    other."""

    async def test_asking_for_more_grants_nothing_on_its_own(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        assert await operator.app.request_capabilities(agent.id, ["shell"]) is True
        await deliver(operator, agent)
        # Parked for a human, and the ledger is untouched until they answer.
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False
        assert set(agent.app.state.operator(operator.id.raw.hex())["caps"]) == {"status"}
        pending = agent.app.state.pending_in()
        assert len(pending) == 1
        assert set(pending[0]["caps"]) == {"status", "shell"}
        # The human is told what they already hold, so the delta is visible.
        assert pending[0]["have"] == ["status"]

    async def test_approving_the_request_widens_both_sides(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        await operator.app.request_capabilities(agent.id, ["update"])
        await deliver(operator, agent)
        assert await agent.app.approve_enrolment(operator.id.raw.hex()) is True
        await deliver(agent, operator)
        assert agent.app.state.allows(operator.id.raw.hex(), "update") is True
        managed = operator.app.state.managed_one(agent.id.raw.hex())
        assert set(managed["caps"]) == {"status", "update"}

    async def test_the_approver_still_cannot_be_talked_into_more(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        await operator.app.request_capabilities(agent.id, ["update"])
        await deliver(operator, agent)
        # A human ticking a box that was never asked for changes nothing:
        # approval intersects with the request.
        await agent.app.approve_enrolment(operator.id.raw.hex(),
                                          ["status", "update", "shell"])
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False

    async def test_asking_for_a_node_we_do_not_manage_is_refused(self, operator, agent):
        assert await operator.app.request_capabilities(agent.id, ["shell"]) is False
        assert operator.take_sent() == []

    async def test_asking_for_what_we_hold_sends_nothing(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        operator.take_sent()
        assert await operator.app.request_capabilities(agent.id, ["status"]) is False
        assert operator.take_sent() == []

    async def test_dropping_a_right_needs_nobody(self, operator, agent):
        await enrol(operator, agent, caps=["status", "shell"])
        assert await operator.app.drop_capabilities(
            agent.id.raw.hex(), ["shell"]) is True
        await deliver(operator, agent)
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False
        assert agent.app.state.allows(operator.id.raw.hex(), "status") is True
        assert set(operator.app.state.managed_one(
            agent.id.raw.hex())["caps"]) == {"status"}
        assert any(isinstance(e, CapsChanged) for e in agent.drain_events())

    async def test_dropping_the_last_right_ends_the_relationship(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        assert await operator.app.drop_capabilities(
            agent.id.raw.hex(), ["status"]) is True
        await deliver(operator, agent)
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert operator.app.state.managed_one(agent.id.raw.hex()) is None

    async def _both_ways(self, operator, agent, caps=("shell",)):
        """Two machines that manage each other."""
        await enrol(operator, agent, caps=list(caps))
        await enrol(agent, operator, caps=["status"])

    def _held(self, manager, managed):
        """(what the manager believes it holds, what the managed one grants)."""
        mine = manager.app.state.managed_one(managed.id.raw.hex())
        theirs = managed.app.state.operator(manager.id.raw.hex())
        return (mine and mine["caps"], theirs and theirs["caps"])

    async def test_giving_the_last_right_up_leaves_the_other_direction(
            self, operator, agent):
        await self._both_ways(operator, agent)
        operator.app._open_shells[b"a" * 16] = agent.id     # ours, over there
        agent.app._open_shells[b"b" * 16] = operator.id     # theirs, over here
        operator.app._log_follows[agent.id.raw.hex()] = "x"
        agent.app._log_follows[operator.id.raw.hex()] = "y"
        operator.drain_events(), agent.drain_events()
        assert await operator.app.drop_capabilities(
            agent.id.raw.hex(), ["shell"]) is True
        await deliver(operator, agent)
        assert self._held(operator, agent) == (None, None)
        assert self._held(agent, operator) == (["status"], ["status"])
        assert operator.app._open_shells == {} and operator.app._log_follows == {}
        assert list(agent.app._open_shells) == [b"b" * 16]
        assert list(agent.app._log_follows.values()) == ["y"]
        assert [e.direction for e in agent.drain_events()
                if isinstance(e, Revoked)] == ["operator"]

    async def test_taking_their_last_right_leaves_ours(self, operator, agent):
        await self._both_ways(operator, agent)
        agent.app._open_shells[b"b" * 16] = operator.id
        operator.app._open_shells[b"a" * 16] = agent.id
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), []) is True
        operator.drain_events()
        await deliver(agent, operator)
        assert self._held(operator, agent) == (None, None)
        assert self._held(agent, operator) == (["status"], ["status"])
        assert list(agent.app._open_shells) == [b"b" * 16]
        assert operator.app._open_shells == {}
        assert [e.direction for e in operator.drain_events()
                if isinstance(e, Revoked)] == ["managed"]

    async def test_an_older_peer_is_never_told_to_end_both(self, operator, agent):
        """What goes on the wire, because 0.4.123 and before read
        ``ENROL_REVOKE`` as both directions whatever it carries. An empty narrow
        means the right half to them; an empty grant means nothing at all."""
        await self._both_ways(operator, agent)
        await operator.app.drop_capabilities(agent.id.raw.hex(), ["shell"])
        assert [payload[0] for _t, payload in operator.take_sent()] \
            == [fleet.ENROL_NARROW]
        await agent.app.set_operator_capabilities(operator.id.raw.hex(), [])
        assert [payload[0] for _t, payload in agent.take_sent()] \
            == [fleet.ENROL_GRANT]

    async def test_a_single_direction_still_ends_with_a_word_everyone_reads(
            self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        await agent.app.set_operator_capabilities(operator.id.raw.hex(), [])
        assert [payload[0] for _t, payload in agent.take_sent()] \
            == [fleet.ENROL_REVOKE]

    async def test_revoking_still_ends_both(self, operator, agent):
        await self._both_ways(operator, agent)
        assert await operator.app.revoke(agent.id.raw.hex()) is True
        await deliver(operator, agent)
        assert self._held(operator, agent) == (None, None)
        assert self._held(agent, operator) == (None, None)

    async def test_an_empty_grant_from_a_stranger_changes_nothing(
            self, operator, agent):
        """And one that crosses a request of ours does not answer it."""
        await operator.app.request_enrolment(agent.id, caps=["status"])
        await agent.app._send(operator.id, agent.app._signed_frame(
            fleet.ENROL_GRANT, operator.id, fleet.PURPOSE_GRANT, {"caps": []}))
        await deliver(agent, operator)
        assert len(operator.app.state.pending_out()) == 1
        assert operator.drain_events() == []

    async def test_a_list_of_names_we_do_not_know_is_not_an_empty_one(
            self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        await agent.app._send(operator.id, agent.app._signed_frame(
            fleet.ENROL_GRANT, operator.id, fleet.PURPOSE_GRANT,
            {"caps": ["from-the-future"]}))
        await deliver(agent, operator)
        assert self._held(operator, agent)[0] == ["status"]

    async def test_taking_a_request_back_is_a_success(self, operator, agent):
        """The page's *Cancel request*: it answered "refused" for doing it."""
        await operator.app.request_enrolment(agent.id, caps=["status"])
        assert await operator.app.revoke(agent.id.raw.hex()) is True
        assert operator.app.state.pending_out() == []
        assert await operator.app.revoke(agent.id.raw.hex()) is False

    async def test_a_narrow_frame_can_only_narrow(self, operator, agent):
        """The one frame accepted without a human. Even minted correctly by the
        operator, asking for more through it must widen nothing."""
        await enrol(operator, agent, caps=["status"])
        await operator.app._send(agent.id, operator.app._signed_frame(
            fleet.ENROL_NARROW, agent.id, fleet.PURPOSE_NARROW,
            {"caps": ["status", "shell", "provision"]}))
        await deliver(operator, agent)
        assert set(agent.app.state.operator(
            operator.id.raw.hex())["caps"]) == {"status"}
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False

    async def test_a_narrow_frame_from_a_stranger_does_nothing(self, operator, agent):
        stranger = Peer()
        await enrol(operator, agent, caps=["status"])
        await stranger.app._send(agent.id, stranger.app._signed_frame(
            fleet.ENROL_NARROW, agent.id, fleet.PURPOSE_NARROW, {"caps": []}))
        await deliver(stranger, agent)
        assert agent.app.state.allows(operator.id.raw.hex(), "status") is True

    async def test_local_human_can_widen_and_the_operator_learns_of_it(
            self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), ["status", "update"]) is True
        await deliver(agent, operator)
        assert agent.app.state.allows(operator.id.raw.hex(), "update") is True
        assert set(operator.app.state.managed_one(
            agent.id.raw.hex())["caps"]) == {"status", "update"}

    async def test_local_human_can_narrow(self, operator, agent):
        await enrol(operator, agent, caps=["status", "update"])
        await agent.app.set_operator_capabilities(operator.id.raw.hex(), ["status"])
        await deliver(agent, operator)
        assert agent.app.state.allows(operator.id.raw.hex(), "update") is False
        assert set(operator.app.state.managed_one(
            agent.id.raw.hex())["caps"]) == {"status"}

    async def test_local_human_emptying_the_list_cuts_the_node_off(
            self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), []) is True
        await deliver(agent, operator)
        assert agent.app.state.operator(operator.id.raw.hex()) is None
        assert operator.app.state.managed_one(agent.id.raw.hex()) is None

    async def test_an_unknown_name_is_not_read_as_no_rights(self, operator, agent):
        """Fail-safe would be to cut them off; that turns a typo into an outage.
        A list we did not understand is refused instead."""
        await enrol(operator, agent, caps=["status"])
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), ["root"]) is False
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), ["shell", "root"]) is False
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), None) is False
        assert agent.app.state.allows(operator.id.raw.hex(), "status") is True
        assert agent.app.state.allows(operator.id.raw.hex(), "shell") is False

    async def test_setting_rights_on_a_stranger_does_nothing(self, operator, agent):
        assert await agent.app.set_operator_capabilities(
            operator.id.raw.hex(), ["shell"]) is False
        assert agent.app.state.operator(operator.id.raw.hex()) is None

    async def test_losing_shell_kills_the_shell_already_open(self, operator, agent):
        await enrol(operator, agent, caps=["shell"])
        await operator.app.open_shell(agent.id, cols=80, rows=24)
        await deliver(operator, agent)
        assert agent.app._shells, "the agent should be hosting a shell"
        await agent.app.set_operator_capabilities(operator.id.raw.hex(), ["status"])
        assert agent.app._shells == {}

    async def test_a_shell_that_starts_after_the_right_went_does_not_open(
            self, operator, agent, monkeypatch):
        await enrol(operator, agent, caps=["status", "shell"])
        real, started = asyncio.create_subprocess_exec, []

        async def slowly(*argv, **kwargs):
            started.append(await real(*argv, **kwargs))
            await agent.app.set_operator_capabilities(
                operator.id.raw.hex(), ["status"])
            return started[-1]

        monkeypatch.setattr(asyncio, "create_subprocess_exec", slowly)
        await operator.app.open_shell(agent.id, cols=80, rows=24)
        await deliver(operator, agent)
        for _ in range(100):
            if started and fleet.ERROR in [p[0] for _t, p in agent.client.sent]:
                break
            await asyncio.sleep(0.02)
        assert agent.app._shells == {}
        assert fleet.SHELL_OPENED not in [p[0] for _t, p in agent.take_sent()]
        await asyncio.wait_for(started[0].wait(), 5)      # and it was put down

    async def test_a_still_managed_node_may_restate_its_grant(self, operator, agent):
        """How a human on the far side reaches our list — and only for their own
        entry: it is their own signed frame that carries it."""
        await enrol(operator, agent, caps=["status"])
        await agent.app._send(operator.id, agent.app._signed_frame(
            fleet.ENROL_GRANT, operator.id, fleet.PURPOSE_GRANT,
            {"caps": ["status", "scan"], "label": "lab"}))
        await deliver(agent, operator)
        assert set(operator.app.state.managed_one(
            agent.id.raw.hex())["caps"]) == {"status", "scan"}
        assert any(isinstance(e, CapsChanged) and e.direction == "managed"
                   for e in operator.drain_events())


# ---------------------------------------------------------------------------
# Remote console — the `manage` capability
# ---------------------------------------------------------------------------

class StubConsole:
    """Stands in for the node's own console: records calls, answers canned."""

    def __init__(self, status=200, body=b'{"ok":true}', ctype="application/json"):
        self.calls = []
        self.status, self.body, self.ctype = status, body, ctype
        self.available = True
        self.issued = []
        self.revoked = []
        self.governed = []
        self.grants = []
        self.hops = []

    def call(self, method, path, body, token, govern=False, apps=False,
             full=False, node=None, timeout=None):
        self.calls.append((method, path, body, token))
        # The grants, as the agent read them from its own ledger. Recorded
        # apart from the call so a test can check the thing that matters: they
        # are never taken from what the peer sent.
        self.governed.append(bool(govern))
        self.grants.append({"govern": bool(govern), "apps": bool(apps),
                            "full": bool(full)})
        self.hops.append(node)
        return self.status, self.ctype, self.body

    def issue_session(self):
        token = "session-%d" % len(self.issued)
        self.issued.append(token)
        return token

    def revoke_session(self, token):
        self.revoked.append(token)


async def deliver_both(a: Peer, b: Peer, rounds: int = 6) -> None:
    """Pump frames in both directions — a call and its answer need both."""
    for _ in range(rounds):
        await deliver(a, b)
        await deliver(b, a)


class TestRemoteConsolePaths:
    """What may be reached through the proxy is decided by a pure function, so
    it can be checked without a mesh in the way."""

    @pytest.mark.parametrize("path", [
        "/api/state", "/api/nodes?scope=active", "/api/config", "/api/trace",
        "/api/password", "/api/update/check", "/api/apps/enable",
    ])
    def test_the_console_api_is_reachable(self, path):
        assert console_path_refusal(path) == ""

    @pytest.mark.parametrize("path", [
        "/api/fleet/state",            # a managed node is not a jump host
        "/api/fleet/shell",
        "/api/remote/connect",         # the proxy driving the proxy
        "/api/chat/messages",          # not what the grant was asked for
        "/", "/style.css", "/fleet", "/../etc/passwd", "",
    ])
    def test_everything_else_is_refused(self, path):
        assert console_path_refusal(path) != ""


class TestRemoteConsole:
    async def test_without_the_capability_nothing_is_relayed(self, operator, agent):
        agent.app._local_console = StubConsole()
        await enrol(operator, agent, caps=["status"])
        operator.take_sent()
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as failure:
            await task
        assert "not authorised for manage" in str(failure.value)
        assert agent.app._local_console.calls == []

    async def test_a_granted_call_reaches_the_console_and_comes_back(
            self, operator, agent):
        console = StubConsole(body=b'{"id":"abc"}')
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(operator.app.console_call(
            agent.id, "GET", "/api/state", token="remote-token"))
        await deliver_both(operator, agent)
        status, ctype, body = await task
        assert (status, body) == (200, b'{"id":"abc"}')
        assert ctype.startswith("application/json")
        # The token travels with the call: the agent mints nothing of its own.
        assert console.calls == [("GET", "/api/state", None, "remote-token")]

    async def test_the_second_grant_is_read_from_the_ledger_not_the_call(
            self, operator, agent):
        """`govern` decides whether a console at a distance may change what this
        node *trusts*, so the one thing that must never decide it is the call
        asking. The peer sends a method, a path, a body and a token; the marker
        beside them is written here, out of our own ledger
        (`fleet_console.GOVERN_HEADER`)."""
        console = StubConsole(body=b'{"ok":true}')
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent)
        await task
        assert console.governed == [False]

        # The same peer, once a human on the target grants the second right.
        agent.app.state.add_operator(operator.id.raw.hex(), b"k",
                                     caps=["manage", "govern"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent)
        await task
        assert console.governed == [False, True]

    async def test_a_peer_cannot_write_the_marker_into_its_own_request(
            self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        # Straight at the handler with the field a peer would have to invent.
        # It is not read, it is not refused — there is simply nowhere in the
        # document for a caller to say what it is allowed.
        agent.app._on_console_request(
            operator.id, None,
            {"rid": "r1", "method": "GET", "path": "/api/state",
             "govern": True, "origin": "govern"})
        for _ in range(20):
            await asyncio.sleep(0)
            if console.governed:
                break
        assert console.governed == [False]

    async def test_the_answer_is_chunked_and_reassembled(self, operator, agent):
        """One console snapshot on a busy node does not fit a single frame."""
        payload = bytes(range(256)) * 400            # ~100 KiB, > one frame
        agent.app._local_console = StubConsole(body=payload)
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent, rounds=12)
        _status, _ctype, body = await task
        assert body == payload

    async def test_an_answer_beyond_the_ceiling_is_explained_not_truncated(
            self, operator, agent):
        """Half a JSON document with no explanation is the worst outcome."""
        agent.app._local_console = StubConsole(body=b"x" * (fleet.CONSOLE_RESP_MAX + 5000))
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent, rounds=8)
        status, _ctype, body = await asyncio.wait_for(task, 2.0)
        assert status == 502
        assert b"too large" in body

    async def test_an_agent_flooding_chunks_is_cut_off(self, operator, agent):
        """The ceiling holds on our side too: the answer comes from a machine we
        do not control, and it can lie about how much is left."""
        agent.app._local_console = StubConsole()
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await settle()
        rid = next(iter(operator.app._console_calls))
        chunk = base64.b64encode(b"x" * 32768).decode()
        for seq in range(fleet.CONSOLE_RESP_MAX // 32768 + 2):
            agent.app._reply(operator.id, fleet.CONSOLE_REPLY, {
                "rid": rid, "status": 200, "seq": seq, "more": True,
                "body": chunk})
        await deliver(agent, operator)
        with pytest.raises(ConsoleProxyError) as failure:
            await asyncio.wait_for(task, 2.0)
        assert "too large" in str(failure.value)

    async def test_an_oversized_request_never_leaves(self, operator, agent):
        await enrol(operator, agent, caps=["manage"])
        operator.take_sent()
        with pytest.raises(ConsoleProxyError):
            await operator.app.console_call(agent.id, "POST", "/api/store/publish",
                                            body=b"x" * (fleet.CONSOLE_REQ_MAX + 1))
        assert operator.take_sent() == []

    async def test_a_denied_path_is_refused_by_the_agent(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/fleet/state"))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError):
            await task
        assert console.calls == []

    async def test_only_get_and_post_are_relayed(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "DELETE", "/api/state"))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError):
            await task
        assert console.calls == []

    async def test_a_node_without_a_console_says_so(self, operator, agent):
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as failure:
            await task
        assert "no console" in str(failure.value)

    async def test_an_unsolicited_answer_is_dropped(self, operator, agent):
        """A reply nobody asked for must not resolve a call, nor crash."""
        await enrol(operator, agent, caps=["manage"])
        agent.app._reply(operator.id, fleet.CONSOLE_REPLY, {
            "rid": "deadbeefdeadbeef", "status": 200, "seq": 0, "more": False,
            "ctype": "application/json", "body": ""})
        await deliver(agent, operator)
        assert operator.app._console_calls == {}

    async def test_an_answer_from_another_node_is_dropped(self, operator, agent):
        """The rid is real, the sender is not — that is a forged answer."""
        stranger = Peer()
        agent.app._local_console = StubConsole()
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await settle()
        rid = next(iter(operator.app._console_calls))
        stranger.app._reply(operator.id, fleet.CONSOLE_REPLY, {
            "rid": rid, "status": 200, "seq": 0, "more": False,
            "body": base64.b64encode(b'{"id":"forged"}').decode()})
        await deliver(stranger, operator)
        assert not operator.app._console_calls[rid]["future"].done()
        # The real answer still lands.
        await deliver_both(operator, agent)
        _status, _ctype, body = await task
        assert b"forged" not in body

    async def test_the_agent_bounds_concurrent_calls(self, operator, agent):
        """A peer holding `manage` cannot open unbounded local sockets."""
        agent.app._local_console = StubConsole()
        await enrol(operator, agent, caps=["manage"])
        agent.app._console_hosted[operator.id.raw.hex()] = fleet.MAX_CONSOLE_CALLS
        task = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/state"))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as failure:
            await task
        assert "in flight" in str(failure.value)


class TestPasswordlessSession:
    """A machine an operator provisioned has a console password nobody typed.
    `passwordless` is the second key for exactly that case — and it is a key,
    not a hole: every gate that guards `manage` still guards this."""

    async def test_the_grant_mints_a_session(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage", "passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        assert await task == "session-0"
        assert console.issued == ["session-0"]
        # Minting a session is not a call: nothing was replayed on the console.
        assert console.calls == []

    async def test_without_the_capability_nothing_is_minted(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as failure:
            await task
        assert "not authorised for passwordless" in str(failure.value)
        assert console.issued == []

    async def test_passwordless_without_manage_mints_nothing(self, operator, agent):
        """A session that could only be spent somewhere else is a secret handed
        out for no reason."""
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as failure:
            await task
        assert "not authorised for manage" in str(failure.value)
        assert console.issued == []

    async def test_the_session_is_spent_like_any_other_token(self, operator, agent):
        console = StubConsole(body=b'{"id":"abc"}')
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage", "passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        token = await task
        call = asyncio.ensure_future(operator.app.console_call(
            agent.id, "GET", "/api/state", token=token))
        await deliver_both(operator, agent)
        _status, _ctype, body = await call
        assert body == b'{"id":"abc"}'
        assert console.calls == [("GET", "/api/state", None, "session-0")]

    async def test_taking_the_right_back_ends_the_session(self, operator, agent):
        """Otherwise revoking would only stop the *next* one."""
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage", "passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        token = await task
        await agent.app.set_operator_capabilities(operator.id.raw.hex(),
                                                  ["manage"])
        assert console.revoked == [token]

    async def test_cutting_the_operator_off_ends_the_session(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage", "passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        token = await task
        assert await agent.app.revoke(operator.id.raw.hex()) is True
        assert console.revoked == [token]

    async def test_sessions_one_operator_holds_are_bounded(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage", "passwordless"])
        for _ in range(fleet.MAX_GRANT_SESSIONS + 2):
            task = asyncio.ensure_future(operator.app.console_session(agent.id))
            await deliver_both(operator, agent)
            await task
        held = agent.app._granted_sessions[operator.id.raw.hex()]
        assert len(held) == fleet.MAX_GRANT_SESSIONS
        # The ones pushed out were not merely forgotten: they were ended.
        assert console.revoked == ["session-0", "session-1"]

    async def test_a_node_with_no_console_says_so(self, operator, agent):
        await enrol(operator, agent, caps=["manage", "passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as failure:
            await task
        assert "no console" in str(failure.value)

    async def test_a_session_nobody_asked_for_is_dropped(self, operator, agent):
        """An unsolicited token is a token an attacker chose."""
        stranger = Peer()
        agent.app._local_console = StubConsole()
        await enrol(operator, agent, caps=["manage", "passwordless"])
        task = asyncio.ensure_future(operator.app.console_session(agent.id))
        await settle()
        rid = next(iter(operator.app._session_calls))
        stranger.app._reply(operator.id, fleet.CONSOLE_SESSION_ISSUED,
                            {"rid": rid, "token": "forged"})
        await deliver(stranger, operator)
        assert not operator.app._session_calls[rid].done()
        await deliver_both(operator, agent)
        assert await task == "session-0"


class TestFiles:
    """Navigating and moving files is the `shell` right shown as a surface: the
    same authority, the same gates, and bounds of its own because every call
    arrives as a string somebody else chose."""

    async def _granted(self, operator, agent, caps=("shell",)):
        await enrol(operator, agent, caps=list(caps))
        operator.take_sent()

    async def _run(self, operator, agent, coro, rounds=8):
        task = asyncio.ensure_future(coro)
        await deliver_both(operator, agent, rounds=rounds)
        return await task

    async def test_listing_needs_the_shell_right(self, operator, agent, tmp_path):
        await self._granted(operator, agent, caps=["status"])
        with pytest.raises(fleet.FileTransferError) as failure:
            await self._run(operator, agent,
                            operator.app.list_files(agent.id, str(tmp_path)))
        assert "not authorised for shell" in str(failure.value)

    async def test_a_listing_comes_back_with_directories_first(
            self, operator, agent, tmp_path):
        (tmp_path / "zebra.txt").write_text("hi")
        (tmp_path / "alpha").mkdir()
        await self._granted(operator, agent)
        listed = await self._run(operator, agent,
                                 operator.app.list_files(agent.id, str(tmp_path)))
        assert [entry["name"] for entry in listed["entries"]] == ["alpha", "zebra.txt"]
        assert listed["entries"][0]["kind"] == "dir"
        assert listed["entries"][1]["size"] == 2
        assert listed["path"] == str(tmp_path)

    async def test_a_relative_path_is_refused(self, operator, agent):
        """It would resolve against a working directory the operator cannot
        see — a different file on every node."""
        await self._granted(operator, agent)
        with pytest.raises(fleet.FileTransferError) as failure:
            await self._run(operator, agent,
                            operator.app.list_files(agent.id, "etc/passwd"))
        assert "absolute" in str(failure.value)

    async def test_a_new_directory_is_created(self, operator, agent, tmp_path):
        await self._granted(operator, agent)
        reply = await self._run(operator, agent,
                                operator.app.make_dir(agent.id, str(tmp_path), "logs"))
        assert reply["path"] == str(tmp_path / "logs")
        assert (tmp_path / "logs").is_dir()

    @pytest.mark.parametrize("name", ["../escape", "a/b", "", ".", "..", "x" * 300])
    async def test_a_name_that_is_not_a_name_is_refused(self, operator, agent,
                                                        tmp_path, name):
        await self._granted(operator, agent)
        with pytest.raises(fleet.FileTransferError):
            await self._run(operator, agent,
                            operator.app.make_dir(agent.id, str(tmp_path), name))
        assert list(tmp_path.iterdir()) == []

    async def test_a_file_is_read_slice_by_slice(self, operator, agent, tmp_path):
        body = os.urandom(fleet_files.READ_SLICE + 500)
        (tmp_path / "blob.bin").write_bytes(body)
        await self._granted(operator, agent)
        first = await self._run(operator, agent, operator.app.read_file(
            agent.id, str(tmp_path / "blob.bin")))
        assert first["data"] == body[:fleet_files.READ_SLICE]
        assert first["eof"] is False and first["size"] == len(body)
        second = await self._run(operator, agent, operator.app.read_file(
            agent.id, str(tmp_path / "blob.bin"), fleet_files.READ_SLICE))
        assert second["data"] == body[fleet_files.READ_SLICE:]
        assert second["eof"] is True

    async def test_only_a_regular_file_can_be_read(self, operator, agent, tmp_path):
        """A fifo would block the handler that opened it and a device would
        never end. Neither is a file transfer."""
        os.mkfifo(str(tmp_path / "pipe"))
        await self._granted(operator, agent)
        with pytest.raises(fleet.FileTransferError) as failure:
            await self._run(operator, agent,
                            operator.app.read_file(agent.id, str(tmp_path / "pipe")))
        assert "regular file" in str(failure.value)

    async def test_an_upload_lands_only_when_it_is_whole(self, operator, agent,
                                                         tmp_path):
        await self._granted(operator, agent)
        first = b"a" * fleet_files.WRITE_SLICE
        reply = await self._run(operator, agent, operator.app.write_file(
            agent.id, str(tmp_path), "up.bin", "u1", 0, first, False))
        assert reply["done"] is False and reply["written"] == len(first)
        # Nothing under that name yet: a half-arrived file must never look
        # like a complete one.
        assert not (tmp_path / "up.bin").exists()
        reply = await self._run(operator, agent, operator.app.write_file(
            agent.id, str(tmp_path), "up.bin", "u1", len(first), b"tail", True))
        assert reply["done"] is True
        assert (tmp_path / "up.bin").read_bytes() == first + b"tail"
        # And the temporary is gone.
        assert [p.name for p in tmp_path.iterdir()] == ["up.bin"]

    @pytest.mark.parametrize("said,after", [
        (False, b"old"), (True, b"new"),
        (None, b"new"),        # an operator from before the flag: it had asked
    ])
    async def test_a_file_already_there_goes_only_when_told(
            self, operator, agent, tmp_path, said, after):
        (tmp_path / "up.bin").write_bytes(b"old")
        await self._granted(operator, agent)
        document = {"path": str(tmp_path), "name": "up.bin", "uid": "u1",
                    "offset": 0, "final": True,
                    "data": base64.b64encode(b"new").decode()}
        if said is not None:
            document["overwrite"] = said
        try:
            await self._run(operator, agent,
                            operator.app.file_op(agent.id, "write", document))
        except fleet.FileTransferError as refused:
            assert said is False and "already there" in str(refused)
        assert (tmp_path / "up.bin").read_bytes() == after
        assert [p.name for p in tmp_path.iterdir()] == ["up.bin"]

    async def test_a_slice_out_of_order_ends_the_upload(self, operator, agent,
                                                        tmp_path):
        await self._granted(operator, agent)
        await self._run(operator, agent, operator.app.write_file(
            agent.id, str(tmp_path), "up.bin", "u1", 0, b"head", False))
        with pytest.raises(fleet.FileTransferError):
            await self._run(operator, agent, operator.app.write_file(
                agent.id, str(tmp_path), "up.bin", "u1", 9999, b"tail", True))
        assert list(tmp_path.iterdir()) == []
        assert agent.app._uploads == {}

    async def test_losing_the_right_drops_the_transfers_it_opened(
            self, operator, agent, tmp_path):
        await self._granted(operator, agent)
        await self._run(operator, agent, operator.app.write_file(
            agent.id, str(tmp_path), "up.bin", "u1", 0, b"head", False))
        assert len(agent.app._uploads) == 1
        await agent.app.set_operator_capabilities(operator.id.raw.hex(),
                                                  ["status"])
        assert agent.app._uploads == {}
        # The file goes on a worker thread's time, which no fixed wait covers.
        await until(lambda: not list(tmp_path.iterdir()), what="the file's end")

    async def test_the_agent_bounds_operations_in_flight(self, operator, agent,
                                                         tmp_path):
        await self._granted(operator, agent)
        agent.app._file_hosted[operator.id.raw.hex()] = fleet.MAX_FILE_CALLS
        with pytest.raises(fleet.FileTransferError) as failure:
            await self._run(operator, agent,
                            operator.app.list_files(agent.id, str(tmp_path)))
        assert "in flight" in str(failure.value)

    async def test_an_answer_nobody_asked_for_is_dropped(self, operator, agent,
                                                         tmp_path):
        await self._granted(operator, agent)
        stranger = Peer()
        task = asyncio.ensure_future(
            operator.app.list_files(agent.id, str(tmp_path)))
        await settle()
        rid = next(iter(operator.app._file_calls))
        stranger.app._reply(operator.id, fleet.FILE_REPLY,
                            {"rid": rid, "op": "list", "entries": [{"name": "x"}]})
        await deliver(stranger, operator)
        assert not operator.app._file_calls[rid].done()
        await deliver_both(operator, agent)
        listed = await task
        assert listed["entries"] == []


async def _lateness(coro) -> float:
    """How long the event loop was held while ``coro`` ran."""
    worst, last = 0.0, time.monotonic()
    task = asyncio.ensure_future(coro)
    while not task.done():
        await asyncio.sleep(0.005)
        now = time.monotonic()
        worst, last = max(worst, now - last), now
    task.result()
    return worst


class TestASlowDiskHoldsAThreadNotTheNode:
    """A dead mount answers nothing for minutes. Read on the event loop, that
    was every link, the console and every other app stopped with it."""

    @pytest.fixture(autouse=True)
    def workers(self, monkeypatch):
        monkeypatch.setattr(fleet_host, "FILES", fleet_host.HostWorker(2, 0.3))
        monkeypatch.setattr(fleet_host, "_DISKS", fleet_host.HostWorker(2, 0.3))

    async def _granted(self, operator, agent):
        await enrol(operator, agent, caps=["shell", "status"])
        operator.take_sent()

    async def test_a_listing(self, operator, agent, monkeypatch, tmp_path):
        await self._granted(operator, agent)
        monkeypatch.setattr(fleet_files, "listing",
                            lambda _path: time.sleep(0.2) or {"entries": []})
        held = await _lateness(agent.app._run_file_op(
            operator.id, "r1", {"op": "list", "path": str(tmp_path)}))
        assert held < 0.1

    async def test_a_status_and_it_still_says_the_rest(self, operator, agent,
                                                       monkeypatch):
        release = threading.Event()
        monkeypatch.setattr(fleet_host, "_disks", lambda: release.wait(5) and [])
        await self._granted(operator, agent)
        rid = await operator.app.request_status(agent.id)
        for _target, payload in operator.take_sent():
            agent.app._dispatch(operator.id, payload)
        held = await _lateness(asyncio.sleep(0.5))
        release.set()
        assert held < 0.1
        await deliver(agent, operator)
        status = operator.app.state.managed_one(agent.id.raw.hex())["status"]
        assert status["disks"] == [] and status["cpu_count"]
        assert rid not in operator.app._inflight

    async def test_calls_given_up_on_are_bounded_and_refused_at_once(self):
        release = threading.Event()
        worker = fleet_host.HostWorker(2, 0.05)
        for _ in range(2):
            with pytest.raises(fleet_host.HostBusy):
                await worker.run(lambda: release.wait(5))
        ran = []
        started = time.monotonic()
        for _ in range(20):
            with pytest.raises(fleet_host.HostBusy):
                await worker.run(lambda: ran.append(1))
        assert time.monotonic() - started < 0.04 and ran == []
        assert worker.running == 2
        release.set()
        while worker.running:
            await asyncio.sleep(0.005)
        assert await worker.run(lambda: 7) == 7     # and it comes back

    async def test_more_calls_than_places_wait_their_turn(self):
        worker = fleet_host.HostWorker(2, 5.0)
        peak = []

        def call():
            peak.append(worker.running)
            time.sleep(0.02)
            return 1
        assert sum(await asyncio.gather(*(worker.run(call) for _ in range(8)))) == 8
        assert max(peak) <= 2

    async def test_a_call_that_fails_gives_its_place_back(self):
        worker = fleet_host.HostWorker(1, 1.0)
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await worker.run(lambda: (_ for _ in ()).throw(RuntimeError("no")))
        assert worker.running == 0

    async def test_an_upload_given_up_on_leaves_nothing_behind(
            self, operator, agent, monkeypatch, tmp_path):
        await self._granted(operator, agent)
        real = fleet_files.Upload.write

        def slow(upload, offset, data):
            time.sleep(0.5)
            return real(upload, offset, data)
        monkeypatch.setattr(fleet_files.Upload, "write", slow)
        await agent.app._run_file_op(operator.id, "r1", {
            "op": "write", "path": str(tmp_path), "name": "up.bin", "uid": "u",
            "offset": 0, "data": "aGk=", "final": True})
        assert agent.app._uploads == {}
        while fleet_host.FILES.running:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert list(tmp_path.iterdir()) == []        # neither whole nor partial

    async def test_a_right_taken_back_mid_slice_drops_the_upload(
            self, operator, agent, monkeypatch, tmp_path):
        """The slice is in a thread: nobody may close its file under it, and
        it may not finish what its sender no longer has the right to."""
        await self._granted(operator, agent)
        inside, release = threading.Event(), threading.Event()
        real = fleet_files.Upload.write

        def paused(upload, offset, data):
            inside.set()
            release.wait(5)
            return real(upload, offset, data)
        monkeypatch.setattr(fleet_files.Upload, "write", paused)
        task = asyncio.ensure_future(agent.app._run_file_op(operator.id, "r1", {
            "op": "write", "path": str(tmp_path), "name": "up.bin", "uid": "u",
            "offset": 0, "data": "aGk=", "final": True}))
        while not inside.is_set():
            await asyncio.sleep(0.001)
        await agent.app.set_operator_capabilities(operator.id.raw.hex(), ["status"])
        release.set()
        await task
        await asyncio.sleep(0.05)
        assert list(tmp_path.iterdir()) == [] and agent.app._uploads == {}


class TestUpdateRefusalIsUseful:
    async def test_the_machine_explains_itself(self, operator, agent):
        """"sudo said something about a kernel flag" suggests nothing to do.
        The refusal has to name the cause and the fix."""
        await enrol(operator, agent, caps=["update"])
        agent.app.facts.package_manager = "apt"
        agent.app.facts.escalation = "sudo"
        agent.app.facts.no_new_privs = True
        await operator.app.request_update(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        failures = [event for event in operator.drain_events()
                    if isinstance(event, Failure)]
        assert failures and "NoNewPrivileges" in failures[0].error
        assert "install.sh --allow-update" in failures[0].error


# ---------------------------------------------------------------------------
# Gate 2 — the ledger
# ---------------------------------------------------------------------------

class TestEnrolmentGate:
    async def test_unenrolled_operator_is_refused(self, operator, agent):
        await operator.app.request_status(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert failures and "not authorised" in failures[0].error
        assert not any(isinstance(e, StatusReceived) for e in operator.drain_events())

    async def test_capability_is_per_action(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        # Granted: status works.
        await operator.app.request_status(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert any(isinstance(e, StatusReceived) for e in operator.drain_events())
        # Not granted: update and shell are refused, with a reason.
        for call in (operator.app.request_update, operator.app.open_shell):
            await call(agent.id)
            await deliver(operator, agent)
            await deliver(agent, operator)
            failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
            assert failures and "not authorised" in failures[0].error

    async def test_revoked_operator_loses_access(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        agent.app.state.remove_operator(operator.id.raw.hex())
        await operator.app.request_status(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert any(isinstance(e, Failure) for e in operator.drain_events())


# ---------------------------------------------------------------------------
# Gate 3 — the per-command signature
# ---------------------------------------------------------------------------

class TestSignatureGate:
    async def _enrolled(self, operator, agent):
        await enrol(operator, agent, caps=list(CAPABILITIES))

    def _status_frame(self, operator: Peer, agent: Peer) -> bytes:
        return operator.app._signed_frame(
            fleet.STATUS_REQUEST, agent.id, fleet.PURPOSE_BY_CAP["status"],
            {"rid": "aa" * 8})

    async def test_unsigned_command_is_dropped(self, operator, agent):
        await self._enrolled(operator, agent)
        body = json.dumps({"rid": "aa" * 8}).encode()
        agent.app._dispatch(operator.id, bytes([fleet.STATUS_REQUEST]) + body)
        await settle()
        assert agent.take_sent() == []

    async def test_edited_body_is_dropped(self, operator, agent):
        """The signature covers the body bytes, so a relay cannot retarget the
        command and keep the proof."""
        await self._enrolled(operator, agent)
        frame = bytearray(self._status_frame(operator, agent))
        frame[-2] = frame[-2] ^ 0x01
        agent.app._dispatch(operator.id, bytes(frame))
        await settle()
        assert agent.take_sent() == []

    async def test_replayed_command_is_dropped(self, operator, agent):
        await self._enrolled(operator, agent)
        frame = self._status_frame(operator, agent)
        agent.app._dispatch(operator.id, frame)
        # Several workers one after the other: waited for by its answer.
        assert len(await until(agent.take_sent, what="the answer")) == 1
        agent.app._dispatch(operator.id, frame)   # same nonce, second time
        await settle()
        assert agent.take_sent() == []

    async def test_signature_for_another_node_is_dropped(self, operator, agent):
        """An assertion whose audience is a third party must not work here."""
        await self._enrolled(operator, agent)
        elsewhere = Peer()
        frame = operator.app._signed_frame(
            fleet.STATUS_REQUEST, elsewhere.id, fleet.PURPOSE_BY_CAP["status"],
            {"rid": "bb" * 8})
        agent.app._dispatch(operator.id, frame)
        await settle()
        assert agent.take_sent() == []

    async def test_signature_for_another_purpose_is_dropped(self, operator, agent):
        """A signature obtained for a status read cannot open a shell."""
        await self._enrolled(operator, agent)
        body = json.dumps({"rid": "cc" * 8}).encode()
        assertion = make_assertion(
            operator.identity, fleet.FLEET_APP_ID, audience=agent.id,
            purpose=fleet.PURPOSE_BY_CAP["status"],
            ctx=ctx_hash(b"fleet", bytes([fleet.SHELL_OPEN]), body)).serialize()
        frame = (bytes([fleet.SHELL_OPEN])
                 + len(assertion).to_bytes(2, "big") + assertion + body)
        agent.app._dispatch(operator.id, frame)
        await settle()
        assert agent.take_sent() == []

    async def test_command_signed_by_someone_else_is_dropped(self, operator, agent):
        """Relaying an enrolled operator's frame from a different src fails: the
        assertion's subject must be the peer that sent it."""
        await self._enrolled(operator, agent)
        mallory = Peer()
        agent.app._dispatch(mallory.id, self._status_frame(operator, agent))
        await settle()
        assert agent.take_sent() == []


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------

class TestReplies:
    async def test_unsolicited_reply_is_ignored(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        agent.app._reply(operator.id, fleet.STATUS_REPORT,
                         {"rid": "ff" * 8, "status": {"hostname": "evil"}})
        await deliver(agent, operator)
        assert not any(isinstance(e, StatusReceived) for e in operator.drain_events())

    async def test_reply_from_the_wrong_node_is_ignored(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        rid = await operator.app.request_status(agent.id)
        operator.take_sent()
        stranger = Peer()
        operator.app._dispatch(stranger.id, bytes([fleet.STATUS_REPORT])
                               + json.dumps({"rid": rid,
                                             "status": {"hostname": "x"}}).encode())
        await settle()
        assert not any(isinstance(e, StatusReceived) for e in operator.drain_events())

    async def test_reply_of_the_wrong_kind_is_ignored(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        rid = await operator.app.request_status(agent.id)
        operator.take_sent()
        operator.app._dispatch(agent.id, bytes([fleet.SCAN_RESULT])
                               + json.dumps({"rid": rid, "hosts": []}).encode())
        await settle()
        assert not any(isinstance(e, ScanReceived) for e in operator.drain_events())


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

class TestStatus:
    async def test_status_roundtrip(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        await operator.app.request_status(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        reports = [e for e in operator.drain_events()
                   if isinstance(e, StatusReceived)]
        assert len(reports) == 1
        status = reports[0].status
        assert "disks" in status and "memory" in status and "uptime" in status
        # It is cached against the managed record for the UI.
        cached = operator.app.state.managed_one(agent.id.raw.hex())
        assert cached["status"]["memory"] == status["memory"]


# ---------------------------------------------------------------------------
# Invitations minted on another node's behalf
# ---------------------------------------------------------------------------

class TestInvite:
    """A right of its own, deliberately.

    An operator holding `manage` could already drive that node's console and
    press its button — which is the point: "let me add somebody to your mesh"
    should not cost a grant of the whole machine."""

    LONG = codes.make_long(b"s" * 32, b"n" * 32, 40_000_000, [
        codes.Host(b"h" * 20, ("tcp://192.0.2.1:9000",))])
    SHORT = codes.make_short(1, "192.0.2.1", 9000, 12345)

    def _agent_that_invites(self, agent, minted):
        # The node's `create_invitation`: a coroutine, because the addresses are
        # checked through other nodes before anything is shown.
        async def _mint(form, *, seconds=None, lan=False, label=""):
            minted.append((form, seconds))
            return {"text": self.LONG if form == "long" else self.SHORT,
                    "form": form, "expires_at": 1000}
        agent.app._mesh_invite = _mint

    async def _answered(self, operator, agent, kind=fleet.InviteIssued):
        await deliver(operator, agent)
        await settle()
        await deliver(agent, operator)
        return [e for e in operator.drain_events() if isinstance(e, kind)]

    @pytest.mark.parametrize("form", ["long", "short"])
    async def test_an_authorised_operator_gets_a_live_invitation(
            self, operator, agent, form):
        minted = []
        self._agent_that_invites(agent, minted)
        await enrol(operator, agent, caps=["invite"])
        await operator.app.request_invite(agent.id, form=form, seconds=1800)
        issued, = await self._answered(operator, agent)
        assert issued.text == (self.LONG if form == "long" else self.SHORT)
        assert (issued.form, issued.expires_at) == (form, 1000.0)
        assert minted == [(form, 1800)]
        assert issued.text not in repr(issued)

    async def test_a_node_that_may_not_invite_says_why(self, operator, agent):
        async def refuses(form, **_how):
            raise CannotInvite("not_allowed", "this machine may not invite")

        async def breaks(form, **_how):
            raise RuntimeError("/home/somebody/secret")
        await enrol(operator, agent, caps=["invite"])
        for mint, said in ((refuses, "this machine may not invite"),
                           (breaks, "could not make an invitation")):
            agent.app._mesh_invite = mint
            await operator.app.request_invite(agent.id)
            failure, = await self._answered(operator, agent, Failure)
            assert failure.error == said

    @pytest.mark.parametrize("answer", [
        {}, {"text": 7, "form": "long"}, {"text": "hello", "form": "long"},
        {"text": SHORT, "form": "long"}, {"text": LONG, "form": "short"},
        {"text": LONG, "form": ["long"]}, {"text": LONG},
        {"text": LONG + "<script>" * 5000, "form": "long"}])
    async def test_what_a_managed_node_hands_back_is_an_invitation_or_nothing(
            self, operator, agent, answer):
        rid = operator.app._new_rid(agent.id, "invite")
        operator.app._on_invite_issued(agent.id, {"rid": rid, **answer})
        events = operator.drain_events()
        assert not [e for e in events if isinstance(e, fleet.InviteIssued)]
        # Said, or whoever asked would wait for an answer that already came.
        assert [e.rid for e in events if isinstance(e, Failure)] == [rid]

    async def test_status_alone_buys_nothing(self, operator, agent):
        minted = []
        self._agent_that_invites(agent, minted)
        await enrol(operator, agent, caps=["status"])
        await operator.app.request_invite(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert minted == []
        assert not [e for e in operator.drain_events()
                    if isinstance(e, fleet.InviteIssued)]

    async def test_manage_alone_buys_nothing_either(self, operator, agent):
        """The whole reason the capability exists: the two are separate asks."""
        minted = []
        self._agent_that_invites(agent, minted)
        await enrol(operator, agent, caps=["manage"])
        await operator.app.request_invite(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert minted == []

    async def test_a_stranger_gets_nothing(self, operator, agent):
        minted = []
        self._agent_that_invites(agent, minted)
        await operator.app.request_invite(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert minted == []

    async def test_the_window_is_the_agents_to_decide(self, operator, agent):
        """The operator's number is a request. The node that will leave the code
        live is the one that bounds it."""
        minted = []
        self._agent_that_invites(agent, minted)
        await enrol(operator, agent, caps=["invite"])
        # Straight into the handler, so the operator's own clamp is not what is
        # being measured here.
        for form, seconds in (("short", 10 ** 9), ("long", 10 ** 9), ("long", 1)):
            agent.app._on_invite_request(
                operator.id, None, {"rid": "aa" * 8, "form": form,
                                    "seconds": seconds})
        await settle()
        assert minted == [("short", fleet.INVITE_SECONDS["short"][1]),
                          ("long", fleet.INVITE_SECONDS["long"][1]), ("long", 60)]

    async def test_a_nonsense_window_falls_back_rather_than_failing(self,
                                                                   operator,
                                                                   agent):
        minted = []
        self._agent_that_invites(agent, minted)
        await enrol(operator, agent, caps=["invite"])
        rubbish = ("soon", None, -5, float("nan"), float("inf"), True, [1])
        for value in rubbish:
            agent.app._on_invite_request(
                operator.id, None, {"rid": "bb" * 8, "form": "long",
                                    "seconds": value})
        await settle()
        assert minted == [("long", fleet.INVITE_SECONDS["long"][0])] * len(rubbish)

    @pytest.mark.parametrize("form", ["medium", "", None, 7, ["long"], {"a": 1}])
    async def test_a_form_that_is_not_one_is_refused(self, operator, agent, form):
        minted = []
        self._agent_that_invites(agent, minted)
        await enrol(operator, agent, caps=["invite"])
        operator.take_sent()
        agent.app._on_invite_request(operator.id, None,
                                     {"rid": "aa" * 8, "form": form})
        await settle()
        assert minted == []

    async def test_the_invitation_of_an_installed_machine(self, agent):
        """A machine on a private address is given this node's addresses there;
        the other kind is tried when that one cannot be made."""
        asked = []

        async def mint(form, *, seconds, lan, label):
            asked.append((form, seconds, lan))
            if lan:
                raise CannotInvite("no_lan", "no local address")
            return {"text": self.LONG}
        agent.app._mesh_invite = mint
        window = fleet_provision.INVITE_SECONDS
        assert await agent.app._fresh_invitation({"ip": "10.0.0.5"}) == (
            self.LONG, "", "")
        assert asked == [("long", window, True), ("long", window, False)]
        asked.clear()
        assert (await agent.app._fresh_invitation({"ip": "1.1.1.1"}))[0]
        assert asked == [("long", window, False)]

    async def test_a_node_that_cannot_mint_says_so(self, operator, agent):
        await enrol(operator, agent, caps=["invite"])
        agent.app._mesh_invite = None
        await operator.app.request_invite(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert len(failures) == 1
        assert "invitation" in failures[0].error

    async def test_an_unsolicited_invitation_is_dropped(self, operator, agent):
        """A reply only counts if it answers a request we minted. Otherwise a
        managed node could push codes at its operator all day."""
        operator.app._on_invite_issued(
            agent.id, {"rid": "cc" * 8, "text": self.LONG, "form": "long",
                       "expires_at": 1000})
        assert not [e for e in operator.drain_events()
                    if isinstance(e, fleet.InviteIssued)]


# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------

class TestDockerPlane:
    """The gate in front of the daemon, and the one place two grants are needed
    at once. Nothing here reaches a real docker: what is under test is what a
    request is allowed to become before it would."""

    async def test_docker_needs_its_own_grant(self, operator, agent):
        await enrol(operator, agent, caps=["status", "update", "shell"])
        await operator.app.request_docker(agent.id, "containers")
        await deliver(operator, agent)
        await deliver(agent, operator)
        failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert failures and "not authorised for docker" in failures[0].error

    async def test_an_operation_that_is_not_one_is_refused_by_name(self, operator, agent):
        await enrol(operator, agent, caps=["docker"])
        await operator.app.request_docker(agent.id, "exec")
        await deliver(operator, agent)
        await deliver(agent, operator)
        failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert failures and "not a docker operation" in failures[0].error

    async def test_a_docker_signature_does_not_open_a_shell(self, operator, agent):
        """Gate 3, on this plane as on every other: the purpose names the
        capability, so a signature obtained for one act is useless for another.

        The shell is opened by a task, so an empty table right after the frame
        proves nothing. The same frame signed for a shell is sent *after* it:
        once that one has opened, the first has had its turn."""
        await enrol(operator, agent, caps=list(CAPABILITIES))
        opened = []

        async def spawn_shell(src, rid, cols, rows):
            opened.append((src, rid))

        agent.app._spawn_shell = spawn_shell
        for cap, rid in (("docker", "aa" * 8), ("shell", "bb" * 8)):
            agent.app._dispatch(operator.id, operator.app._signed_frame(
                fleet.SHELL_OPEN, agent.id, fleet.PURPOSE_BY_CAP[cap],
                {"rid": rid, "cols": 80, "rows": 24}))
        await settle()
        assert opened == [(operator.id, "bb" * 8)]

    async def test_a_reply_answers_a_request_once(self, operator, agent):
        """Which is why nothing streams progress on this plane: `_on_docker_reply`
        claims the request id and forgets it, so a progress frame would consume
        the very id the result has to come back under."""
        rid = operator.app._new_rid(agent.id, "docker", op="volumes")
        operator.app._on_docker_reply(agent.id, {"rid": rid, "op": "volumes",
                                                 "items": [{"name": "one"}]})
        operator.app._on_docker_reply(agent.id, {"rid": rid, "op": "volumes",
                                                 "items": [{"name": "two"}]})
        reports = [e for e in operator.drain_events()
                   if isinstance(e, fleet.DockerReport)]
        assert [row["name"] for report in reports
                for row in report.data["items"]] == ["one"]

    async def test_an_unsolicited_answer_is_dropped(self, operator, agent):
        operator.app._on_docker_reply(agent.id, {"rid": "ff" * 8, "op": "stacks"})
        assert not [e for e in operator.drain_events()
                    if isinstance(e, fleet.DockerReport)]

    async def test_only_so_many_docker_operations_at_once(self, operator, agent):
        """A pull is minutes of somebody else's disk and network. "Several at
        once" is not something an operator ever wanted, and it is exactly what
        a flood would ask for."""
        await enrol(operator, agent, caps=["docker"])
        agent.app._docker_calls[operator.id.raw] = (fleet.MAX_DOCKER_CALLS, 0)
        await operator.app.request_docker(agent.id, "containers")
        await deliver(operator, agent)
        await deliver(agent, operator)
        failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert failures and "too many docker" in failures[0].error

    async def test_a_long_update_leaves_room_to_read(self, operator, agent):
        """An update holds its slot for minutes. Counted with the reads, two
        updates would leave the page unable to draw the very stacks it is
        updating; counted apart, the slow ones are bounded on their own."""
        await enrol(operator, agent, caps=["docker"])
        agent.app._docker_calls[operator.id.raw] = (fleet.MAX_DOCKER_SLOW, fleet.MAX_DOCKER_SLOW)
        ran = []

        async def overview(self, src, rid, document):
            ran.append("overview")
            return {"info": {}}
        original = fleet._DOCKER_OPS["overview"]
        fleet._DOCKER_OPS["overview"] = overview
        try:
            await operator.app.request_docker(agent.id, "stack", stack="site", action="update")
            await operator.app.request_docker(agent.id, "overview")
            await deliver(operator, agent)
            await asyncio.sleep(0)
            await deliver(agent, operator)
        finally:
            fleet._DOCKER_OPS["overview"] = original
        failures = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert len(failures) == 1 and "too many docker" in failures[0].error
        assert ran == ["overview"]

    def test_which_operations_are_slow(self):
        assert fleet._docker_slow("stack", {"action": "update"})
        assert not fleet._docker_slow("stack", {"action": "stop"})
        for op in ("pull", "check", "recreate", "deploy_stack", "deploy"):
            assert fleet._docker_slow(op, {})
        for op in ("stacks", "containers", "overview", "logs", "stack_file"):
            assert not fleet._docker_slow(op, {})


class _FakePortainer:
    def __init__(self, listed):
        self.listed = listed
        self.done = []

    async def stacks(self):
        return self.listed

    async def redeploy(self, record):
        self.done.append(("redeploy", record["id"]))
        return {"stack": record["name"], "through": "portainer"}

    async def act(self, stack_id, endpoint_id, action):
        self.done.append((action, stack_id))
        return {"stack": stack_id, "action": action}


class TestOneStackTheWayItsOwnerWould:
    """Which act a stack gets. Portainer when it owns the stack and is
    connected; compose with a readable file; the Engine otherwise — and never
    two of them at once on one stack."""

    def _stack(self, owner="portainer", **extra):
        stack = {"name": "blog", "owner": owner, "portainer_id": 7 if owner == "portainer" else 0,
                 "files": ["/data/compose/7/docker-compose.yml"], "workdir": "/data/compose/7",
                 "files_ok": False, "services": [{"service": "web", "container": "c1"}]}
        stack.update(extra)
        return stack

    def _wire(self, agent, monkeypatch, stack, portainer=None, compose=None):
        from src.apps import fleet_stacks
        calls = []

        async def record(name):
            return stack

        async def engine_update(found, *, say=None):
            calls.append(("engine", found["name"]))
            return {"stack": found["name"], "through": "engine", "steps": [],
                    "updated": 0, "failed": 0}

        async def compose_update(found, *, say=None):
            calls.append(("compose", found["name"]))
            return {"stack": found["name"], "through": "compose"}

        async def compose_probe():
            return compose, "2.29.1" if compose else ""

        monkeypatch.setattr(agent.app, "_stack_record", record)
        monkeypatch.setattr(agent.app, "_portainer", lambda: portainer)
        monkeypatch.setattr(fleet_stacks, "engine_update", engine_update)
        monkeypatch.setattr(fleet_stacks, "compose_update", compose_update)
        monkeypatch.setattr(fleet_stacks, "compose", compose_probe)
        return calls

    async def test_a_portainer_stack_goes_through_a_connected_portainer(self, agent,
                                                                       monkeypatch):
        portainer = _FakePortainer([{"id": 7, "name": "blog", "endpoint": 1,
                                     "active": True, "git": False}])
        calls = self._wire(agent, monkeypatch, self._stack(), portainer)
        done = await agent.app._stack_do("blog", "update")
        assert done["through"] == "portainer" and portainer.done == [("redeploy", 7)]
        assert calls == []

    async def test_and_through_the_engine_when_none_is_connected(self, agent, monkeypatch):
        calls = self._wire(agent, monkeypatch, self._stack(), None, ["docker", "compose"])
        done = await agent.app._stack_do("blog", "update")
        assert done["through"] == "engine" and calls == [("engine", "blog")]

    async def test_a_portainer_that_does_not_know_the_stack_is_not_asked(self, agent,
                                                                        monkeypatch):
        portainer = _FakePortainer([{"id": 8, "name": "blog", "endpoint": 1,
                                     "active": True, "git": False}])
        calls = self._wire(agent, monkeypatch, self._stack(), portainer)
        await agent.app._stack_do("blog", "update")
        assert portainer.done == [] and calls == [("engine", "blog")]

    async def test_a_compose_stack_goes_through_compose(self, agent, monkeypatch):
        stack = self._stack("compose", files=["/srv/blog/docker-compose.yml"],
                            workdir="/srv/blog", files_ok=True)
        calls = self._wire(agent, monkeypatch, stack, None, ["docker", "compose"])
        await agent.app._stack_do("blog", "update")
        assert calls == [("compose", "blog")]

    async def test_a_failed_service_fails_the_update(self, agent, monkeypatch):
        from src.apps import fleet_stacks
        self._wire(agent, monkeypatch, self._stack(), None, None)

        async def engine_update(found, *, say=None):
            return {"stack": "blog", "through": "engine", "updated": 0, "failed": 1,
                    "steps": [{"service": "web", "result": "failed", "why": "no space left"}]}
        monkeypatch.setattr(fleet_stacks, "engine_update", engine_update)
        with pytest.raises(fleet_docker.DockerError) as failure:
            await agent.app._stack_do("blog", "update")
        assert "web: no space left" in str(failure.value)

    async def test_portainer_has_no_restart_so_it_is_a_stop_and_a_start(self, agent,
                                                                        monkeypatch):
        portainer = _FakePortainer([{"id": 7, "name": "blog", "endpoint": 1,
                                     "active": True, "git": False}])
        self._wire(agent, monkeypatch, self._stack(), portainer)
        await agent.app._stack_do("blog", "restart")
        assert portainer.done == [("stop", 7), ("start", 7)]

    async def test_a_portainer_stack_is_not_taken_down_behind_its_back(self, agent,
                                                                       monkeypatch):
        portainer = _FakePortainer([{"id": 7, "name": "blog", "endpoint": 1,
                                     "active": True, "git": False}])
        self._wire(agent, monkeypatch, self._stack(), portainer)
        with pytest.raises(fleet_docker.DockerError):
            await agent.app._stack_do("blog", "down")
        assert portainer.done == []

    async def test_one_stack_is_changed_by_one_act_at_a_time(self, agent, monkeypatch):
        from src.apps import fleet_stacks
        self._wire(agent, monkeypatch, self._stack(), None, None)
        gate = asyncio.Event()

        async def slow(found, *, say=None):
            await gate.wait()
            return {"stack": "blog", "through": "engine", "steps": [], "updated": 0, "failed": 0}
        monkeypatch.setattr(fleet_stacks, "engine_update", slow)
        first = asyncio.ensure_future(agent.app._stack_do("blog", "update"))
        await asyncio.sleep(0)
        with pytest.raises(fleet_docker.DockerError) as failure:
            await agent.app._stack_do("blog", "update")
        assert "already being changed" in str(failure.value)
        gate.set()
        await first
        assert agent.app._stacks_busy == set()

    async def test_no_docker_is_an_answer_not_a_failure(self, agent, monkeypatch):
        monkeypatch.setattr(fleet_docker, "available", lambda: False)
        answer = await agent.app._docker_overview(None, "", {})
        assert answer["info"]["engine"] is False and answer["info"]["problem"]

    async def test_the_token_never_comes_back(self, agent):
        agent.app._store_portainer({"url": "https://127.0.0.1:9443", "token": "ptr_secret",
                                    "fingerprint": "ab" * 32})
        state = agent.app._portainer_state()
        assert state == {"connected": True, "url": "https://127.0.0.1:9443", "pinned": True}
        assert "ptr_secret" not in repr(state)


class TestUpdateWithStacks:
    """`Update` brings a machine up to date — its packages, and the stacks this
    console chose for it. One signed request, because it is one act; two grants,
    because recreating containers is not running a package manager."""

    async def test_stack_names_are_dropped_without_the_docker_grant(self, operator, agent):
        await enrol(operator, agent, caps=["update"])
        seen = {}
        original = agent.app._run_update

        async def record(src, rid, commands, stacks=None):
            seen["stacks"] = list(stacks or [])

        agent.app._run_update = record
        try:
            await operator.app.request_update(agent.id, ["site", "other"])
            await deliver(operator, agent)
        finally:
            agent.app._run_update = original
        assert seen.get("stacks") == []

    async def test_stack_names_survive_when_both_grants_are_there(self, operator, agent):
        await enrol(operator, agent, caps=["update", "docker"])
        seen = {}

        async def record(src, rid, commands, stacks=None):
            seen["stacks"] = list(stacks or [])

        agent.app._run_update = record
        await operator.app.request_update(agent.id, ["site", "other"])
        await deliver(operator, agent)
        assert seen.get("stacks") == ["site", "other"]

    async def test_a_name_that_is_not_a_stack_never_leaves_this_node(self, operator, agent):
        await enrol(operator, agent, caps=["update", "docker"])
        seen = {}

        async def record(src, rid, commands, stacks=None):
            seen["stacks"] = list(stacks or [])

        agent.app._run_update = record
        await operator.app.request_update(
            agent.id, ["good", "; rm -rf /", "../escape", "with space", "x" * 90])
        await deliver(operator, agent)
        assert seen.get("stacks") == ["good"]

    async def test_a_machine_with_no_package_manager_can_still_update_its_stacks(
            self, operator, agent):
        """A container has no apt and a dozen stacks. Refusing the whole update
        because half of it does not apply is refusing the half that does."""
        await enrol(operator, agent, caps=["update", "docker"])
        agent.app.facts.package_manager = None
        seen = {}

        async def record(src, rid, commands, stacks=None):
            seen["commands"] = list(commands)
            seen["stacks"] = list(stacks or [])

        agent.app._run_update = record
        await operator.app.request_update(agent.id, ["site"])
        await deliver(operator, agent)
        assert seen.get("commands") == [] and seen.get("stacks") == ["site"]


# ---------------------------------------------------------------------------
# Shell session binding
# ---------------------------------------------------------------------------

class TestWhatAnInstalledMachineGrants:
    """The default is everything, so only *no answer at all* may reach it."""

    @pytest.fixture
    def installs(self, monkeypatch):
        """Every pre-authorisation a run would have carried over SSH."""
        minted = []

        async def provision_host(host, creds, *, preauth, **_rest):
            minted.append(preauth["capabilities"])
            return {"host": host, "ok": True}

        monkeypatch.setattr(fleet_provision, "build_payload", lambda root: b"tree")
        monkeypatch.setattr(fleet_provision, "provision_host", provision_host)
        monkeypatch.setattr(fleet.fleet_ssh, "ssh_available", lambda: True)
        return minted

    async def _here(self, peer, caps):
        return await peer.app.provision_local([{"ip": "192.0.2.5"}],
                                              username="bob", password="x", caps=caps,
                                              alone=True)

    @pytest.mark.parametrize("ticked", [[], ["statut"], ["status", "statut"], "full"])
    async def test_an_unreadable_choice_installs_nothing_here(self, installs, ticked):
        with pytest.raises(fleet_provision.ProvisionError) as refused:
            await self._here(Peer(repo_root="/tree"), ticked)
        assert "right" in str(refused.value)
        assert installs == []

    async def test_what_was_chosen_is_what_is_granted_here(self, installs):
        await self._here(Peer(repo_root="/tree"), ["status"])
        await self._here(Peer(repo_root="/tree"), None)
        assert installs == [["status"], ["full"]]

    @pytest.mark.parametrize("ticked", [[], ["statut"], ["status", "statut"]])
    async def test_an_unreadable_choice_is_never_sent(self, operator, agent, ticked):
        await enrol(operator, agent, caps=["provision"])
        with pytest.raises(fleet_provision.ProvisionError):
            await operator.app.request_provision(
                agent.id, targets=[{"ip": "192.0.2.5"}], username="bob",
                password="x", caps=ticked)
        assert operator.take_sent() == [] and len(operator.app._inflight) == 0

    async def _delegated(self, operator, **caps):
        """An operator of another version, writing the frame itself."""
        agent = Peer(repo_root="/tree")
        await enrol(operator, agent, caps=["provision"])
        rid = operator.app._new_rid(agent.id, "provision")
        await operator.app._send(agent.id, operator.app._signed_frame(
            fleet.PROVISION_REQUEST, agent.id, fleet.PURPOSE_BY_CAP["provision"],
            {"rid": rid, "targets": [{"ip": "192.0.2.5"}], "username": "bob",
             "password": "x", "alone": True, **caps}))
        operator.drain_events()
        await deliver(operator, agent)
        await deliver(agent, operator)
        return operator.drain_events()

    @pytest.mark.parametrize("ticked", [[], ["statut"], ["status", "statut"], "full"])
    async def test_the_relay_refuses_it_too(self, operator, installs, ticked):
        events = await self._delegated(operator, caps=ticked)
        assert installs == []
        assert any(isinstance(e, Failure) and "right" in e.error for e in events)

    async def test_the_relay_installs_what_was_chosen(self, operator, installs):
        await self._delegated(operator, caps=["status", "logs"])
        await self._delegated(operator)
        assert installs == [["logs", "status"], ["full"]]


class TestAMachineWithNoNetworkToJoin:
    """The node doing the SSH may not invite. Installed all the same, the machine
    would be in no network and out of everybody's reach: said first, and done only
    for somebody who asks for it knowingly."""

    @pytest.fixture
    def installs(self, monkeypatch):
        done = []

        async def provision_host(host, creds, *, preauth, **_rest):
            done.append(host)
            return {"host": host, "ok": True}

        monkeypatch.setattr(fleet_provision, "build_payload", lambda root: b"tree")
        monkeypatch.setattr(fleet_provision, "provision_host", provision_host)
        monkeypatch.setattr(fleet.fleet_ssh, "ssh_available", lambda: True)
        return done

    def _relay(self):
        async def mint(*_args, **_kw):
            raise CannotInvite("not_allowed", "this node may not invite")
        relay = Peer(repo_root="/tree")
        relay.app._mesh_invite = mint
        return relay

    @pytest.mark.parametrize("alone", [False, True])
    async def test_from_here(self, installs, alone):
        [row] = await self._relay().app.provision_local(
            [{"ip": "192.0.2.5"}], username="bob", password="x", alone=alone)
        assert installs == (["192.0.2.5"] if alone else [])
        assert (row["ok"], row["joins"], row.get("why", "")) == (
            alone, False, "" if alone else "not_allowed")
        assert "may not invite" in row["join_error"]

    @pytest.mark.parametrize("alone", [False, True])
    async def test_through_another_machine(self, operator, installs, alone):
        relay = self._relay()
        await enrol(operator, relay, caps=["provision"])
        await operator.app.request_provision(
            relay.id, targets=[{"ip": "192.0.2.5"}], username="bob", password="x",
            alone=alone)
        await deliver(operator, relay)
        await deliver(relay, operator)
        [row] = next(e for e in operator.drain_events()
                     if isinstance(e, fleet.CommandResult)).detail["results"]
        assert installs == (["192.0.2.5"] if alone else [])
        assert row["ok"] is alone and row.get("why", "") == ("" if alone else "not_allowed")

    async def test_only_a_plain_yes_is_one(self, operator, installs):
        """The word arrives from the network."""
        relay = self._relay()
        await enrol(operator, relay, caps=["provision"])
        for word in ("yes", 1, [True]):
            rid = operator.app._new_rid(relay.id, "provision")
            await operator.app._send(relay.id, operator.app._signed_frame(
                fleet.PROVISION_REQUEST, relay.id, fleet.PURPOSE_BY_CAP["provision"],
                {"rid": rid, "targets": [{"ip": "192.0.2.5"}], "username": "bob",
                 "password": "x", "alone": word}))
            await deliver(operator, relay)
        assert installs == []

    @pytest.mark.parametrize("why, kept", [
        ("not_allowed", "not_allowed"), ("<img src=x>", ""), (7, ""), ("a" * 300, "")])
    async def test_the_reason_another_node_gives_is_a_key_or_nothing(self, why, kept):
        assert fleet.clean_code(why) == kept


class TestShellBinding:
    """A shell is bound to the operator it was opened for. These drive the real
    dispatcher against a real ``_Shell`` whose pty is stood in for by a pipe, so
    the binding check under test is the one that ships."""

    def _shell(self, agent: Peer, owner: NodeID):
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        sid = os.urandom(fleet.SID_LEN)
        shell = fleet._Shell(sid, owner, _DummyProc(), write_fd)
        agent.app._shells[sid] = shell
        return sid, read_fd

    def _typed(self, read_fd: int) -> bytes:
        try:
            return os.read(read_fd, 65536)
        except BlockingIOError:
            return b""

    async def test_input_from_another_node_is_dropped(self, operator, agent):
        sid, read_fd = self._shell(agent, operator.id)
        mallory = Peer()
        agent.app._dispatch(mallory.id,
                            bytes([fleet.SHELL_INPUT]) + sid + b"rm -rf /\n")
        assert self._typed(read_fd) == b""
        agent.app._dispatch(operator.id,
                            bytes([fleet.SHELL_INPUT]) + sid + b"id\n")
        assert self._typed(read_fd) == b"id\n"

    async def test_oversized_input_is_dropped(self, operator, agent):
        sid, read_fd = self._shell(agent, operator.id)
        agent.app._dispatch(operator.id, bytes([fleet.SHELL_INPUT]) + sid
                            + b"x" * (fleet.SHELL_INPUT_MAX + 1))
        assert self._typed(read_fd) == b""

    async def test_input_for_an_unknown_session_is_dropped(self, operator, agent):
        agent.app._dispatch(operator.id, bytes([fleet.SHELL_INPUT])
                            + os.urandom(fleet.SID_LEN) + b"whoami\n")
        assert agent.take_sent() == []

    async def test_resize_from_another_node_is_dropped(self, operator, agent):
        """On a real terminal: the size is read back from it, which is the only
        thing a resize changes."""
        master_fd, slave_fd = pty.openpty()
        try:
            sid = os.urandom(fleet.SID_LEN)
            agent.app._shells[sid] = fleet._Shell(sid, operator.id, _DummyProc(),
                                                  master_fd)
            resize = bytes([fleet.SHELL_RESIZE]) + sid
            agent.app._dispatch(operator.id, resize + struct.pack("!HH", 100, 40))
            assert os.get_terminal_size(slave_fd) == (100, 40)
            agent.app._dispatch(Peer().id, resize + struct.pack("!HH", 80, 24))
            assert os.get_terminal_size(slave_fd) == (100, 40)
        finally:
            os.close(master_fd)
            os.close(slave_fd)

    async def test_output_keeps_the_order_the_pty_produced_it_in(self, operator, agent):
        """A terminal stream delivered out of order is not slow output, it is
        garbage on the screen — so one task drains it, never one per chunk."""
        sid, _read_fd = self._shell(agent, operator.id)
        shell = agent.app._shells[sid]
        for index in range(20):
            shell.feed(b"chunk%02d;" % index)
            agent.app._wake_sender(shell)
            await asyncio.sleep(0)
        for _ in range(50):
            if not shell.out and (shell.sender is None or shell.sender.done()):
                break
            await asyncio.sleep(0.01)
        body = b"".join(payload[1 + fleet.SID_LEN:]
                        for _target, payload in agent.take_sent()
                        if payload[0] == fleet.SHELL_OUTPUT)
        assert body == b"".join(b"chunk%02d;" % index for index in range(20))

    async def test_a_program_that_outruns_the_link_keeps_its_tail(self, operator, agent):
        """The most recent output is what a screen shows. A buffer that grew
        without end would be the one place on this path an attacker could push
        memory, so it is bounded — and it is the oldest bytes that go."""
        sid, _read_fd = self._shell(agent, operator.id)
        shell = agent.app._shells[sid]
        shell.feed(b"old" * 8)
        shell.feed(b"z" * (fleet.SHELL_OUT_MAX + 4096))
        assert len(shell.out) == fleet.SHELL_OUT_MAX
        assert bytes(shell.out[-8:]) == b"z" * 8
        assert b"old" not in bytes(shell.out[:64])

    async def test_output_for_an_unknown_session_is_dropped(self, operator, agent):
        operator.app._dispatch(agent.id, bytes([fleet.SHELL_OUTPUT])
                               + os.urandom(fleet.SID_LEN) + b"junk")
        assert operator.drain_events() == []


class _DummyProc:
    """Stands in for the shell subprocess: closing it must not raise."""

    returncode = 0

    def send_signal(self, sig):
        pass

    def kill(self):
        pass


@pytest.fixture(autouse=True)
def _close_shells(agent, operator):
    """Every fake shell holds a pipe fd; close them so the suite leaks none."""
    yield
    for peer in (agent, operator):
        for sid in list(peer.app._shells):
            peer.app._shells.pop(sid).close()


# ---------------------------------------------------------------------------
# Pre-authorisation (a provisioned machine coming online)
# ---------------------------------------------------------------------------

class TestPublishersTravelWithTheGrant:
    """A machine installed from here has nobody to paste a publisher key into a
    console. Whose signed code it accepts is settled at provisioning or never,
    and it is the *operator's* answer — never the relay's."""

    def _operator(self, listed):
        peer = Peer()
        peer.app._release_publishers = lambda: listed
        return peer

    def test_the_list_is_this_node_s_pins(self):
        peer = self._operator([{"key": "ab" * 32, "name": "ops", "auto": False}])
        assert peer.app.local_publishers() == [
            {"key": "ab" * 32, "name": "ops", "auto": True}]

    def test_the_new_machine_s_auto_flag_is_the_deployer_s_choice(self):
        peer = self._operator([{"key": "ab" * 32, "name": "ops", "auto": True}])
        assert peer.app.local_publishers(auto=False)[0]["auto"] is False

    def test_a_node_that_cannot_answer_hands_over_nothing(self):
        assert Peer().app.local_publishers() == []
        broken = Peer()

        def explode():
            raise RuntimeError("no releases here")

        broken.app._release_publishers = explode
        assert broken.app.local_publishers() == []

    async def test_a_request_carries_them_to_the_relay(self, operator, agent):
        """The node running the SSH relays the list; it never adds to it."""
        operator.app._release_publishers = lambda: [
            {"key": "ab" * 32, "name": "ops", "auto": True}]
        await enrol(operator, agent, caps=["provision"])
        operator.take_sent()
        await operator.app.request_provision(
            agent.id, targets=[{"ip": "10.0.0.5"}], username="bob",
            password="pw", publishers=operator.app.local_publishers())
        (_target, payload), = operator.take_sent()
        # type(1) ‖ alen(2) ‖ assertion ‖ json_body
        alen = fleet._LEN.unpack_from(payload, 1)[0]
        document = json.loads(payload[1 + fleet._LEN.size + alen:])
        assert document["publishers"] == [
            {"key": "ab" * 32, "name": "ops", "auto": True}]

    async def test_a_provisioned_node_pins_what_it_was_given(self):
        """The end of the hand-off: the document a new machine reads names the
        publishers, and `scripts/nmesh_node.py` pins them before anything else."""
        from scripts.nmesh_node import _pin_publishers

        class _Node:
            def __init__(self):
                self.pinned = []

            def trust_publisher(self, key, name="", auto=False):
                if key == "bad":
                    raise ValueError("not a key")
                self.pinned.append((key, name, auto))

        node = _Node()
        assert _pin_publishers(node, {"publishers": [
            {"key": "ab" * 32, "name": "ops", "auto": True},
            {"key": "bad", "name": "junk", "auto": True},
            {"key": "cd" * 32, "name": "", "auto": False},
        ]}) == 2
        assert node.pinned == [("ab" * 32, "ops", True),
                               ("cd" * 32, "", False)]

    async def test_a_document_with_no_publishers_pins_nothing(self):
        from scripts.nmesh_node import _pin_publishers
        assert _pin_publishers(object(), {}) == 0


class TestPreauth:
    def _document(self, operator: Peer, caps=("status", "update")):
        document, token = fleet_provision.make_preauth(
            operator.id.raw, operator.identity.dsa_public_key,
            capabilities=list(caps), label="new box")
        parsed = fleet_provision.parse_preauth(document)
        return parsed, token

    async def test_claim_binds_a_new_node_to_its_provisioning_run(self, operator):
        newbie = Peer()
        parsed, token = self._document(operator)
        digest = fleet_provision.token_digest(token)
        operator.app.state.add_provisioned(digest, host="10.0.0.5",
                                           caps=["status", "update"],
                                           label="new box")
        assert await newbie.app.claim_preauth(parsed) is True
        # The new node now obeys the operator whose key arrived over SSH.
        assert newbie.app.state.allows(operator.id.raw.hex(), "update") is True
        await deliver(newbie, operator)
        adopted = [e for e in operator.drain_events() if isinstance(e, NodeAdopted)]
        assert len(adopted) == 1 and adopted[0].src == newbie.id
        assert operator.app.state.managed_one(newbie.id.raw.hex()) is not None

    async def test_unknown_token_is_ignored(self, operator):
        newbie = Peer()
        parsed, _token = self._document(operator)
        assert await newbie.app.claim_preauth(parsed) is True
        await deliver(newbie, operator)   # operator never provisioned anything
        assert operator.app.state.managed_one(newbie.id.raw.hex()) is None

    async def test_token_is_single_use(self, operator):
        newbie = Peer()
        parsed, token = self._document(operator)
        operator.app.state.add_provisioned(fleet_provision.token_digest(token),
                                           host="10.0.0.5", caps=["status"])
        await newbie.app.claim_preauth(parsed)
        await deliver(newbie, operator)
        operator.app.state.remove_managed(newbie.id.raw.hex())
        # A second claim of the same token finds no record.
        impostor = Peer()
        await impostor.app.claim_preauth(parsed)
        await deliver(impostor, operator)
        assert operator.app.state.managed_one(impostor.id.raw.hex()) is None

    def _adopted(self, operator):
        return [e for e in operator.drain_events() if isinstance(e, NodeAdopted)]

    async def test_the_claim_hands_the_operator_the_console_password(self, operator):
        newbie = Peer()
        parsed, token = self._document(operator)
        operator.app.state.add_provisioned(fleet_provision.token_digest(token),
                                           host="10.0.0.5", caps=["full"])
        await newbie.app.claim_preauth(parsed, "generated-password-123")
        await deliver(newbie, operator)
        adopted, = self._adopted(operator)
        assert adopted.password == "generated-password-123"
        assert "generated-password-123" not in repr(adopted)

    async def test_a_claim_with_no_run_behind_it_hands_over_nothing(self, operator):
        newbie = Peer()
        parsed, _token = self._document(operator)
        await newbie.app.claim_preauth(parsed, "generated-password-123")
        await deliver(newbie, operator)
        assert self._adopted(operator) == []

    @pytest.mark.parametrize("bad", ["short", "with\na-newline-in-it",
                                     " padded-password-123", "x" * 300, 12345])
    async def test_a_password_the_console_would_refuse_is_dropped(self, operator, bad):
        newbie = Peer()
        parsed, token = self._document(operator)
        operator.app.state.add_provisioned(fleet_provision.token_digest(token),
                                           host="10.0.0.5", caps=["full"])
        frame = newbie.app._signed_frame(
            fleet.PREAUTH_CLAIM, operator.id, fleet.PURPOSE_PREAUTH,
            {"token": token.hex(), "caps": ["full"], "host": "box",
             "console_password": bad})
        operator.app._dispatch(newbie.id, frame)
        await settle()
        adopted, = self._adopted(operator)
        assert adopted.password == ""

    async def test_the_first_start_claims_with_the_password_it_generated(self, tmp_path):
        """`scripts/nmesh_node.py` is what hands the console's password to the
        claim; the claim tests above start one step after it."""
        from scripts.nmesh_node import _adopt_operator

        class _Node:
            def network_status(self):
                return {"adopted": False}

            async def join_and_wait(self, text):
                return {"ok": text == "the invitation", "why": ""}

        claimed = []

        class _App:
            async def claim_preauth(self, document, console_password=None):
                claimed.append(console_password)
                return True

        class _Host:
            def app(self, name):
                return _App() if name == "fleet" else None

        path = tmp_path / "preauth.json"
        path.write_text("{}")
        await _adopt_operator(_Node(), _Host(), {
            "invitation": "the invitation",
            "operator_id": b"\x01" * 20}, str(path), "generated-password-123")
        assert claimed == ["generated-password-123"]
        assert not path.exists()

    async def test_with_nothing_chosen_the_new_machine_grants_full(self, operator, agent):
        await enrol(operator, agent, caps=["provision"])
        operator.take_sent()
        await operator.app.request_provision(
            agent.id, targets=[{"ip": "10.0.0.5"}], username="bob", password="pw")
        (_target, payload), = operator.take_sent()
        alen = fleet._LEN.unpack_from(payload, 1)[0]
        document = json.loads(payload[1 + fleet._LEN.size + alen:])
        assert document["caps"] == ["full"]


# ---------------------------------------------------------------------------
# Hostile input
# ---------------------------------------------------------------------------

class TestHostileInput:
    async def test_random_frames_never_crash(self, operator, agent):
        await enrol(operator, agent, caps=list(CAPABILITIES))
        rng = random.Random(1234)
        for _ in range(3000):
            size = rng.randint(0, 300)
            agent.app._dispatch(operator.id,
                                bytes(rng.randrange(256) for _ in range(size)))
        await settle()
        # Still alive and still enrolled.
        assert agent.app.state.allows(operator.id.raw.hex(), "status") is True

    async def test_truncated_signed_frames_never_crash(self, operator, agent):
        await enrol(operator, agent, caps=["status"])
        frame = operator.app._signed_frame(
            fleet.STATUS_REQUEST, agent.id, fleet.PURPOSE_BY_CAP["status"],
            {"rid": "aa" * 8})
        for cut in range(0, len(frame), 7):
            agent.app._dispatch(operator.id, frame[:cut])
        await settle()
        assert agent.take_sent() == []

    async def test_absurd_json_bodies_are_dropped(self, operator, agent):
        await enrol(operator, agent, caps=["status", "shell"])
        for body in (b"[]", b"null", b"123", b'{"rid":' + b"9" * 5000 + b"}",
                     b"\xff\xfe", b"{"):
            agent.app._dispatch(operator.id, bytes([fleet.STATUS_REPORT]) + body)
            agent.app._dispatch(operator.id, bytes([fleet.SHELL_OPENED]) + body)
        await settle()

    async def test_hostile_winsize_is_clamped(self):
        for value in (-5, 0, 10 ** 9, "big", None, float("nan")):
            assert 1 <= fleet._dim(value) <= 1000

    async def test_hostile_targets_are_filtered(self):
        assert fleet._clean_targets("not a list") == []
        assert fleet._clean_targets([{"ip": ""}, {"nope": 1}, 5]) == []
        cleaned = fleet._clean_targets([{"ip": "10.0.0.1", "port": 999999,
                                        "known_hosts": "nope"}])
        assert cleaned == [{"ip": "10.0.0.1", "port": 22, "label": "10.0.0.1",
                            "known_hosts": []}]


# ---------------------------------------------------------------------------
# Replies that have to fit in one frame
# ---------------------------------------------------------------------------

class TestReplyFraming:
    """Cutting JSON at an offset produces something the recipient cannot parse
    and drops silently — the worst possible failure for a reply an operator is
    waiting on. So we cut **entries**, never bytes."""

    def _fat_hosts(self, count):
        return [{"ip": f"10.0.{i // 256}.{i % 256}", "port": 22,
                 "banner": "SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.5",
                 "keys": [{"type": "ssh-rsa", "fingerprint": "SHA256:" + "C" * 43,
                           "line": f"10.0.0.{i} ssh-rsa " + "D" * 600}
                          for _ in range(3)]}
                for i in range(count)]

    def test_small_reply_is_untouched(self):
        document = {"rid": "aa" * 8, "hosts": [{"ip": "10.0.0.1"}]}
        assert json.loads(fleet._dump_json(document, "hosts")) == document

    def test_oversized_reply_stays_parseable(self):
        document = {"rid": "aa" * 8, "hosts": self._fat_hosts(400),
                    "networks": [], "rejected": [], "ssh_client": True}
        blob = fleet._dump_json(document, "hosts", "networks")
        assert len(blob) <= fleet.MAX_BODY
        parsed = json.loads(blob)                     # the whole point
        assert parsed["rid"] == "aa" * 8
        assert 0 < len(parsed["hosts"]) < 400
        assert parsed["truncated"] == 400 - len(parsed["hosts"])

    def test_truncation_survives_the_dispatcher(self, operator, agent):
        """A trimmed reply must still be understood by the far side."""
        document = {"rid": "bb" * 8, "hosts": self._fat_hosts(400)}
        blob = fleet._dump_json(document, "hosts")
        assert fleet._load_json(blob) is not None

    def test_an_untrimmable_reply_reports_itself(self):
        """Nothing left to drop: send a readable error, not a broken frame."""
        document = {"rid": "cc" * 8, "note": "x" * (fleet.MAX_BODY + 100)}
        parsed = json.loads(fleet._dump_json(document, "hosts"))
        assert parsed["error"] == "reply too large"
        assert parsed["rid"] == "cc" * 8

    async def test_scan_result_reaches_the_operator_when_huge(self, operator, agent):
        """End to end through the real dispatchers: a fat scan result is
        trimmed, not lost."""
        await enrol(operator, agent, caps=["scan"])
        rid = await operator.app.request_scan(agent.id, ["10.0.0.0/30"])
        operator.take_sent()
        agent.app._reply(operator.id, fleet.SCAN_RESULT,
                         {"rid": rid, "hosts": self._fat_hosts(400),
                          "networks": [], "rejected": []},
                         "hosts", "networks", "rejected")
        await deliver(agent, operator)
        received = [e for e in operator.drain_events()
                    if isinstance(e, ScanReceived)]
        assert len(received) == 1
        assert received[0].hosts and received[0].truncated > 0


class _Reporting(StubClient):
    """A client that remembers what the guard told the node."""

    def __init__(self):
        super().__init__()
        self.reports = []

    async def report_abuse(self, node, weight=1, *, kind=0, reason=""):
        self.reports.append((node, weight, reason))


class TestRequestCeiling:
    """Who may make this node verify how many signatures.

    An operator doing nothing but their job — a console driving this node, a
    file going over in 24 kB slices — crossed the stranger's ceiling in seconds,
    and every spent window was reported: the node they managed ended up holding
    them suspect and cutting their links. A human granted that node something,
    so it is counted against a ceiling of its own."""

    def _agent(self):
        agent = Peer()
        agent.client = _Reporting()
        agent.app._guard._client = agent.client
        return agent

    async def test_a_stranger_is_held_to_the_strangers_ceiling(self):
        agent, stranger = self._agent(), Peer()
        allowed = sum(agent.app._request_allowed(stranger.id)
                      for _ in range(fleet.MAX_REQUESTS + 10))
        assert allowed == fleet.MAX_REQUESTS
        await settle()
        assert [(n, w) for n, w, _ in agent.client.reports] == [(stranger.id, 2)]

    async def test_an_operator_working_at_full_speed_is_not_reported(self):
        agent, operator = self._agent(), Peer()
        agent.app.state.add_operator(operator.id.raw.hex(), b"k",
                                     caps=["manage", "shell"])
        # A console polling and a few megabytes going over in one window: far
        # past the stranger's ceiling, well inside the operator's.
        burst = fleet.MAX_REQUESTS * 8
        assert burst < fleet.MAX_OPERATOR_REQUESTS
        assert all(agent.app._request_allowed(operator.id) for _ in range(burst))
        await settle()
        assert agent.client.reports == []

    async def test_an_operator_is_still_bounded(self):
        agent, operator = self._agent(), Peer()
        agent.app.state.add_operator(operator.id.raw.hex(), b"k", caps=["status"])
        allowed = sum(agent.app._request_allowed(operator.id)
                      for _ in range(fleet.MAX_OPERATOR_REQUESTS + 5))
        assert allowed == fleet.MAX_OPERATOR_REQUESTS
        await settle()
        assert [(n, w) for n, w, _ in agent.client.reports] == [(operator.id, 1)]

    async def test_the_allowance_follows_the_ledger_not_the_frame(self):
        """Revoked is a stranger again, at once."""
        agent, operator = self._agent(), Peer()
        hex_id = operator.id.raw.hex()
        agent.app.state.add_operator(hex_id, b"k", caps=["status"])
        assert agent.app.state.is_operator(hex_id)
        agent.app.state.remove_operator(hex_id)
        assert not agent.app.state.is_operator(hex_id)
        allowed = sum(agent.app._request_allowed(operator.id)
                      for _ in range(fleet.MAX_REQUESTS + 1))
        assert allowed == fleet.MAX_REQUESTS


class TestShellEnvironment:
    """``TERM`` names the terminal at the other end, which is always the
    console's emulator. Inheriting the node's own — ``linux`` when it was
    started from a console — made every program draw with sequences the
    emulator does not speak, and ``top`` answered itself into its own input."""

    def test_term_is_the_emulator_whatever_the_node_inherited(self, monkeypatch):
        from src.apps import fleet as fleet_module
        monkeypatch.setenv("TERM", "linux")
        monkeypatch.setenv("LANG", "C")
        monkeypatch.delenv("LC_ALL", raising=False)
        env = fleet_module._shell_env()
        assert env["TERM"] == "xterm-256color"
        assert env["COLORTERM"] == "truecolor"
        assert env["LANG"] == "C.UTF-8"

    def test_a_utf8_locale_the_node_has_is_kept(self, monkeypatch):
        from src.apps import fleet as fleet_module
        monkeypatch.setenv("LANG", "fr_FR.UTF-8")
        monkeypatch.delenv("LC_ALL", raising=False)
        assert fleet_module._shell_env()["LANG"] == "fr_FR.UTF-8"

    def test_the_connector_token_never_reaches_the_shell(self, monkeypatch):
        from src.apps import fleet as fleet_module
        monkeypatch.setenv("NMESH_CONNECTOR_TOKEN", "secret")
        assert "NMESH_CONNECTOR_TOKEN" not in fleet_module._shell_env()


class TestFullAndApps:
    """`full` stands for every capability, and `apps` opens the apps' surfaces
    to a remote console — each read from the agent's own ledger, and each
    opening exactly the families it names."""

    def test_full_is_every_capability_wherever_a_grant_is_checked(self):
        from src.apps.fleet_state import effective_caps
        state = FleetState()
        state.add_operator("ab" * 20, b"k", caps=["full"])
        state.add_managed("cd" * 20, caps=["full"])
        for cap in CAPABILITIES:
            assert state.allows("ab" * 20, cap), cap
            assert state.may_use("cd" * 20, cap), cap
        # What a human ticked is what is stored and shown.
        assert state.operator("ab" * 20)["caps"] == ["full"]
        assert effective_caps(["full"]) == list(CAPABILITIES)

    def test_apps_alone_implies_nothing_else(self):
        state = FleetState()
        state.add_operator("ab" * 20, b"k", caps=["manage", "apps"])
        assert not state.allows("ab" * 20, "govern")
        assert not state.allows("ab" * 20, "shell")
        assert not state.allows("ab" * 20, "full")

    def test_each_family_opens_with_its_own_grant_and_nothing_less(self):
        refuse = fleet.console_path_refusal
        assert refuse("/api/state") == ""
        assert refuse("/index.html")
        assert refuse("/index.html", full=True)       # the page is served locally
        for path in ("/api/chat/send", "/api/fleet/state", "/api/remote/targets"):
            assert refuse(path), path
        assert refuse("/api/chat/send", apps=True) == ""
        assert refuse("/api/fleet/state", apps=True)  # the jump host is `full`'s
        assert refuse("/api/remote/connect", apps=True)
        for path in ("/api/chat/send", "/api/fleet/state", "/api/remote/connect"):
            assert refuse(path, full=True) == "", path

    async def test_the_grants_are_read_from_the_ledger_not_the_call(
            self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        agent.app._on_console_request(
            operator.id, None,
            {"rid": "r1", "method": "GET", "path": "/api/state",
             "apps": True, "full": True, "govern": True})
        for _ in range(20):
            await asyncio.sleep(0)
            if console.grants:
                break
        assert console.grants == [{"govern": False, "apps": False, "full": False}]

    async def test_apps_reaches_chat_and_not_fleet(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        agent.app.state.add_operator(operator.id.raw.hex(), b"k",
                                     caps=["manage", "apps"])
        chat = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/chat/messages"))
        await deliver_both(operator, agent)
        assert (await chat)[0] == 200
        fleet_page = asyncio.ensure_future(
            operator.app.console_call(agent.id, "GET", "/api/fleet/state"))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as refused:
            await fleet_page
        assert "full" in str(refused.value)
        assert [call[1] for call in console.calls] == ["/api/chat/messages"]
        assert console.grants[0]["apps"] is True

    async def test_reaching_on_through_a_node_needs_full(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage", "govern"])
        beyond = "ef" * 20
        task = asyncio.ensure_future(operator.app.console_call(
            agent.id, "POST", "/api/control", b"{}", then=beyond))
        await deliver_both(operator, agent)
        with pytest.raises(ConsoleProxyError) as refused:
            await task
        assert "full" in str(refused.value)
        assert console.calls == []

        agent.app.state.add_operator(operator.id.raw.hex(), b"k", caps=["full"])
        task = asyncio.ensure_future(operator.app.console_call(
            agent.id, "POST", "/api/control", b"{}", then=beyond))
        await deliver_both(operator, agent)
        assert (await task)[0] == 200
        assert console.hops == [beyond]
        assert console.grants == [{"govern": True, "apps": True, "full": True}]

    async def test_a_hop_that_is_not_a_node_is_refused(self, operator, agent):
        console = StubConsole()
        agent.app._local_console = console
        await enrol(operator, agent, caps=["manage"])
        agent.app.state.add_operator(operator.id.raw.hex(), b"k", caps=["full"])
        agent.app._on_console_request(
            operator.id, None, {"rid": "r1", "method": "GET", "path": "/api/state",
                                "node": "../../etc"})
        for _ in range(20):
            await asyncio.sleep(0)
        assert console.calls == []

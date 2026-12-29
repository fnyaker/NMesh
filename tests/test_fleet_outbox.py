"""
What fleet owes a peer on a slow link: the answer, in order, and nothing lost
in silence.

The link here is a gate the test holds shut. That is the whole condition the
old code failed under: replies shared sixty-four slots with the work itself, so
a full table threw away the final frame of an update, and the slots counted for
work that was thrown away never came back.
"""
import asyncio
import json
import sys

import pytest

from src.apps import fleet, fleet_outbox
from src.apps.fleet import CommandResult, Failure, FileTransferError
from src.apps.fleet_outbox import KEPT, REFUSAL, STREAM, Outboxes
from src.node_id import NodeID
from tests.test_fleet import Peer, deliver, enrol, settle
from tests.test_fleet_logs import _logs, _pump_once, _received

A, B = NodeID(b"\x0a" * 20), NodeID(b"\x0b" * 20)


@pytest.fixture
def operator():
    return Peer()


@pytest.fixture
def agent():
    return Peer()


class _Link:
    """A mesh send that waits until the gate opens."""

    def __init__(self):
        self.gate = asyncio.Event()
        self.sent = []

    async def send(self, target, payload):
        await self.gate.wait()
        self.sent.append((target, payload))

    def to(self, target):
        return [payload for peer, payload in self.sent if peer == target]


def _boxes(link, allows=lambda _node, _cap: True):
    return Outboxes(link.send, allows)


def _shut(peer):
    """Close this peer's way out; returns the event that opens it."""
    gate, send = asyncio.Event(), peer.client.send

    async def slow(target, payload):
        await gate.wait()
        await send(target, payload)

    peer.client.send = slow
    return gate


def _documents(peer, kind):
    return [json.loads(payload[1:]) for _target, payload in peer.client.sent
            if payload[0] == kind]


class TestTheQueue:
    async def test_frames_leave_in_the_order_they_were_said(self):
        link = _Link()
        boxes = _boxes(link)
        for number in range(200):
            boxes.post(A, b"%d" % number)
        link.gate.set()
        await settle()
        assert link.to(A) == [b"%d" % number for number in range(200)]

    async def test_what_was_kept_is_never_what_gives_way(self):
        link, gone = _Link(), []
        boxes = _boxes(link)
        boxes.post(A, b"first")
        await settle()                       # on the wire: no longer queued
        for number in range(fleet_outbox.MAX_STREAM + 10):
            boxes.post(A, b"line %d" % number, kind=STREAM,
                       dropped=lambda n=number: gone.append(n))
            if number == 3:
                boxes.post(A, b"step")
        boxes.post(A, b"result")
        link.gate.set()
        await settle()
        assert gone == list(range(10))        # the oldest, and each one told
        left = link.to(A)
        assert left[0] == b"first" and left[1] == b"step" and left[-1] == b"result"
        assert left[2] == b"line 10"
        assert left[-2] == b"line %d" % (fleet_outbox.MAX_STREAM + 9)
        assert len(left) == fleet_outbox.MAX_STREAM + 3

    async def test_a_slow_peer_holds_up_nobody_else(self):
        link, other = _Link(), []

        async def send(target, payload):
            if target == A:
                await link.gate.wait()
            other.append((target, payload))

        boxes = Outboxes(send, lambda _node, _cap: True)
        boxes.post(A, b"stuck")
        boxes.post(B, b"through")
        await settle()
        assert other == [(B, b"through")]
        boxes.stop()

    async def test_refusals_are_bounded_and_never_take_an_answers_place(self):
        link = _Link()
        boxes = _boxes(link)
        boxes.post(A, b"on the wire")
        await settle()
        taken = [boxes.post(A, b"no", kind=REFUSAL)
                 for _ in range(fleet_outbox.MAX_REFUSALS + 5)]
        assert taken.count(True) == fleet_outbox.MAX_REFUSALS
        assert boxes.congested(A) is False
        assert boxes.post(A, b"answer") is True
        link.gate.set()
        await settle()
        assert link.to(A)[-1] == b"answer"

    async def test_strangers_cannot_open_queues_without_end(self, monkeypatch):
        monkeypatch.setattr(fleet_outbox, "MAX_PEERS", 3)
        link = _Link()
        boxes = _boxes(link)
        peers = [NodeID(bytes([n]) * 20) for n in range(1, 6)]
        assert [boxes.post(peer, b"no", kind=REFUSAL) for peer in peers] \
            == [True, True, True, False, False]
        assert boxes.post(peers[4], b"answer", kind=KEPT) is True
        boxes.stop()

    async def test_the_right_is_read_as_the_frame_leaves(self):
        link, held = _Link(), {"logs"}
        boxes = _boxes(link, lambda node, cap: node == A.raw.hex() and cap in held)
        boxes.post(A, b"on the wire")
        await settle()
        boxes.post(A, b"a log line", need="logs")
        boxes.post(A, b"an answer")
        held.clear()
        link.gate.set()
        await settle()
        assert link.to(A) == [b"on the wire", b"an answer"]

    async def test_congestion_counts_answers_and_clears(self):
        link = _Link()
        boxes = _boxes(link)
        boxes.post(A, b"on the wire")
        await settle()
        for _ in range(fleet_outbox.MAX_WAITING - 1):
            boxes.post(A, b"x")
        for _ in range(5):
            boxes.post(A, b"y", kind=STREAM)
        assert boxes.congested(A) is False
        boxes.post(A, b"x")
        assert boxes.congested(A) is True and boxes.congested(B) is False
        link.gate.set()
        await settle()
        assert boxes.congested(A) is False
        assert boxes._boxes == {}             # nothing kept for a quiet peer
        boxes.post(A, b"again")
        await settle()
        assert link.to(A)[-1] == b"again"


class TestAnUpdateOnASlowLink:
    async def test_the_end_arrives_and_the_gap_is_named(self, operator, agent):
        await enrol(operator, agent, caps=["update"])
        rid = operator.app._new_rid(agent.id, "update")
        gate = _shut(agent)
        talk = "import sys; sys.stdout.write(('x'*79+chr(10))*12800+'THE LAST LINE')"
        await agent.app._run_update(operator.id, rid,
                                    [[sys.executable, "-c", talk]], [])
        assert len(agent.app._outbox._boxes[operator.id.raw].frames) \
            <= fleet_outbox.MAX_STREAM + 4
        gate.set()
        await settle()
        output = [entry["text"] for entry in _documents(agent, fleet.UPDATE_OUTPUT)]
        assert "THE LAST LINE" in "".join(output)
        assert "pieces of output skipped" in output[-1]
        assert agent.client.sent[-1][1][0] == fleet.UPDATE_RESULT
        await deliver(agent, operator)
        assert [event.ok for event in operator.drain_events()
                if isinstance(event, CommandResult)] == [True]
        assert agent.app._skipped == {}

    async def test_a_link_that_keeps_up_loses_nothing(self, operator, agent):
        await enrol(operator, agent, caps=["update"])
        await agent.app._run_update(
            operator.id, "ab" * 8, [[sys.executable, "-c", "print('hello')"]], [])
        await settle()
        output = "".join(entry["text"] for entry
                         in _documents(agent, fleet.UPDATE_OUTPUT))
        assert output == "hello\n"


def _busy(peer):
    """Fill this app's job table, as sixty-four slow jobs would."""
    never = asyncio.Event()
    while peer.app._spawn(never.wait()):
        pass
    return never


class TestWorkThereIsNoRoomFor:
    async def _ask(self, operator, agent, right):
        if right == "shell":
            task = asyncio.create_task(operator.app.list_files(agent.id, "/"))
        elif right == "manage":
            task = asyncio.create_task(
                operator.app.console_call(agent.id, "GET", "/api/state"))
        else:
            task = asyncio.create_task(
                operator.app.request_docker(agent.id, "overview"))
        await deliver(operator, agent)
        return task

    def _counted(self, agent):
        app = agent.app
        return (app._file_hosted, app._console_hosted, app._docker_calls)

    @pytest.mark.parametrize("right", ["shell", "manage", "docker"])
    async def test_it_is_refused_and_not_counted(self, operator, agent, right):
        class Console:
            available = True

        agent.app._local_console = Console()
        await enrol(operator, agent, caps=[right])
        never = _busy(agent)
        operator.drain_events()
        for _ in range(12):                  # more than any per-peer allowance
            task = await self._ask(operator, agent, right)
            await deliver(agent, operator)
            if right == "docker":
                await task
                [event] = [e for e in operator.drain_events()
                           if isinstance(e, Failure)]
                assert "busy" in event.error
            else:
                with pytest.raises((FileTransferError, fleet.ConsoleProxyError),
                                   match="busy"):
                    await asyncio.wait_for(task, 1)
            assert self._counted(agent) == ({}, {}, {})
        never.set()
        await settle()
        assert not agent.app._jobs

    async def test_an_idle_node_answers_again(self, operator, agent, tmp_path):
        await enrol(operator, agent, caps=["shell"])
        never = _busy(agent)
        for _ in range(fleet.MAX_FILE_CALLS + 2):
            task = await self._ask(operator, agent, "shell")
            await deliver(agent, operator)
            with pytest.raises(FileTransferError):
                await asyncio.wait_for(task, 1)
        never.set()
        await settle()
        task = asyncio.create_task(
            operator.app.list_files(agent.id, str(tmp_path)))
        await deliver(operator, agent)
        await deliver(agent, operator)
        assert (await asyncio.wait_for(task, 1))["path"] == str(tmp_path)

    @pytest.mark.parametrize("right", ["shell", "manage", "docker"])
    async def test_a_job_cancelled_before_it_began_gives_its_slot_back(
            self, operator, agent, right):
        """A ``finally`` in a coroutine that never started never runs."""
        class Console:
            available = True

        agent.app._local_console = Console()
        await enrol(operator, agent, caps=[right])
        task = asyncio.create_task({
            "shell": lambda: operator.app.list_files(agent.id, "/"),
            "manage": lambda: operator.app.console_call(agent.id, "GET", "/api/state"),
            "docker": lambda: operator.app.request_docker(agent.id, "overview"),
        }[right]())
        await settle()
        for _target, payload in operator.take_sent():
            agent.app._dispatch(operator.id, payload)
        assert any(self._counted(agent))
        for job in list(agent.app._jobs):
            job.cancel()
        await settle()
        assert self._counted(agent) == ({}, {}, {})
        task.cancel()

    async def test_a_peer_that_reads_nothing_is_refused_before_the_work(
            self, operator, agent, monkeypatch):
        """The queue of answers is bounded where the work begins, so that it
        never has to be bounded by losing one."""
        await enrol(operator, agent, caps=["status"])
        done = []

        async def status(_facts):
            done.append(1)
            return {}

        monkeypatch.setattr(fleet.fleet_host, "status", status)
        gate = _shut(agent)
        for _ in range(fleet_outbox.MAX_WAITING + 40):
            await operator.app.request_status(agent.id)
            await deliver(operator, agent)
        assert len(done) <= fleet_outbox.MAX_WAITING + 1
        gate.set()
        await settle()
        assert len(_documents(agent, fleet.STATUS_REPORT)) == len(done)
        assert any("busy" in entry["error"]
                   for entry in _documents(agent, fleet.ERROR))


class TestPushesOnASlowLink:
    async def test_lines_that_gave_way_are_counted_in_the_next_push(
            self, operator, agent, monkeypatch):
        monkeypatch.setattr(fleet_outbox, "MAX_STREAM", 2)
        await enrol(operator, agent, caps=["logs"])
        source = _logs(agent)
        await operator.app.follow_logs(agent.id, True)
        await deliver(operator, agent)
        await deliver(agent, operator)
        operator.drain_events()
        gate = _shut(agent)
        for number in range(12):      # enough that a push owning up gives way
            source.book.record("node", f"line {number}")
            await _pump_once(agent.app)
        gate.set()           # one on the wire, two waiting, nine gone
        await settle()
        source.book.record("node", "after")
        await _pump_once(agent.app)
        await deliver(agent, operator)
        pushed = [event for event in _received(operator) if event.pushed]
        said = sum(len(event.lines) for event in pushed)
        assert (said, sum(event.lost for event in pushed)) == (4, 9)
        assert pushed[-1].lines[-1]["message"] == "after"

    async def test_asking_to_stop_is_heard_when_busy(self, operator, agent):
        await enrol(operator, agent, caps=["logs"])
        _logs(agent)
        await operator.app.follow_logs(agent.id, True)
        await deliver(operator, agent)
        assert agent.app._log_followers
        never = _busy(agent)
        await operator.app.follow_logs(agent.id, False)
        await deliver(operator, agent)
        assert agent.app._log_followers == {}
        never.set()


class TestAShellSaysItIsOpenFirst:
    async def test_no_output_leaves_before_the_session_is_named(
            self, operator, agent, monkeypatch):
        """Queued behind other answers, the announcement would arrive after the
        first prompt — which the operator then drops."""
        monkeypatch.setenv("SHELL", "/bin/sh")
        await enrol(operator, agent, caps=["shell"])
        await operator.app.open_shell(agent.id)
        await settle()
        send = agent.client.send

        async def slow(target, payload):
            await asyncio.sleep(0.02)
            await send(target, payload)

        agent.client.send = slow
        for _ in range(20):
            agent.app._reply(operator.id, fleet.STATUS_REPORT, {"rid": "earlier"})
        await deliver(operator, agent)
        for _ in range(100):
            kinds = [payload[0] for _target, payload in agent.client.sent
                     if payload[0] in (fleet.SHELL_OPENED, fleet.SHELL_OUTPUT)]
            if len(set(kinds)) == 2:
                break
            await asyncio.sleep(0.02)
        assert kinds[0] == fleet.SHELL_OPENED and fleet.SHELL_OUTPUT in kinds
        await agent.app.stop()

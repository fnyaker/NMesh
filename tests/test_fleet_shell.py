"""
What is typed reaches the program, what it prints reaches the operator, and a
shell nobody attends keeps nobody else out.

On real ptys: the defects here were all in what a pty does — it takes a few
kilobytes and then says "not now", and it says "gone" while its last words are
still on their way.
"""
import asyncio
import os
import pty
import time
import tty

import pytest

from src.apps import fleet
from src.apps.fleet import Failure, ShellClosed, ShellInputError, ShellOpened, ShellOutput
from src.node_id import NodeID
from tests.test_fleet import Peer, _DummyProc, deliver, enrol, settle

SID = b"\x09" * fleet.SID_LEN


@pytest.fixture
def operator():
    return Peer()


@pytest.fixture
def agent():
    return Peer()


@pytest.fixture(autouse=True)
async def _hang_up(operator, agent):
    yield
    for peer in (operator, agent):
        await peer.app.stop()


def _hosted(agent, owner, *, sid=SID, idle=0.0):
    """A shell on a real pty, with a program that reads only when asked."""
    master, slave = pty.openpty()
    tty.setraw(slave)
    os.set_blocking(master, False)
    shell = fleet._Shell(sid, owner, _DummyProc(), master)
    shell.attended -= idle
    agent.app._shells[sid] = shell
    return shell, slave


def _type(agent, src, data, sid=SID):
    agent.app._dispatch(src.id, bytes([fleet.SHELL_INPUT]) + sid + data)


async def _read(slave, count):
    os.set_blocking(slave, False)
    out = b""
    async with asyncio.timeout(10):
        while len(out) < count:
            try:
                out += os.read(slave, 65536)
            except BlockingIOError:
                await asyncio.sleep(0.001)
    return out


class TestPastingIntoABusyTerminal:
    async def test_it_waits_for_the_program_and_stays_whole(self, operator, agent):
        shell, slave = _hosted(agent, operator.id)
        paste = os.urandom(35 * 1024)
        for start in range(0, len(paste), fleet.SHELL_INPUT_MAX):
            _type(agent, operator, paste[start:start + fleet.SHELL_INPUT_MAX])
        assert agent.app._shells.get(SID) is shell and shell.typed
        _type(agent, operator, b"END")
        assert await _read(slave, len(paste) + 3) == paste + b"END"
        assert shell.typed == b"" and shell.writing is None
        os.close(slave)

    async def test_what_nobody_reads_is_bounded_and_said(self, operator, agent):
        shell, slave = _hosted(agent, operator.id)
        for _ in range(fleet.SHELL_IN_MAX // fleet.SHELL_INPUT_MAX + 20):
            _type(agent, operator, b"x" * fleet.SHELL_INPUT_MAX)
        assert len(shell.typed) <= fleet.SHELL_IN_MAX
        assert SID in agent.app._shells
        await settle()
        said = b"".join(payload for _t, payload in agent.take_sent()
                        if payload[0] == fleet.SHELL_OUTPUT)
        assert b"was dropped" in said
        os.close(slave)

    async def test_closing_with_a_paste_waiting_leaves_nothing(self, operator, agent):
        shell, slave = _hosted(agent, operator.id)
        for _ in range(20):
            _type(agent, operator, b"x" * fleet.SHELL_INPUT_MAX)
        assert shell.writing is not None
        agent.app._close_shell(SID)
        assert shell.writing is None and shell.typed == b""
        os.close(slave)


class TestTypingFromTheOperator:
    def _open(self, operator, agent):
        operator.app._open_shells[SID] = agent.id

    async def test_a_long_paste_goes_in_pieces_every_version_takes(
            self, operator, agent):
        self._open(operator, agent)
        paste = os.urandom(3 * fleet.SHELL_INPUT_MAX + 5)
        assert await operator.app.shell_input(agent.id, SID, paste) is True
        pieces = [payload[1 + fleet.SID_LEN:] for _t, payload in operator.take_sent()]
        assert len(pieces) == 4
        assert max(map(len, pieces)) == fleet.SHELL_INPUT_MAX
        assert b"".join(pieces) == paste

    async def test_two_pastes_do_not_mix(self, operator, agent):
        self._open(operator, agent)
        send = operator.client.send

        async def slow(target, payload):
            await asyncio.sleep(0)
            await send(target, payload)
        operator.client.send = slow
        size = 3 * fleet.SHELL_INPUT_MAX
        await asyncio.gather(operator.app.shell_input(agent.id, SID, b"a" * size),
                             operator.app.shell_input(agent.id, SID, b"b" * size))
        assert b"".join(p[1 + fleet.SID_LEN:] for _t, p in operator.take_sent()) \
            == b"a" * size + b"b" * size

    async def test_too_much_is_refused_whole_and_said(self, operator, agent):
        self._open(operator, agent)
        with pytest.raises(ShellInputError, match="too much"):
            await operator.app.shell_input(agent.id, SID,
                                           b"x" * (fleet.SHELL_PASTE_MAX + 1))
        assert operator.take_sent() == []

    async def test_a_shell_that_is_not_open_says_so(self, operator, agent):
        assert await operator.app.shell_input(agent.id, SID, b"x") is False
        assert await operator.app.shell_resize(agent.id, SID, 80, 24) is False
        assert await operator.app.close_shell(agent.id, SID) is False
        self._open(operator, agent)
        assert await operator.app.close_shell(NodeID(b"\x01" * 20), SID) is False
        assert SID in operator.app._open_shells      # somebody else's stays open


class TestForgottenShells:
    def _full(self, agent, operator, idles):
        slaves = []
        for index, idle in enumerate(idles):
            _shell, slave = _hosted(agent, operator.id, idle=idle,
                                    sid=bytes([index]) * fleet.SID_LEN)
            slaves.append(slave)
        return slaves

    async def _ask(self, operator, agent):
        opened = []

        async def spawn_shell(src, rid, cols, rows):
            opened.append(rid)
        agent.app._spawn_shell = spawn_shell
        await enrol(operator, agent, caps=["shell"])
        await operator.app.open_shell(agent.id)
        await deliver(operator, agent)
        await deliver(agent, operator)
        return opened, [e.error for e in operator.drain_events()
                        if isinstance(e, Failure)]

    async def test_the_one_left_longest_gives_way(self, operator, agent):
        slaves = self._full(agent, operator, (400, 900, 10, 350))
        for shell in agent.app._shells.values():
            shell.last_active = time.monotonic()         # `top` is still drawing
        opened, failures = await self._ask(operator, agent)
        assert len(opened) == 1 and failures == []
        assert bytes([1]) * fleet.SID_LEN not in agent.app._shells
        assert len(agent.app._shells) == fleet.MAX_SHELLS - 1
        for slave in slaves:
            os.close(slave)

    async def test_shells_in_use_are_nobodys_to_take(self, operator, agent):
        slaves = self._full(agent, operator, (0, 0, 0, 0))
        opened, failures = await self._ask(operator, agent)
        assert opened == [] and "too many" in failures[0]
        for slave in slaves:
            os.close(slave)

    async def test_a_page_being_read_counts_as_somebody(self, operator, agent):
        """An empty input: typed nowhere, and enough."""
        shell, slave = _hosted(agent, operator.id, idle=1000)
        operator.app._open_shells[SID] = agent.id
        await operator.app.attend_shell(SID)
        (_target, payload), = operator.take_sent()
        assert payload == bytes([fleet.SHELL_INPUT]) + SID
        agent.app._dispatch(operator.id, payload)
        assert time.monotonic() - shell.attended < 5
        os.set_blocking(slave, False)
        with pytest.raises(BlockingIOError):
            os.read(slave, 10)
        # And an older version, which writes it: a pty takes nothing as nothing.
        assert os.write(shell.master_fd, b"") == 0
        os.close(slave)

    @pytest.mark.parametrize("printing", [True, False])
    async def test_nobody_for_hours_ends_it_however_much_it_prints(
            self, operator, agent, monkeypatch, printing):
        shell, slave = _hosted(agent, operator.id, idle=fleet.SHELL_UNATTENDED + 1)
        if not printing:
            shell.last_active = shell.attended
        real = asyncio.sleep
        monkeypatch.setattr(fleet.asyncio, "sleep", lambda _s: real(0))
        task = asyncio.create_task(agent.app._reap_loop())
        for _ in range(20):
            await real(0)
        task.cancel()
        assert SID not in agent.app._shells
        os.close(slave)


class TestTheLastWords:
    async def test_the_end_of_the_output_and_the_status_arrive(
            self, operator, agent, monkeypatch, tmp_path):
        """A program that prints and exits at once, over a link slower than it."""
        script = tmp_path / "sh"
        script.write_text("#!/bin/sh\n"
                          "i=0; while [ $i -lt 3000 ]; do echo line-$i; i=$((i+1)); done\n"
                          "echo THE-END; exec <&- >&- 2>&-; sleep 0.3; exit 7\n")
        script.chmod(0o755)
        monkeypatch.setenv("SHELL", str(script))
        await enrol(operator, agent, caps=["shell"])
        agent.take_sent()
        send = agent.client.send

        async def slow(target, payload):
            await asyncio.sleep(0.02)
            await send(target, payload)
        agent.client.send = slow
        await operator.app.open_shell(agent.id)
        await deliver(operator, agent)
        async with asyncio.timeout(20):
            while not any(p[0] == fleet.SHELL_CLOSE for _t, p in agent.client.sent):
                await asyncio.sleep(0.01)
        await deliver(agent, operator)
        events = operator.drain_events()
        assert isinstance(events[-1], ShellClosed) and events[-1].status == 7
        assert any(isinstance(e, ShellOpened) for e in events)
        output = b"".join(e.data for e in events if isinstance(e, ShellOutput))
        assert output.rstrip().endswith(b"THE-END") and b"line-0" in output
        assert agent.app._shells == {}

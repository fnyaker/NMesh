"""No test contacts a real machine: the guard in `conftest.py`, held to it.

Every refusal here is provoked on purpose, checked, then cleared: a test that
left one behind would fail at teardown, which is what the last class proves.
"""
import asyncio
import os
import re
import shutil
import socket
import subprocess
import sys

import pytest

from tests.conftest import RealMachineContact

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
STRANGER = ("192.0.2.1", 9)


@pytest.fixture
def refusals(contact_attempts):
    """What the guard refused, handed over so the test itself is not failed."""
    yield contact_attempts
    contact_attempts.clear()


class TestWhatIsRefused:
    def test_a_connection(self, refusals):
        with socket.socket() as sock, pytest.raises(RealMachineContact):
            sock.connect(STRANGER)
        assert len(refusals) == 1

    def test_a_datagram(self, refusals):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            with pytest.raises(RealMachineContact):
                sock.sendto(b"x", STRANGER)
            with pytest.raises(RealMachineContact):
                sock.sendmsg([b"x"], [], 0, STRANGER)
        assert len(refusals) == 2

    async def test_a_connection_through_the_event_loop(self, refusals):
        with pytest.raises(OSError):
            await asyncio.open_connection(*STRANGER)
        assert len(refusals) == 1

    def test_a_name_lookup(self, refusals):
        with pytest.raises(RealMachineContact):
            socket.getaddrinfo("node.example.org", 443)
        assert len(refusals) == 1

    @pytest.mark.parametrize("argv", [
        ["ssh", "-l", "bob", "192.0.2.5"],
        ["/usr/bin/scp", "a", "bob@192.0.2.5:"],
        ["sftp", "192.0.2.5"],
        ["ssh-keyscan", "-p", "22", "192.0.2.5"],
        ["sudo", "-n", "ssh", "192.0.2.5"],
        ["sh", "-c", "cd /tmp && ssh 192.0.2.5 true"],
    ], ids=["ssh", "scp", "sftp", "keyscan", "behind sudo", "inside sh -c"])
    def test_a_remote_shell(self, refusals, argv):
        with pytest.raises(RealMachineContact):
            subprocess.run(argv, capture_output=True, timeout=30)
        assert len(refusals) == 1
        assert "bob" not in refusals[0]        # no account in a failure report

    async def test_a_remote_shell_started_by_the_event_loop(self, refusals):
        with pytest.raises(RealMachineContact):
            await asyncio.create_subprocess_exec("ssh", "192.0.2.5")
        assert len(refusals) == 1


class TestWhatIsLeftAlone:
    @pytest.mark.skipif(shutil.which("ssh-keyscan") is None, reason="needs ssh-keyscan")
    def test_reading_this_machine_s_own_host_keys(self, contact_attempts):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            subprocess.run(["ssh-keyscan", "-T", "1", "-p", str(port), "127.0.0.1"],
                           capture_output=True, timeout=30)
        assert contact_attempts == []

    def test_this_machine(self, contact_attempts):
        with socket.create_server(("127.0.0.1", 0)) as server:
            socket.create_connection(server.getsockname(), timeout=5).close()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"x", ("127.0.0.1", 9))
        socket.getaddrinfo("localhost", 80)
        socket.getaddrinfo("192.0.2.1", 80)      # an address: nothing is asked
        assert contact_attempts == []

    def test_a_unix_socket(self, contact_attempts, tmp_path):
        with socket.socket(socket.AF_UNIX) as server, \
                socket.socket(socket.AF_UNIX) as client:
            server.bind(str(tmp_path / "s"))
            server.listen(1)
            client.connect(str(tmp_path / "s"))
        assert contact_attempts == []

    def test_an_ordinary_process(self, contact_attempts):
        done = subprocess.run(["sh", "-c", "echo not-ssh"], capture_output=True,
                              timeout=30)
        assert done.stdout == b"not-ssh\n"
        assert contact_attempts == []


class TestTheTestThatTriedFails:
    """The refusal alone is not enough: the code under test survives it."""

    def _run(self, tmp_path, body: str, **env) -> str:
        (tmp_path / "conftest.py").write_text("from tests.conftest import *\n")
        (tmp_path / "test_inner.py").write_text(body)
        (tmp_path / "pytest.ini").write_text("[pytest]\nasyncio_mode = auto\n")
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
             "-c", str(tmp_path / "pytest.ini"), str(tmp_path)],
            capture_output=True, text=True, timeout=100, cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": ROOT, **env})
        return done.stdout + done.stderr

    def test_even_when_the_error_was_swallowed(self, tmp_path):
        output = self._run(tmp_path, (
            "import socket, subprocess\n"
            "def test_connects():\n"
            "    try:\n"
            "        socket.create_connection(('192.0.2.1', 9), timeout=1)\n"
            "    except Exception:\n"
            "        pass\n"
            "def test_runs_ssh():\n"
            "    try:\n"
            "        subprocess.run(['ssh', '192.0.2.1'])\n"
            "    except Exception:\n"
            "        pass\n"
            "def test_does_neither():\n"
            "    pass\n"))
        # Each culprit is named, and the innocent test after them is not.
        assert set(re.findall(r"^ERROR \S+::(\w+)", output, re.M)) == \
            {"test_connects", "test_runs_ssh"}, output
        assert "tried to contact a real machine" in output

    @pytest.mark.parametrize("opted_in, refused", [
        ("1", {"test_unmarked"}), ("0", {"test_marked", "test_unmarked"})])
    def test_the_way_past_takes_a_mark_and_an_operator(self, tmp_path, opted_in,
                                                       refused):
        """A lookup the resolver answers without a network, so nothing leaves
        even where the guard is lifted."""
        body = ("import pytest, socket\n"
                "def lookup():\n"
                "    try:\n"
                "        socket.getaddrinfo('no-such-name.invalid', 1,\n"
                "                           flags=socket.AI_NUMERICHOST)\n"
                "    except OSError:\n"
                "        pass\n"
                "@pytest.mark.real_network\n"
                "def test_marked():\n"
                "    lookup()\n"
                "def test_unmarked():\n"
                "    lookup()\n")
        output = self._run(tmp_path, body, NMESH_NETWORK_TESTS=opted_in)
        assert set(re.findall(r"^ERROR \S+::(\w+)", output, re.M)) == refused, output

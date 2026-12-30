"""
The launcher: what may fail without taking the node down, and how it stops.

`scripts/nmesh_node.py` is run as a real process wherever the claim is about a
process (a signal, an exit code, a second instance, a re-exec), and imported
for the pieces that decide.
"""
import asyncio
import http.client
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import types

import pytest

from src import app_registry, boot_guard, console_auth, safe_file
from src.alerts import AlertBook
from src.apps import fleet_provision
from src.node import MeshNode
from src.webconsole import WebConsole
from tests import old_updater
from tests.conftest import make_manager
from tests.test_update_service import ADA, make

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "nmesh_node.py")
PASSWORD = "a-launch-password"

posix = pytest.mark.skipif(os.name != "posix", reason="signals and locks")


@pytest.fixture(scope="module")
def launcher():
    spec = importlib.util.spec_from_file_location("nmesh_node_launcher", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _free_port(kind=socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Running:
    """One launcher process, and what it printed."""

    def __init__(self, tmp_path, *args, conf="", env=None):
        self.data = tmp_path / "data"
        self.console_port = _free_port()
        config = tmp_path / "nmesh.conf"
        config.write_text("stun = false\nno_udp = true\n" + conf)
        environ = dict(os.environ, NMESH_BOOT_COUNTED="1", PYTHONUNBUFFERED="1",
                       **(env or {}))
        environ.pop("NMESH_SERVICE_MANAGED", None)
        if "console_port" not in conf:
            args = (*args, "--console-port", str(self.console_port))
        self.process = subprocess.Popen(
            [sys.executable, SCRIPT, "--config", str(config), "--data",
             str(self.data), "--listen", f"127.0.0.1:{_free_port()}", "--no-tls",
             *args], cwd=ROOT, env=environ, text=True,
            # A suite run in the background has SIGINT ignored, and hands it on.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.lines = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.append(line)

    @property
    def output(self) -> str:
        return "".join(self.lines)

    def wait_for(self, done, timeout=60):
        end = time.monotonic() + timeout
        while not done():
            assert time.monotonic() < end, self.output
            time.sleep(0.05)

    def up(self, starts=1):
        self.wait_for(lambda: self.output.count("=" * 60) >= 2 * starts
                      or self.process.poll() is not None)
        assert self.process.poll() is None, self.output
        return self

    def stop(self, number=signal.SIGTERM) -> int:
        self.process.send_signal(number)
        return self.process.wait(20)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(10)


def _console(node, method, path, body=None, token=None):
    """One request to a running node's console, as its page makes it."""
    connection = http.client.HTTPConnection("127.0.0.1", node.console_port,
                                            timeout=10)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        connection.request(method, path, json.dumps(body or {}), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _ask(node, operation, params, token):
    """One operation of the control plane: its result, or its refusal."""
    status, frame = _console(node, "POST", "/api/control", {
        "v": 1, "id": "t", "op": operation, "params": params}, token)
    return status, frame["result"] if frame["ok"] else frame


class TestWhatTheConsoleIsTold:
    def test_a_flag_is_a_setting_nobody_can_save(self, tmp_path):
        """Saved, it changed the file, and the next start read the flag again."""
        with Running(tmp_path, env={"NMESH_CONSOLE_PASSWORD": PASSWORD}) as node:
            node.up()
            _status, answer = _console(node, "POST", "/api/login",
                                       {"password": PASSWORD})
            token = answer["token"]
            _status, shown = _ask(node, "config.get", {}, token)
            assert shown["fixed_by_launch"] == ["console_port", "data", "listen",
                                                "no_tls"]
            assert shown["restart_needed"] == []
            port = next(row for row in shown["settings"]
                        if row["name"] == "console_port")
            assert (port["value"], port["editable"]) == (node.console_port, False)
            status, refused = _ask(node, "config.save", {
                "settings": {"console_port": _free_port()}}, token)
            assert status == 409 and "command line" in refused["error"]
            status, saved = _ask(node, "config.save", {
                "settings": {"no_chat": True},
                "revision": shown["revision"]}, token)
            assert status == 200, saved
            _status, state = _console(node, "GET", "/api/state", token=token)
            assert state["restart_needed"] == ["no_chat"]


# A launched program that says who it is and what it was given, then waits.
CHILD = ("import os,sys,time;"
         "open(sys.argv[1],'a').write(str(os.getpid())+' '+"
         "repr('NMESH_CONSOLE_PASSWORD' in os.environ)+chr(10));time.sleep(60)")


def _child(tmp_path):
    script, out = tmp_path / "child.py", tmp_path / "children"
    script.write_text(CHILD)
    return out, f"{sys.executable} {script} {out}"


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@posix
class TestStopping:
    @pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
    def test_a_signal_stops_everything_in_order_and_in_time(self, tmp_path, number):
        out, command = _child(tmp_path)
        with Running(tmp_path, "--launch", command,
                     env={"NMESH_CONSOLE_PASSWORD": PASSWORD}) as node:
            node.up()
            node.wait_for(lambda: out.exists() and out.read_text().endswith("\n"))
            pid, held_the_password = out.read_text().split()
            assert held_the_password == "False"
            asked = time.monotonic()
            assert node.stop(number) == 0, node.output
            assert time.monotonic() - asked < 10
            assert not _alive(int(pid))
            # The state directory is free again.
            safe_file.lock_instance(str(node.data)).release()

    def test_a_restart_never_doubles_a_launched_program(self, tmp_path):
        """No service manager: the process replaces itself. The program it had
        launched used to stay, beside the one the new image started. The
        password has to come back too — nothing outside would provide it."""
        out, command = _child(tmp_path)
        with Running(tmp_path, "--launch", command,
                     env={"NMESH_CONSOLE_PASSWORD": PASSWORD}) as node:
            node.up()
            pid = node.process.pid
            token = _login(node.console_port)
            _post(node.console_port, "/api/control", token, {
                "v": 1, "id": "1", "op": "node.restart", "params": {"confirm": True}})
            node.up(starts=2)
            node.wait_for(lambda: out.read_text().count("\n") == 2)
            first, second = [int(line.split()[0])
                             for line in out.read_text().splitlines()]
            assert not _alive(first) and _alive(second)
            assert node.process.pid == pid
            assert _login(node.console_port)
            assert "differ" not in node.output
            assert node.stop() == 0

    def test_a_stop_half_way_through_a_start(self, tmp_path):
        with Running(tmp_path) as node:
            node.wait_for(lambda: (node.data / "node.key").exists())
            assert node.stop() == 0, node.output


def _post(port, path, token, body):
    import http.client
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    connection.request("POST", path, json.dumps(body), headers)
    answer = connection.getresponse()
    return answer.status, json.loads(answer.read() or b"{}")


def _login(port):
    status, body = _post(port, "/api/login", None, {"password": PASSWORD})
    assert status == 200, body
    return body["token"]


@posix
class TestOneIdentityOnce:
    def test_a_second_node_leaves_and_help_still_answers(self, tmp_path, launcher):
        data = tmp_path / "data"
        data.mkdir()
        lock = safe_file.lock_instance(str(data))
        try:
            with Running(tmp_path) as second:
                assert second.process.wait(60) == launcher.EXIT_ALREADY_RUNNING
                second.wait_for(lambda: "already running" in second.output, 5)
            assert not (data / "node.key").exists()     # before any identity
            # How the updater of 0.4.x checks a new version: beside the live node.
            shown = subprocess.run([sys.executable, SCRIPT, "--data", str(data),
                                    "--help"], capture_output=True, timeout=60)
            assert shown.returncode == 0
        finally:
            lock.release()

    def test_a_refused_start_is_not_held_against_the_tree(
            self, tmp_path, launcher, monkeypatch):
        told = []
        monkeypatch.setattr(launcher, "_clean_stop", lambda: told.append(True))
        lock = launcher._claim_identity(str(tmp_path))
        with pytest.raises(SystemExit) as left:
            launcher._claim_identity(str(tmp_path))
        assert left.value.code == launcher.EXIT_ALREADY_RUNNING and told == [True]
        lock.release()

    def test_an_ephemeral_identity_holds_nothing(self, launcher):
        assert launcher._claim_identity(None) is None


@posix
class TestNothingHereStopsTheMesh:
    def test_every_busy_port_and_a_damaged_credential_at_once(self, tmp_path):
        """Each of these used to end the process, mesh included."""
        data = tmp_path / "data"
        data.mkdir()
        (data / "console.cred").write_text("")
        (data / "console.sessions").write_text(json.dumps(
            [{"h": "a" * 64, "until": time.time() + 600, "made": "yesterday"}]))
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
            tcp.bind(("127.0.0.1", 0)); tcp.listen()
            udp.bind(("127.0.0.1", 0))
            busy, busy_udp = tcp.getsockname()[1], udp.getsockname()[1]
            conf = (f"console_port = {busy}\nno_udp = false\nudp = {busy_udp}\n"
                    f"connector_port = {busy}\nlaunch = /nonexistent/program\n")
            with Running(tmp_path, conf=conf) as node:
                node.up()
                said = node.output
                assert f"cannot open 127.0.0.1:{busy}" in said
                assert f"NOT LISTENING : udp://0.0.0.0:{busy_udp}" in said
                assert f"data connector cannot open port {busy}" in said
                assert "Could not launch /nonexistent/program" in said
                assert "nmesh_password.py" in said and "locked" in said
                # Answering elsewhere, and to nobody.
                port = int(said.split("it answers at http://127.0.0.1:")[1]
                           .split("/")[0])
                assert port != busy
                for attempt in ("", PASSWORD):
                    status, _ = _post(port, "/api/login", None, {"password": attempt})
                    assert status != 200
                assert (data / "console.cred").read_text() == ""   # not replaced
                assert node.stop() == 0, node.output


class _Node:
    def __init__(self):
        self.alerts = AlertBook()

    def log(self, *_args, **_kwargs):
        pass


class _Console:
    """Binds where it is allowed to."""

    def __init__(self, *allowed):
        self.allowed, self.bound, self.tried = set(allowed), None, []

    def bind(self, host, port):
        self.tried.append((host, port))
        if (host, port) not in self.allowed:
            raise OSError(98, "Address already in use")
        self.bound = (host, port)

    @property
    def url(self):
        return "http://%s:%s/" % self.bound


class TestConsoleKeeper:
    def keeper(self, launcher, wanted, console, held=None, tmp_path=None):
        memory = launcher.LaunchMemory(str(tmp_path) if tmp_path else None)
        if held:
            memory.put("console", held)
        return launcher.ConsoleKeeper(_Node(), lambda: console, wanted, memory)

    async def test_it_falls_back_to_what_held_and_returns(self, launcher, tmp_path):
        wanted, held = ("192.0.2.5", 8787), ("192.0.2.4", 8080)
        console = _Console(held, ("127.0.0.1", 8787))
        keeper = self.keeper(launcher, wanted, console,
                             {"host": held[0], "port": held[1]}, tmp_path)
        assert await keeper.open() is False
        assert console.bound == held
        assert await keeper.open() is False           # one notice, not one a try
        (row,) = keeper.node.alerts.alerts()
        assert row["level"] == "error" and row["count"] == 1
        assert "192.0.2.5:8787" in row["summary"]
        # A fallback is not what held: the next start still aims at `wanted`.
        assert launcher.LaunchMemory(str(tmp_path)).get("console")["port"] == 8080

        console.allowed.add(wanted)
        assert await keeper.open() is True
        assert console.bound == wanted and keeper.node.alerts.alerts() == []
        assert launcher.LaunchMemory(str(tmp_path)).get("console") == {
            "host": "192.0.2.5", "port": 8787}

    @pytest.mark.parametrize("configured, held, reach", [
        ("127.0.0.1", "0.0.0.0", 0), ("127.0.0.1", "192.0.2.4", 0),
        ("192.0.2.5", "0.0.0.0", 0), ("0.0.0.0", "192.0.2.4", 1),
        ("0.0.0.0", "0.0.0.0", 2)])
    def test_it_never_answers_wider_than_configured(
            self, launcher, configured, held, reach):
        keeper = self.keeper(launcher, (configured, 8787), _Console(),
                             {"host": held, "port": 8080})
        found = keeper.fallbacks()
        assert max(launcher._reach(host) for host, _port in found) == reach
        assert found[-1] == ("127.0.0.1", 0)
        assert (configured, 8787) not in found      # that one just failed

    @pytest.mark.parametrize("held", [
        {"host": 5, "port": 80}, {"host": "192.0.2.4", "port": "80"},
        {"host": "192.0.2.4", "port": True}, {"host": "192.0.2.4", "port": 99999}])
    def test_a_doctored_memory_names_no_address(self, launcher, held):
        keeper = self.keeper(launcher, ("0.0.0.0", 8787), _Console(), held)
        assert keeper.fallbacks() == [("127.0.0.1", 8787), ("127.0.0.1", 0)]

    async def test_a_console_that_cannot_be_built_is_tried_again(self, launcher):
        console, broken = _Console(("127.0.0.1", 8787)), [True]

        def build():
            if broken:
                raise PermissionError(13, "Permission denied")
            return console
        keeper = launcher.ConsoleKeeper(_Node(), build, ("127.0.0.1", 8787),
                                        launcher.LaunchMemory(None))
        assert await keeper.open() is False
        assert keeper.node.alerts.alerts()[0]["detail"].startswith("Permission denied")
        broken.clear()
        assert await keeper.open() is True

    async def test_retries_are_further_and_further_apart(self, launcher, monkeypatch):
        slept = []

        async def sleep(delay):
            slept.append(delay)
        monkeypatch.setattr(launcher.asyncio, "sleep", sleep)
        answers = iter([False] * 9)

        async def attempt():
            if next(answers, True):
                return True
            raise OSError("still busy")
        await launcher._keep_trying(attempt)
        assert slept[:3] == [5, 10, 20] and max(slept) == launcher.RETRY_MAX
        assert len(slept) == 10


@pytest.mark.parametrize("content", [
    b"", b"{", b"[]", b'{"console": 3}', b"[" * 9000, b"x" * 20000])
def test_a_damaged_memory_is_an_empty_one(launcher, tmp_path, content):
    (tmp_path / "launch.state").write_bytes(content)
    assert launcher.LaunchMemory(str(tmp_path)).get("console") == {}


class TestAppSwitches:
    def start(self, launcher, tmp_path, *, fleet=False, no_chat=False):
        class Args:
            pass
        args = Args()
        args.fleet, args.no_chat = fleet, no_chat
        registry = app_registry.AppRegistry(str(tmp_path))
        launcher._apply_app_switches(registry, args,
                                     launcher.LaunchMemory(str(tmp_path)))
        return registry

    def test_switching_back_switches_back(self, launcher, tmp_path):
        on = self.start(launcher, tmp_path, fleet=True, no_chat=True)
        assert on.is_enabled("fleet") and not on.is_enabled("chat")
        off = self.start(launcher, tmp_path)
        assert not off.is_enabled("fleet") and off.is_enabled("chat")

    def test_a_choice_on_the_apps_page_outlives_a_restart(self, launcher, tmp_path):
        page = self.start(launcher, tmp_path, fleet=True, no_chat=True)
        page.set_enabled("fleet", False)
        page.set_enabled("chat", True)
        after = self.start(launcher, tmp_path, fleet=True, no_chat=True)
        assert not after.is_enabled("fleet") and after.is_enabled("chat")

    def test_a_first_start_never_switches_off_what_was_chosen(
            self, launcher, tmp_path):
        """Coming from a version that remembered nothing, `fleet = false` is
        also what a file says that never mentioned it."""
        app_registry.AppRegistry(str(tmp_path)).set_enabled("fleet", True)
        assert self.start(launcher, tmp_path).is_enabled("fleet")


class TestWhatAnOlderInstallLeaves:
    def test_a_flag_that_is_gone_is_said_and_the_node_starts(self, tmp_path):
        """A service file outlives the version it was written for."""
        with Running(tmp_path, "--dynamic-address", "--lan-discovery",
                     "--entry-points", "192.0.2.1:9000 nonsense",
                     conf="lan_discovery = true\n") as node:
            node.up()
            assert "dynamic_address is no longer used" in node.output
            assert node.output.count("lan_discovery is no longer used") == 2
            assert "entry_points — expected host:port — ignored" in node.output

    def test_a_flag_nobody_ever_had_still_stops_it(self, launcher):
        assert launcher._without_removed(["--fleet", "--lan-discoveries"]) == (
            ["--fleet", "--lan-discoveries"], [])

    def test_an_old_pre_authorisation_is_refused_out_loud(self, tmp_path):
        data = tmp_path / "data"
        data.mkdir()
        left = data / fleet_provision.PREAUTH_FILENAME
        left.write_text(json.dumps({"v": 1, "join_uris": [], "join_code": "c"}))
        with Running(tmp_path) as node:
            node.up()
            assert "installed by an older version" in node.output
            assert not left.exists()


async def test_the_launch_password_leaves_the_environment(launcher, monkeypatch):
    """Read, then gone: whatever the node starts inherits what is left — a
    fleet shell as much as a launched program."""
    monkeypatch.setenv("NMESH_CONSOLE_PASSWORD", PASSWORD)
    monkeypatch.setattr(sys, "argv", ["nmesh_node.py", "--help"])
    with pytest.raises(SystemExit):
        await launcher.main()
    assert "NMESH_CONSOLE_PASSWORD" not in os.environ


class TestNoStun:
    async def test_nothing_is_sent_to_a_stun_server(self, launcher, monkeypatch):
        from src import stun
        asked = []

        async def discover(*_args, **_kwargs):
            asked.append("probe")
        monkeypatch.setattr(stun, "discover_public_addr", discover)
        node = MeshNode(transport_manager=make_manager())

        class Udp:
            def send_raw(self, _data, place):
                if place[0] == "192.0.2.1":
                    asked.append("meeting")
                return True
        node._udp_server = Udp()

        async def resolve(*_args, **_kwargs):
            return [(0, 0, 0, "", ("192.0.2.1", 3478))]
        monkeypatch.setattr("src.mesh.traversal.bounded_getaddrinfo", resolve)
        monkeypatch.setattr("src.mesh.traversal._STUN_SECONDS", 0.05)
        await node.discover_public_udp_addr()
        await node._outside()
        assert asked == ["probe", "meeting"]        # what it does by default
        del asked[:]
        launcher._forbid_stun(node)
        await node.discover_public_udp_addr()
        await node._outside()
        assert asked == []


class TestUdpRetry:
    async def test_a_busy_port_leaves_nothing_in_the_way_of_the_next_try(
            self, launcher):
        node = MeshNode(transport_manager=make_manager())
        with socket.socket(type=socket.SOCK_DGRAM) as busy:
            busy.bind(("127.0.0.1", 0))
            port = busy.getsockname()[1]
            await launcher._start_udp(node, port)
            assert node.udp_port() is None and node.listen_failures()
        await launcher._start_udp(node, port)
        assert node.udp_port() == port
        await node.stop()


class TestShutdown:
    async def test_only_a_stop_somebody_asked_for_is_a_clean_one(self, launcher,
                                                                 monkeypatch):
        """A version that dies on an exception passes through here too. Taken
        for a stop on purpose, it was started again for ever and never undone."""
        told = []
        monkeypatch.setattr(launcher, "_clean_stop", lambda: told.append(True))
        await launcher.Shutdown().run()
        assert told == []
        asked = launcher.Shutdown()
        monkeypatch.setattr(asked, "arm", lambda: None)
        asked.started = True
        asked._on_signal(signal.SIGTERM, None)
        await asked.run()
        assert told == [True]
        await launcher.Shutdown().for_restart()
        assert told == [True, True]

    async def test_order_bounds_and_the_boot_guard(self, launcher, monkeypatch):
        """Every step runs even when the one before it hangs — swallowing its
        cancellation included — and the whole stays inside its bound."""
        did = []

        class Part:
            def __init__(self, name, hang=False):
                self.name, self.hang = name, hang

            async def _go(self, **_kwargs):
                did.append(self.name)
                until = time.monotonic() + (5 if self.hang else 0)
                while time.monotonic() < until:
                    try:
                        await asyncio.sleep(0.2)
                    except asyncio.CancelledError:
                        pass
            stop = stop_all = _go

            def kill_now(self):
                did.append("killed")

            async def _stop_state_writer(self):
                did.append("flushed")

        class Console:
            def stop(self):
                did.append("console")

        class Guard:
            @staticmethod
            def clean_stop(root):
                did.append("clean")
                assert root == launcher.ROOT
                raise RuntimeError("never the reason a node did not stop")
        monkeypatch.setattr(launcher, "_boot_guard", lambda: Guard)
        stop = launcher.Shutdown("secret-from-launch")
        for name in ("CONSOLE", "APPS", "PROGRAMS", "CONNECTOR", "FLUSH"):
            monkeypatch.setattr(stop, name, 0.1)
        monkeypatch.setattr(stop, "TOTAL", 1.0)
        stop.console, stop.host = Console(), Part("apps", hang=True)
        stop.launcher, stop.connector = Part("programs"), Part("connector")
        stop.node = Part("node", hang=True)
        monkeypatch.delenv("NMESH_CONSOLE_PASSWORD", raising=False)
        before = time.monotonic()
        both = await asyncio.gather(stop.for_restart(), stop.run())
        assert time.monotonic() - before < 3
        assert did == ["console", "apps", "programs", "killed", "connector",
                       "node", "flushed", "clean"]
        assert both[0] is True
        assert os.environ.pop("NMESH_CONSOLE_PASSWORD") == "secret-from-launch"
        stop.signal = signal.SIGTERM
        assert await stop.for_restart() is False      # asked to end: it ends
        assert "NMESH_CONSOLE_PASSWORD" not in os.environ

    async def test_a_version_of_an_installation_speaks_for_itself(self, launcher,
                                                                 monkeypatch):
        said = []

        class Versions:
            def note_stopped(self):
                said.append("stopped")
        monkeypatch.setattr(launcher, "_VERSIONS", Versions())
        monkeypatch.setattr(launcher, "_boot_guard", None)      # the old layout's
        launcher._clean_stop()
        assert said == ["stopped"]
        monkeypatch.setattr(launcher, "ROOT", "/app/versions/1.2.3-0123456789ab")
        launcher._count_this_start()

    async def test_a_second_signal_does_not_wait(self, launcher, monkeypatch):
        class Left(BaseException):
            pass

        def leave(code):
            raise Left(code)
        stop = launcher.Shutdown()
        monkeypatch.setattr(stop, "arm", lambda: None)
        monkeypatch.setattr(launcher.os, "_exit", leave)
        stop.started = True
        stop._on_signal(15, None)
        await asyncio.wait_for(stop.requested.wait(), 5)
        with pytest.raises(Left) as left:
            stop._on_signal(15, None)
        assert left.value.args == (143,)

    async def test_an_interrupted_adoption_is_tried_again(self, launcher, tmp_path,
                                                          monkeypatch):
        """Told to stop while joining: the pre-authorisation stays, or a
        machine nobody sits at is never adopted."""
        path = tmp_path / "preauth"
        path.write_text("{}")

        async def joining(*_args):
            await asyncio.sleep(3600)
        monkeypatch.setattr(launcher, "_join_mesh", joining)
        task = asyncio.ensure_future(
            launcher._adopt_operator(None, None, {}, str(path)))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert path.exists()


class TestATrialOfTheLayoutBefore:
    """A node that comes from 0.4.x, on the guard its own updater left."""

    async def _settle(self, launcher, tmp_path, monkeypatch, *, needs_link=None,
                      linked_after=None):
        module = launcher._boot_guard()
        for name, value in (("HEALTHY_AFTER", 0.02), ("LINK_AGAIN", 0.02),
                            ("LINK_WITHIN", 0.3)):
            monkeypatch.setattr(module, name, value)
        monkeypatch.setattr(launcher, "ROOT", str(tmp_path))
        if needs_link is not None:
            old_updater.start_trial(str(tmp_path), "2.0.0", "1.0.0",
                                    needs_link=needs_link)
            boot_guard.begin(str(tmp_path))
        node = types.SimpleNamespace(on=False)
        node.linked = lambda: node.on
        did = []
        launcher._settle_the_trial(node, lambda *said: did.append(said),
                                   lambda: did.append("restart"))
        if linked_after is not None:
            await asyncio.sleep(linked_after)
            assert did == []
            node.on = True
        for _ in range(100):
            if did:
                break
            await asyncio.sleep(0.02)
        return did, boot_guard.trial(str(tmp_path))

    @pytest.mark.parametrize("needs_link, linked_after", [(False, None), (True, 0.1)])
    async def test_up_and_linked_if_it_was_is_proved(
            self, launcher, tmp_path, monkeypatch, needs_link, linked_after):
        assert await self._settle(
            launcher, tmp_path, monkeypatch, needs_link=needs_link,
            linked_after=linked_after) == (
                [("info", "this version has proved itself", "")], None)

    async def test_no_link_at_all_goes_back(self, launcher, tmp_path, monkeypatch):
        did, trial = await self._settle(launcher, tmp_path, monkeypatch, needs_link=True)
        assert did == ["restart"] and trial["boots"] > boot_guard.MAX_TRIAL_BOOTS
        assert "mesh" in trial["reason"]

    @pytest.mark.parametrize("restored, summary, detail", [
        (True, "the update to 2.0.0 was rolled back", "why"),
        (False, "the update to 2.0.0 is failing and could not be undone",
         "why: nothing there")])
    async def test_what_the_guard_did_is_said_once(
            self, launcher, tmp_path, monkeypatch, restored, summary, detail):
        boot_guard._note(str(tmp_path), {"version": "2.0.0", "previous": "1.0.0",
                                         "boots": 4}, "why", restored=restored,
                         detail="" if restored else "nothing there")
        did, _trial = await self._settle(launcher, tmp_path, monkeypatch)
        assert did == [("error", summary, detail)]
        assert boot_guard.take_note(str(tmp_path)) is None

    def test_an_error_is_on_the_board(self, launcher, capsys):
        node = types.SimpleNamespace(alerts=AlertBook(), log=lambda *_a, **_k: None)
        tell = launcher._teller(node)
        tell("info", "ready", "")
        assert node.alerts.alerts() == []
        tell("error", "rolled back", "why")
        assert [row["summary"] for row in node.alerts.alerts()] == ["rolled back"]
        assert "rolled back — why" in capsys.readouterr().out


class TestReleasesOverTheMesh:
    async def test_the_mesh_is_asked_first_and_the_node_knows_the_keys(self, launcher,
                                                                      tmp_path):
        node = MeshNode(transport_manager=make_manager())
        try:
            service = launcher._update_service(
                node, types.SimpleNamespace(data=str(tmp_path)),
                str(tmp_path / "nmesh.conf"), lambda: True)
            assert service.sources[0] is node.releases
            assert [source.name for source in service.sources] == ["mesh", "github"]
            assert node.update_keys == service.known_keys
        finally:
            await node.stop()

    async def test_the_version_that_runs_is_served(self, launcher, tmp_path, monkeypatch):
        node, said = MeshNode(transport_manager=make_manager()), []
        monkeypatch.setattr(node, "log", lambda text, **_kwargs: said.append(text))
        envelope, artifact = make(tmp_path, "9.0.0", ADA)
        paths = [tmp_path / "envelope.json", tmp_path / "artifact.nmpkg"]
        paths[0].write_bytes(envelope)
        paths[1].write_bytes(artifact)
        bad = []

        async def share():
            if bad:
                raise OSError("gone")
        updates = types.SimpleNamespace(share=share)
        try:
            service = launcher._update_service(
                node, types.SimpleNamespace(data=str(tmp_path)), None, lambda: True)
            await launcher._share_versions(node, updates)
            assert await node.releases.latest() == [] and said == []
            await service._serve(envelope, str(paths[1]), False)
            assert await node.releases.latest() == [envelope]
            assert node.running_version[1] == b""           # published, not what runs
            await service._serve(envelope, str(paths[1]), True)
            assert node.running_version[1].hex() == package.parse(
                envelope, package.oqs_verify).id
            service._let_go(package.parse(envelope, package.oqs_verify).id)
            assert await node.releases.latest() == []
            bad.append(1)
            await launcher._share_versions(node, updates)     # no reason to stop
            assert len(said) == 1 and "not shared" in said[0]
        finally:
            await node.stop()


class TestConsoleFiles:
    def console(self, directory, **kwargs):
        node = MeshNode(transport_manager=make_manager())
        kwargs.setdefault("use_tls", False)
        return WebConsole(node, host="127.0.0.1", port=0,
                          state_dir=str(directory), **kwargs)

    @pytest.mark.parametrize("content", ["", "scrypt$", "scrypt$$",
                                         "scrypt$" + "ab" * 16 + "$" + "cd" * 9])
    async def test_a_damaged_credential_locks(self, tmp_path, content):
        path = tmp_path / "console.cred"
        path.write_text(content)
        console = self.console(tmp_path, password=PASSWORD)
        assert console.locked and console.generated_password is None
        assert not console._check_password(PASSWORD)
        assert not console._check_password("")
        assert path.read_text() == content
        (problem,) = console.problems
        assert "--reset-password" in problem[2]
        console_auth.write(str(path), "a-reset-password")
        assert self.console(tmp_path)._check_password("a-reset-password")

    async def test_a_damaged_certificate_is_replaced_and_kept(self, tmp_path):
        first = self.console(tmp_path, use_tls=True)
        (tmp_path / "console_key.pem").write_text("")
        second = self.console(tmp_path, use_tls=True)
        assert second.cert_fingerprint != first.cert_fingerprint
        assert second.problems[0][0] == "console.certificate"
        kept = [name for name in os.listdir(tmp_path) if ".damaged-" in name]
        assert len(kept) == 2
        assert self.console(tmp_path, use_tls=True).problems == []

    async def test_a_move_keeps_the_console_and_a_refused_one_keeps_the_address(
            self, tmp_path):
        console = self.console(tmp_path, password=PASSWORD)
        console.start(asyncio.get_running_loop())
        try:
            token = await asyncio.to_thread(_login, console.port)
            first = console.bound
            with socket.socket() as busy:
                busy.bind(("127.0.0.1", 0)); busy.listen()
                with pytest.raises(OSError):
                    await asyncio.to_thread(console.bind, *busy.getsockname())
            assert console.bound == first
            await asyncio.to_thread(console.bind, "127.0.0.1", 0)
            assert console.bound != first
            status, _ = await asyncio.to_thread(
                _post, console.port, "/api/control", token,
                {"v": 1, "id": "1", "op": "config.get", "params": {}})
            assert status == 200                      # the same session
            with pytest.raises(OSError):
                socket.create_connection(first, 2)
        finally:
            await asyncio.to_thread(console.stop)
        with pytest.raises(OSError):
            console.bind("127.0.0.1", 0)              # stopped is stopped
        assert console.bound is None


class TestRestartWorker:
    class Left(BaseException):
        pass

    def worker(self, monkeypatch, tmp_path, stop, loop):
        from src import updater, webconsole
        did = []

        def leave(code):
            raise self.Left(code)
        monkeypatch.setattr(webconsole.os, "_exit", leave)
        monkeypatch.setattr(updater, "reexec", lambda: did.append("reexec"))
        node = MeshNode(transport_manager=make_manager())
        console = WebConsole(node, port=0, use_tls=False, state_dir=str(tmp_path))
        console._RESTART_DELAY = 0
        console._loop = loop
        console.set_shutdown(stop, lambda: did.append("abandon"))

        def run():
            try:
                console._restart_worker(updater.RESTART_REEXEC)
            except self.Left:
                did.append("exit")
        return did, run

    @pytest.mark.parametrize("answer, expected", [
        (True, ["stopped", "reexec", "exit"]), (False, ["stopped"]),
        (OSError(), ["stopped", "abandon", "reexec", "exit"])])
    async def test_it_stops_everything_first(self, monkeypatch, tmp_path,
                                             answer, expected):
        async def stop():
            did.append("stopped")
            if isinstance(answer, Exception):
                raise answer
            return answer
        did, run = self.worker(monkeypatch, tmp_path, stop,
                               asyncio.get_running_loop())
        await asyncio.to_thread(run)
        assert did == expected


def test_a_damaged_identity_is_said_and_never_replaced(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "node.key").write_bytes(b"not a key")
    done = subprocess.run(
        [sys.executable, SCRIPT, "--data", str(data), "--no-udp",
         "--listen", f"127.0.0.1:{_free_port()}"],
        capture_output=True, text=True, timeout=60, cwd=tmp_path,
        env=dict(os.environ, NMESH_BOOT_COUNTED="1",
                 NMESH_CONFIG=str(tmp_path / "nmesh.conf")))
    assert done.returncode == 1
    assert "cannot use its identity" in done.stderr
    assert "Traceback" not in done.stderr
    assert (data / "node.key").read_bytes() == b"not a key"

"""A refusal that a page can act on: the word beside the sentence, all the way
from the machine that refused to the browser, and nothing else let through."""
import asyncio
import json
import time

import pytest

from src import control
from src.apps import (fleet, fleet_docker, fleet_provision, fleet_report,
                      fleet_ssh, fleet_stacks)
from src.apps.fleet import Failure
from src.apps.fleet_web import FleetBridge
from tests.test_console_fleet import _get, _login, _make, _post
from tests.test_control_plane import _with_fleet
from tests.test_control_plane import _login as _plane_login
from tests.test_control_plane import _make_console
from tests.test_fleet import agent, deliver, enrol, operator  # noqa: F401

NODE = "ee" * 20
KEY = {"type": "ssh-ed25519", "line": "192.0.2.5 ssh-ed25519 AAAA",
       "fingerprint": "SHA256:abc"}


async def _refused(operator, agent, exc) -> Failure:
    """What the operator hears of one docker operation that raised ``exc``."""
    async def handler(self, src, rid, document):
        raise exc

    original = fleet._DOCKER_OPS["volumes"]
    fleet._DOCKER_OPS["volumes"] = handler
    try:
        await operator.app.request_docker(agent.id, "volumes")
        await deliver(operator, agent)
        await deliver(agent, operator)
    finally:
        fleet._DOCKER_OPS["volumes"] = original
    [failure] = [e for e in operator.drain_events() if isinstance(e, Failure)]
    return failure


class TestTheWordTravels:
    async def test_from_the_machine_that_refused_to_the_event(self, operator, agent):
        await enrol(operator, agent, caps=["docker"])

        failure = await _refused(operator, agent, fleet_docker.DockerError(
            "there is already one", "stack_exists"))
        assert (failure.error, failure.code) == ("there is already one", "stack_exists")

    async def test_an_older_machine_gives_none(self, operator, agent):
        rid = operator.app._new_rid(agent.id, "docker", op="volumes")
        operator.app._on_error(agent.id, {"rid": rid, "error": "no"})
        [failure] = operator.drain_events()
        assert (failure.error, failure.code) == ("no", "")

    @pytest.mark.parametrize("said", [
        7, None, ["stack_exists"], {"a": 1}, "<img>", "x" * 49, "", "A", "a b",
        "a\n", "no_answer"])
    async def test_only_a_word_is_a_word(self, operator, agent, said):
        """And the one word that says a machine was silent is ours to say."""
        rid = operator.app._new_rid(agent.id, "docker", op="volumes")
        operator.app._on_error(agent.id, {"rid": rid, "error": "no", "code": said})
        [failure] = operator.drain_events()
        assert failure.code == ""

    async def test_a_file_already_there_has_one(self, operator, agent, tmp_path):
        (tmp_path / "a").write_bytes(b"old")
        await enrol(operator, agent, caps=["shell"])
        ask = asyncio.create_task(operator.app.write_file(
            agent.id, str(tmp_path), "a", "u1", 0, b"new", True))
        for _ in range(100):
            await deliver(operator, agent)
            await deliver(agent, operator)
            if ask.done():
                break
            await asyncio.sleep(0.01)
        with pytest.raises(fleet.FileTransferError) as refused:
            await ask
        assert refused.value.code == "file_exists"
        assert (tmp_path / "a").read_bytes() == b"old"

    async def test_an_installation_that_cannot_start_says_which_way(
            self, operator, agent, monkeypatch, tmp_path):
        await enrol(operator, agent, caps=["provision"])
        agent.app._repo_root = str(tmp_path)
        monkeypatch.setattr(fleet_ssh, "ssh_available", lambda: False)
        await operator.app.request_provision(
            agent.id, targets=[{"ip": "192.0.2.5"}], username="root")
        await deliver(operator, agent)
        await deliver(agent, operator)
        [failure] = [e for e in operator.drain_events() if isinstance(e, Failure)]
        assert failure.code == "ssh_client_missing"


class TestReplacingAStackIsSaid:
    @pytest.mark.parametrize("sent,replace", [
        ({}, False), ({"replace": True}, True), ({"replace": "yes"}, False),
        ({"replace": 1}, False), ({"replace": False}, False)])
    async def test_only_true_replaces(self, operator, monkeypatch, sent, replace):
        asked = []

        async def deploy(name, compose, *, root="", replace=False, say=None):
            asked.append(replace)
            return {}

        monkeypatch.setattr(fleet_stacks, "deploy", deploy)
        await operator.app._docker_deploy_stack(
            None, "r", {"stack": "web", "compose": "services: {}", **sent})
        assert asked == [replace]


class TestPorts:
    @staticmethod
    def _bindings(*ports):
        return fleet_docker.container_spec(
            {"image": "img", "ports": list(ports)})["HostConfig"]["PortBindings"]

    def test_one_container_port_may_open_several(self):
        assert self._bindings(
            {"host": 80, "container": 80}, {"host": 8080, "container": "80"},
            {"host": 53, "container": 80, "proto": "udp"},
            {"host": 80, "container": 80}) == {
                "80/tcp": [{"HostPort": "80"}, {"HostPort": "8080"}],
                "80/udp": [{"HostPort": "53"}]}

    def test_an_address_is_kept(self):
        assert self._bindings({"host": 80, "container": 80, "address": "::1"}) == {
            "80/tcp": [{"HostPort": "80", "HostIp": "::1"}]}

    @pytest.mark.parametrize("port", [
        "80:80", None, {}, {"host": 80}, {"host": 80, "container": 0},
        {"host": 70000, "container": 80}, {"host": True, "container": 80},
        {"host": "8_0", "container": 80}, {"host": -1, "container": 80},
        {"host": 80, "container": 80, "proto": "sctp"},
        # Dropped, this one opened the port to everybody.
        {"host": 80, "container": 80, "address": "127.0.0.l"},
        {"host": 80, "container": 80, "address": 5}])
    def test_one_that_cannot_be_kept_refuses_the_container(self, port):
        with pytest.raises(fleet_docker.DockerError) as refused:
            self._bindings({"host": 22, "container": 22}, port)
        assert refused.value.code == "bad_port" and str(refused.value)

    def test_too_many_or_unreadable_is_said(self):
        for ports in ([{"host": n, "container": n} for n in range(1, 40)], "80:80"):
            with pytest.raises(fleet_docker.DockerError):
                fleet_docker.container_spec({"image": "img", "ports": ports})


class TestWhatIsLetThrough:
    def test_whose_container_it_is_and_what_was_left(self):
        for op in ("containers", "stacks"):
            rows = fleet_report.clean_docker(op, {"items": [
                {"own": True}, {"own": "yes"}, {}]})["items"]
            assert [row["own"] for row in rows] == [True, False, False]
        assert fleet_report.clean_docker(
            "recreate", {"info": {"leftover": "web_old"}})["info"]["leftover"] == "web_old"
        assert fleet_report.clean_docker(
            "recreate", {"info": {"leftover": ["<b>"]}})["info"]["leftover"] == ""

    async def test_an_installation_answer_is_typed(self, operator, agent):
        rid = operator.app._new_rid(agent.id, "provision")
        operator.app._on_provision_result(agent.id, {"rid": rid, "results": [
            7, {"host": ["x"], "ok": "yes", "code": "<b>", "keys": "x", "output": 3,
                "evil": 1},
            {"host": "192.0.2.5", "ok": False, "code": "host_key_unconfirmed",
             "error": "e", "keys": [KEY, 5], "output": ["a", 1] * 80}]})
        [event] = operator.drain_events()
        first, second = event.detail["results"]
        assert first["host"] == "" and first["ok"] is False and first["code"] == ""
        assert first["keys"] == [] and first["output"] == [] and "evil" not in first
        assert second["code"] == "host_key_unconfirmed" and second["keys"] == [KEY]
        assert len(second["output"]) == 30

    async def test_the_page_is_given_each_machines_word_and_keys(self, operator, agent):
        """In either order: an answer may beat the job it belongs to."""
        bridge = FleetBridge(operator.app)
        entry = {"host": "192.0.2.5", "ok": False, "code": "host_key_changed",
                 "error": "changed", "keys": [KEY], "output": ["ssh: no"]}
        for early in (False, True):
            rid = operator.app._new_rid(agent.id, "provision")
            if not early:
                bridge._job(rid, "provision", agent.id.raw.hex())
            operator.app._on_provision_result(agent.id, {"rid": rid,
                                                         "results": [entry]})
            for event in operator.drain_events():
                bridge._on_event(event)
            if early:
                bridge._job(rid, "provision", agent.id.raw.hex())
            [job] = [j for j in bridge.snapshot()["jobs"] if j["rid"] == rid]
            assert job["state"] == "failed"
            assert job["results"] == [{
                "host": "192.0.2.5", "label": "", "ok": False, "status": "",
                "error": "changed", "code": "host_key_changed", "why": "",
                "keys": [KEY]}]
        assert "ssh: no" in json.dumps(bridge.snapshot()["log"])


async def _asked(path, body, replace):
    """One POST to a console whose bridge has ``replace`` in place of its own."""
    node, console, host, _built = await _make(enabled=True)
    try:
        _status, token = await _login(console)
        bridge = host.bridge("fleet")
        for name, stand_in in replace.items():
            setattr(bridge, name, stand_in)
        status, _, _, data = await _post(console, path, token, body)
        return status, data
    finally:
        console.stop()
        await host.stop_all()
        await node.stop()


def _raising(exc):
    def stand_in(*_args, **_kwargs):
        raise exc
    return stand_in


class TestTheRoutes:
    @pytest.mark.parametrize("action,method,exc,status,code", [
        ("docker", "docker", fleet_docker.DockerError("taken", "stack_exists"),
         502, "stack_exists"),
        ("upload", "files_upload", fleet.FileTransferError("there", "file_exists"),
         502, "file_exists"),
        ("provision", "provision_local", fleet_provision.ProvisionError("no", "x_y"),
         400, "x_y"),
        ("provision", "provision_local", fleet_ssh.HostKeyUnknown(),
         400, "host_key_unconfirmed"),
        ("input", "shell_input", fleet.ShellInputError("too much"),
         413, "input_too_long")])
    async def test_a_refusal_comes_with_its_word(self, action, method, exc,
                                                 status, code):
        body = {"node": NODE if action != "provision" else "", "op": "x",
                "data": "aGk=", "name": "a", "targets": [{}], "username": "root"}
        got, data = await _asked("/api/fleet/" + action, body, {method: _raising(exc)})
        assert (got, data["ok"], data["code"]) == (status, False, code)
        assert data["error"] == str(exc)

    async def test_one_without_a_word_says_none(self):
        _status, data = await _asked("/api/fleet/docker", {"node": NODE, "op": "x"},
                                     {"docker": _raising(fleet_docker.DockerError("no"))})
        assert data["error"] == "no" and "code" not in data

    @pytest.mark.parametrize("said,meant", [
        (None, False), (True, True), ("true", False), (1, False)])
    async def test_a_file_is_replaced_only_when_told(self, said, meant):
        seen = []

        def files_upload(_node, _path, _name, _raw, overwrite=False):
            seen.append(overwrite)
            return {}

        body = {"node": NODE, "data": "aGk=", "name": "a"}
        if said is not None:
            body["overwrite"] = said
        await _asked("/api/fleet/upload", body, {"files_upload": files_upload})
        assert seen == [meant]

    async def test_replacing_a_stack_reaches_the_machine(self):
        seen = {}

        def docker(_node, _op, **arguments):
            seen.update(arguments)
            return {}

        await _asked("/api/fleet/docker", {
            "node": NODE, "op": "deploy_stack", "replace": True, "other": 1},
            {"docker": docker})
        assert seen == {"replace": True}

    async def test_groups_are_made_and_renamed_never_emptied(self):
        node, console, host, built = await _make(enabled=True)
        try:
            _status, token = await _login(console)
            state = built["app"].state
            state.add_managed(NODE, caps=["update"])

            async def groups(**body):
                status, _, _, data = await _post(
                    console, "/api/fleet/groups", token, body)
                return status, data

            assert (await groups(op="set", group="a", nodes=[NODE], create=True))[0] == 200
            status, data = await groups(op="set", group="a", nodes=[], create=True)
            assert status == 400 and "already" in data["error"]
            status, data = await groups(op="rename", group="a", to="b")
            assert status == 200 and data["name"] == "b" and data["nodes"] == [NODE]
            status, data = await groups(op="rename", group="a", to="c")
            assert status == 400 and "no such group" in data["error"]
            status, data = await groups(op="set", group="\n", nodes=[])
            assert status == 400 and "not usable" in data["error"]
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_a_session_over_there_is_one_sign_ins(self):
        """A second browser was told "connected", and then refused by all it
        asked."""
        node, console, host, built = await _make(enabled=True)
        try:
            tokens = [(await _login(console))[1] for _ in range(2)]
            built["app"].state.add_managed(NODE, caps=["manage"])
            bridge = host.bridge("fleet")
            bridge._remote[(tokens[0], NODE)] = {"token": "t", "at": time.monotonic()}
            said = []
            for token in tokens:
                _s, _, _, data = await _get(console, "/api/remote/targets", token)
                said.append(data["targets"][0]["connected"])
            assert said == [True, False]
            # An app call carries no sign-in, so it makes no claim about one.
            [row] = bridge.api_map_targets()["targets"]
            assert row["id"] == NODE and "connected" not in row
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()


class TestTheRelayIsAPipe:
    @staticmethod
    async def _through(monkeypatch, answer):
        node, console = await _make_console()

        class _Far:
            def remote_call(self, session, node_hex, method, path, body, then=None):
                return answer(body)

        try:
            token = await _plane_login(console)
            _with_fleet(monkeypatch, _Far())
            channel = control.RemoteChannel(NODE, console._control_relay(token))
            frame = control.encode({"v": 1, "id": "abc", "op": "settings.set",
                                    "params": {}})
            return json.loads(await asyncio.to_thread(channel.send, frame))
        finally:
            console.stop()
            await node.stop()

    async def test_what_the_far_plane_refused_with_is_untouched(self, monkeypatch):
        """Two people changed the same setting. The answer names what the other
        one changed, and through a driven machine that was thrown away."""
        said = {"v": 1, "id": "abc", "ok": False, "code": "conflict",
                "error": "changed meanwhile", "detail": {"conflicts": ["port"]}}
        got = await self._through(monkeypatch, lambda _body: (
            409, "application/json", json.dumps(said).encode()))
        assert got == said

    async def test_an_old_revision_through_a_driven_node(self, monkeypatch, tmp_path):
        """The same, with a real console at the far end."""
        far_node, far = await _make_console(config_path=str(tmp_path / "nmesh.conf"))
        try:
            token = await _plane_login(far)

            async def ask(op, **params):
                return await _post(far, "/api/control", token, {
                    "v": 1, "id": "abc", "op": op, "params": params})

            _s, _, _, before = await ask("config.get")
            await ask("config.save", settings={"connector_port": 7077})
            status, _, _, refused = await ask(
                "config.save", settings={"connector_port": 7078},
                revision=before["result"]["revision"])
            assert status == 409
            got = await self._through(monkeypatch, lambda _body: (
                status, "application/json", json.dumps(refused).encode()))
            assert got["id"] == "abc"
            assert got["detail"]["conflicts"] == [
                {"name": "connector_port", "value": 7077}]
        finally:
            far.stop()
            await far_node.stop()

    @pytest.mark.parametrize("payload", [
        b'{"error":"no session on that node"}', b"[]", b"<html>", b"",
        b'{"v":1,"ok":false,"code":7}', b'{"v":1,"ok":true,"code":"x"}'])
    async def test_what_is_no_frame_is_phrased_as_one(self, monkeypatch, payload):
        got = await self._through(monkeypatch, lambda _body: (
            401, "application/json", payload))
        assert got["ok"] is False and got["code"] == "unauthorized" and got["error"]

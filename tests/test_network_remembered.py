"""
The network page's settings are still there after a restart, or the answer says
they will not be.

Six of its operations changed the running node and wrote nothing, on a page
that says these settings survive a restart; and the ones that did write threw
away whether it had worked.
"""
import asyncio
import importlib.util
import os
import socket

import pytest

from src import config as node_config
from src import control
from src.node import MeshNode
from src.transports.manager import TransportManager
from src.transports.registry import register_all

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def net(tmp_path):
    node = MeshNode(transport_manager=register_all(TransportManager()))
    path = str(tmp_path / "nmesh.conf")
    context = control.Context(node=node, loop=asyncio.get_running_loop(),
                              config_path=path)
    channel = control.LocalChannel(control.build(context))

    async def call(op, **params):
        return await asyncio.to_thread(channel.call, "network." + op, params)

    call.node, call.context, call.path = node, context, path
    call.stored = lambda: node_config.load(path)[0]
    yield call
    await node.stop()


class TestItIsWritten:
    @pytest.mark.parametrize("op,setting,on", [
        ("punch", "no_punch", False), ("punch_keepalive", "punch_keepalive", True),
        ("discovery", "lan_discovery", True), ("dynamic", "dynamic_address", True)])
    async def test_a_switch(self, op, setting, on, net):
        for enabled in (True, False):
            reply = await net(op, enabled=enabled)
            assert reply.ok, reply.error
            assert reply.result["persisted"] is True and reply.result["note"] == ""
            assert net.stored()[setting] is (enabled if on else not enabled)

    async def test_a_number_and_the_bundle(self, net):
        assert (await net("balance", value=70)).result["persisted"] is True
        reply = await net("mlo", always=True, skew_ms=40, keepalive_slow_min=16000)
        assert reply.result["persisted"] is True
        stored = net.stored()
        assert (stored["transport_balance"], stored["mlo_always"],
                stored["mlo_skew_ms"], stored["keepalive_slow_min_ms"]) == (
                    70, True, 40, 16000)

    async def test_what_the_bundle_took_before_a_refusal_is_kept(self, net):
        reply = await net("mlo", always=True, keepalive_fast_min=5000,
                          keepalive_fast_max=1000)
        assert reply.ok is False
        assert net.node._mlo_always is True and net.stored()["mlo_always"] is True

    async def test_udp(self, net):
        port = _free_port(socket.SOCK_DGRAM)
        reply = await net("udp", action="start", port=port)
        assert reply.ok and reply.result["persisted"] is True
        assert (net.stored()["udp"], net.stored()["no_udp"]) == (port, False)
        # Already up on that port: another one is a refusal, not a quiet yes.
        other = await net("udp", action="start", port=_free_port(socket.SOCK_DGRAM))
        assert other.ok is False and str(port) in other.error
        assert net.stored()["udp"] == port
        assert (await net("udp", action="stop")).result["persisted"] is True
        assert (net.stored()["udp"], net.stored()["no_udp"]) == (port, True)

    async def test_a_listener_comes_and_goes(self, net):
        first, second = (f"tcp://127.0.0.1:{_free_port()}" for _ in range(2))
        for uri in (first, second):
            assert (await net("listen", uri=uri)).result["persisted"] is True
        assert net.stored()["also_listen"] == f"{first} {second}"
        assert (await net("unlisten", uri=first)).result["persisted"] is True
        assert net.stored()["also_listen"] == second

    async def test_the_address_with_a_setting_of_its_own(self, net):
        address = f"127.0.0.1:{_free_port()}"
        node_config.save(net.path, {**node_config.defaults(), "listen": address})
        await net.node.console_add_listen("tcp://" + address)
        assert (await net("unlisten", uri="tcp://" + address)).result["persisted"]
        assert net.stored()["no_listen"] is True
        assert net.stored()["listen"] == address
        assert (await net("listen", uri="tcp://" + address)).result["persisted"]
        assert net.stored()["no_listen"] is False
        assert net.stored()["also_listen"] == ""

    async def test_the_spool_has_one_too(self, net, tmp_path):
        spool = str(tmp_path / "spool")
        node_config.save(net.path, {**node_config.defaults(), "spool": spool})
        module = control.modules.network.NetworkModule(net.context)
        assert module._remember_listener("spool://" + spool, False)["persisted"]
        assert net.stored().get("spool") is None


class TestItIsSaidWhenItIsNot:
    async def test_a_node_with_no_file(self, net):
        net.context.config_path = ""
        for op, params in (("punch", {"enabled": False}),
                           ("dynamic", {"enabled": True}), ("balance", {"value": 3}),
                           ("mlo", {"always": True}),
                           ("listen", {"uri": f"tcp://127.0.0.1:{_free_port()}"})):
            reply = await net(op, **params)
            assert reply.ok, reply.error
            assert reply.result["persisted"] is False
            assert "no configuration file" in reply.result["note"], op
        assert net.node._punch_enabled is False

    async def test_a_file_that_cannot_be_written(self, net, tmp_path):
        net.context.config_path = str(tmp_path / "gone" / "nmesh.conf")
        reply = await net("punch", enabled=False)
        assert reply.ok and reply.result["persisted"] is False
        assert "could not write" in reply.result["note"]

    async def test_a_listener_the_file_never_named(self, net):
        uri = f"tcp://127.0.0.1:{_free_port()}"
        await net.node.console_add_listen(uri)          # the command line's
        reply = await net("unlisten", uri=uri)
        assert reply.ok and reply.result["persisted"] is False
        assert "restart" in reply.result["note"]

    async def test_a_port_the_node_could_not_open_is_not_remembered(self, net):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
            taken.bind(("0.0.0.0", 0))
            port = taken.getsockname()[1]
            assert (await net("udp", action="start", port=port)).ok is False
            # Asked again, the node says nothing went wrong. It still did.
            assert (await net("udp", action="start", port=port)).ok is False
        assert net.stored() == {}

    async def test_discovery_that_did_not_start(self, net, monkeypatch):
        async def deaf():
            pass
        monkeypatch.setattr(net.node, "start_lan_discovery", deaf)
        assert (await net("discovery", enabled=True)).ok is False
        assert net.stored() == {}

    async def test_an_address_that_does_not_fit_one_line_of_the_file(self, net):
        module = control.modules.network.NetworkModule(net.context)
        long = "tcp://127.0.0.1:1/" + "x" * node_config.MAX_VALUE
        kept = module._remember_listener(long, True)
        assert kept["persisted"] is False and "too long" in kept["note"]


class TestTheLauncherReadsIt:
    async def test_the_new_settings_reach_the_node(self, tmp_path, monkeypatch):
        """The launcher itself, stopped at the point where the node is up."""
        spec = importlib.util.spec_from_file_location(
            "nmesh_node_remembered", os.path.join(ROOT, "scripts", "nmesh_node.py"))
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        # The launcher believes this process is its own: it would take the
        # signals, and end it nine seconds after the node stopped.
        monkeypatch.setattr(launcher.Shutdown, "arm", lambda _self: None)
        monkeypatch.setattr(launcher.Shutdown, "watch_signals", lambda _self: None)
        good, busy = _free_port(), _free_port()
        path = tmp_path / "nmesh.conf"
        path.write_text("no_listen = true\nno_punch = true\nno_udp = true\n"
                        "punch_keepalive = true\n"
                        f"also_listen = tcp://127.0.0.1:{busy} nope://x "
                        f"tcp://127.0.0.1:{good}\n")
        seen = {}

        class Stop(Exception):
            pass

        async def halt(node):
            if not seen:        # the node's own monitor asks too, even as it stops
                seen.update(node=node, punch=node._punch_enabled,
                            uris=node._transport_manager.listening_uris())
            await asyncio.sleep(0)
            return None

        monkeypatch.setattr(MeshNode, "discover_public_ip", halt)

        def stop(node, _value):
            seen["keepalive"] = node._punch_keepalive
            raise Stop

        monkeypatch.setattr(MeshNode, "set_transport_balance", stop)
        monkeypatch.setattr("sys.argv", ["nmesh_node.py", "--config", str(path),
                                         "--data", str(tmp_path / "data")])
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", busy))
            taken.listen()
            try:
                with pytest.raises(Stop):
                    await launcher.main()
                assert seen["uris"] == [f"tcp://127.0.0.1:{good}"]
                assert seen["punch"] is False and seen["keepalive"] is True
                said = "\n".join(launcher._listener_lines(seen["node"]))
                assert f"NOT LISTENING : tcp://127.0.0.1:{busy}" in said
                assert "NOT LISTENING : nope://x" in said
            finally:
                await seen["node"].stop()

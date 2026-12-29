"""
Process launcher tests.

Verify the security-relevant behaviour: environment injection carries the
connector coordinates, bad commands are rejected, children are terminated on
stop, and a launched child can actually reach the mesh through the connector.
"""
import asyncio
import json
import os
import sys
import tempfile

import pytest

from src.data_connector import DataConnector
from src.process_launcher import ProcessLauncher
from tests.conftest import make_node

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Conn:
    """Minimal stand-in exposing what the launcher reads."""
    host = "127.0.0.1"
    port = 8790
    token = "the-token"


class TestLauncher:
    async def test_env_injection(self):
        launcher = ProcessLauncher(_Conn())
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "env.txt")
            child = ("import os,sys;"
                     "open(sys.argv[1],'w').write("
                     "os.environ['NMESH_CONNECTOR_TOKEN']+'|'+os.environ['NMESH_CONNECTOR_PORT'])")
            lp = await launcher.launch([sys.executable, "-c", child, out])
            await asyncio.wait_for(lp.process.wait(), timeout=15)
            assert open(out).read() == "the-token|8790"
        await launcher.stop_all()

    async def test_kill_now_leaves_nothing(self, tmp_path):
        launcher = ProcessLauncher(_Conn())
        ready = tmp_path / "ready"
        lp = await launcher.launch([sys.executable, "-c", (
            "import signal,sys,time; signal.signal(15, signal.SIG_IGN);"
            "open(sys.argv[1],'w').close(); time.sleep(100)"), str(ready)])
        while not ready.exists():
            await asyncio.sleep(0.02)
        launcher.kill_now()
        await asyncio.wait_for(lp.process.wait(), timeout=5)
        await launcher.stop_all()
        assert launcher.processes == []

    async def test_the_nodes_secrets_stay_with_the_node(self, tmp_path, monkeypatch):
        """The console password is given through the environment so that it is
        not in `ps`; a launched program was then handed it, and with it the
        whole console, whatever its permissions."""
        monkeypatch.setenv("NMESH_CONSOLE_PASSWORD", "the-password")
        monkeypatch.setenv("NMESH_MCP_TOKEN", "a-token")
        monkeypatch.setenv("NMESH_SOMETHING_NEW", "a-secret-nobody-listed")
        monkeypatch.setenv("NMESH_ATTENDED", "0")
        monkeypatch.setenv("NMESH_APP_ID", "a1b2c3d4e5f60718")
        monkeypatch.setenv("SOMETHING_ELSE", "kept")
        launcher = ProcessLauncher(_Conn())
        out = tmp_path / "env.json"
        child = "import json,os,sys;json.dump(dict(os.environ),open(sys.argv[1],'w'))"
        lp = await launcher.launch([sys.executable, "-c", child, str(out)],
                                   env={"NMESH_GIVEN": "on purpose"})
        await asyncio.wait_for(lp.process.wait(), timeout=15)
        await launcher.stop_all()
        env = json.loads(out.read_text())
        assert {name for name in env if name.startswith("NMESH_")} == {
            "NMESH_CONNECTOR_HOST", "NMESH_CONNECTOR_PORT",
            "NMESH_CONNECTOR_TOKEN", "NMESH_NODE_ID",
            "NMESH_ATTENDED", "NMESH_APP_ID", "NMESH_GIVEN"}
        assert env["SOMETHING_ELSE"] == "kept"
        assert os.environ["NMESH_CONSOLE_PASSWORD"] == "the-password"

    async def test_bad_command_rejected(self):
        launcher = ProcessLauncher(_Conn())
        with pytest.raises(ValueError):
            await launcher.launch("not-a-list")
        with pytest.raises(ValueError):
            await launcher.launch([])

    async def test_stop_all_terminates_children(self):
        launcher = ProcessLauncher(_Conn())
        lp = await launcher.launch([sys.executable, "-c", "import time; time.sleep(100)"])
        assert lp.returncode is None
        await launcher.stop_all()
        assert lp.returncode is not None
        assert launcher.processes == []

    async def test_launched_app_reaches_mesh(self):
        # A real child connects through the connector and reports the node id.
        node, _ = await make_node()
        conn = DataConnector(node, host="127.0.0.1", port=0, token="tok")
        await conn.start()
        launcher = ProcessLauncher(conn, node_id=node.id)
        try:
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, "id.txt")
                child = (
                    "import asyncio,os,sys\n"
                    f"sys.path.insert(0, {REPO_ROOT!r})\n"
                    "from src.data_connector import ConnectorClient\n"
                    "async def main():\n"
                    "    c = ConnectorClient.from_env()\n"
                    "    await c.connect()\n"
                    "    me = await c.whoami()\n"
                    "    open(os.environ['OUT'],'w').write(me.raw.hex())\n"
                    "    await c.close()\n"
                    "asyncio.run(main())\n"
                )
                lp = await launcher.launch(
                    [sys.executable, "-c", child], env={"OUT": out})
                await asyncio.wait_for(lp.process.wait(), timeout=20)
                assert open(out).read() == node.id.raw.hex()
        finally:
            await launcher.stop_all()
            await conn.stop()
            await node.stop()


class TestAnAppIsLaunchedAsItself:
    """A launched app that is one particular app gets its own token, so what a
    person granted it is what it is answered — the shared token would make it
    "a local process" and nothing more."""

    def test_the_child_gets_its_own_token_and_id(self):
        from src.process_launcher import ProcessLauncher

        class Connector:
            host, port, token = "127.0.0.1", 9, "shared"

            @staticmethod
            def token_for(app_id):
                return "app-" + app_id.hex()

        env = ProcessLauncher(Connector()).app_env(bytes.fromhex("a1b2c3d4e5f60718"))
        assert env["NMESH_CONNECTOR_TOKEN"] == "app-a1b2c3d4e5f60718"
        assert env["NMESH_APP_ID"] == "a1b2c3d4e5f60718"
        assert ProcessLauncher(Connector()).connection_env()["NMESH_CONNECTOR_TOKEN"] == "shared"

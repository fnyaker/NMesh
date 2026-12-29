"""
Process launcher — the node spawns declared applications and wires them to the
mesh's data connector.

When you launch a NMesh node you can declare programs to run alongside it. The
launcher starts each one and injects, via the environment, the coordinates of
the local data connector (host, port, and a bearer token of the child's own). The child then uses
``ConnectorClient.from_env()`` to join the mesh — so the node becomes the network
bridge for the app, and the app never has to know how the mesh works.

Security (see AGENTS.md): commands are operator-declared configuration, not
network input; they are executed with ``exec`` (never a shell), so there is no
command-injection surface. The token is passed only through the child's
environment, and the node's own `NMESH_*` settings — its console password among
them — are not. The number of children is bounded, and all of them are terminated
when the node stops.
"""
from __future__ import annotations

import asyncio
import os

_MAX_PROCS = 64
_TERM_GRACE = 5.0   # seconds to wait after SIGTERM before SIGKILL

# What a child inherits of the node's own `NMESH_*` settings: how it declares
# itself, and nothing else. The console password arrives in that namespace, and
# with it a launched program drove the whole node whatever its permissions.
# Kept as the exception rather than listing the secrets, so that the next one
# added is not leaked by default.
_OWN_PREFIX = "NMESH_"
_INHERITED = frozenset({"NMESH_APP_ID", "NMESH_ATTENDED"})


def inherited_env() -> dict[str, str]:
    """The node's environment without what is the node's alone."""
    return {name: value for name, value in os.environ.items()
            if not name.upper().startswith(_OWN_PREFIX) or name in _INHERITED}


class LaunchedProcess:
    def __init__(self, name: str, process: asyncio.subprocess.Process,
                 token: str | None = None) -> None:
        self.name = name
        self.process = process
        self.token = token

    @property
    def pid(self) -> int:
        return self.process.pid

    @property
    def returncode(self) -> int | None:
        return self.process.returncode


class ProcessLauncher:
    def __init__(self, connector, node_id=None) -> None:
        self._connector = connector
        self._node_id = node_id
        self._procs: list[LaunchedProcess] = []

    def connection_env(self, token: str | None = None) -> dict[str, str]:
        """Environment variables an ``exec``'d child reads to reach the mesh:
        with ``token``, or the connector's shared one."""
        return {
            "NMESH_CONNECTOR_HOST": self._connector.host,
            "NMESH_CONNECTOR_PORT": str(self._connector.port),
            "NMESH_CONNECTOR_TOKEN": self._connector.token if token is None else token,
            "NMESH_NODE_ID": self._node_id.raw.hex() if self._node_id else "",
        }

    def app_env(self, app_id: bytes) -> dict[str, str]:
        """The same coordinates, for a child that is one particular app: its
        id, and **its own** token in place of the shared one. Only a client
        holding its own token is answered anything a person granted that app
        (`src/app_perms.py`); the shared token says "a local process"."""
        token_for = getattr(self._connector, "token_for", None)
        env = self.connection_env()
        env["NMESH_APP_ID"] = bytes(app_id).hex()
        if token_for is not None:
            env["NMESH_CONNECTOR_TOKEN"] = token_for(bytes(app_id))
        return env

    async def launch(self, command, *, name: str | None = None,
                     env: dict | None = None, cwd: str | None = None,
                     app_id: bytes | None = None) -> LaunchedProcess:
        if not isinstance(command, (list, tuple)) or not command:
            raise ValueError("command must be a non-empty list of arguments")
        if any(not isinstance(a, str) for a in command):
            raise ValueError("command arguments must be strings")
        if len(self._procs) >= _MAX_PROCS:
            raise RuntimeError("process launcher at capacity")
        child_env = inherited_env()
        # Its own token either way, never the shared one: its app's when the
        # caller says which app it is, else one good for whichever single
        # section it opens first (`DataConnector.launch_token`).
        token = None
        if app_id:
            child_env.update(self.app_env(app_id))
        else:
            issue = getattr(self._connector, "launch_token", None)
            token = issue() if issue is not None else None
            child_env.update(self.connection_env(token))
        if env:
            child_env.update(env)
        try:
            proc = await asyncio.create_subprocess_exec(*command, env=child_env, cwd=cwd)
        except BaseException:
            self._revoke(token)
            raise
        lp = LaunchedProcess(name or os.path.basename(command[0]), proc, token)
        self._procs.append(lp)
        return lp

    @property
    def processes(self) -> list[LaunchedProcess]:
        return list(self._procs)

    def _revoke(self, token: str | None) -> None:
        if token is not None:
            self._connector.revoke_launch_token(token)

    async def _terminate(self, lp: LaunchedProcess, grace: float) -> None:
        if lp.process.returncode is not None:
            return
        try:
            lp.process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(lp.process.wait(), grace)
        except asyncio.TimeoutError:
            try:
                lp.process.kill()
            except ProcessLookupError:
                pass
            try:
                await lp.process.wait()
            except Exception:
                pass

    async def stop_all(self, grace: float = _TERM_GRACE) -> None:
        await asyncio.gather(*(self._terminate(lp, grace) for lp in list(self._procs)),
                             return_exceptions=True)
        for lp in self._procs:
            self._revoke(lp.token)
        self._procs = [lp for lp in self._procs if lp.returncode is None]

    def kill_now(self) -> None:
        """Whatever is still there, without waiting and from any thread: the
        process that would start these again is about to replace this one."""
        for lp in list(self._procs):
            if lp.returncode is None:
                try:
                    lp.process.kill()
                except (ProcessLookupError, OSError):
                    pass

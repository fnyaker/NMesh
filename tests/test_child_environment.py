"""No program the node starts is handed what only the node may know.

The console password arrives in ``NMESH_CONSOLE_PASSWORD``. A child that inherits
the environment as it stands can read it, and `ssh` can even forward it."""

import ast
import asyncio
import pathlib
import subprocess
import sys

import pytest

from src import ip_utils
from src.apps import fleet_ssh, fleet_stacks

ROOT = pathlib.Path(__file__).resolve().parent.parent
SECRET = "correct-horse"
# The preflight runs the *next node*, not a program: `src/updater.py` decides.
NOT_HERE = {"updater.py"}


@pytest.fixture(autouse=True)
def _password(monkeypatch):
    monkeypatch.setenv("NMESH_CONSOLE_PASSWORD", SECRET)


async def test_a_compose_command_does_not_see_the_console_password():
    code, out = await fleet_stacks.run(
        [sys.executable, "-c", "import os; print(sorted(os.environ))"])
    assert code == 0 and "PATH" in out
    assert "NMESH_CONSOLE_PASSWORD" not in out


async def test_the_ssh_tools_do_not_see_it(monkeypatch):
    seen = []

    async def spy(*argv, env=None, **_kw):
        seen.append((argv[0], env))
        raise OSError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    monkeypatch.setattr(fleet_ssh.shutil, "which", lambda _name: "/bin/true")
    await fleet_ssh._keyscan("192.0.2.1", 22, 1)
    await fleet_ssh._fingerprint("x")
    assert [name for name, _env in seen] == ["ssh-keyscan", "ssh-keygen"]
    for _name, env in seen:
        assert env and "PATH" in env and SECRET not in env.values()


def test_the_address_tools_do_not_see_it(monkeypatch):
    seen = []

    def spy(argv, env=None, **_kw):
        seen.append(env)
        raise OSError

    monkeypatch.setattr(subprocess, "run", spy)
    ip_utils._networks_from_command()
    assert len(seen) == 2
    assert all(env and SECRET not in env.values() for env in seen)


def test_every_launch_says_which_environment_it_gives():
    """A launch with no ``env`` inherits everything, silently."""
    silent = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        if path.name in NOT_HERE:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and (node.func.attr in ("create_subprocess_exec", "Popen",
                                            "create_subprocess_shell")
                         or (node.func.attr == "run"
                             and getattr(node.func.value, "id", "") == "subprocess"))
                    and not any(k.arg == "env" for k in node.keywords)):
                silent.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert silent == []

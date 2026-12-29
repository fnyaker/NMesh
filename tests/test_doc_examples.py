"""What the app and transport guides tell a reader to run does run, and what they
tell a reader to call exists."""
import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from src.data_connector import ConnectorClient

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "Docs"
CLIENT = ConnectorClient("127.0.0.1", 1, "no token", b"\0" * 8)      # never connected
GUIDES = [DOCS / name for name in (
    "Apps/chat", "Apps/contacts", "Apps/fleet", "Apps/fleet-internals", "Apps/mcp",
    "AppAPI/guide", "AppAuth/guide", "AppPermissions/guide", "AppStorage/guide",
    "AppStore/guide", "DataConnector/guide", "Pseudos/guide", "Transports/guide")]


def _python_blocks(path: Path) -> list[str]:
    return re.findall(r"^```python\n(.*?)^```", path.read_text("utf-8"), re.S | re.M)


def test_the_transport_template_runs_as_it_is(tmp_path):
    """From another directory: a reader starts it by its path."""
    done = subprocess.run(
        [sys.executable, "-B", str(DOCS / "Transports" / "template.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "hello over my transport" in done.stdout


@pytest.mark.parametrize("guide", GUIDES, ids=lambda p: str(p.relative_to(DOCS)))
def test_every_python_example_parses(guide):
    for block in _python_blocks(guide):
        # `await` and `return` stand outside a function in an example.
        body = "async def example():\n" + "".join(
            "    " + line + "\n" for line in block.splitlines())
        ast.parse(body)


@pytest.mark.parametrize("guide", GUIDES, ids=lambda p: str(p.relative_to(DOCS)))
def test_what_an_example_asks_of_the_client_exists(guide):
    called = {name for block in _python_blocks(guide)
              for name in re.findall(r"\bclient\.([a-z_]+)", block)}
    assert {name for name in called if not hasattr(CLIENT, name)} == set()


def test_the_client_methods_the_connector_guide_lists_exist():
    text = (DOCS / "DataConnector" / "guide").read_text("utf-8")
    table = text[text.index("## What else a client can do"):
                 text.index("### Driving the node")]
    names = {name for row in re.findall(r"^\| [^|]+ \| (`[^|]+) \|", table, re.M)
             for name in re.findall(r"`([a-z_]+)(?:\([^`]*\))?`", row)}
    assert len(names) > 10
    assert {name for name in names if not hasattr(CLIENT, name)} == set()

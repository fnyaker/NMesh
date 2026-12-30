"""
No integration test writes the number of a port it listens on.

The suite runs under `pytest-xdist`, and more than one copy of it may run on a
machine. A number two of them share is a race whose loser does not fail on what
it was testing: `MeshNode.start` survives a refused bind, so the test fails
seconds later, waiting for a session. It hides, too: locally the pair may never
overlap, and on a busier runner the failure lands on an unrelated change.

`tests.integration.free_port()` gives a port nobody holds. This is checked in
the **fast** suite: a guard that runs only with what it guards is one you find
out about from CI.
"""
from __future__ import annotations

import ast
import pathlib
import re

import pytest

INTEGRATION = pathlib.Path(__file__).resolve().parent / "integration"
# An address this machine listens on, with a port written in it. Port 0 is the
# kernel's choice, and no test may listen under 1024.
_ADDRESS = re.compile(r"(?:127\.0\.0\.1|0\.0\.0\.0|\[::1?\]|localhost):[1-9]\d{3,4}\b")
# A bare number handed to a helper is a port too when it looks like one: the
# range these tests once wrote theirs in.
_PORT_RANGE = range(19000, 20000)


def _written_ports(source: str) -> list[tuple[int, str]]:
    """``(line, what)`` for every port written as a number in ``source``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found += [(node.lineno, said) for said in _ADDRESS.findall(node.value)]
        elif isinstance(node, ast.Call):
            given = [*node.args, *(word.value for word in node.keywords)]
            found += [(arg.lineno, str(arg.value)) for arg in given
                      if isinstance(arg, ast.Constant) and type(arg.value) is int
                      and arg.value in _PORT_RANGE]
    return found


@pytest.mark.parametrize("line, wrong", [
    ('node.start(["tcp://127.0.0.1:19100"])', True),
    ('node.start(["tcp://0.0.0.0:9000"])', True),
    ("_linked_pair(19341)", True),
    ("_linked_pair(port=19341)", True),
    ('node.start([f"tcp://127.0.0.1:{port}"])', False),
    ('server.listen("127.0.0.1:0")', False),
    ('scan(["127.0.0.1:22"])', False),
    ("trace.start(events=20000)", False),
])
def test_what_counts_as_a_written_port(line, wrong):
    assert bool(_written_ports(line)) is wrong


def test_no_integration_test_writes_its_port():
    files = sorted(INTEGRATION.glob("*.py"))
    assert len(files) > 15, "the integration tests are not where they were"
    found = [f"{path.name}:{line}: {said}" for path in files
             for line, said in _written_ports(path.read_text())]
    assert not found, ("use tests.integration.free_port():\n  "
                       + "\n  ".join(found))


def test_no_test_picks_a_port_at_random():
    """`random.randint(20000, 40000)` reaches into the kernel's ephemeral range,
    where a port may already be another socket's — and `MeshNode.start`
    swallows the failed bind, so the test fails later on "connection refused".
    Two unit tests did it, and failed about one run in twelve."""
    tests = pathlib.Path(__file__).resolve().parent
    found = []
    for path in sorted(tests.rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text())):
            name = getattr(getattr(call, "func", None), "attr", None) or \
                getattr(getattr(call, "func", None), "id", None)
            if (isinstance(call, ast.Call) and name in ("randint", "randrange")
                    and call.args and isinstance(call.args[0], ast.Constant)
                    and isinstance(call.args[0].value, int)
                    and call.args[0].value >= 1024):
                found.append(f"{path.relative_to(tests)}:{call.lineno}")
    assert not found, "use tests.integration.free_port(): " + ", ".join(found)

import os
import subprocess

import pytest

from tests.lab.world import ROOT, Lab, unavailable
from tests.tools.js import IN_CI

# The commit a repaired node has to live with, 0.4.123; CI reads the same file.
LIVE_VERSION = (ROOT / "tests" / "lab" / "LIVE_VERSION").read_text().strip()


@pytest.fixture(scope="session")
def _namespaces():
    if why := unavailable():
        assert not IN_CI, f"the network lab must run in CI: {why}"
        pytest.skip(why)


@pytest.fixture
def lab(_namespaces, tmp_path, request):
    with Lab(tmp_path) as lab:
        yield lab
        if getattr(request.node, "lab_failed", False):
            for machine in lab.machines.values():
                print(f"--- {machine.name}\n{machine.tail()}")
        elif "attacked" not in request.keywords:
            assert _held_against(lab) == [], "every machine here is an honest one"


def _held_against(lab) -> list:
    """What any machine still up holds against another, whatever the test was
    about: no box, cut, move or older version may make an honest one a culprit."""
    held = []
    for machine in lab.machines.values():
        if machine.pid is None or machine.ask("GET", "/api/state", timeout=5)[0] != 200:
            continue
        abuse = machine.state.get("abuse") or {}
        if "limit" in abuse:                    # not a machine of an earlier version
            held += [(machine.name, row) for row in abuse["nodes"]]
    return held


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if call.when == "call" and report.failed:
        item.lab_failed = True
    return report


@pytest.fixture(scope="session")
def live_tree(tmp_path_factory):
    """The program as the live nodes run it. `NMESH_LAB_LIVE_TREE` names an
    unpacked copy where the checkout has no history (CI)."""
    if ready := os.environ.get("NMESH_LAB_LIVE_TREE"):
        return ready
    target = tmp_path_factory.mktemp("live") / "NMesh"
    target.mkdir()
    archive = subprocess.run(["git", "archive", LIVE_VERSION], cwd=ROOT, capture_output=True)
    if archive.returncode:
        assert not IN_CI, "set NMESH_LAB_LIVE_TREE: this checkout has no history"
        pytest.skip(f"no {LIVE_VERSION[:7]} in this checkout")
    subprocess.run(["tar", "-x", "-C", str(target)], input=archive.stdout, check=True)
    return target

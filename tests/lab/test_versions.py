"""Repaired nodes beside the version the live network runs.

The live nodes are updated one at a time, so for a while both versions share a
network, and any of them may have to go back.
"""
import shutil
import subprocess
import sys

import pytest

from tests.lab.world import ROOT, until

INSTALL = """
import pathlib, sys
sys.path.append(sys.argv.pop())       # this repository, after the tree itself
from tests import old_updater
root = pathlib.Path.cwd()
files = {str(path.relative_to(root)): path.read_bytes()
         for name in ("src", "scripts", "start.sh", "pyproject.toml", "requirements.txt")
         for path in ([root / name] if (root / name).is_file() else (root / name).rglob("*"))
         if path.is_file() and "__pycache__" not in path.parts}
old, new = sys.argv[1:]
text = files["src/node.py"].decode()
assert text.count(old) == 1, "the code moved: move this line with it"
files["src/node.py"] = text.replace(old, new).encode()
old_updater.apply_files_sync(files, "9.9.9", root=str(root))
"""

# The live version dials a neighbour that has just gone again after up to a
# minute: restarted seconds after its first links, a node was back at 64 to 65 s,
# whichever version it came back as (5 s when every node runs this one). A wait
# of 60 s measured that ladder, not the update.
LIVE_REDIAL = 120

# Each restart may cost that wait, and the 120 s any test is given ran out on a
# busy machine after the last of four. Each wait below still ends the test itself.
SEVERAL_RESTARTS = 600


def _all_reach_each_other(machines):
    for one in machines:
        for other in machines:
            if one is not other:
                assert one.reaches(other, timeout=15), f"{one.name} -> {other.name}"


@pytest.mark.timeout(SEVERAL_RESTARTS)
def test_a_live_network_is_updated_one_node_at_a_time(lab, live_tree):
    nodes = lab.network(3, tree=live_tree)
    names = [node.id for node in nodes]
    for node in nodes:
        node.restart(tree=None)
        for each in nodes:
            each.linked(len(nodes) - 1, timeout=LIVE_REDIAL)
        _all_reach_each_other(nodes)
    assert [node.id for node in nodes] == names, "an update keeps every identity"


@pytest.mark.timeout(SEVERAL_RESTARTS)
def test_a_node_can_go_back_to_the_live_version(lab, live_tree):
    nodes = lab.network(2, tree=live_tree)
    before = nodes[1].id
    nodes[1].restart(tree=None)
    nodes[1].linked(1, timeout=LIVE_REDIAL)
    nodes[1].restart(tree=live_tree)
    nodes[1].linked(1, timeout=LIVE_REDIAL)
    assert nodes[1].id == before
    _all_reach_each_other(nodes)


def test_an_invitation_of_the_live_version_is_refused_by_name(lab, live_tree):
    """The two versions share a network; an invitation is for one of them."""
    old = lab.public("old").start(tree=live_tree)
    new = lab.laptop("new", lab.box("home")).start()
    answer = new.try_to_join(old.code()["code"])
    assert not answer["ok"] and answer["why"], answer


@pytest.mark.timeout(SEVERAL_RESTARTS)
def test_a_live_network_goes_straight_to_this_version_and_lets_a_laptop_in(lab, live_tree):
    """The live version was never followed by the repaired one: root first, then
    a public node, and the laptop enters while two nodes are still old."""
    root, public, *late = nodes = lab.network(4, tree=live_tree)
    root.restart(tree=None)
    root.linked(3, timeout=LIVE_REDIAL)
    root.control("members.create", name="home", members=[n.id for n in nodes[1:]])
    public.restart(tree=None)
    public.linked(3, timeout=LIVE_REDIAL)
    until(lambda: public.control("members.status")["adopted"], 60, "the network of version 2")
    root.control("members.authority", designate=[public.id])
    until(lambda: public.control("members.status")["may_invite"], 60, "the right to invite")

    home = lab.box("home")
    by_code = lab.laptop("typed", home).start()
    by_code.join(public.code())
    by_file = lab.laptop("sent", home).start()
    by_file.join(root.ticket())
    for laptop in (by_code, by_file):
        for node in nodes:
            assert laptop.reaches(node, timeout=30), f"{laptop.name} -> {node.name}"

    for node in late:
        node.restart(tree=None)
        node.linked(3, timeout=LIVE_REDIAL)
        until(lambda: node.control("members.status")["adopted"], 60, "adoption")
    _all_reach_each_other([*nodes, by_code, by_file])


@pytest.fixture
def installed(tmp_path):
    """This tree, installed on a machine of its own, where it can be updated."""
    target = tmp_path / "installed"
    target.mkdir()
    for name in ("src", "scripts"):
        shutil.copytree(ROOT / name, target / name,
                        ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("start.sh", "pyproject.toml", "requirements.txt"):
        shutil.copy2(ROOT / name, target / name)
    (target / ".git").mkdir()       # a clone, which a container may update too
    return target


def test_a_new_version_that_dies_on_an_error_is_undone(lab, installed):
    """An ordinary exception, late in the start: the node stops in good order,
    so nothing but the count of its starts says that this version is no good."""
    first, second = lab.network(2, tree=installed)
    name = second.id
    second.stop()
    line = "        self._announce_own_pseudo()   # peers that were already up learn our name\n"
    subprocess.run([sys.executable, "-c", INSTALL, line,
                    line + "        raise RuntimeError('a mistake in the new version')\n", str(ROOT)],
                   cwd=installed, check=True, timeout=60)
    deaths = 0
    while (installed / ".nmesh-trial.json").exists():       # the service manager
        assert deaths < 6, f"never undone:\n{second.tail()}"
        second.launch(tree=installed)
        # Either it dies, or it has put the old version back and that one runs.
        until(lambda: lab.call("status", pid=second.pid) is not None
              or not (installed / ".nmesh-trial.json").exists(),
              60, "the new version to die or to be undone")
        if lab.call("status", pid=second.pid) is not None:
            assert "a mistake in the new version" in second.tail()
            second.pid = None
            deaths += 1
    assert deaths == 3
    second.ready()
    assert second.id == name
    second.linked_to(first)
    assert "a mistake in the new version" not in (installed / "src" / "node.py").read_text()

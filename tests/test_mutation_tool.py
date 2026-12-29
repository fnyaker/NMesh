"""The mutation tool, and that its catalogue still describes this tree.

Running the catalogue takes minutes and has its own CI job; what is checked on
every run is cheap: every entry still applies, and still names tests that exist.
"""
import ast
import pathlib
import queue
import subprocess

import pytest

from tests.mutation import __main__ as tool
from tests.mutation.catalogue import ROOT, CatalogueError, Mutation, load
from tests.mutation.generate import mutants


def _names(path: pathlib.Path) -> set[str]:
    """`Class::test` and `test` as pytest spells them in one file."""
    found = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.add(node.name)
        elif isinstance(node, ast.ClassDef):
            found.add(node.name)
            found |= {f"{node.name}::{m.name}" for m in node.body
                      if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
    return found


@pytest.mark.parametrize("mutation", load(), ids=lambda m: m.id)
def test_every_entry_still_describes_the_tree(mutation):
    source = (ROOT / mutation.file).read_text(encoding="utf-8")
    assert source.count(mutation.old) == 1, "the code moved: move the entry with it"
    if mutation.file.endswith(".py"):
        ast.parse(source.replace(mutation.old, mutation.new))
    for test in mutation.tests:
        name, _, inside = test.partition("::")
        assert (ROOT / name).is_file(), test
        if inside:
            assert inside.split("[")[0] in _names(ROOT / name), test


@pytest.fixture
def tree(tmp_path):
    """A one-check project of its own, with one test that needs it and one not."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "door.py").write_text(
        "def opens(key):\n    if key != 'right':\n        return False\n    return True\n")
    (tmp_path / "test_door.py").write_text(
        "from src.door import opens\n"
        "def test_refuses(): assert not opens('wrong')\n"
        "def test_opens(): assert opens('right')\n")
    (tmp_path / "conftest.py").write_text("")
    return tmp_path


def _door(test):
    return Mutation("door", "any key opens", "src/door.py",
                    "if key != 'right':", "if False:", (test,))


def test_a_test_that_needs_the_check_notices(tree):
    before = (tree / "src" / "door.py").read_text()
    assert tool.judge(tree, _door("test_door.py::test_refuses")) == ""
    assert (tree / "src" / "door.py").read_text() == before


def test_a_test_that_does_not_is_reported(tree):
    assert tool.judge(tree, _door("test_door.py::test_opens")).startswith("SURVIVED")


def test_a_test_that_does_not_exist_is_not_a_success(tree):
    assert tool.judge(tree, _door("test_door.py::test_gone")).startswith("BROKEN")


def test_an_entry_the_code_moved_away_from_is_refused(tree):
    (tree / "src" / "door.py").write_text("def opens(key): return True\n")
    with pytest.raises(CatalogueError):
        tool.judge(tree, _door("test_door.py::test_opens"))


def test_a_red_or_endless_test_on_the_unaltered_tree_is_found(tree, monkeypatch):
    """File by file: one that fails does not hide behind the others."""
    trees = queue.Queue()
    trees.put(tree)
    assert tool._not_green(trees, ["test_door.py::test_opens", "test_door.py::test_refuses"]) == []
    (tree / "test_red.py").write_text("def test_no(): assert False\n")
    red = tool._not_green(trees, ["test_door.py::test_opens", "test_red.py"])
    assert len(red) == 1 and "1 failed" in red[0]
    (tree / "test_slow.py").write_text("import time\ndef test_long(): time.sleep(30)\n")
    monkeypatch.setattr(tool, "_LIMIT", 1.0)
    assert tool._not_green(trees, ["test_slow.py"]) == ["over 1 s: test_slow.py"]
    assert trees.qsize() == 1, "the tree is given back"


def test_changed_lines_make_their_own_mutants(tree):
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(tree)]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "one"]):
        subprocess.run(git + command, check=True)
    door = tree / "src" / "door.py"
    door.write_text(door.read_text() + "def shut(key):\n    return not opens(key)\n")
    made = mutants(tree, "HEAD", ("test_door.py",))
    assert [m.what for m in made] == ["returns None: not opens(key)"]
    assert tool.judge_any(tree, made[0]) == "SURVIVED"

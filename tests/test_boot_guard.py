"""
A tree on trial, and the way back to the one that worked.

An update that installs cleanly and then dies on start is the worst outcome an
unattended machine can have: the service manager starts it, it dies, for ever,
and the machine is off the mesh until somebody walks up to it. These tests hold
the guard to what it promises — a tree that never stays up is put back after
its chances, a tree that does is left alone, and the guard itself is never the
reason a node did not start.
"""
import os
import pathlib
import subprocess
import sys

import pytest

from src import boot_guard as guard
from tests import old_updater

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tree(root, label):
    """A stand-in for an installed tree: what a rollback has to put back."""
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "node.py").write_text(f"{label} node\n")
    (root / "start.sh").write_text(f"#!/bin/sh\necho {label}\n")
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "node.key").write_text("IDENTITY")


def _updated(tmp_path, monkeypatch):
    """A node that has just swapped in a new tree with the updater of 0.4.x."""
    root = tmp_path / "install"
    _tree(root, "old")
    monkeypatch.setattr(old_updater, "preflight", lambda _root: "")
    with open(os.path.join(ROOT, "src", "boot_guard.py"), "rb") as handle:
        own_guard = handle.read()
    old_updater.apply_files_sync({"src/node.py": b"new node\n",
                                  "src/boot_guard.py": own_guard,
                                  "start.sh": b"#!/bin/sh\necho new\n",
                                  "scripts/nmesh_node.py": b"# launcher\n"},
                                 "9.9.9", root=str(root))
    return root


class TestATreeOnTrial:
    def test_a_node_that_was_not_updated_is_not_on_trial(self, tmp_path):
        _tree(tmp_path, "old")
        assert guard.begin(str(tmp_path)) == guard.NOT_ON_TRIAL

    def test_every_start_is_counted(self, tmp_path, monkeypatch):
        root = _updated(tmp_path, monkeypatch)
        for boots in range(1, guard.MAX_TRIAL_BOOTS + 1):
            assert guard.begin(str(root)) == guard.ON_TRIAL
            assert guard.trial(str(root))["boots"] == boots
        assert (root / "src" / "node.py").read_text() == "new node\n"

    def test_a_tree_that_never_stays_up_is_put_back(self, tmp_path, monkeypatch):
        root = _updated(tmp_path, monkeypatch)
        for _ in range(guard.MAX_TRIAL_BOOTS):
            guard.begin(str(root))
        assert guard.begin(str(root)) == guard.ROLLED_BACK
        assert (root / "src" / "node.py").read_text() == "old node\n"
        assert (root / "start.sh").read_text() == "#!/bin/sh\necho old\n"
        # What the release added and the old tree never had is gone with it…
        assert not (root / "scripts").exists()
        # …kept aside for whoever wants to know why it failed…
        assert (root / guard.FAILED_DIR / "src" / "node.py").read_text() == "new node\n"
        # …and the node's state was never part of any of it.
        assert (root / "data" / "node.key").read_text() == "IDENTITY"
        assert guard.trial(str(root)) is None
        assert guard.begin(str(root)) == guard.NOT_ON_TRIAL

    def test_the_rollback_is_said_once(self, tmp_path, monkeypatch):
        root = _updated(tmp_path, monkeypatch)
        for _ in range(guard.MAX_TRIAL_BOOTS + 1):
            guard.begin(str(root))
        note = guard.take_note(str(root))
        assert note["restored"] is True and note["version"] == "9.9.9"
        assert note["previous"] and "started" in note["reason"]
        assert guard.take_note(str(root)) is None

    def test_a_tree_that_stays_up_is_the_tree(self, tmp_path, monkeypatch):
        root = _updated(tmp_path, monkeypatch)
        guard.begin(str(root))
        assert guard.confirm(str(root)) is True
        for _ in range(guard.MAX_TRIAL_BOOTS + 2):
            assert guard.begin(str(root)) == guard.NOT_ON_TRIAL
        assert (root / "src" / "node.py").read_text() == "new node\n"
        assert guard.confirm(str(root)) is False

    def test_a_rollback_cut_short_is_finished_by_the_next_start(self, tmp_path,
                                                                monkeypatch):
        """Power cut half-way: `src` is already back, `start.sh` is not. The
        trial file is still there, so the next start finishes the job."""
        root = _updated(tmp_path, monkeypatch)
        for _ in range(guard.MAX_TRIAL_BOOTS):
            guard.begin(str(root))
        backup = root / guard.BACKUP_DIR
        os.makedirs(root / guard.FAILED_DIR)
        os.replace(root / "src", root / guard.FAILED_DIR / "src")
        os.replace(backup / "src", root / "src")
        assert guard.begin(str(root)) == guard.ROLLED_BACK
        assert (root / "src" / "node.py").read_text() == "old node\n"
        assert (root / "start.sh").read_text() == "#!/bin/sh\necho old\n"

    def test_with_nothing_to_go_back_to_it_stops_counting(self, tmp_path):
        _tree(tmp_path, "new")
        old_updater.start_trial(str(tmp_path), "9.9.9", "0.0.1")
        for _ in range(guard.MAX_TRIAL_BOOTS):
            guard.begin(str(tmp_path))
        assert guard.begin(str(tmp_path)) == guard.NOT_ON_TRIAL
        assert guard.trial(str(tmp_path)) is None
        note = guard.take_note(str(tmp_path))
        assert note["restored"] is False and "no previous tree" in note["detail"]

    @pytest.mark.parametrize("content", [b"", b"not json", b"[1,2]",
                                         b'{"boots": "many"}', b"\xff" * 64,
                                         b"{" * 20000,
                                         b'{"boots": 9, "added": ["data", "/etc"]}'])
    def test_a_trial_file_it_cannot_read_never_stops_a_start(self, tmp_path,
                                                            content):
        _tree(tmp_path, "new")
        (tmp_path / guard.TRIAL_FILE).write_bytes(content)
        assert guard.begin(str(tmp_path)) in (guard.NOT_ON_TRIAL, guard.ON_TRIAL)
        assert (tmp_path / "src" / "node.py").read_text() == "new node\n"
        # Whatever the file says it added, the node's state is not a release.
        assert (tmp_path / "data" / "node.key").read_text() == "IDENTITY"

    def test_a_doctored_file_does_not_make_the_state_a_release(self, tmp_path,
                                                               monkeypatch):
        root = _updated(tmp_path, monkeypatch)
        (root / guard.TRIAL_FILE).write_text(
            '{"version": "9", "boots": 9, "added": ["data", "../install", "scripts"]}')
        assert guard.begin(str(root)) == guard.ROLLED_BACK
        assert not (root / "scripts").exists()
        assert (root / "data" / "node.key").read_text() == "IDENTITY"


class TestTheLaunchers:
    def test_start_sh_is_told_to_start_again_after_a_rollback(self, tmp_path,
                                                             monkeypatch):
        root = _updated(tmp_path, monkeypatch)
        script = os.path.join(ROOT, "src", "boot_guard.py")

        def run():
            return subprocess.run([sys.executable, script, "begin", str(root)],
                                  capture_output=True, text=True, timeout=60)

        for _ in range(guard.MAX_TRIAL_BOOTS):
            assert run().returncode == 0
        result = run()
        assert result.returncode == guard.EXIT_ROLLED_BACK
        assert "previous" in result.stdout
        assert run().returncode == 0

    def test_a_guard_given_nonsense_lets_the_node_start(self, tmp_path):
        script = os.path.join(ROOT, "src", "boot_guard.py")
        for argv in ([], ["begin"], ["what", str(tmp_path)]):
            result = subprocess.run([sys.executable, script, *argv],
                                    capture_output=True, timeout=60)
            assert result.returncode == 0

    def test_it_loads_on_its_own(self):
        """It runs exactly when the rest of the tree cannot be trusted to
        import, so it must import nothing of the project."""
        source = open(os.path.join(ROOT, "src", "boot_guard.py")).read()
        assert "from ." not in source and "import src" not in source

    def test_start_sh_counts_before_it_touches_anything(self):
        """Run for real in `tests/test_start_script.py`; here, that nothing —
        not even a definition — comes before it."""
        source = open(os.path.join(ROOT, "start.sh")).read()
        guarded = source.index('"$guard_file" begin')
        assert guarded < source.index("ok()")
        assert "NMESH_BOOT_COUNTED=1" in source[guarded:source.index("ok()")]

    def test_the_launcher_counts_a_start_start_sh_did_not(self, tmp_path,
                                                          monkeypatch):
        """A re-exec after an update runs the launcher without start.sh, and
        must be counted; a start start.sh already counted must not be twice."""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "nmesh_node_for_guard", os.path.join(ROOT, "scripts", "nmesh_node.py"))
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        root = _updated(tmp_path, monkeypatch)
        monkeypatch.setattr(launcher, "ROOT", str(root))
        monkeypatch.setenv("NMESH_BOOT_COUNTED", "1")
        launcher._count_this_start()
        assert guard.trial(str(root))["boots"] == 0
        assert "NMESH_BOOT_COUNTED" not in os.environ
        launcher._count_this_start()
        assert guard.trial(str(root))["boots"] == 1


class TestTheUpdaterOfThoseNodes:
    """What 0.4.x does with the version it installs, before the guard has it."""

    def _install(self, tmp_path, files):
        root = tmp_path / "install"
        _tree(root, "old")
        (root / ".venv").mkdir()
        (root / ".venv" / "marker").write_text("venv")
        return root, lambda: old_updater.apply_files_sync(files, "9.9.9", root=str(root))

    def test_this_very_tree_is_one_it_accepts(self, tmp_path):
        """The first step out of 0.4.x: what is shipped now starts for the check
        that updater makes, moves in whole, and goes on trial."""
        here = pathlib.Path(ROOT)
        files = {str(path.relative_to(here)): path.read_bytes()
                 for name in guard.REPLACE_ENTRIES if name != "Docs"
                 for path in [here / name, *(here / name).rglob("*")]
                 if path.is_file() and "__pycache__" not in path.parts}
        root, install = self._install(tmp_path, files)
        install()
        assert (root / "src" / "boot.py").read_bytes() == files["src/boot.py"]
        assert os.access(root / "start.sh", os.X_OK)
        assert guard.trial(str(root))["version"] == "9.9.9"
        assert guard.trial(str(root))["boots"] == 0     # a check is not a start

    def test_what_makes_this_node_is_not_a_release(self, tmp_path, monkeypatch):
        monkeypatch.setattr(old_updater, "preflight", lambda _root: "")
        root, install = self._install(tmp_path, {
            "src/node.py": b"new", "start.sh": b"new", "data/node.key": b"THEIRS",
            "data/extra": b"planted", ".venv/marker": b"theirs"})
        install()
        assert (root / "src" / "node.py").read_text() == "new"
        assert (root / "data" / "node.key").read_text() == "IDENTITY"
        assert (root / ".venv" / "marker").read_text() == "venv"
        assert os.listdir(root / "data") == ["node.key"]
        assert not (root / ".nmesh-update").exists()

    def test_a_swap_that_fails_is_undone_on_the_spot(self, tmp_path, monkeypatch):
        monkeypatch.setattr(old_updater, "preflight", lambda _root: "")
        root, install = self._install(tmp_path, {
            "src/node.py": b"new", "start.sh": b"new", "scripts/x.py": b"new"})
        real, failed = old_updater.shutil.move, []

        def move(source, target):
            if ".nmesh-update" in str(source) and source.endswith("scripts") and not failed:
                failed.append(source)
                raise OSError("disk full")
            return real(source, target)
        monkeypatch.setattr(old_updater.shutil, "move", move)
        with pytest.raises(old_updater.UpdateError, match="disk full"):
            install()
        assert (root / "src" / "node.py").read_text() == "old node\n"
        assert not (root / "scripts").exists()
        # Said to whoever asked: nothing is left for the next start to undo.
        assert guard.trial(str(root)) is None and guard.take_note(str(root)) is None

    def test_a_tree_that_does_not_start_never_moves_in(self, tmp_path):
        root, install = self._install(tmp_path, {
            "src/node.py": b"new", "start.sh": b"new",
            "scripts/nmesh_node.py": b"raise SystemExit('no such module')"})
        with pytest.raises(old_updater.PreflightError, match="no such module"):
            install()
        assert (root / "src" / "node.py").read_text() == "old node\n"
        assert guard.trial(str(root)) is None


def test_start_sh_goes_back_when_src_went_with_the_installation(tmp_path):
    """The guard lives in what the swap moves; its copy does not."""
    root = tmp_path / "install"
    (root / "src").mkdir(parents=True)
    (root / "src" / "mark").write_text("old")
    with open(os.path.join(ROOT, "start.sh")) as source:
        (root / "start.sh").write_text(source.read())
    old_updater.start_swap(str(root), "2.0.0", "1.0.0")
    (root / guard.BACKUP_DIR).mkdir()
    os.replace(root / "src", root / guard.BACKUP_DIR / "src")
    # The restored script is replaced by one that only says it was run.
    (root / guard.BACKUP_DIR / "start.sh").write_text("echo went back\n")
    result = subprocess.run(["bash", str(root / "start.sh")], timeout=60,
                            capture_output=True, text=True, cwd=root)
    assert result.stdout.splitlines()[-1] == "went back"
    assert (root / "src" / "mark").read_text() == "old"

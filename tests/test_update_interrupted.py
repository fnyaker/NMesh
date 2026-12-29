"""
An installation cut at any instant, repeated, or run twice at once.

The promise (`src/updater.py`, `src/boot_guard.py`): whatever happens while the
tree is being replaced, the next start finds a whole tree, old or new, never a
mixture and never nothing; and the version to go back to is always the last one
that proved itself.
"""
import os
import threading

import pytest

from src import boot_guard as guard
from src import safe_file, updater

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUARD = open(os.path.join(ROOT, "src", "boot_guard.py"), "rb").read()


@pytest.fixture(autouse=True)
def _installable(monkeypatch):
    monkeypatch.setattr(updater, "updatable", lambda: (True, ""))
    monkeypatch.setattr(updater, "preflight", lambda _root: "")


def _release(label, extra=()):
    files = {"src/node.py": label.encode(), "src/boot_guard.py": GUARD,
             "start.sh": label.encode(), "requirements.txt": label.encode()}
    files.update({name: label.encode() for name in extra})
    return files


def _installed(tmp_path, label="good"):
    root = tmp_path / "install"
    root.mkdir()
    updater._write_files(_release(label), str(root))
    (root / "data").mkdir()
    (root / "data" / "node.key").write_text("IDENTITY")
    return root


def _install(root, label, extra=(), **kwargs):
    return updater.apply_files_sync(_release(label, extra), label,
                                    root=str(root), **kwargs)


def _labels(root):
    """What each piece of the tree is, `None` where there is nothing."""
    return {name: (root / name).read_text() if (root / name).exists() else None
            for name in ("src/node.py", "start.sh", "requirements.txt",
                         "scripts/extra.py")}


def _whole(label, extra=None):
    return {"src/node.py": label, "start.sh": label, "requirements.txt": label,
            "scripts/extra.py": extra}


def _next_start(root):
    """What `start.sh` does first, with whichever guard is there to run."""
    assert (root / "start.sh").exists() or (root / guard.GUARD_COPY).exists()
    assert ((root / "src" / "boot_guard.py").exists()
            or (root / guard.GUARD_COPY).read_bytes() == GUARD)
    return guard.begin(str(root))


# Every call through which the swap changes the disk.
_STEPS = (("shutil", "move"), ("shutil", "copyfile"), ("shutil", "rmtree"),
          ("os", "replace"), ("os", "unlink"), ("os", "fsync"))


def _cut_at(step, action):
    """Run ``action`` in a child that dies, like a power cut, at one step.
    Returns whether it got that far."""
    pid = os.fork()
    if pid == 0:
        try:
            left = [step]
            for module, name in _STEPS:
                target = getattr(updater, module)
                real = getattr(target, name)

                def dying(*args, _real=real, **kwargs):
                    left[0] -= 1
                    if left[0] < 0:
                        os._exit(9)
                    return _real(*args, **kwargs)
                setattr(target, name, dying)
            action()
            os._exit(0)
        except BaseException:
            os._exit(1)
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert status in (0, 9)
    return status == 9


class TestAPowerCut:
    @pytest.mark.parametrize("on_trial", [False, True])
    def test_at_every_instant_leaves_a_whole_tree(self, tmp_path, on_trial):
        """``on_trial``: a second install over one that never proved itself."""
        step, outcomes = 0, set()
        while True:
            home = tmp_path / str(step)
            home.mkdir()
            root = _installed(home)
            if on_trial:
                _install(root, "bad")
            cut = _cut_at(step, lambda: _install(root, "new", ["scripts/extra.py"]))
            _next_start(root)
            found = _labels(root)
            allowed = [_whole("good"), _whole("new", "new")]
            if on_trial:
                allowed.append(_whole("bad"))
            assert found in allowed, (step, found)
            assert (root / "data" / "node.key").read_text() == "IDENTITY"
            outcomes.add(found["start.sh"])
            # And the install that was cut can simply be asked for again.
            _install(root, "later")
            assert _labels(root)["src/node.py"] == "later"
            if not cut:
                break
            step += 1
        assert step > 20 and outcomes >= {"good", "new"}

    def test_during_the_way_back_too(self, tmp_path):
        step = 0
        while True:
            home = tmp_path / str(step)
            home.mkdir()
            root = _installed(home)
            _install(root, "bad", ["scripts/extra.py"])
            for _ in range(guard.MAX_TRIAL_BOOTS):
                guard.begin(str(root))
            cut = _cut_at(step, lambda: guard.begin(str(root)))
            _next_start(root)
            assert _labels(root) == _whole("good"), step
            # Said, and said right, whenever it was cut: this is what stops the
            # version from being installed again on its own.
            note = guard.take_note(str(root))
            assert note["version"] == "bad" and note["restored"], step
            assert not note["interrupted"]
            if not cut:
                break
            step += 1
        assert step > 8

    def test_a_cut_installation_says_so_and_is_not_a_bad_version(self, tmp_path):
        root = _installed(tmp_path)
        guard.start_swap(str(root), "new", "good")
        (root / guard.BACKUP_DIR).mkdir()
        os.replace(root / "src", root / guard.BACKUP_DIR / "src")
        assert _next_start(root) == guard.ROLLED_BACK
        note = guard.take_note(str(root))
        assert note["interrupted"] and "interrupted" in note["reason"]

    def test_still_so_when_the_way_back_is_cut_as_well(self, tmp_path):
        root = _installed(tmp_path)
        guard.start_swap(str(root), "new", "good")
        (root / guard.BACKUP_DIR).mkdir()
        os.replace(root / "src", root / guard.BACKUP_DIR / "src")
        (root / guard.BACKUP_DIR / "start.sh").write_text("good")
        assert _cut_at(9, lambda: guard.begin(str(root)))
        assert guard.trial(str(root))["state"] == guard.ROLLING_BACK
        _next_start(root)
        assert _labels(root) == _whole("good")
        assert guard.take_note(str(root))["interrupted"]

    def test_an_older_failure_is_not_mixed_with_this_one(self, tmp_path):
        root = _installed(tmp_path)
        (root / guard.FAILED_DIR / "Docs").mkdir(parents=True)
        _install(root, "bad")
        for _ in range(guard.MAX_TRIAL_BOOTS + 1):
            guard.begin(str(root))
        assert (root / guard.FAILED_DIR / "src").exists()
        assert not (root / guard.FAILED_DIR / "Docs").exists()

    def test_a_node_that_went_on_running_finishes_it_before_the_next(
            self, tmp_path):
        """The way back is there and nothing restarted: the half-moved tree must
        not be taken for the one to go back to."""
        root = _installed(tmp_path)
        guard.start_swap(str(root), "half", "good")
        (root / guard.BACKUP_DIR).mkdir()
        os.replace(root / "src", root / guard.BACKUP_DIR / "src")
        _install(root, "next")
        assert _labels(root) == _whole("next")
        for _ in range(guard.MAX_TRIAL_BOOTS + 1):
            guard.begin(str(root))
        assert _labels(root) == _whole("good")

    def test_what_moves_is_on_the_disk_and_written_down_first(self, tmp_path,
                                                              monkeypatch):
        root, events = _installed(tmp_path), []
        real_sync, real_move = os.fsync, updater.shutil.move

        def sync(descriptor):
            events.append(os.path.basename(
                os.readlink(f"/proc/self/fd/{descriptor}")))
            return real_sync(descriptor)

        def move(source, target):
            events.append("MOVE")
            return real_move(source, target)
        monkeypatch.setattr(os, "fsync", sync)
        monkeypatch.setattr(updater.shutil, "move", move)
        _install(root, "new")
        first, last = events.index("MOVE"), len(events) - events[::-1].index("MOVE")
        before, after = events[:first], events[last:]
        assert {"node.py", "start.sh", "src", "tree", "install"} <= set(before)
        assert any(name.startswith(guard.TRIAL_FILE) for name in before)
        assert guard.BACKUP_DIR in after and "install" in after
        assert any(name.startswith(guard.TRIAL_FILE) for name in after)

    def test_the_bytecode_is_ready_and_names_the_real_place(self, tmp_path):
        root = _installed(tmp_path)
        _install(root, "label = 1")
        (compiled,) = (root / "src" / "__pycache__").glob("node.*.pyc")
        assert str(root / "src" / "node.py").encode() in compiled.read_bytes()

    def test_a_start_while_an_installation_runs_touches_nothing(self, tmp_path):
        root = _installed(tmp_path)
        guard.start_swap(str(root), "new", "good")
        (root / guard.BACKUP_DIR).mkdir()
        os.replace(root / "src", root / guard.BACKUP_DIR / "src")
        with safe_file.FileLock(str(root / guard.UPDATE_LOCK)):
            assert guard.begin(str(root)) == guard.NOT_ON_TRIAL
            assert not (root / "src").exists()
        assert guard.begin(str(root)) == guard.ROLLED_BACK


class TestInstallingTwice:
    def test_the_way_back_is_the_last_version_that_worked(self, tmp_path):
        root = _installed(tmp_path)
        _install(root, "bad1", ["scripts/extra.py"])
        _install(root, "bad2")
        for _ in range(guard.MAX_TRIAL_BOOTS + 1):
            guard.begin(str(root))
        assert _labels(root) == _whole("good")

    def test_a_piece_only_the_second_one_brings_is_kept_if_the_good_one_had_it(
            self, tmp_path):
        root = _installed(tmp_path)
        (root / "Docs").write_text("good docs")
        _install(root, "bad1")                       # says nothing about Docs
        _install(root, "bad2", ["Docs"])
        for _ in range(guard.MAX_TRIAL_BOOTS + 1):
            guard.begin(str(root))
        assert (root / "Docs").read_text() == "good docs"

    def test_once_proved_it_becomes_the_way_back(self, tmp_path):
        root = _installed(tmp_path)
        _install(root, "better")
        guard.confirm(str(root))
        _install(root, "bad")
        for _ in range(guard.MAX_TRIAL_BOOTS + 1):
            guard.begin(str(root))
        assert _labels(root) == _whole("better")

    def test_at_the_same_time_only_one_runs(self, tmp_path, monkeypatch):
        root = _installed(tmp_path)
        inside, leave = threading.Event(), threading.Event()

        def slow(_root):
            inside.set()
            assert leave.wait(20)
            return ""
        monkeypatch.setattr(updater, "preflight", slow)
        first = threading.Thread(target=_install, args=(root, "one"))
        first.start()
        assert inside.wait(20)
        with pytest.raises(updater.UpdateError, match="still running"):
            _install(root, "two")
        leave.set()
        first.join(20)
        assert _labels(root) == _whole("one")

    def test_the_version_waiting_to_prove_itself_is_named(self, tmp_path):
        root = _installed(tmp_path)
        assert updater.pending_version(str(root)) == ""
        _install(root, "new")
        assert updater.pending_version(str(root)) == "new"
        guard.confirm(str(root))
        assert updater.pending_version(str(root)) == ""


class TestWhatCountsAsAFailedStart:
    def test_stopping_on_purpose_does_not(self, tmp_path):
        root = _installed(tmp_path)
        _install(root, "new")
        guard.clean_stop(str(root))            # the version that installed it
        assert guard.trial(str(root))["boots"] == 0
        for _ in range(guard.MAX_TRIAL_BOOTS * 3):
            assert guard.begin(str(root)) == guard.ON_TRIAL
            guard.clean_stop(str(root))
        assert _labels(root) == _whole("new")

    def test_a_clean_stop_does_not_undo_giving_up(self, tmp_path):
        root = _installed(tmp_path)
        _install(root, "new", needs_link=True)
        assert guard.trial(str(root))["needs_link"] is True
        guard.begin(str(root))
        assert guard.give_up(str(root), "it never found the mesh again")
        for _ in range(3):
            guard.clean_stop(str(root))
        assert guard.begin(str(root)) == guard.ROLLED_BACK
        assert guard.take_note(str(root))["reason"] == "it never found the mesh again"
        assert not guard.give_up(str(root), "again")

"""The one way state reaches the disk (src/safe_file.py)."""
import os
import subprocess
import sys

import pytest

from src import safe_file


def test_short_writes_are_completed(tmp_path, monkeypatch):
    real = os.write
    monkeypatch.setattr(safe_file.os, "write",
                        lambda fd, data: real(fd, bytes(data[:7])))
    path = tmp_path / "state"
    safe_file.write_atomic(str(path), b"x" * 100)
    assert path.read_bytes() == b"x" * 100


def test_a_full_disk_leaves_the_old_file_and_no_litter(tmp_path, monkeypatch):
    path = tmp_path / "state"
    path.write_bytes(b"good")
    real, calls = os.write, []

    def full(fd, data):
        calls.append(1)
        if len(calls) > 1:
            raise OSError(28, "No space left on device")
        return real(fd, bytes(data[:3]))
    monkeypatch.setattr(safe_file.os, "write", full)
    with pytest.raises(OSError):
        safe_file.write_atomic(str(path), b"replacement")
    assert path.read_bytes() == b"good"
    assert os.listdir(tmp_path) == ["state"]


def test_a_write_that_makes_no_progress_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_file.os, "write", lambda fd, data: 0)
    with pytest.raises(OSError):
        safe_file.write_atomic(str(tmp_path / "state"), b"data")


def test_the_bytes_reach_the_disk_before_the_rename(tmp_path, monkeypatch):
    order = []
    real_sync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(safe_file.os, "fsync",
                        lambda fd: (order.append("sync"), real_sync(fd))[1])
    monkeypatch.setattr(safe_file.os, "replace",
                        lambda a, b: (order.append("rename"), real_replace(a, b))[1])
    safe_file.write_atomic(str(tmp_path / "state"), b"data")
    assert order == ["sync", "rename", "sync"]


def test_mode_is_private_by_default_and_symlinks_are_followed(tmp_path):
    real = tmp_path / "real"
    real.write_bytes(b"old")
    link = tmp_path / "link"
    link.symlink_to(real)
    safe_file.write_atomic(str(link), "new")
    assert link.is_symlink() and real.read_bytes() == b"new"
    assert real.stat().st_mode & 0o777 == 0o600


def test_absent_and_unreadable_are_different_answers(tmp_path):
    assert safe_file.read(str(tmp_path / "nothing"), 10) is None
    with pytest.raises(OSError):
        safe_file.read(str(tmp_path), 10)          # a directory: exists, unreadable
    (tmp_path / "big").write_bytes(b"x" * 11)
    with pytest.raises(ValueError):
        safe_file.read(str(tmp_path / "big"), 10)
    (tmp_path / "exact").write_bytes(b"x" * 10)
    assert safe_file.read(str(tmp_path / "exact"), 10) == b"x" * 10


def test_a_damaged_file_is_kept_and_copies_are_bounded(tmp_path):
    path = tmp_path / "state"
    for index in range(safe_file.MAX_DAMAGED_COPIES + 2):
        path.write_text(str(index))
        assert safe_file.set_aside(str(path)) is not None
        assert not path.exists()
    kept = sorted(p.read_text() for p in tmp_path.iterdir())
    assert kept == ["2", "3", "4"]
    assert safe_file.set_aside(str(path)) is None


def test_one_node_per_identity(tmp_path):
    code = ("import sys; from src import safe_file\n"
            "try: safe_file.lock_instance(sys.argv[1]); print('free')\n"
            "except safe_file.AlreadyLocked: print('held')")

    def other():
        return subprocess.run([sys.executable, "-c", code, str(tmp_path)],
                              capture_output=True, text=True).stdout.split()[-1]
    lock = safe_file.lock_instance(str(tmp_path))
    assert other() == "held"
    with pytest.raises(safe_file.AlreadyLocked):
        safe_file.lock_instance(str(tmp_path))
    lock.release()
    assert other() == "free"


def test_what_a_power_cut_left_is_cleared_and_nothing_else(tmp_path, monkeypatch):
    path = tmp_path / "node.key"
    monkeypatch.setattr(safe_file.os, "replace", lambda *_a: os._exit(9))
    child = os.fork()
    if child == 0:
        safe_file.write_atomic(str(path), b"half a key")
        os._exit(0)
    os.waitpid(child, 0)
    (left,) = os.listdir(tmp_path)
    keep = {"node.key", "node.key.tmp", ".hidden", "notes.12345678.tmp"}
    for name in keep:
        (tmp_path / name).write_text("mine")
    safe_file.clear_unfinished(str(tmp_path))
    assert left not in os.listdir(tmp_path)
    assert set(os.listdir(tmp_path)) == keep
    safe_file.clear_unfinished(str(tmp_path / "nowhere"))

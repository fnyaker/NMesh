"""An app update is the old version or the new one, never what a failure left."""
import os

import pytest

from src.app_catalog import InstalledApps

APP = "a" * 16


def _held(tmp_path):
    root = tmp_path / "apps" / APP
    return {str(p.relative_to(root)): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def _apps(tmp_path):
    return InstalledApps(str(tmp_path / "installed.json"), str(tmp_path / "apps"))


def test_an_update_replaces_every_file(tmp_path):
    apps = _apps(tmp_path)
    apps.write_files(APP, {"main.py": b"1", "gone.py": b"1"})
    apps.write_files(APP, {"main.py": b"2", "lib/new.py": b"2"})
    assert _held(tmp_path) == {"main.py": b"2", os.path.join("lib", "new.py"): b"2"}
    assert os.listdir(tmp_path / "apps") == [APP]


def test_one_that_fails_leaves_the_version_that_was_there(tmp_path):
    apps = _apps(tmp_path)
    apps.write_files(APP, {"main.py": b"1", "lib.py": b"1"})
    with pytest.raises(TypeError):
        apps.write_files(APP, {"main.py": b"2", "lib.py": None})
    assert _held(tmp_path) == {"main.py": b"1", "lib.py": b"1"}


def test_one_cut_between_the_two_is_put_back_at_the_next_start(tmp_path):
    apps = _apps(tmp_path)
    apps.write_files(APP, {"main.py": b"1"})
    apps.record({"app_id": APP, "name": "x"})
    os.replace(tmp_path / "apps" / APP, tmp_path / "apps" / (APP + ".old"))
    _apps(tmp_path)
    assert _held(tmp_path) == {"main.py": b"1"}

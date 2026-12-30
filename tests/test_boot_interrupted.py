"""
The step of `src/boot.py`, killed at every change it makes to the disk.

The promise (`Docs/Architecture/updates.md`): whatever the instant, the next
start finds one whole version, old or new, and a decision once written is
carried through, never half remembered.
"""
import contextlib
import os

import pytest

from src import boot
from tests.boot_world import World, files, killed_at, write_tree


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """Counted like the rest, without waiting for this machine's disks."""
    monkeypatch.setattr(os, "sync", lambda: None)
    monkeypatch.setattr(os, "fsync", lambda _descriptor: None)


def _each_instant(tmp_path, prepare, action, check, least):
    step, seen = 0, set()
    while True:
        home = tmp_path / str(step)
        home.mkdir()
        world = World(home)
        prepare(world)
        cut = killed_at(step, lambda: action(world))
        seen.add(check(world, step))
        if not cut:
            break
        step += 1
    assert step >= least, step
    return seen


def _installable(world, after):
    """Nothing of the cut stands in the way of the next installation."""
    assert world.install("0.9.0") == boot.ON_TRIAL
    assert world.whole() == "0.9.0"
    assert boot._version_in(world.previous()) == after


class TestAPowerCut:
    def test_during_an_installation(self, tmp_path):
        def prepare(world):
            world.fresh("0.4.0").step()
            world.install("0.5.0")
            world.confirm()
            world.step()
            world.request_install(*world.package("0.6.0", requirements="new\n"), "0.6.0")

        def check(world, step):
            found = world.start()
            state = world.state()
            assert state["switch"] is None
            assert boot._version_in(world.previous()) == (
                "0.5.0" if found == "0.6.0" else "0.4.0"), step
            if found == "0.6.0":
                assert state["trial"]["from"] == world.previous()
            else:
                # Asked for once, tried once, and said.
                assert found == "0.5.0" and state["trial"] is None
                assert state["last"]["version"] in ("0.5.0", "0.6.0")
            world.confirm()
            world.step()
            _installable(world, found)
            return found
        assert _each_instant(tmp_path, prepare, World.step, check, 45) == {"0.5.0", "0.6.0"}

    @pytest.mark.parametrize("asked", [False, True])
    def test_on_the_way_back(self, tmp_path, asked):
        def prepare(world):
            world.fresh("0.5.0")
            world.install("0.6.0")
            if asked:
                world.request_rollback()
            else:
                for _ in range(boot.MAX_TRIAL_BOOTS - 1):
                    world.step()

        def check(world, step):
            found = world.start()
            # A request cut before it was written down is lost, and asked again.
            if asked and found == "0.6.0":
                world.request_rollback()
                found = world.start()
            assert found == "0.5.0", step
            state = world.state()
            assert state["trial"] is state["switch"] is None
            assert [entry["version"] for entry in state["refused"]] == ["0.6.0"]
            assert state["last"]["outcome"] == "rolled_back"
            _installable(world, found)
            return found
        _each_instant(tmp_path, prepare, World.step, check, 15)

    def test_while_the_old_layout_is_taken_over(self, tmp_path):
        def prepare(world):
            write_tree(world.prefix, {**files("0.4.120"), ".venv/bin/python": "",
                                      "_oqs/lib/liboqs.so": "", "data/node.key": "IDENTITY"})

        def check(world, step):
            assert world.whole() == "0.4.120", step
            world.adopt()
            assert world.start() == "0.4.120"
            assert os.path.exists(world._path("current", ".env", "oqs", "lib", "liboqs.so"))
            assert open(world._path("data", "node.key")).read() == "IDENTITY"
            _installable(world, "0.4.120")
            return "0.4.120"
        _each_instant(tmp_path, prepare, World.adopt, check, 30)

    def test_during_a_first_installation(self, tmp_path):
        """Nothing to go back to: what is cut is simply run again."""
        def check(world, _step):
            world.step()
            world.fresh("0.5.0")
            assert world.start() == "0.5.0"
            return True
        _each_instant(tmp_path, lambda _world: None, World.fresh, check, 25)

    def test_while_a_proven_version_replaces_the_entry_points(self, tmp_path):
        def prepare(world):
            world.fresh("0.5.0")
            world.install("0.6.0")
            world.confirm()

        def check(world, _step):
            assert world.start() == "0.6.0"
            for name, source in (("boot.py", "src/boot.py"), ("start.sh", "scripts/entry.sh")):
                assert open(world._path(name)).read() == files("0.6.0")[source]
            assert world.state()["last"]["outcome"] == "proven"
            return True
        _each_instant(tmp_path, prepare, World.step, check, 10)

    def test_a_cut_installation_is_said_and_not_refused(self, tmp_path):
        world = World(tmp_path).fresh("0.5.0")
        world.request_install(*world.package("0.6.0"), "0.6.0")

        def cut(*_args):
            os._exit(9)
        pid = os.fork()
        if pid == 0:
            world._prepare = cut
            world.step()
            os._exit(1)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
        assert world.start() == "0.5.0"
        assert world.status()["reason"] == "it was interrupted"
        assert world.status()["refused"] == []

    def test_a_half_removed_version_is_not_taken_for_one(self, tmp_path, monkeypatch):
        """The same package, prepared, dropped by a step that is cut, and asked
        for again."""
        # A directory is listed in the order its disk likes. The worst one: its
        # mark comes last.
        real = os.scandir

        @contextlib.contextmanager
        def mark_last(path="."):
            with real(path) as entries:
                yield iter(sorted(entries, key=lambda entry: entry.name == ".ready"))
        monkeypatch.setattr(os, "scandir", mark_last)
        world = World(tmp_path).fresh("0.5.0")
        world.step()                    # what a step sets aside is there already
        prepared = world.prepare(*world.package("0.6.0"))
        assert killed_at(2, world._tidy)
        assert not world._ready(prepared)
        assert world.install("0.6.0") == boot.ON_TRIAL
        assert world.whole() == "0.6.0"

    def test_a_rebuilt_environment_that_is_cut_gives_the_old_one_back(self, tmp_path):
        def check(world, _step):
            world.step()
            assert world.whole() == "0.5.0"
            return True
        _each_instant(tmp_path, World.fresh, lambda world: world._set_environment(
            world.tree(world.current()), fresh=True), check, 8)

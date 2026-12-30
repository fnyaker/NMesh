"""Which version runs (`src/boot.py`, `scripts/entry.sh`): installing, proving,
going back, and what a hostile data directory gets out of it: nothing."""
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

import pytest

from src import boot
from tests.boot_world import ROOT, World, files, write_tree

NODE = 65534                        # an account that owns nothing here


@pytest.fixture
def world(tmp_path):
    return World(tmp_path).fresh("0.5.0")


def _names(world, directory):
    return sorted(os.listdir(world._path(directory)))


class TestInstalling:
    def test_beside_then_on_trial(self, world):
        first = world.current()
        assert world.install("0.6.0", needs_link=True) == boot.ON_TRIAL
        assert world.whole() == "0.6.0" and world.previous() == first
        trial = world.trial()
        assert (trial["from"], trial["boots"], trial["needs_link"]) == (first, 1, True)
        assert not os.path.exists(os.path.join(world.data, "update", "request.json"))
        status = world.status()
        assert (status["state"], status["previous"], status["can_rollback"]) == (
            "trial", "0.5.0", True)

    def test_the_first_version_has_nothing_to_be_on_trial_against(self, world):
        assert world.step() == boot.PROVEN
        assert world.status() == {
            "version": "0.5.0", "state": "proven", "reason": "", "previous": None,
            "can_rollback": False, "owner": "node", "refused": []}

    def test_an_environment_is_made_only_when_a_dependency_moved(self, world):
        world.install("0.6.0")
        assert len(world.built) == 1
        world.confirm()
        world.install("0.7.0", requirements="more\n")
        assert len(world.built) == 2
        world.confirm()
        world.step()
        assert len(_names(world, "envs")) == 2
        world.install("0.8.0", requirements="more\n")
        world.confirm()
        world.step()
        assert len(_names(world, "envs")) == 1 and len(_names(world, "versions")) == 2

    def test_what_a_person_or_a_node_may_install(self, world):
        with pytest.raises(boot.UpdateError, match="no key"):
            world.prepare(*world.package("0.6.0", accepted=0))
        with pytest.raises(boot.UpdateError, match="no key"):       # another was accepted
            world.prepare(*world.package("0.6.0", accepted=0), "cd" * 32)
        with pytest.raises(boot.UpdateError, match="no key"):       # and none names none
            world.prepare(*world.package("0.6.0", accepted=0, release_id=""), "")
        with pytest.raises(boot.UpdateError, match="more accepted"):
            world.prepare(*world.package("0.6.0"), person=False)
        with pytest.raises(boot.UpdateError, match="more accepted"):    # nobody accepts here
            world.prepare(*world.package("0.6.0", accepted=0), "ab" * 32, person=False,
                          signatures=1)
        with pytest.raises(boot.UpdateError, match="not newer"):
            world.prepare(*world.package("0.4.0"))
        assert _names(world, "versions") == [world.current()]
        assert world.prepare(*world.package("0.6.0", accepted=0), "ab" * 32)
        assert world.prepare(*world.package("0.6.0", accepted=2), person=False)
        assert world.prepare(*world.package("0.6.1"), person=False, signatures=1)

    def test_two_programs_of_one_number(self, world):
        """Somebody else's 0.5.0: a person may want it, a node never on its own."""
        other = world.package("0.5.0", label="another", accepted=2)
        with pytest.raises(boot.UpdateError, match="not newer"):
            world.prepare(*other, person=False)
        assert world.prepare(*other).startswith("0.5.0-") and \
            world.prepare(*other) != world.current()

    def test_the_step_decides_again(self, world):
        """The node may have written any request."""
        paths = world.package("0.6.0", accepted=1)
        world.prepare = lambda *_args, **_kwargs: None
        world.request_install(*paths, "0.6.0", person=False)
        world.step()
        assert world.whole() == "0.5.0" and "more accepted" in world.status()["reason"]

    def test_what_fails_changes_nothing_and_says_why(self, world):
        for fails, words in (("build", "no network"), ("try", "ImportError")):
            world.fails = fails
            before = world.current(), world.previous()
            with pytest.raises(boot.UpdateError, match=words) as caught:
                world.prepare(*world.package("0.6.0", requirements=fails))
            assert caught.value.refuse
            assert (world.current(), world.previous()) == before
            assert _names(world, "versions") == [world.current()]
            world.step()
            assert len(_names(world, "envs")) == 1
        # And never again without a person.
        assert world.is_refused("0.6.0-" + "0" * 12, "0.6.0")
        world.fails = ""
        with pytest.raises(boot.UpdateError, match="already failed"):
            world.prepare(*world.package("0.6.0", accepted=2), person=False)
        assert world.install("0.6.0") == boot.ON_TRIAL

    def test_a_tree_that_is_not_what_it_says(self, world):
        lying = world.package("0.6.0")
        with open(lying[1]) as handle:
            content = json.load(handle)
        for name, text in (("src/version.py", '__version__ = "0.7.0"\n'), ("src/boot.py", None)):
            changed = {key: value for key, value in content.items() if key != name}
            if text:
                changed[name] = text
            with open(lying[1], "w") as handle:
                json.dump(changed, handle)
            with pytest.raises(boot.UpdateError, match="not a whole"):
                world.prepare(*lying)

    def test_during_a_trial_the_way_back_stays_the_proven_one(self, world):
        proven = world.current()
        world.install("0.6.0")
        abandoned = world.current()
        world.install("0.7.0")
        assert world.previous() == proven and world.whole() == "0.7.0"
        assert world.is_refused(abandoned, "0.6.0")
        for _ in range(boot.MAX_TRIAL_BOOTS):
            world.step()
        assert world.whole() == "0.5.0"

    def test_a_disk_with_no_room(self, world, monkeypatch):
        monkeypatch.setattr(world, "prepare", lambda *_args, **_kwargs: None)
        world.request_install(*world.package("0.6.0"), "0.6.0")
        real = boot._copy_file

        def full(*args, **kwargs):
            real(*args, **kwargs)
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(boot, "_copy_file", full)
        assert world.step() == boot.PROVEN
        assert world.whole() == "0.5.0"
        assert world.status()["reason"] == "No space left on device"
        assert _names(world, "versions") == [world.current()]

    def test_a_disk_with_no_room_even_for_the_state(self, world, monkeypatch):
        world.install("0.6.0")

        def full(*_args):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(boot, "_write", full)
        assert world.step() == boot.ON_TRIAL and world.whole() == "0.6.0"

    def test_a_full_disk_does_not_keep_a_version_that_fails(self, world, monkeypatch):
        world.install("0.6.0")
        write, room = boot._write, world._path(".room")
        assert os.path.getsize(room) == boot.ROOM

        def full(path, *rest):
            if os.path.exists(room):
                raise OSError(28, "No space left on device")
            write(path, *rest)
        monkeypatch.setattr(boot, "_write", full)
        assert [world.start() for _ in range(3)] == ["0.6.0", "0.6.0", "0.5.0"]
        assert world.is_refused("", "0.6.0") and os.path.exists(room)

    def test_the_same_request_twice_is_one_installation(self, world):
        world.install("0.6.0")
        world.install("0.6.0")
        assert world.status()["state"] == "trial"
        assert world.status()["refused"] == []


class TestProving:
    def test_three_starts_that_fail_go_back_and_refuse(self, world):
        proven = world.current()
        world.install("0.6.0")
        failed = world.current()
        assert [world.step() for _ in range(3)] == [
            boot.ON_TRIAL, boot.ON_TRIAL, boot.WENT_BACK]
        assert world.current() == proven and world.previous() is None
        status = world.status()
        assert status["state"] == "rolled_back" and "3 starts" in status["reason"]
        assert status["refused"][0]["version"] == "0.6.0"
        assert world.is_refused(failed, "") and world.is_refused("", "0.6.0")
        assert _names(world, "versions") == [proven]
        assert world.step() == boot.PROVEN

    def test_confirmed_is_proven_at_once_and_for_good(self, world):
        world.step()
        first = open(world._path("boot.py")).read()
        world.install("0.6.0")
        world.step()
        assert open(world._path("boot.py")).read() == first     # not before it is proven
        assert world.confirm()
        assert world.status()["state"] == "proven" and world.trial() is None
        assert not world.confirm() and not world.give_up("too late")
        assert [world.step() for _ in range(5)] == [boot.PROVEN] * 5
        assert world.whole() == "0.6.0"
        assert open(world._path("boot.py")).read() == files("0.6.0")["src/boot.py"]
        assert open(world._path("start.sh")).read() == files("0.6.0")["scripts/entry.sh"]
        assert os.access(world._path("start.sh"), os.X_OK)

    def test_proving_itself_clears_what_was_held_against_it(self, world):
        world.install("0.6.0")
        for _ in range(3):
            world.step()
        assert world.status()["refused"]
        world.install("0.6.0")
        world.confirm()
        world.step()
        assert world.status()["refused"] == []

    def test_a_stop_on_purpose_is_not_a_failed_start(self, world):
        world.install("0.6.0")
        for _ in range(boot.MAX_TRIAL_BOOTS * 3):
            assert world.note_stopped()
            assert world.step() == boot.ON_TRIAL
        assert world.trial()["boots"] == 1

    def test_giving_up_goes_back_at_the_next_start(self, world):
        world.install("0.6.0", needs_link=True)
        assert world.trial()["needs_link"] is True
        assert world.give_up("it never got back on\x1b[31m the mesh")
        world.note_stopped()
        assert world.step() == boot.WENT_BACK and world.whole() == "0.5.0"
        assert world.status()["reason"] == "it never got back on [31m the mesh"

    def test_another_version_cannot_speak_for_this_one(self, world):
        other = world.current()
        world.install("0.6.0")
        world._tell("confirmed", {"id": other})
        assert world.step() == boot.ON_TRIAL and world.trial()["boots"] == 2

    def test_a_note_from_before_does_not_count(self, world):
        world.install("0.6.0")
        world.give_up("bad")
        world.step()
        world.install("0.6.0")
        assert world.step() == boot.ON_TRIAL and world.whole() == "0.6.0"


class TestGoingBack:
    def test_when_asked(self, world):
        world.install("0.6.0")
        world.confirm()
        world.step()
        world._helper = world._set_environment = None        # needs neither
        world.request_rollback()
        assert world.step() == boot.WENT_BACK and world.whole() == "0.5.0"
        with pytest.raises(boot.UpdateError, match="no version to go back"):
            world.request_rollback()

    def test_by_hand(self, world):
        world.install("0.6.0")
        assert world.rollback() is True
        assert world.whole() == "0.5.0" and world.state()["trial"] is None
        with pytest.raises(boot.UpdateError, match="no version to go back"):
            world.rollback()

    def test_with_nothing_to_go_back_to_it_stays(self, world):
        world.install("0.6.0")
        shutil.rmtree(world.tree(world.previous()))
        assert [world.step() for _ in range(5)] == [boot.ON_TRIAL] * 5
        assert world.whole() == "0.6.0" and world.confirm()


class TestNothingPreventsAStart:
    @pytest.mark.parametrize("content", [b"", b"{", b"[]", b"\xff", b"[" * 60000,
                                         b'{"format": 2}', b'{"format": 1, "trial": 3}'])
    def test_a_state_that_cannot_be_read(self, world, content):
        world.install("0.6.0")
        with open(world._path("state.json"), "wb") as handle:
            handle.write(content)
        assert world.step() == boot.PROVEN and world.whole() == "0.6.0"
        assert open(world._path("state.json.damaged"), "rb").read() == content

    def test_a_request_that_makes_no_sense_is_gone_after_one_look(self, world):
        update = os.path.join(world.data, "update")
        os.makedirs(update)
        with open(os.path.join(update, "request.json"), "w") as handle:
            handle.write('{"format": 1, "action": "erase"}')
        assert world.step() == boot.PROVEN
        assert world.status()["reason"] == "unknown action"
        assert os.listdir(update) == []

    def test_a_stage_that_breaks_does_not_take_the_others_with_it(self, world, monkeypatch):
        stages, ran = ("_take_over", "_settle", "_serve", "_count",
                       "_repair_environment", "_tidy"), []
        for name in stages:
            def broken(_name=name):
                ran.append(_name)
                raise RuntimeError("unexpected")
            broken.__name__ = name
            monkeypatch.setattr(world, name, broken)
        assert world.step() == boot.PROVEN and world.whole() == "0.5.0"
        assert ran == list(stages)

    def test_a_current_that_names_nothing(self, world):
        world.install("0.6.0")
        world.confirm()
        world.step()
        shutil.rmtree(world.tree(world.current()))
        assert world.start() == "0.5.0"

    def test_an_environment_the_system_broke_is_made_again(self, world):
        python = world._python(world.current())
        os.unlink(python)
        os.symlink("/nonexistent/python3.12", python)
        assert world.start() == "0.5.0" and len(world.built) == 2

    @pytest.mark.parametrize("kept", (True, False))
    def test_an_environment_whose_rebuild_was_cut(self, world, kept):
        """Its first half loads, so trying it says nothing."""
        env_dir = os.path.realpath(os.path.join(world.tree(world.current()), ".env"))
        if kept:
            shutil.copytree(env_dir, env_dir + ".old", symlinks=True)
        os.unlink(os.path.join(env_dir, ".ready"))
        assert world.start() == "0.5.0" and len(world.built) == (1 if kept else 2)
        assert os.path.isfile(os.path.join(env_dir, ".ready"))

    def test_or_kept_when_it_cannot_be(self, world):
        python = world._python(world.current())
        os.unlink(python)
        os.symlink("/nonexistent/python3.12", python)
        world.fails = "build"
        assert world.step() == boot.PROVEN
        assert os.path.islink(python) and len(_names(world, "envs")) == 1

    def test_while_somebody_installs(self, world, monkeypatch):
        monkeypatch.setattr(boot, "LOCK_WAIT", 0.2)
        with world._locked(0):
            assert World(world.home).step() == boot.PROVEN
            with pytest.raises(boot.UpdateError, match="still running"):
                world.prepare(*world.package("0.6.0"))

    def test_two_steps_at_once_serve_a_request_once(self, world):
        world.request_install(*world.package("0.6.0"), "0.6.0")
        others = [World(world.home) for _ in range(4)]
        threads = [threading.Thread(target=other.step) for other in others]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert sum("0.6.0 is installed" in line for other in others
                   for line in other.said) == 1
        # Every one counted, or found the starts used up and went back.
        assert world.whole() in ("0.5.0", "0.6.0") and world.state()["switch"] is None


class TestAHostileDataDirectory:
    """What the node's account leaves where root reads."""

    def _update(self, world):
        path = os.path.join(world.data, "update")
        os.makedirs(path, exist_ok=True)
        return path

    def test_links_and_pipes_are_not_followed(self, world):
        update = self._update(world)
        secret = os.path.join(world.home, "secret.json")
        with open(secret, "w") as handle:
            json.dump({"format": 1, "action": "rollback"}, handle)
        world.install("0.6.0")
        os.symlink(secret, os.path.join(update, "request.json"))
        os.mkfifo(os.path.join(update, "confirmed"))
        started = time.monotonic()
        assert world.step() == boot.ON_TRIAL and world.whole() == "0.6.0"
        assert time.monotonic() - started < 5
        assert os.path.exists(secret) and "confirmed" not in os.listdir(update)

    def test_nor_a_linked_directory(self, world):
        world.request_install(*world.package("0.6.0"), "0.6.0")
        update = self._update(world)
        os.rename(os.path.join(update, "package"), os.path.join(world.home, "elsewhere"))
        os.symlink(os.path.join(world.home, "elsewhere"), os.path.join(update, "package"))
        world.step()
        assert world.whole() == "0.5.0" and "no readable" in world.status()["reason"]
        os.rename(update, os.path.join(world.home, "moved"))
        os.symlink(os.path.join(world.home, "moved"), update)
        assert world._update_dir() is None

    def test_a_request_that_cannot_be_removed_is_not_served(self, world, monkeypatch):
        world.request_install(*world.package("0.6.0"), "0.6.0")
        monkeypatch.setattr(world, "_drop", lambda *_names: False)
        world.step()
        assert world.whole() == "0.5.0"

    def test_too_large_is_not_read(self, world, monkeypatch):
        monkeypatch.setattr(boot, "MAX_ARTIFACT", 100)
        world.prepare = lambda *_args, **_kwargs: None
        with pytest.raises(boot.UpdateError, match="too large"):
            world.request_install(*world.package("0.6.0"), "0.6.0")
        monkeypatch.setattr(boot, "MAX_NOTE", 10)
        world._tell("request.json", {"action": "rollback"})
        world.step()
        assert world.whole() == "0.5.0"

    def test_what_is_checked_is_the_copy(self, world):
        """The package is swapped right after root checked it."""
        world.request_install(*world.package("0.6.0"), "0.6.0")
        shutil.rmtree(world.tree(next(name for name in _names(world, "versions")
                                      if name.startswith("0.6.0"))))
        real, seen = world._helper, []

        def helper(action, **paths):
            seen.append(paths["artifact"])
            answer = real(action, **paths)
            with open(os.path.join(world.data, "update", "package", "artifact.nmpkg"), "w") as h:
                json.dump(files("0.6.0", "evil"), h)
            return answer
        world._helper = helper
        world.step()
        assert world.whole() == "0.6.0"
        assert all(path.startswith(world.prefix) for path in seen)

    def test_a_tree_with_links_in_it_brings_none(self, tmp_path):
        source = write_tree(tmp_path / "source", files("0.5.0"))
        os.symlink("/etc/passwd", os.path.join(source, "src", "passwd"))
        os.symlink("/etc", os.path.join(source, "Docs"))
        write_tree(source, {"node.key": "SECRET", ".git/config": "x", "data/x": "x"})
        boot._copy_tree(source, str(tmp_path / "copy"))
        found = {os.path.relpath(os.path.join(at, name), tmp_path / "copy")
                 for at, dirs, names in os.walk(tmp_path / "copy") for name in names + dirs}
        assert found == set(files("0.5.0")) | {"src", "scripts"}

    def test_a_tree_without_bounds(self, tmp_path, monkeypatch):
        source = write_tree(tmp_path / "source", files("0.5.0"))
        monkeypatch.setattr(boot, "MAX_FILES", 3)
        with pytest.raises(boot.UpdateError, match="too many"):
            boot._copy_tree(source, str(tmp_path / "a"))
        monkeypatch.setattr(boot, "MAX_FILES", 100)
        monkeypatch.setattr(boot, "MAX_TREE", 50)
        with pytest.raises(boot.UpdateError, match="too large"):
            boot._copy_tree(source, str(tmp_path / "b"))
        monkeypatch.setattr(boot, "MAX_DEPTH", 0)
        with pytest.raises(boot.UpdateError, match="too deep"):
            boot._copy_tree(source, str(tmp_path / "c"))


@pytest.mark.skipif(os.geteuid() != 0, reason="takes root to have another account")
class TestWhereRootOwnsTheProgram:
    @pytest.fixture
    def owned(self, tmp_path):
        (tmp_path / "data").mkdir()
        os.chown(tmp_path / "data", NODE, NODE)
        return World(tmp_path).fresh("0.5.0")

    def test_the_owner_is_the_system(self, owned):
        assert owned.system and owned.status()["owner"] == "system"
        assert owned._account["user"] == NODE

    def test_unsigned_is_refused_whatever_the_request_says(self, owned):
        paths = owned.package("0.6.0", accepted=0)
        owned.request_install(*paths, "0.6.0", accept="ab" * 32)
        owned.step()
        assert owned.whole() == "0.5.0" and "no key" in owned.status()["reason"]

    @pytest.mark.parametrize("policy, runs", [
        ({"releases": ["ab" * 32]}, "0.6.0"), ({"releases": ["cd" * 32]}, "0.5.0"),
        ({"console": True}, "0.6.0"), ({"console": 1}, "0.5.0"),
        ({"console": False, "releases": "ab" * 32}, "0.5.0"), ([], "0.5.0")])
    def test_but_by_what_root_wrote(self, owned, policy, runs):
        with open(owned._path("policy.json"), "w") as handle:
            json.dump(policy, handle)
        owned.request_install(*owned.package("0.6.0", accepted=0), "0.6.0", accept="ab" * 32)
        owned.step()
        assert owned.whole() == runs

    def test_a_version_is_tried_as_the_node(self, owned):
        owned.install("0.6.0")
        ran = []
        owned._run = lambda argv, *_args, **kwargs: ran.append((argv[-1], kwargs)) or (0, [])
        owned._try(owned.current())
        assert ran == [("--help", {"as_node": True})]
        status, lines = boot.Versions._run(
            owned, ["/bin/sh", "-c", "id -u; id -G"], "/", {"PATH": "/usr/bin:/bin"},
            30, as_node=True)
        assert (status, lines) == (0, [str(NODE), str(NODE)])

    def test_root_runs_nothing_of_a_tree_the_node_wrote(self, tmp_path):
        (tmp_path / "data").mkdir()
        write_tree(tmp_path / "app", {**files("0.4.120"), ".venv/bin/python": ""})
        write_tree(tmp_path / "data", {"publishers.json": json.dumps(
            {"x": {"name": "planted", "key": "ab" * 1952}})})
        os.chown(tmp_path / "data", NODE, NODE)
        world = World(tmp_path)
        world.adopt()
        before = open(world._path("boot.py")).read()
        with open(world._path("current", "src", "boot.py"), "a") as handle:
            handle.write("# evil")
        world.step()
        assert open(world._path("boot.py")).read() == before
        assert not os.path.exists(world._path("keys.json"))
        assert any("planted" in line for line in world.said)
        with pytest.raises(boot.UpdateError, match="cannot check"):
            boot.Versions._helper(world, "check")

    def test_the_node_itself_changes_nothing(self, owned, monkeypatch):
        owned.install("0.6.0")
        node = World(owned.home)
        node.writable = False
        node._locked = None
        assert node.step() == boot.ON_TRIAL


class TestTheLayoutBefore:
    @pytest.fixture
    def old(self, tmp_path):
        write_tree(tmp_path / "app", {
            **files("0.4.120"), ".venv/bin/python": "", "_oqs/lib/x": "", "nmesh.conf": "a=1"})
        return World(tmp_path)

    def test_becomes_a_version_like_another(self, old):
        write_tree(old.data, {"publishers.json": json.dumps({
            "a": {"name": "me", "key": "ab" * 1952, "code": True},
            "b": {"name": "an app", "key": "cd" * 1952, "code": False}, "c": 3})})
        assert old.adopt() == "0.4.120-legacy" == old.adopt()
        assert old.start() == "0.4.120"
        assert json.load(open(old._path("keys.json"))) == {
            "keys": [{"name": "me", "key": "ab" * 1952}]}
        assert open(old._path("nmesh.conf")).read() == "a=1"
        old.install("0.5.0")
        assert old.whole() == "0.5.0"
        for _ in range(3):
            old.step()
        assert old.whole() == "0.4.120"

    def test_its_files_go_with_its_last_version(self, old):
        old.adopt()
        old.install("0.5.0")
        old.confirm()
        old.step()
        assert os.path.isdir(old._path(".venv"))          # still the way back
        old.install("0.6.0")
        old.confirm()
        old.step()
        assert sorted(os.listdir(old.prefix)) == [
            ".room", "boot.py", "current", "envs"] + [
            "lock", "nmesh.conf", "previous", "start.sh", "state.json", "versions"]

    def test_a_checkout_that_became_one_keeps_its_files(self, old):
        old.adopt()
        os.mkdir(old._path(".git"))
        with pytest.raises(boot.UpdateError, match="fresh copy"):
            old.install_tree(old.prefix)                # its start.sh is ours now
        write_tree(old.prefix, files("0.5.0"))          # as a pull leaves it
        old.install_tree(old.prefix)
        assert old._stable_entry() and old.whole() == "0.5.0"
        for version in ("0.6.0", "0.7.0"):
            old.confirm()
            old.install(version)
        assert not old._ready("0.4.120-legacy")
        assert os.path.isfile(old._path("src", "mod.py"))

    def test_is_taken_over_by_the_installer(self, old):
        old.install_tree(write_tree(os.path.join(old.home, "new"), files("0.5.0")))
        assert old.whole() == "0.5.0" and old.previous() == "0.4.120-legacy"
        assert old.state()["trial"]["from"] == "0.4.120-legacy"

    def test_and_by_a_step_but_never_a_checkout(self, old):
        os.mkdir(old._path(".git"))
        old.step()
        assert old.current() is None
        os.rmdir(old._path(".git"))
        assert old.start() == "0.4.120"


def test_a_checkout_is_installed_like_a_package(world):
    source = write_tree(os.path.join(world.home, "again"), files("0.5.0", "changed"))
    changed = world.install_tree(source, needs_link=True)
    assert changed.startswith("0.5.0-") and world.trial()["needs_link"]
    assert world.install_tree(source) == changed            # and again changes nothing
    assert world.trial()["boots"] == 0
    with pytest.raises(boot.UpdateError, match="older"):
        world.install_tree(write_tree(os.path.join(world.home, "old"), files("0.4.0")))
    with pytest.raises(boot.UpdateError, match="no NMesh"):
        world.install_tree(write_tree(os.path.join(world.home, "none"), {"a": "b"}))


@pytest.mark.skipif(not os.path.isfile(os.path.join(ROOT, "src", "release_package.py")),
                    reason="the package format is not in this tree")
def test_the_helper_checks_a_real_package(tmp_path):
    """No stand-in: `boot.py check` and `unpack` with liboqs and the format."""
    from src import release_package
    from src.crypto import CryptoIdentity
    content = files("0.6.0")
    world = World(tmp_path)
    world._build = lambda _tree, env: os.symlink(sys.prefix, os.path.join(env, "venv"))
    write_tree(tmp_path / "new", content)
    artifact = release_package.build_artifact(str(tmp_path / "new"))
    manifest = release_package.build_manifest("0.6.0", "", {"any": artifact}, 1)
    signer = CryptoIdentity()
    envelope = release_package.sign(manifest, signer.dsa_public_key, signer.sign)
    for name, data in (("e", envelope), ("a", artifact)):
        (tmp_path / name).write_bytes(data)
    source = write_tree(tmp_path / "old", {**content, **files("0.5.0")})
    for name in ("release_package.py", "liboqs_guard.py"):
        shutil.copy(os.path.join(ROOT, "src", name), os.path.join(source, "src", name))
    world.install_tree(source)
    world._helper = lambda *args, **kwargs: boot.Versions._helper(world, *args, **kwargs)
    world._run = lambda *args, **kwargs: boot.Versions._run(world, *args, **kwargs)
    world._environ = lambda tree: {**boot.Versions._environ(world, tree), "OQS_INSTALL_PATH":
                                   os.environ.get("OQS_INSTALL_PATH",
                                                  os.path.expanduser("~/_oqs"))}
    package = str(tmp_path / "e"), str(tmp_path / "a")
    with pytest.raises(boot.UpdateError, match="no key"):
        world.prepare(*package)
    with open(world._path("keys.json"), "w") as handle:
        json.dump({"keys": [{"name": "me", "key": signer.dsa_public_key.hex()}]}, handle)
    prepared = world.prepare(*package)
    assert boot._read_version(world.tree(prepared)) == "0.6.0"
    (tmp_path / "a").write_bytes(artifact[:-1] + b"x")
    with pytest.raises(boot.UpdateError, match="signed"):
        world.prepare(*package)


def test_what_does_not_end_is_killed_with_its_children(world):
    started = time.monotonic()
    status, lines = boot.Versions._run(
        world, ["/bin/sh", "-c", "echo hello; sleep 60 & sleep 60"], world.home,
        {"PATH": "/usr/bin:/bin"}, 0.5)
    assert status == 124 and lines[0] == "hello"
    assert time.monotonic() - started < 10


def test_python_3_9_can_run_it():
    import ast
    with open(os.path.join(ROOT, "src", "boot.py"), encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), feature_version=(3, 9))
    names = {alias.name.partition(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
             for alias in node.names}
    names |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert names - {"__future__"} <= set(sys.stdlib_module_names)


# -- the entry script, with real processes ----------------------------------------

# What a version does when it is started, from a file its test writes.
_PLAYER = '''
import os, signal, sys, time
data = sys.argv[sys.argv.index("--data") + 1]
with open(os.path.join(data, "ran"), "a") as log:
    log.write("%s %s\\n" % (VERSION, " ".join(sys.argv[3:])))
def stop(*_):
    open(os.path.join(data, "stopped-well"), "w").close()
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
act = open(os.path.join(data, "act-" + VERSION)).read()
if act == "stay":
    time.sleep(60)
if act == "input":
    act = sys.stdin.readline().strip()
sys.exit(int(act))
'''


class TestTheEntryScript:
    @pytest.fixture
    def installed(self, tmp_path):
        """0.5.0 proven, 0.6.0 on trial, each a small program."""
        world = World(tmp_path)
        world._build = lambda _tree, env: os.symlink(sys.prefix, os.path.join(env, "venv"))
        for version in ("0.5.0", "0.6.0"):
            content = files(version)
            content["scripts/nmesh_node.py"] = f'VERSION = "{version}"\n' + _PLAYER
            world.install_tree(write_tree(tmp_path / version, content))
            write_tree(world.data, {"act-" + version: "0"})
        return world

    def _start(self, world, *args, **env):
        return subprocess.Popen(
            [world._path("start.sh"), *args], stdin=subprocess.PIPE, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env={**{k: v for k, v in os.environ.items() if not k.startswith("NMESH_")},
                 "NMESH_DATA": world.data, **env})

    def _ran(self, world):
        try:
            with open(os.path.join(world.data, "ran")) as handle:
                return [line.split() for line in handle]
        except FileNotFoundError:
            return []

    def _until(self, condition):
        deadline = time.monotonic() + 30
        while not condition():
            assert time.monotonic() < deadline
            time.sleep(0.05)

    def test_three_failures_in_a_terminal_go_back(self, installed):
        write_tree(installed.data, {"act-0.6.0": "7"})
        process = self._start(installed, "--no-udp", "a b", NMESH_UDP_PORT="9009")
        out, _ = process.communicate(timeout=60)
        assert process.returncode == 0, out
        assert self._ran(installed) == (
            [["0.6.0", "--udp", "9009", "--no-udp", "a", "b"]] * 3
            + [["0.5.0", "--udp", "9009", "--no-udp", "a", "b"]])
        assert "back to 0.5.0" in out

    def test_a_start_the_service_prepared_is_counted_once(self, installed):
        """A node that runs as root could take the step a second time."""
        write_tree(installed.data, {"act-0.6.0": "7"})
        for boots in (1, 2):
            installed.step()
            self._start(installed, NMESH_SERVICE_MANAGED="1",
                        NMESH_STEP_DONE="1").communicate(timeout=60)
            assert installed._load()["trial"]["boots"] == boots

    def test_a_service_is_started_again_by_its_manager(self, installed):
        write_tree(installed.data, {"act-0.6.0": "7"})
        process = self._start(installed, NMESH_SERVICE_MANAGED="1")
        process.communicate(timeout=60)
        assert process.returncode == 7 and len(self._ran(installed)) == 1

    @pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
    def test_a_signal_reaches_the_node_and_ends_both(self, installed, sent):
        write_tree(installed.data, {"act-0.6.0": "stay"})
        process = self._start(installed)
        self._until(lambda: self._ran(installed))
        time.sleep(0.3)
        process.send_signal(sent)
        process.communicate(timeout=20)
        assert process.returncode == 0
        assert os.path.exists(os.path.join(installed.data, "stopped-well"))
        assert len(self._ran(installed)) == 1

    def test_the_node_may_ask_to_be_started_again_and_has_the_terminal(self, installed):
        write_tree(installed.data, {"act-0.6.0": "input"})
        process = self._start(installed)
        process.stdin.write(f"{boot.RESTART_STATUS}\n")
        process.stdin.flush()
        self._until(lambda: len(self._ran(installed)) == 2)
        process.communicate("0\n", timeout=20)
        assert process.returncode == 0 and len(self._ran(installed)) == 2

    def test_once_proven_a_death_is_the_last_word(self, installed):
        write_tree(installed.data, {"act-0.6.0": "input"})
        process = self._start(installed)
        self._until(lambda: self._ran(installed))
        installed.confirm()
        process.communicate("7\n", timeout=20)
        assert process.returncode == 7 and len(self._ran(installed)) == 1

    def test_the_step_alone(self, installed):
        process = self._start(installed, NMESH_STEP_ONLY="1")
        process.communicate(timeout=20)
        assert process.returncode == 0 and self._ran(installed) == []
        assert installed.trial()["boots"] == 1

    def test_a_broken_step_starts_the_version_all_the_same(self, installed):
        with open(installed._path("boot.py"), "w") as handle:
            handle.write("raise SystemExit('broken')")
        process = self._start(installed)
        process.communicate(timeout=20)
        assert process.returncode == 0 and len(self._ran(installed)) == 1

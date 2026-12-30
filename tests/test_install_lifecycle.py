"""install.sh run for real, end to end, against a node's identity.

A tree with the real installer and scripts, and two stand-ins that write down who
ran them: `start.sh`, which installs nothing, and `src/boot.py`, which lays a
version down the way the real one does (Docs/Architecture/updates.md) and does
nothing else. Two situations:

* **a user install**, everything under one home;
* **a root install** whose node runs as `nobody`. It needs real root: who owns
  what is the whole point. CI runs the suite as root in a container.

Nothing outside the test's own directory is written, root or not.
"""
import fcntl
import os
import pwd
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")
IS_ROOT = os.geteuid() == 0
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ACCOUNT = "nobody"


def _has_account():
    try:
        pwd.getpwnam(ACCOUNT)
        return True
    except KeyError:
        return False


pytestmark = pytest.mark.skipif(
    BASH is None or shutil.which("python3", path=SYSTEM_PATH) is None
    or not _has_account() or os.uname().sysname != "Linux",
    reason="needs bash, a system python3 and the nobody account")

START_STUB = r"""#!/usr/bin/env bash
echo "$(id -un) start.sh system=${NMESH_SYSTEM_ONLY:-} home=$HOME" >> "@LOG@"
[ "${NMESH_SYSTEM_ONLY:-}" != "${FAIL_SYSTEM:-none}" ]
"""

BOOT_STUB = r"""
import os, pathlib, shutil, sys
action, options = sys.argv[1], sys.argv[2:]
said = dict(zip(options[::2], options[1::2]))
prefix, data = pathlib.Path(said["--prefix"]), pathlib.Path(said["--data"])
source = pathlib.Path(__file__).resolve().parent.parent
with open("@LOG@", "a") as log:
    print(os.popen("id -un").read().strip(), "boot.py", action, *options, file=log)
if action in os.environ.get("FAIL_BOOT", "").split():
    sys.exit(os.environ.get("FAIL_WHY", "no"))
old = [name for name in ("src", "scripts", "install.sh") if (prefix / name).exists()]
where = prefix / "versions" / ("9-new" if action == "install-tree" else "1-legacy")
if action == "adopt":
    assert old and not (prefix / "current").exists()
    where.mkdir(parents=True)
    for name in old:
        (shutil.copytree if (prefix / name).is_dir() else shutil.copy)(prefix / name, where / name)
else:
    assert "src" not in old or (prefix / "current").exists(), "adopted first"
    shutil.rmtree(where, ignore_errors=True)
    shutil.copytree(source, where)
(prefix / "envs" / "e").mkdir(parents=True, exist_ok=True)
shutil.copy(source / "start.sh", prefix / "start.sh")
shutil.copy(__file__, prefix / "boot.py")
link = prefix / "next"
link.symlink_to(where.relative_to(prefix))
os.replace(link, prefix / "current")
"""


class Machine:
    def __init__(self, base: Path, as_root: bool) -> None:
        self.base, self.as_root = base, as_root
        self.home = base / "home"
        self.log = base / "log"
        self.source = base / "source"
        self.stubs = base / "stubs"
        for path in (self.home, self.source / "src" / "apps", self.stubs):
            path.mkdir(parents=True)
        self.log.write_text("")
        self.log.chmod(0o666)
        self.user = pwd.getpwnam(ACCOUNT)
        self._tree()
        if IS_ROOT:
            base.chmod(0o755)
            if not as_root:
                for path in [self.home]:
                    os.chown(path, self.user.pw_uid, self.user.pw_gid)

    def _tree(self) -> None:
        for name in ("config", "pseudo", "console_auth", "console_sessions",
                     "safe_file", "version"):
            shutil.copy(ROOT / "src" / f"{name}.py", self.source / "src")
        shutil.copy(ROOT / "src" / "apps" / "fleet_host.py",
                    self.source / "src" / "apps")
        (self.source / "src" / "node.py").write_text("# the program\n")
        (self.source / "src" / "boot.py").write_text(
            BOOT_STUB.replace("@LOG@", str(self.log)))
        shutil.copytree(ROOT / "scripts", self.source / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "install.sh", self.source)
        start = self.source / "start.sh"
        start.write_text(START_STUB.replace("@LOG@", str(self.log)))
        start.chmod(0o755)

    def old_layout(self, prefix: Path, data: Path, conf="pseudo = Alice\n") -> Path:
        """What an installer from before versions/ left, the node's to write."""
        prefix.mkdir(parents=True)
        for name in ("src", "scripts"):
            shutil.copytree(self.source / name, prefix / name)
        for name in ("install.sh", "start.sh"):
            shutil.copy(self.source / name, prefix)
        (prefix / ".venv" / "bin").mkdir(parents=True)
        (prefix / ".venv" / "bin" / "python").symlink_to(
            shutil.which("python3", path=SYSTEM_PATH))
        (prefix / ".nmesh-trial.json").write_text('{"boots": 3}')
        (prefix / "nmesh.conf").write_text(conf)
        key = identity(data)
        self.give(prefix, data)
        prefix.chmod(0o700)
        return key

    def give(self, *paths) -> None:
        if IS_ROOT:
            for top in paths:
                for path in [top, *top.rglob("*")]:
                    os.lchown(path, self.user.pw_uid, self.user.pw_gid)

    def install(self, *args, check=True, cwd=None, **extra):
        env = {"PATH": f"{self.stubs}:{SYSTEM_PATH}",
               "HOME": str(self.home),
               "NMESH_SYSTEMD_RUN_DIR": str(self.base / "no-systemd"),
               "NMESH_CLI": str(self.home / "nmeshctl"),
               "NMESH_CHOICES": str(self.home / "choices"),
               "NMESH_LIBOQS_CACHE": str(self.home / "cache"),
               **extra}
        if self.as_root:
            args = (*args, "--no-docker", "--no-allow-update")
        kwargs = {}
        if IS_ROOT and not self.as_root:
            # What the test put there is this user's too, or nothing in it could
            # be deleted and every "it is still there" would be true for free.
            for path in [self.home, *self.home.rglob("*")]:
                os.lchown(path, self.user.pw_uid, self.user.pw_gid)
            kwargs = {"user": self.user.pw_uid, "group": self.user.pw_gid,
                      "extra_groups": []}
        result = subprocess.run(
            [BASH, str(self.source / "install.sh"), *args], env=env,
            cwd=cwd or self.home, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=120, **kwargs)
        if check:
            assert result.returncode == 0, result.stdout + result.stderr
        return result

    def lines(self) -> list:
        return self.log.read_text().splitlines()


@pytest.fixture
def make():
    made = []

    def build(as_root=False) -> Machine:
        if as_root and not IS_ROOT:
            pytest.skip("who owns what needs real root")
        # Not tmp_path: its parents are closed to every other account.
        base = Path(tempfile.mkdtemp(prefix="nmesh-install-", dir="/tmp"))
        made.append(base)
        return Machine(base, as_root)
    yield build
    for base in made:
        shutil.rmtree(base, ignore_errors=True)


def identity(data: Path, text="IDENTITY") -> Path:
    made = [path for path in (data, *data.parents) if not path.exists()]
    data.mkdir(parents=True, exist_ok=True)
    key = data / "node.key"
    key.write_text(text)
    owner = data.stat() if not made else made[-1].parent.stat()
    for path in (*made, key):
        os.chown(path, owner.st_uid, owner.st_gid)
    return key


# ── a user install: the state is inside the install directory ───────────────

class TestTheIdentityOutlivesTheProgram:
    # (--prefix, --data), relative to the home; None is "not given"
    LAYOUTS = {
        "defaults": (None, None, ".local/share/nmesh", ".local/state/nmesh"),
        "own prefix": ("app", None, "app", ".local/state/nmesh"),
        "own data": (None, "state", ".local/share/nmesh", "state"),
        "data beside": ("app", "app/deep/state", "app", "app/deep/state"),
        "data is the prefix": ("app", "app", "app", "app"),
        "prefix in the data": ("state/app", "state", "state/app", "state"),
        "data in a program directory": ("app", "app/docker/state", "app",
                                        "app/docker/state"),
        "data where it used to be": ("app", "app/data", "app", "app/data"),
    }

    @pytest.mark.parametrize("layout", LAYOUTS)
    def test_uninstall_then_reinstall_is_the_same_node(self, make, layout):
        prefix, data, where, state = self.LAYOUTS[layout]
        machine = make()
        flags = []
        if prefix:
            flags += ["--prefix", str(machine.home / prefix)]
        if data:
            flags += ["--data", str(machine.home / data)]
        machine.install(*flags, "--pseudo", "Alice")
        key = identity(machine.home / state)
        conf = machine.home / state / "nmesh.conf"
        assert "pseudo = Alice" in conf.read_text()

        # Only the prefix is said: that is how the program is named.
        out = machine.install("--uninstall", *(flags[:2] if prefix else [])).stdout
        assert key.read_text() == "IDENTITY"
        assert "pseudo = Alice" in conf.read_text()
        assert not (machine.home / where / "src").exists()
        for name in ("versions", "envs", "current", "start.sh", "boot.py"):
            assert not os.path.lexists(machine.home / where / name), name
        if not state.startswith(where + "/") and not where.startswith(state):
            assert not (machine.home / where).exists()
        assert not (machine.home / "nmeshctl").exists()
        assert f"State kept in {machine.home / state}" in out

        # And nothing at all is said to come back to it.
        out = machine.install().stdout
        assert "keeps its identity" in out
        if layout == "data where it used to be":
            state = ".local/state/nmesh"        # said by nobody this time: moved
            conf = machine.home / state / "nmesh.conf"
        assert f"State in     : {machine.home / state}\n" in out
        assert f"Installed in : {machine.home / where}\n" in out
        assert "pseudo = Alice" in conf.read_text()

    def test_an_upgrade_needs_no_flag(self, make):
        machine = make()
        machine.install("--prefix", str(machine.home / "app"),
                        "--data", str(machine.home / "state"))
        identity(machine.home / "state")
        out = machine.install().stdout
        assert f"State in     : {machine.home / 'state'}\n" in out
        assert machine.lines()[-1].startswith("nobody boot.py install-tree ")

    def test_moving_the_program_does_not_change_the_node(self, make):
        machine = make()
        machine.install()
        state = machine.home / ".local/state/nmesh"
        identity(state)
        out = machine.install("--prefix", str(machine.home / "elsewhere")).stdout
        assert f"State in     : {state}\n" in out

    def test_a_relative_directory_is_the_one_it_was_typed_in(self, make):
        machine = make()
        out = machine.install("--data", "state", "--prefix", "./app/").stdout
        assert f"State in     : {machine.home / 'state'}\n" in out
        assert f"Installed in : {machine.home / 'app'}\n" in out

    def test_state_behind_a_symlink_is_kept(self, make):
        machine = make()
        real = machine.home / "disk"
        prefix = machine.home / ".local/share/nmesh"
        machine.install("--data", str(prefix / "data"))
        shutil.rmtree(prefix / "data")
        identity(real)
        (prefix / "data").symlink_to(real)
        machine.install("--uninstall")
        assert (prefix / "data" / "node.key").read_text() == "IDENTITY"

    def test_a_program_entry_that_is_a_symlink_loses_only_the_link(self, make):
        machine = make()
        machine.install()
        prefix = machine.home / ".local/share/nmesh"
        outside = machine.home / "outside"
        outside.mkdir()
        (outside / "file").write_text("mine")
        (prefix / "_oqs").symlink_to(outside)
        machine.install("--uninstall")
        assert (outside / "file").read_text() == "mine"

    def test_files_nobody_thought_of_are_kept(self, make):
        machine = make()
        machine.install()
        notes = machine.home / ".local/share/nmesh" / "notes.txt"
        notes.write_text("mine")
        machine.install("--uninstall")
        assert notes.exists()

    def test_a_directory_that_is_not_an_install_is_left_alone(self, make):
        """`--uninstall --prefix ~/projects`: same names, somebody's work."""
        machine = make()
        work = machine.home / "projects"
        (work / "docker").mkdir(parents=True)
        (work / "README.md").write_text("mine")
        machine.install("--uninstall", "--prefix", str(work))
        assert (work / "README.md").exists() and (work / "docker").exists()

    def test_a_git_checkout_is_run_where_it_is(self, make):
        """`--prefix` naming the checkout itself: nothing in it is moved, and an
        uninstall leaves the sources."""
        machine = make()
        (machine.source / ".git").mkdir()
        machine.give(machine.source)
        machine.install("--prefix", str(machine.source))
        assert not (machine.source / "versions").exists()
        assert "nmeshctl.py" in (machine.home / "nmeshctl").read_text()
        machine.install("--uninstall", "--purge", "--prefix", str(machine.source))
        assert (machine.source / "src" / "node.py").exists()

    @pytest.mark.parametrize("flag", ["--prefix", "--data"])
    @pytest.mark.parametrize("path", ["/", "/etc", "/home", "~"])
    def test_a_directory_that_is_everybody_s_is_refused(self, make, flag, path):
        machine = make()
        path = str(machine.home) if path == "~" else path
        result = machine.install(flag, path, check=False)
        assert result.returncode != 0
        assert "a directory of NMesh's own" in result.stdout

    def test_a_second_identity_is_announced(self, make):
        machine = make()
        identity(machine.home / ".local/share/nmesh/data")
        out = machine.install("--data", str(machine.home / "new")).stdout
        assert "A NEW identity will be created" in out
        assert str(machine.home / ".local/share/nmesh/data") in out


class TestPurge:
    def test_it_deletes_program_state_and_record(self, make):
        machine = make()
        machine.install("--data", str(machine.home / "state"))
        identity(machine.home / "state")
        out = machine.install("--uninstall", "--purge").stdout
        assert "identity is gone for good" in out
        assert not (machine.home / "state").exists()
        assert not (machine.home / ".local/share/nmesh").exists()
        assert not (machine.home / "choices").exists()

    def test_it_deletes_what_a_symlink_leads_to(self, make):
        """"Gone for good" has to be true of the key, not of a link to it."""
        machine = make()
        real = machine.home / "disk"
        key = identity(real)
        (machine.home / "state").symlink_to(real)
        machine.install("--data", str(machine.home / "state"))
        machine.install("--uninstall", "--purge")
        assert not key.exists() and not (machine.home / "state").is_symlink()

    def test_another_node_s_identity_is_not_collateral(self, make):
        machine = make()
        machine.install("--data", str(machine.home / "state"))
        (machine.home / ".local/share/nmesh/data").unlink()     # the link to ours
        other = identity(machine.home / ".local/share/nmesh/data", "OTHER")
        identity(machine.home / "state")
        machine.install("--uninstall", "--purge")
        assert other.read_text() == "OTHER"

    def test_purging_elsewhere_leaves_this_service_s_state(self, make):
        """The recorded --data belongs to the recorded --prefix."""
        machine = make()
        machine.install("--data", str(machine.home / "state"))
        key = identity(machine.home / "state")
        machine.install("--uninstall", "--purge",
                        "--prefix", str(machine.home / "never-was"))
        assert key.exists()

    def test_nor_when_its_state_is_at_the_usual_place(self, make):
        machine = make()
        machine.install()
        key = identity(machine.home / ".local/state/nmesh")
        machine.install("--uninstall", "--purge",
                        "--prefix", str(machine.home / "never-was"))
        assert key.exists()

    def test_nothing_is_left(self, make):
        machine = make()
        machine.install()
        identity(machine.home / ".local/state/nmesh")
        (machine.home / "cache" / "liboqs-1").mkdir(parents=True)
        machine.install("--uninstall", "--purge")
        left = [path for path in machine.home.rglob("*") if not path.is_dir()]
        assert not left and not (machine.home / "cache").exists()

    def test_what_does_not_look_like_state_is_not_deleted(self, make):
        machine = make()
        photos = machine.home / "photos"
        photos.mkdir()
        (photos / "one.jpg").write_text("mine")
        machine.install("--uninstall", "--purge", "--data", str(photos))
        assert (photos / "one.jpg").exists()


class TestAnInstallOlderThanTheRecord:
    """Nodes already out there have a service definition and no record: that is
    where the installer reads what it is upgrading."""

    @pytest.mark.parametrize("init,writer", [
        ("systemd-system", 'systemd_unit /srv/n "$D" bob "" multi-user.target'),
        ("openrc", 'openrc_service /srv/n "$D" bob nmesh'),
        ("runit", 'runit_service /srv/n "$D" ""'),
        ("launchd", 'launchd_plist /srv/n "$D" org.nmesh.nmesh ""'),
    ])
    def test_the_service_definition_says_where_it_is(self, tmp_path, init, writer):
        snippet = (
            f'. "{ROOT}/install.sh"\nD="/srv/my state"; INIT={init}; SERVICE=nmesh\n'
            f'UNIT_PATH="{tmp_path}/unit"; {writer} > "$UNIT_PATH"\n'
            'echo "$(recorded prefix)|$(recorded data)|$(recorded run_as)"')
        out = subprocess.run(
            [BASH, "-c", snippet], capture_output=True, text=True, timeout=30,
            env={"PATH": SYSTEM_PATH, "HOME": str(tmp_path), "PREFIX": "/p",
                 "NMESH_INSTALL_LIB": "1", "NMESH_CHOICES": str(tmp_path / "none")})
        run_as = "bob" if init in ("systemd-system", "openrc") else ""
        assert out.stdout.strip() == f"/srv/n|/srv/my state|{run_as}", out.stderr

    def test_a_unit_without_a_user_is_a_node_running_as_root(self, tmp_path):
        snippet = (
            f'. "{ROOT}/install.sh"\nINIT=systemd-system; SERVICE=nmesh\n'
            f'UNIT_PATH="{tmp_path}/unit"\n'
            'systemd_unit /srv/n /srv/d "" "" multi-user.target > "$UNIT_PATH"\n'
            'recorded run_as')
        out = subprocess.run(
            [BASH, "-c", snippet], capture_output=True, text=True, timeout=30,
            env={"PATH": SYSTEM_PATH, "HOME": str(tmp_path),
                 "NMESH_INSTALL_LIB": "1", "NMESH_CHOICES": str(tmp_path / "none")})
        assert out.stdout.strip() == "root"


    def test_the_definitions_written_before_are_still_read(self, tmp_path):
        for init, line, key, value in (
                ("systemd-system", "Environment=NMESH_DATA=/srv/d", "data", "/srv/d"),
                ("openrc", 'command_user="bob"', "run_as", "bob")):
            (tmp_path / "unit").write_text(line + "\n")
            out = subprocess.run(
                [BASH, "-c", f'. "{ROOT}/install.sh"\nINIT={init}; SERVICE=nmesh\n'
                 f'UNIT_PATH="{tmp_path}/unit"; recorded {key}'],
                capture_output=True, text=True, timeout=30,
                env={"PATH": SYSTEM_PATH, "HOME": str(tmp_path),
                     "NMESH_INSTALL_LIB": "1", "NMESH_CHOICES": str(tmp_path / "none")})
            assert out.stdout.strip() == value, out.stderr


# ── from the layout before versions/ ────────────────────────────────────────

class TestTheStateLeavesTheProgram:
    def _old(self, machine):
        self.prefix = machine.home / ".local/share/nmesh"
        self.state = machine.home / ".local/state/nmesh"
        self.before = self.prefix / "data"
        machine.old_layout(self.prefix, self.before)
        (machine.home / "choices").write_text(
            f"prefix={self.prefix}\ndata={self.before}\n")

    def test_it_is_moved_whole_with_a_link_behind(self, make):
        machine = make()
        self._old(machine)
        inode = (self.before / "node.key").stat().st_ino
        out = machine.install().stdout
        assert (self.state / "node.key").stat().st_ino == inode, "renamed, not copied"
        assert self.before.is_symlink() and self.before.samefile(self.state)
        assert (self.state / "nmesh.conf").read_text().count("pseudo = Alice") == 1
        assert (self.prefix / "nmesh.conf").is_symlink()
        assert (self.prefix / "nmesh.conf").samefile(self.state / "nmesh.conf")
        assert f"State in     : {self.state}\n" in out
        assert f"data={self.state}\n" in (machine.home / "choices").read_text()
        # The old version is kept first, then the new one laid beside it.
        ran = [line.split()[2] for line in machine.lines() if " boot.py " in line]
        assert ran == ["adopt", "install-tree"]
        assert (self.prefix / "current/src/node.py").exists()
        assert not (self.prefix / ".nmesh-trial.json").exists()
        # And nothing moves a second time.
        machine.install()
        assert (self.state / "node.key").stat().st_ino == inode

    def test_not_while_a_node_runs_on_it(self, make):
        machine = make()
        self._old(machine)
        with open(self.before / ".nmesh-instance.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            out = machine.install().stdout
        assert "a node is running on it" in out
        assert not self.before.is_symlink() and (self.before / "node.key").exists()
        assert not self.state.exists()
        assert f"State in     : {self.before}\n" in out

    def test_not_over_another_node(self, make):
        machine = make()
        self._old(machine)
        other = identity(self.state, "OTHER")
        out = machine.install().stdout
        assert "could not be moved" in out
        assert other.read_text() == "OTHER"
        assert (self.before / "node.key").read_text() == "IDENTITY"
        assert not os.path.lexists(str(self.before) + ".moved")

    def test_another_disk_leaves_it_where_it_is(self, make):
        """A rename across filesystems fails; there is no copy to fall back on."""
        if not os.path.isdir("/dev/shm") \
                or os.stat("/dev/shm").st_dev == os.stat("/tmp").st_dev:
            pytest.skip("needs a second filesystem")
        machine = make()
        self._old(machine)
        elsewhere = Path(tempfile.mkdtemp(prefix="nmesh-state-", dir="/dev/shm"))
        try:
            machine.give(elsewhere)
            out = machine.install(XDG_STATE_HOME=str(elsewhere)).stdout
            assert "could not be moved" in out
            assert not (elsewhere / "nmesh").exists()
        finally:
            shutil.rmtree(elsewhere)
        assert (self.before / "node.key").read_text() == "IDENTITY"
        assert not os.path.lexists(str(self.before) + ".moved")

    def test_a_move_cut_short_is_not_a_new_node(self, make):
        """Power lost between the two renames: the state is at its new place and
        nothing is at the old one."""
        machine = make()
        self._old(machine)
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.before.rename(self.state)
        out = machine.install().stdout
        assert "keeps its identity" in out
        assert f"State in     : {self.state}\n" in out

    def test_the_service_is_stopped_meanwhile_and_comes_back(self, make):
        """Also when the installation fails: an upgrade that does not work must
        not leave a machine without its node."""
        for fail in ("", "install-tree"):
            machine = make()
            self._old(machine)
            (machine.stubs / "systemctl").write_text(
                f'#!/bin/sh\nshift\necho "service $*" >> "{machine.log}"\n')
            (machine.stubs / "systemctl").chmod(0o755)
            unit = machine.home / ".config/systemd/user/nmesh.service"
            unit.parent.mkdir(parents=True)
            unit.write_text(f"WorkingDirectory={self.prefix}\n"
                            f"Environment=NMESH_DATA={self.before}\n")
            machine.install(check=False, FAIL_BOOT=fail,
                            NMESH_SYSTEMD_RUN_DIR=str(machine.base))
            said = [line for line in machine.lines()
                    if line.startswith(("service st", "service re")) or "boot.py" in line]
            assert said[0] == "service stop nmesh"
            assert " adopt " in said[1] and " install-tree " in said[2]
            assert said[-1] == ("service start nmesh" if fail else "service restart nmesh")
            if not fail:
                text = unit.read_text()
                assert f'Environment="NMESH_DATA={self.state}"' in text
                # Its own start.sh takes the step: nobody else does.
                assert "ExecStartPre" not in text and "NMESH_STEP_DONE" not in text

    def test_a_settings_link_of_one_s_own_is_read_through(self, make):
        machine = make()
        self._old(machine)
        (self.prefix / "nmesh.conf").rename(machine.home / "mine.conf")
        (self.prefix / "nmesh.conf").symlink_to(machine.home / "mine.conf")
        machine.install()
        assert "pseudo = Alice" in (self.state / "nmesh.conf").read_text()
        assert (self.prefix / "nmesh.conf").samefile(self.state / "nmesh.conf")

    def test_a_state_said_by_hand_is_not_moved(self, make):
        machine = make()
        self._old(machine)
        machine.install("--data", str(self.before))
        assert not self.before.is_symlink() and (self.before / "node.key").exists()

    def test_settings_already_there_are_not_replaced(self, make):
        machine = make()
        self._old(machine)
        (self.before / "nmesh.conf").write_text("pseudo = Bob\n")
        machine.give(self.before)
        out = machine.install().stdout
        assert "is not used" in out
        assert "pseudo = Bob" in (self.state / "nmesh.conf").read_text()
        assert "pseudo = Alice" in (self.prefix / "nmesh.conf").read_text()

    def test_a_failure_says_so_and_keeps_the_state(self, make):
        machine = make()
        self._old(machine)
        result = machine.install(check=False, FAIL_BOOT="install-tree")
        assert result.returncode != 0 and "The installation failed" in result.stdout
        assert self.before.samefile(self.state), "whatever still starts there finds it"
        assert (self.state / "node.key").read_text() == "IDENTITY"
        # A compiler is only the answer to packages that would not install.
        assert not any("system=all" in line for line in machine.lines())
        machine.install(check=False, FAIL_BOOT="install-tree",
                        FAIL_WHY="its Python packages could not be installed: x")
        assert any("system=all" in line for line in machine.lines())

    def test_an_old_version_that_cannot_run_is_not_kept(self, make):
        machine = make()
        self._old(machine)
        (self.prefix / ".venv/bin/python").unlink()
        machine.install()
        assert [line.split()[2] for line in machine.lines() if " boot.py " in line] \
            == ["install-tree"]
        assert not (self.prefix / "src").exists()
        assert (self.state / "node.key").read_text() == "IDENTITY"

    def test_a_system_that_cannot_run_it_is_left_untouched(self, make):
        machine = make()
        self._old(machine)
        result = machine.install(check=False, FAIL_SYSTEM="1")
        assert result.returncode != 0
        assert not self.before.is_symlink() and (self.prefix / "src/node.py").exists()


# ── a root install: root's program, the account's state ─────────────────────

class TestARootInstall:
    def _installed(self, make, *args):
        machine = make(as_root=True)
        self.prefix, self.data = machine.base / "opt", machine.base / "state"
        self.flags = ("--prefix", str(self.prefix), "--data", str(self.data),
                      "--run-as", ACCOUNT)
        machine.install(*self.flags, *args)
        return machine

    def _program_is_root_s(self):
        for path in [self.prefix, *self.prefix.rglob("*")]:
            state = path.lstat()
            assert state.st_uid == 0 and state.st_gid == 0, path
            assert path.is_symlink() or not state.st_mode & 0o022, path
            assert path.is_symlink() or state.st_mode & 0o004, f"{path}: the node reads it"

    def test_the_node_owns_its_state_and_nothing_else(self, make):
        machine = self._installed(make, "--pseudo", "Alice")
        self._program_is_root_s()
        assert self.data.stat().st_mode & 0o777 == 0o700
        for path in [self.data, *self.data.rglob("*")]:
            assert path.lstat().st_uid == machine.user.pw_uid, path
        # The console writes the settings: they are the node's too.
        assert "pseudo = Alice" in (self.data / "nmesh.conf").read_text()
        assert os.readlink(self.prefix / "nmesh.conf") == str(self.data / "nmesh.conf")
        assert machine.lines()[-1] == (
            f"root boot.py install-tree --prefix {self.prefix} --data {self.data} "
            f"--user {ACCOUNT}")

    def test_it_takes_over_nobody_else_s_directory(self, make):
        machine = make(as_root=True)
        theirs = machine.base / "theirs"
        theirs.mkdir()
        (theirs / "thesis.txt").write_text("precious")
        os.chown(theirs, machine.user.pw_uid, machine.user.pw_gid)
        result = machine.install("--prefix", str(theirs), "--data",
                                 str(machine.base / "state"), "--run-as", ACCOUNT, check=False)
        assert result.returncode != 0 and "not NMesh's" in result.stdout
        assert theirs.stat().st_uid == machine.user.pw_uid

    def test_the_program_is_never_inside_the_state(self, make):
        machine = make(as_root=True)
        state = machine.base / "state"
        result = machine.install("--prefix", str(state / "app"), "--data", str(state),
                                 "--run-as", ACCOUNT, check=False)
        assert result.returncode != 0 and "outside the state" in result.stdout
        assert not (state / "app").exists()

    def test_a_purge_leaves_what_is_not_ours(self, make):
        machine = self._installed(make)
        (self.prefix / "thesis.txt").write_text("precious")
        (self.prefix / ".room").write_text("")
        out = machine.install(*self.flags, "--uninstall", "--purge").stdout
        assert os.listdir(self.prefix) == ["thesis.txt"] and "not NMesh's" in out
        assert not self.data.exists()

    @pytest.mark.parametrize("args", (
        ("--service", ""), ("--service", "../x"), ("--service", "a b"),
        ("--prefix", "/srv/$(id)"), ("--data", '/srv/a"b')))
    def test_what_a_service_definition_cannot_hold(self, make, args):
        for more in ((), ("--uninstall",)):
            result = make().install(*args, *more, check=False)
            assert result.returncode != 0 and "[fail]" in result.stdout

    def test_root_s_umask_does_not_close_the_program_to_the_node(self, make):
        machine = make(as_root=True)
        self.prefix, self.data = machine.base / "opt", machine.base / "state"
        old = os.umask(0o077)
        try:
            machine.install("--prefix", str(self.prefix), "--data", str(self.data),
                            "--run-as", ACCOUNT)
        finally:
            os.umask(old)
        self._program_is_root_s()

    def test_root_never_uses_a_home_that_is_not_its_own(self, make):
        """pip, git and cargo take settings, and code to run, from there."""
        machine = self._installed(make)
        homes = {line.split("home=")[1] for line in machine.lines() if "home=" in line}
        assert homes == {pwd.getpwuid(0).pw_dir}

    def _old(self, make):
        machine = make(as_root=True)
        self.prefix, self.data = machine.base / "opt", machine.base / "state"
        self.key = machine.old_layout(self.prefix, self.data)
        self.flags = ("--prefix", str(self.prefix), "--data", str(self.data),
                      "--run-as", ACCOUNT)
        return machine

    def test_an_old_one_becomes_root_s(self, make):
        machine = self._old(make)
        machine.install(*self.flags)
        self._program_is_root_s()
        assert self.key.read_text() == "IDENTITY"
        assert "pseudo = Alice" in (self.data / "nmesh.conf").read_text()
        assert (self.prefix / "data").samefile(self.data)
        assert (self.data / "nmesh.conf").stat().st_uid == machine.user.pw_uid
        ran = [line.split()[:3] for line in machine.lines() if " boot.py " in line]
        assert ran == [["root", "boot.py", "adopt"], ["root", "boot.py", "install-tree"]]

    def test_a_node_moving_to_root_keeps_nothing_the_account_built(self, make):
        machine = self._old(make)
        machine.install(*self.flags[:4], "--run-as", "root")
        ran = [line.split()[2] for line in machine.lines() if " boot.py " in line]
        assert ran == ["install-tree"]
        assert not (self.prefix / ".venv").exists() and not (self.prefix / "src").exists()
        assert self.key.read_text() == "IDENTITY"

    def test_what_the_node_planted_is_not_believed(self, make):
        """Names of the new layout in a directory the node could write: keys root
        would trust, a version it would run."""
        machine = self._old(make)
        (self.prefix / "keys.json").write_text("{}")
        (self.prefix / "state.json").write_text("{}")
        (self.prefix / "versions" / "8-evil").mkdir(parents=True)
        machine.give(self.prefix)
        machine.install(*self.flags)
        assert not (self.prefix / "keys.json").exists()
        assert not (self.prefix / "state.json").exists()
        assert not (self.prefix / "versions" / "8-evil").exists()

    def test_what_the_operator_added_since_is_kept(self, make):
        machine = self._installed(make)
        (self.prefix / "keys.json").write_text('{"keys": []}')
        machine.install()
        assert (self.prefix / "keys.json").read_text() == '{"keys": []}'

    def test_its_links_lead_root_nowhere(self, make):
        machine = self._old(make)
        victim = machine.base / "victim"
        victim.mkdir()
        (victim / "file").write_text("precious")
        (victim / "file").chmod(0o600)
        victim.chmod(0o700)
        shutil.rmtree(self.prefix / "scripts")
        (self.prefix / "scripts").symlink_to(victim)
        (self.prefix / "_oqs").symlink_to(victim)
        (self.prefix / "src" / "node.py").unlink()
        (self.prefix / "src" / "node.py").symlink_to(victim / "file")
        (self.prefix / "nmesh.conf").unlink()
        (self.prefix / "nmesh.conf").symlink_to(victim / "file")
        machine.give(self.prefix)
        machine.install(*self.flags)
        assert os.listdir(victim) == ["file"]
        assert (victim / "file").read_text() == "precious"
        assert victim.stat().st_mode & 0o777 == 0o700 and victim.stat().st_uid == 0
        assert (victim / "file").stat().st_mode & 0o777 == 0o600
        for path in self.prefix.rglob("*"):
            assert not path.is_file() or path.read_bytes() != b"precious", path

    def test_the_library_of_the_version_to_go_back_to_is_still_found(self, make):
        """A shared library is a chain of links; without it, going back is to a
        version that cannot start."""
        machine = self._old(make)
        lib = self.prefix / "_oqs" / "lib"
        lib.mkdir(parents=True, exist_ok=True)
        (lib / "liboqs.so.0.16.0").write_text("library")
        (lib / "liboqs.so.9").symlink_to("liboqs.so.0.16.0")
        (lib / "liboqs.so").symlink_to("liboqs.so.9")
        for name, target in (("up", ".."), ("out", "../../../x"), ("far", "/etc/passwd")):
            (lib / name).symlink_to(target)
        machine.give(self.prefix)
        machine.install(*self.flags)
        assert (lib / "liboqs.so").read_text() == "library"
        assert sorted(os.listdir(lib)) == ["liboqs.so", "liboqs.so.0.16.0", "liboqs.so.9"]

    def test_state_inside_the_program_is_not_followed_as_root(self, make):
        """`--data <prefix>/data`: the account can swap its state for a link, and
        the directory around it becoming root's does not make that link root's."""
        machine = self._old(make)
        victim = machine.base / "victim"
        victim.mkdir(mode=0o755)
        (victim / "file").write_text("precious")
        inside = self.prefix / "data"
        inside.symlink_to(victim)
        os.lchown(inside, machine.user.pw_uid, machine.user.pw_gid)
        flags = ("--prefix", str(self.prefix), "--data", str(inside))
        for _ in range(2):
            machine.install(*flags, "--run-as", ACCOUNT, check=False)
        machine.install("--uninstall", "--purge", *flags, check=False)
        assert victim.stat().st_uid == 0
        assert victim.stat().st_mode & 0o777 == 0o755
        assert (victim / "file").read_text() == "precious"

    def test_a_link_it_made_is_not_root_s_once_the_directory_is(self, make):
        """The same link, leading first to a directory of the account's: the
        program is taken over, then that directory is swapped."""
        machine = make(as_root=True)
        self.prefix = machine.base / "opt"
        theirs = machine.base / "theirs"
        machine.old_layout(self.prefix, theirs / "state")
        machine.give(theirs)
        inside = self.prefix / "data"
        inside.symlink_to(theirs / "state")
        os.lchown(inside, machine.user.pw_uid, machine.user.pw_gid)
        flags = ("--prefix", str(self.prefix), "--data", str(inside), "--run-as", ACCOUNT)
        machine.install(*flags)
        assert self.prefix.stat().st_uid == 0
        victim = machine.base / "victim"
        victim.mkdir(mode=0o755)
        (theirs / "state").rename(theirs / "aside")
        (theirs / "state").symlink_to(victim)
        machine.install(*flags, check=False)
        assert victim.stat().st_uid == 0 and victim.stat().st_mode & 0o777 == 0o755

    def test_state_inside_the_program_stays_the_account_s(self, make):
        machine = make(as_root=True)
        self.prefix = machine.base / "opt"
        inside = self.prefix / "data"
        for _ in range(2):
            machine.install("--prefix", str(self.prefix), "--data", str(inside),
                            "--run-as", ACCOUNT)
            assert inside.stat().st_uid == machine.user.pw_uid
            assert self.prefix.stat().st_uid == 0

    def test_a_directory_somebody_else_can_swap_is_refused(self, make):
        """Root runs `<prefix>/boot.py` before every start: whoever can rename the
        directory above it would be root."""
        machine = make(as_root=True)
        for name, change in (("theirs", lambda path: os.chown(path, 1234, 0)),
                             ("shared", lambda path: path.chmod(0o777))):
            above = machine.base / name
            above.mkdir()
            change(above)
            result = machine.install("--prefix", str(above / "deep" / "nmesh"),
                                     "--data", str(machine.base / "state"),
                                     "--run-as", ACCOUNT, check=False)
            assert result.returncode != 0 and str(above) in result.stdout, name
            assert not (above / "deep").exists()

    def test_one_directory_cannot_be_both(self, make):
        machine = make(as_root=True)
        same = str(machine.base / "opt")
        result = machine.install("--prefix", same, "--data", same, check=False)
        assert result.returncode != 0 and "two directories" in result.stdout

    def test_a_password_reset_runs_as_the_account(self, make):
        machine = self._installed(make)
        identity(self.data)
        out = machine.install("--reset-password").stdout
        assert "New console password" in out
        assert (self.data / "console.cred").stat().st_uid == machine.user.pw_uid

    def test_what_an_older_install_left_to_root_is_handed_over(self, make):
        machine = self._installed(make)
        key = identity(self.data)
        os.chown(key, 0, 0)
        key.chmod(0o600)
        machine.install()
        assert key.stat().st_uid == machine.user.pw_uid
        assert key.read_text() == "IDENTITY"

    def test_the_command_line_follows_the_version(self, make):
        machine = self._installed(make)
        command = machine.home / "nmeshctl"
        assert command.stat().st_uid == 0 and command.stat().st_mode & 0o777 == 0o755
        script = self.prefix / "current" / "scripts" / "nmeshctl.py"
        for said in ("one", "two"):
            script.write_text(f"import sys\nprint('{said}', *sys.argv[1:])\n")
            out = subprocess.run([str(command), "update", "a b"], text=True,
                                 capture_output=True, timeout=30,
                                 env={"PATH": SYSTEM_PATH}).stdout
            assert out == f"{said} update a b\n"

    def test_the_wrapper_steps_as_root_then_becomes_the_node(self, make):
        """What OpenRC and launchd run, for real, with a node that says who and
        where it is."""
        machine = self._installed(make)
        start = self.prefix / "start.sh"
        start.write_text('#!/bin/sh\nid -u; id -G; pwd\n'
                         'echo "$HOME|$NMESH_DATA|$NMESH_CONFIG|$NMESH_STEP_DONE|$USER"\n'
                         'printf "<%s>" "$@"\n')
        boot = self.prefix / "boot.py"
        wrapper = self.prefix / "service"
        text = subprocess.run(
            [BASH, "-c", f'. "{ROOT}/install.sh"; service_wrapper "{self.prefix}" '
             f'"{self.data}" {ACCOUNT} "$(shell_quote --pseudo "a; id")" "$(system_python)"'],
            capture_output=True, text=True, timeout=30,
            env={"PATH": SYSTEM_PATH, "HOME": "/", "NMESH_INSTALL_LIB": "1"}).stdout
        wrapper.write_text(text)
        wrapper.chmod(0o755)
        for step in ("print('step', os.getuid(), os.environ['HOME'], *sys.argv[1:])",
                     "sys.exit('no')"):
            boot.write_text(f"import os, sys\n{step}\n")
            out = subprocess.run([str(wrapper)], capture_output=True, text=True, timeout=30,
                                 extra_groups=[0, 4321],
                                 env={"PATH": SYSTEM_PATH, "HOME": str(self.data)}).stdout
            lines = out.splitlines()
            if "print" in step:
                assert lines.pop(0) == (f"step 0 {pwd.getpwuid(0).pw_dir} step --prefix "
                                        f"{self.prefix} --data {self.data} --user {ACCOUNT}")
            # A step that fails is never a node that does not start.
            assert lines[0] == str(machine.user.pw_uid)
            assert not {"0", "4321"} & set(lines[1].split())
            assert lines[2:] == [
                str(self.prefix),
                f"{self.data}|{self.data}|{self.data}/nmesh.conf|1|{ACCOUNT}",
                "<--pseudo><a; id>"]

    def test_an_uninstall_leaves_the_state_alone_and_nothing_else(self, make):
        machine = self._installed(make)
        identity(self.data)
        machine.install("--uninstall")
        assert (self.data / "node.key").read_text() == "IDENTITY"
        assert not self.prefix.exists()
        assert not (machine.home / "nmeshctl").exists()


class TestTheUpdateGrantGoesWithTheNode:
    def _remove(self, tmp_path, rule, run_user="nmesh"):
        etc, lib = tmp_path / "rule", tmp_path / "lib" / "wrapper"
        lib.parent.mkdir()
        lib.write_text("#!/bin/sh\n")
        etc.write_text(rule)
        stubs = tmp_path / "stubs"
        stubs.mkdir()
        (stubs / "id").write_text('#!/bin/sh\necho 0\n')
        (stubs / "id").chmod(0o755)
        out = subprocess.run(
            [BASH, "-c", f'. "{ROOT}/install.sh"\nSUDO=; RUN_USER={run_user}; '
             f'UPDATE_RULE="{etc}"; UPDATE_WRAPPER="{lib}"\n'
             'remove_update_grant && echo REMOVED || echo LEFT'],
            capture_output=True, text=True, timeout=30,
            env={"PATH": f"{stubs}:{SYSTEM_PATH}", "HOME": str(tmp_path),
                 "NMESH_INSTALL_LIB": "1"})
        return out.stdout.strip(), etc.exists(), lib.exists()

    def test_the_rule_and_the_script_are_removed(self, tmp_path):
        assert self._remove(
            tmp_path, "# NMesh\nnmesh ALL=(root) NOPASSWD: /x\n") == ("REMOVED", False, False)

    def test_another_account_s_rule_is_left(self, tmp_path):
        assert self._remove(
            tmp_path, "other ALL=(root) NOPASSWD: /x\n") == ("LEFT", True, True)

    def test_uninstall_does_it(self):
        text = (ROOT / "install.sh").read_text()
        uninstall = text[text.index("# ── uninstall ─"):text.index("# ── install ─")]
        assert "remove_update_grant" in uninstall

    def test_the_installer_and_the_generator_name_one_script(self):
        text = (ROOT / "install.sh").read_text()
        generator = (ROOT / "scripts" / "nmesh_sudoers.py").read_text()
        path = "/usr/local/lib/nmesh/nmesh-update"
        assert f"UPDATE_WRAPPER={path}" in text
        assert f'WRAPPER_PATH = "{path}"' in generator


class TestThePasswordScriptByHand:
    @pytest.mark.skipif(not IS_ROOT, reason="only root can become somebody")
    def test_as_root_it_writes_as_the_state_s_owner(self, make):
        machine = make()
        state = machine.home / "state"
        identity(state)
        result = subprocess.run(
            [shutil.which("python3", path=SYSTEM_PATH),
             str(machine.source / "scripts" / "nmesh_password.py"), str(state)],
            capture_output=True, text=True, timeout=60)
        assert result.returncode == 0 and result.stdout.strip(), result.stderr
        assert (state / "console.cred").stat().st_uid == machine.user.pw_uid

    def test_root_is_left_before_the_state_is_touched(self, monkeypatch, tmp_path):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "password_script", ROOT / "scripts" / "nmesh_password.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        calls = []
        owner = type("Stat", (), {"st_uid": 996, "st_gid": 997})
        monkeypatch.setattr(script.os, "geteuid", lambda: 0)
        monkeypatch.setattr(script.os, "stat", lambda path, **kw: owner)
        for name in ("setgroups", "setgid", "setuid"):
            monkeypatch.setattr(script.os, name,
                                lambda value, name=name: calls.append((name, value)))
        script.become_owner(str(tmp_path))
        # The group first: once the user is gone, so is the right to change it.
        assert calls == [("setgroups", []), ("setgid", 997), ("setuid", 996)]

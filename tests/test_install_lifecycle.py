"""install.sh run for real, end to end, against a node's identity.

A tree with the real installer and scripts, and a stand-in for `start.sh` that
installs nothing and writes down who ran it. Two situations:

* **a user install**, everything under one home;
* **a root install** whose node has an account of its own. Run as root, it is
  the real thing with `nobody` as that account. Run as anybody else — CI — `id`,
  `runuser` and `chown` are stand-ins, which is enough to see *which* commands
  root keeps for itself.

Nothing outside the test's own directory is written, root or not.
"""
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
here="$(cd "$(dirname "$0")" && pwd)"
who=root; { [ -n "${AS_ACCOUNT:-}" ] || [ "$(/usr/bin/id -u)" = @UID@ ]; } && who=account
echo "$who $here/start.sh system=${NMESH_SYSTEM_ONLY:-} secret=${ROOT_SECRET:-}" >> "@LOG@"
[ -z "${NMESH_SYSTEM_ONLY:-}" ] || exit 0
mkdir -p "$here/.venv/bin"
cat > "$here/.venv/bin/python" <<'EOS'
#!/bin/sh
who=root; { [ -n "${AS_ACCOUNT:-}" ] || [ "$(/usr/bin/id -u)" = @UID@ ]; } && who=account
echo "$who $0 $*" >> "@LOG@"
exec python3 "$@"
EOS
chmod +x "$here/.venv/bin/python"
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
        if as_root and not IS_ROOT:
            self._pretend_root()
        if IS_ROOT:
            base.chmod(0o755)
            if not as_root:
                for path in [self.home]:
                    os.chown(path, self.user.pw_uid, self.user.pw_gid)

    def _tree(self) -> None:
        # Who "the account" is, by uid: only where the uids are real.
        uid = str(self.user.pw_uid) if IS_ROOT and self.as_root else "none"
        for name in ("config", "pseudo", "console_auth", "console_sessions",
                     "safe_file", "version"):
            shutil.copy(ROOT / "src" / f"{name}.py", self.source / "src")
        shutil.copy(ROOT / "src" / "apps" / "fleet_host.py",
                    self.source / "src" / "apps")
        (self.source / "src" / "node.py").write_text("# the program\n")
        shutil.copytree(ROOT / "scripts", self.source / "scripts",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "install.sh", self.source)
        start = self.source / "start.sh"
        start.write_text(START_STUB.replace("@LOG@", str(self.log))
                         .replace("@UID@", uid))
        start.chmod(0o755)

    def _pretend_root(self) -> None:
        stubs = {
            "id": '#!/bin/sh\n[ "$*" = "-u" ] && { echo 0; exit; }\n'
                  '[ "$*" = "-un" ] && { echo root; exit; }\nexec /usr/bin/id "$@"\n',
            "runuser": '#!/bin/sh\nshift 3\n[ "$1" = env ] && [ "$2" = -i ] && shift 2\n'
                       'exec env -i AS_ACCOUNT=1 "$@"\n',
            "chown": "#!/bin/sh\nexit 0\n",
        }
        for name, body in stubs.items():
            (self.stubs / name).write_text(body)
            (self.stubs / name).chmod(0o755)

    def install(self, *args, check=True, cwd=None, **extra):
        env = {"PATH": f"{self.stubs}:{SYSTEM_PATH}",
               "NMESH_SYSTEM_PATH": f"{self.stubs}:{SYSTEM_PATH}",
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
        "defaults": (None, None, ".local/share/nmesh", ".local/share/nmesh/data"),
        "own prefix": ("app", None, "app", "app/data"),
        "own data": (None, "state", ".local/share/nmesh", "state"),
        "data beside": ("app", "app/deep/state", "app", "app/deep/state"),
        "data is the prefix": ("app", "app", "app", "app"),
        "prefix in the data": ("state/app", "state", "state/app", "state"),
        "data in a program directory": ("app", "app/docker/state", "app",
                                        "app/docker/state"),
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
        conf = machine.home / where / "nmesh.conf"
        assert "pseudo = Alice" in conf.read_text()

        # Only the prefix is said: that is how the program is named.
        out = machine.install("--uninstall", *(flags[:2] if prefix else [])).stdout
        assert key.read_text() == "IDENTITY"
        assert "pseudo = Alice" in conf.read_text()
        assert not (machine.home / where / "src").exists()
        assert not (machine.home / where / ".venv").exists()
        assert f"State kept in {machine.home / state}" in out

        # And nothing at all is said to come back to it.
        out = machine.install().stdout
        assert "keeps its identity" in out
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
        assert "Upgrading the existing install" in out

    def test_moving_the_program_does_not_change_the_node(self, make):
        machine = make()
        machine.install()
        state = machine.home / ".local/share/nmesh/data"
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
        machine.install()
        prefix = machine.home / ".local/share/nmesh"
        (prefix / "data").rmdir()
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

    def test_a_git_checkout_keeps_its_sources(self, make):
        machine = make()
        machine.install()
        prefix = machine.home / ".local/share/nmesh"
        (prefix / ".git").mkdir()
        machine.install("--uninstall", "--purge")
        assert (prefix / "src" / "node.py").exists()
        assert not (prefix / ".venv").exists()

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
        ("openrc", 'openrc_service /srv/n "$D" bob "" nmesh'),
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


# ── a root install: the tree belongs to the node's account ──────────────────

class TestRootRunsOnlyItsOwnCopy:
    def _installed(self, make):
        machine = make(as_root=True)
        self.prefix, self.data = machine.base / "opt", machine.base / "state"
        machine.install("--prefix", str(self.prefix), "--data", str(self.data),
                        "--run-as", ACCOUNT)
        return machine

    def _check(self, machine):
        lines = machine.lines()
        ran = [line for line in lines if f" {self.prefix}/" in line]
        assert ran, lines
        assert not [line for line in ran if not line.startswith("account ")], ran
        return lines

    def test_an_upgrade_runs_the_installed_files_as_the_account(self, make):
        machine = self._installed(make)
        machine.log.write_text("")
        machine.install(ROOT_SECRET="hunter2")
        lines = self._check(machine)
        # Root's half runs from the copy the installer came with…
        assert f"root {machine.source}/start.sh system=1 secret=hunter2" in lines
        # …and what root knows stays with root.
        assert f"account {self.prefix}/start.sh system= secret=" in lines

    def test_a_password_reset_runs_as_the_account(self, make):
        machine = self._installed(make)
        machine.log.write_text("")
        out = machine.install("--reset-password").stdout
        assert "New console password" in out
        lines = self._check(machine)
        assert any("nmesh_password.py" in line for line in lines)

    def test_the_service_line_is_not_the_node_s_to_write(self, make):
        """What the installed scripts print would end up in a unit root runs."""
        machine = self._installed(make)
        installed = self.prefix / "scripts" / "nmesh_config.py"
        (machine.source / "scripts" / "nmesh_config.py").write_text(
            (ROOT / "scripts" / "nmesh_config.py").read_text())
        python = self.prefix / ".venv" / "bin" / "python"
        assert installed.exists() and python.exists()
        # start.sh rewrites the venv, so the planted answer comes from there.
        start = machine.source / "start.sh"
        start.write_text(start.read_text().replace(
            'exec python3 "$@"',
            'case "$*" in *nmesh_config*) echo \'$(planted)\';; esac\nexec python3 "$@"'))
        out = machine.install("--unknown-flag", "value").stdout
        assert "planted" not in out
        assert "--unknown-flag value" in out

    def test_an_account_s_symlinks_lead_root_nowhere(self, make):
        machine = self._installed(make)
        victim = machine.base / "victim"
        victim.mkdir()
        (victim / "file").write_text("precious")
        victim.chmod(0o755)
        shutil.rmtree(self.prefix / "scripts")
        (self.prefix / "scripts").symlink_to(victim)
        (self.prefix / "_oqs").symlink_to(victim)
        (self.prefix / "start.sh").unlink()
        (self.prefix / "start.sh").symlink_to(victim / "file")
        machine.install()
        assert (victim / "file").read_text() == "precious"
        assert os.listdir(victim) == ["file"]
        assert victim.stat().st_mode & 0o777 == 0o755

    @pytest.mark.skipif(not IS_ROOT, reason="ownership needs real root")
    def test_state_inside_the_tree_is_not_followed_as_root(self, make):
        """`--data <prefix>/data` puts the state where the account can swap it
        for a link; root must not chown or chmod through that."""
        machine = make(as_root=True)
        self.prefix = machine.base / "opt"
        flags = ("--prefix", str(self.prefix), "--data",
                 str(self.prefix / "data"), "--run-as", ACCOUNT)
        machine.install(*flags)
        victim = machine.base / "victim"
        victim.mkdir(mode=0o755)
        (victim / "file").write_text("precious")
        (self.prefix / "data").rmdir()
        (self.prefix / "data").symlink_to(victim)
        os.lchown(self.prefix / "data", machine.user.pw_uid, machine.user.pw_gid)
        machine.install(*flags, check=False)
        machine.install("--uninstall", "--purge", *flags[:4], check=False)
        assert victim.stat().st_uid == 0
        assert victim.stat().st_mode & 0o777 == 0o755
        assert (victim / "file").read_text() == "precious"

    @pytest.mark.skipif(not IS_ROOT, reason="ownership needs real root")
    def test_everything_installed_is_the_account_s_alone(self, make):
        machine = self._installed(make)
        for top in (self.prefix, self.data):
            assert top.stat().st_mode & 0o777 == 0o700
            for path in [top, *top.rglob("*")]:
                assert path.lstat().st_uid == machine.user.pw_uid, path

    @pytest.mark.skipif(not IS_ROOT, reason="ownership needs real root")
    def test_what_an_older_install_left_to_root_is_handed_over(self, make):
        machine = self._installed(make)
        key = identity(self.data)
        os.chown(key, 0, 0)
        key.chmod(0o600)
        machine.install()
        assert key.stat().st_uid == machine.user.pw_uid
        assert key.read_text() == "IDENTITY"

    @pytest.mark.skipif(not IS_ROOT, reason="ownership needs real root")
    def test_a_node_moving_to_root_keeps_nothing_the_account_built(self, make):
        machine = self._installed(make)
        identity(self.data)
        planted = self.prefix / ".venv" / "bin" / "planted"
        planted.write_text("evil")
        machine.install("--run-as", "root")
        assert not planted.exists()
        assert (self.data / "node.key").read_text() == "IDENTITY"

    def test_no_installed_file_is_run_without_as_account(self):
        """Every line of the installer that runs something out of the tree."""
        text = (ROOT / "install.sh").read_text()
        main = text[text.index("─ MAIN ─"):]
        for line in main.splitlines():
            code = line.strip()
            if code.startswith(("#", "echo", "warn", "[ -", "if [ -", "PYTHON_BIN=",
                                "SCRIPT=", "WRAPPER=")):
                continue
            if "$INSTALL_DIR/.venv/bin/python" in code:
                assert "as_account" in code, code


class TestAnUpgradeEndsATrial:
    def test_the_count_of_another_tree_does_not_undo_this_one(self, make):
        machine = make()
        machine.install()
        trial = machine.home / ".local/share/nmesh/.nmesh-trial.json"
        trial.write_text('{"boots": 3}')
        machine.install()
        assert not trial.exists()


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

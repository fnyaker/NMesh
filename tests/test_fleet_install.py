"""
Installing on another machine, run for real against programs that behave like
the real ones: an `ssh` that asks for a password on its terminal and hands its
arguments to a shell of the far side, a `su` and a `sudo` that ask every time.

What is proved: one escalation for the whole install, `set -eu` in force, no
password anywhere but at the prompt it belongs to, and nothing at all sent to a
machine whose key nobody confirmed.
"""
import io
import json
import os
import stat
import sys
import tarfile
import time

import pytest

from src.apps import fleet_provision as fp
from src.apps import fleet_ssh
from src.apps.fleet_ssh import SshCredentials, SshError

# Not `ssh`: the suite's guard (`conftest.py`) refuses to start a program of that
# name, and stays in force here for the real one.
FAKE_SSH = "pretend-shell"
LINE = "192.0.2.5 ssh-ed25519 AAAA"
LOGIN, ADMIN, PHRASE = "login-secret", "admin-secret", "phrase-secret"

COMMON = r'''
import json, os, subprocess, sys, termios
BASE = os.environ["FAKE_BASE"]
def note(**what):
    with open(BASE + "/log", "a") as out:
        out.write(json.dumps(what) + "\n")
def ask(prompt, tty=None):
    """Like getpass, pam and OpenSSH: echo off, input flushed, then the prompt."""
    if tty is None:
        tty = os.open("/dev/tty", os.O_RDWR)
    old = termios.tcgetattr(tty)
    new = termios.tcgetattr(tty)
    new[3] &= ~termios.ECHO
    termios.tcsetattr(tty, termios.TCSAFLUSH, new)
    os.write(tty, prompt.encode())
    got = b""
    while not got.endswith(b"\n"):
        got += os.read(tty, 1)
    termios.tcsetattr(tty, termios.TCSAFLUSH, old)
    os.write(tty, b"\r\n")
    return got.decode().strip()
CASE = json.load(open(BASE + "/case"))
'''

SSH = COMMON + r'''
args = sys.argv[1:]
note(run="ssh", argv=args)
if CASE.get("password"):
    typed = ask("bob@192.0.2.5's password: ")
    note(typed=typed, at="ssh")
    if typed != CASE["password"]:
        sys.stderr.write("bob@192.0.2.5: Permission denied (publickey,password).\n")
        sys.exit(255)
# What the real one does: the words joined by spaces, given to the far shell.
command = " ".join(args[args.index("--") + 1:])
if "-tt" in args:
    mode = termios.tcgetattr(0)
    mode[3] |= termios.ECHO          # the far terminal's own, on by default
    termios.tcsetattr(0, termios.TCSANOW, mode)
env = dict(os.environ, HOME=BASE + "/home", FAKE_UID="1000", FAR_SECRET="far-env")
sys.stderr.write(CASE.get("greeting", ""))
sys.stderr.flush()
if "greeting" in CASE:
    import time
    time.sleep(0.3)         # read alone, as a prompt is, and not with what follows
sys.exit(subprocess.call(["/bin/sh", "-c", command], env=env))
'''

SU = COMMON + r'''
_dash, account, _c, command = sys.argv[1:]
typed = ask("Password: ")
note(typed=typed, at="su", account=account)
if typed != CASE["accounts"][account]["password"]:
    sys.stderr.write("su: Authentication failure\n")
    sys.exit(1)
env = dict(os.environ, HOME=BASE + "/" + account,
           FAKE_UID=str(CASE["accounts"][account]["uid"]))
# As util-linux does: what it starts is a session with no terminal of its own.
sys.exit(subprocess.call(["/bin/sh", "-c", command], env=env,
                         start_new_session=True))
'''

SUDO = COMMON + r'''
args = sys.argv[1:]
if args[0] == "-n":
    if not CASE.get("sudo_free"):
        sys.stderr.write("sudo: a password is required\n")
        sys.exit(1)
    args = args[1:]
else:
    prompt = os.environ.get("SUDO_PROMPT", "[sudo] mot de passe : ")
    tty = None
    if args[0] == "-S":
        tty, args = 0, args[1:]
    if args[0] == "-p":
        prompt, args = args[1], args[2:]
    for attempt in range(3):
        typed = ask(prompt.replace("%p", "bob"), tty)
        note(typed=typed, at="sudo")
        if typed == CASE["sudo"]:
            break
        sys.stderr.write("Sorry, try again.\n")
    else:
        sys.exit(1)
os.execvpe(args[0], args, dict(os.environ, FAKE_UID="0"))
'''

ID = r'''#!/bin/sh
case "$1" in -u) echo "${FAKE_UID:-1000}";; -un) echo bob;; esac
'''

INSTALL = r'''#!/bin/sh
{ echo "uid=$(id -u)"; for a in "$@"; do echo "arg=$a"; done; } >> "$FAKE_BASE/installed"
echo "Console password: shown-once"
printf 'password: '
sleep 0.3
exit "${FAKE_INSTALL_STATUS:-0}"
'''


class Far:
    """The far machine, and the programs both sides use."""

    def __init__(self, base, monkeypatch, **case):
        self.base = base
        self.bin = base / "bin"
        self.bin.mkdir()
        (base / "home").mkdir()
        self.case(**case)
        for name, body in ((FAKE_SSH, SSH), ("su", SU), ("sudo", SUDO)):
            self.program(name, f"#!{sys.executable} -I\n" + body)
        self.program("id", ID)
        monkeypatch.setattr(fleet_ssh, "SSH_PROGRAM", FAKE_SSH)
        monkeypatch.setenv("FAKE_BASE", str(base))
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")

    def case(self, **case):
        (self.base / "case").write_text(json.dumps(case))

    def program(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    @property
    def log(self):
        try:
            return [json.loads(line) for line in
                    (self.base / "log").read_text().splitlines()]
        except FileNotFoundError:
            return []

    @property
    def typed(self):
        return [(entry["at"], entry["typed"]) for entry in self.log
                if "typed" in entry]

    @property
    def installed(self):
        try:
            return (self.base / "installed").read_text().splitlines()
        except FileNotFoundError:
            return []

    async def install(self, creds, *, keys=(LINE,), mode="system", timeout=30.0,
                      **more):
        self.steps = []
        return await fp.provision_host(
            "192.0.2.5", creds, payload=_payload(), preauth={"v": 1},
            known_hosts_lines=list(keys), mode=mode, timeout=timeout,
            install_dir=str(self.base / "opt dir"),
            data_dir=str(self.base / "state"),
            on_progress=lambda _host, step: self.steps.append(step), **more)


def _payload():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in (("install.sh", INSTALL), ("start.sh", "#!/bin/sh\n")):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(text), 0o755
            archive.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


@pytest.fixture
def far(tmp_path, monkeypatch):
    # A home with a quote in it: everything goes through two shells.
    base = tmp_path / "it's far"
    base.mkdir()
    return Far(base, monkeypatch, password=LOGIN, sudo=LOGIN)


def _said(result):
    return json.dumps(result)


class TestOneEscalation:
    async def test_another_account_that_is_root(self, far):
        """`su` asks every time it is called: a second call was never answered,
        and the install waited half an hour to fail."""
        far.case(password=LOGIN, accounts={"admin": {"password": ADMIN, "uid": 0}})
        result = await far.install(SshCredentials(
            "bob", password=LOGIN, can_sudo=False, sudo_user="admin",
            sudo_password=ADMIN))
        assert result["ok"] is True and result["code"] == "", result
        assert far.typed == [("ssh", LOGIN), ("ssh", LOGIN), ("su", ADMIN)]
        assert far.installed[0] == "uid=0"
        assert (far.base / "state" / fp.PREAUTH_FILENAME).exists()
        assert list((far.base / "home").iterdir()) == []

    async def test_another_account_that_can_sudo(self, far):
        """What the page asks for: "an account that can sudo", not only root."""
        far.case(password=LOGIN, sudo=ADMIN,
                 accounts={"admin": {"password": ADMIN, "uid": 1001}})
        result = await far.install(SshCredentials(
            "bob", password=LOGIN, can_sudo=False, sudo_user="admin",
            sudo_password=ADMIN))
        assert result["ok"] is True, result
        assert far.typed[2:] == [("su", ADMIN), ("sudo", ADMIN)]
        assert far.installed[0] == "uid=0"

    async def test_the_login_account_through_sudo(self, far):
        result = await far.install(SshCredentials("bob", password=LOGIN))
        assert result["ok"] is True, result
        assert far.typed == [("ssh", LOGIN), ("ssh", LOGIN), ("sudo", LOGIN)]

    async def test_a_sudo_that_asks_nothing_is_typed_nothing(self, far):
        far.case(password=LOGIN, sudo_free=True)
        result = await far.install(SshCredentials("bob", password=LOGIN))
        assert result["ok"] is True, result
        assert far.typed == [("ssh", LOGIN), ("ssh", LOGIN)]

    async def test_the_options_reach_the_installer_as_words(self, far):
        result = await far.install(SshCredentials("bob", password=LOGIN),
                                   options={"docker": False, "node_flags": ["--fleet"]})
        assert result["ok"] is True, result
        assert [line[4:] for line in far.installed[1:]] == [
            "--prefix", str(far.base / "opt dir"), "--data", str(far.base / "state"),
            "--service", "nmesh", "--no-docker", "--fleet"]

    async def test_a_user_install_answers_the_sudo_install_sh_calls(self, far):
        far.program("needs-root", "#!/bin/sh\nexec sudo true\n")
        payload = INSTALL.replace("printf 'password: '", "needs-root")
        assert "needs-root" in payload
        import tests.test_fleet_install as here
        old, here.INSTALL = here.INSTALL, payload
        try:
            result = await far.install(SshCredentials("bob", password=LOGIN),
                                       mode="user")
        finally:
            here.INSTALL = old
        assert result["ok"] is True, result
        assert far.typed == [("ssh", LOGIN), ("ssh", LOGIN), ("sudo", LOGIN)]
        assert far.installed[0] == "uid=1000" and "arg=bob" in far.installed


class TestAPasswordThatIsWrong:
    """Said at once, and typed once: a prompt left unanswered held the run for
    half an hour, and a second try burns the target's lockout."""

    async def test_the_administrators_through_su(self, far):
        far.case(password=LOGIN, accounts={"admin": {"password": "other", "uid": 0}})
        result = await far.install(SshCredentials(
            "bob", password=LOGIN, can_sudo=False, sudo_user="admin",
            sudo_password=ADMIN))
        assert (result["ok"], result["code"]) == (False, "elevation_refused")
        assert far.typed.count(("su", ADMIN)) == 1 and far.installed == []

    async def test_the_administrators_through_sudo(self, far):
        far.case(password=LOGIN, sudo="other")
        begun = time.monotonic()
        result = await far.install(SshCredentials("bob", password=LOGIN,
                                                  sudo_password=ADMIN), timeout=60.0)
        assert time.monotonic() - begun < 30, "it waited for its own timeout"
        assert (result["ok"], result["code"]) == (False, "elevation_refused")
        assert far.typed.count(("sudo", ADMIN)) == 1 and far.installed == []

    async def test_none_given_for_an_account_that_has_one(self, far):
        far.case(password=LOGIN, accounts={"admin": {"password": ADMIN, "uid": 0}})
        result = await far.install(SshCredentials(
            "bob", password=LOGIN, can_sudo=False, sudo_user="admin"))
        assert result["code"] == "elevation_password_missing"

    async def test_the_logins(self, far):
        result = await far.install(SshCredentials("bob", password="wrong"))
        assert (result["error"], result["code"]) == ("authentication failed",
                                                     "auth_failed")
        assert far.typed == [("ssh", "wrong")]


class TestTheScriptIsHeldToItsWord:
    async def test_the_far_environment_is_not_sent_back(self, far, monkeypatch):
        """`ssh` joins its arguments: `sh -c "set -eu…"` ran `set` alone there,
        which printed every variable the far machine had."""
        monkeypatch.setenv("FAKE_INSTALL_STATUS", "3")
        result = await far.install(SshCredentials("bob", password=LOGIN))
        assert result["ok"] is False and result["code"] == "install_failed"
        assert any("shown-once" in line for line in result["output"])
        assert "far-env" not in _said(result)

    async def test_a_failure_nobody_checked_stops_it(self, far):
        """`set -eu` in force, in both phases."""
        code, text = await fleet_ssh.run(
            "192.0.2.5", SshCredentials("bob", password=LOGIN),
            ["/bin/sh", "-c", "set -eu\nfalse\necho went-on"],
            known_hosts_lines=[LINE], timeout=20)
        assert code != 0 and "went-on" not in text and "far-env" not in text
        real = fp._INSTALL_PHASE
        assert real.splitlines()[1] == "set -eu"

    async def test_an_unset_variable_stops_the_install(self, far, monkeypatch):
        monkeypatch.setattr(fp, "_INSTALL_PHASE", fp._INSTALL_PHASE.replace(
            'say "install dir', ': "$NOT_THERE"\n    say "install dir'))
        result = await far.install(SshCredentials("bob", password=LOGIN))
        assert result["ok"] is False and far.installed == []

    async def test_no_password_comes_back_in_the_log(self, far, monkeypatch):
        """The far terminal echoes: one typed outside its prompt is printed.
        `install.sh` here ends on a line that looks like one."""
        far.case(password=LOGIN, sudo_free=True)
        monkeypatch.setenv("FAKE_INSTALL_STATUS", "3")      # its output is kept
        result = await far.install(SshCredentials("bob", password=LOGIN,
                                                  sudo_password=ADMIN))
        assert result["code"] == "install_failed" and result["output"]
        assert ADMIN not in _said(result) and ADMIN not in str(far.log)
        assert LOGIN not in _said(result) and LOGIN not in str(far.steps)


class TestAMachineNobodyConfirmed:
    async def test_nothing_is_sent_and_its_keys_are_shown(self, far, monkeypatch):
        keys = [{"type": "ssh-ed25519", "line": LINE, "fingerprint": "SHA256:x"}]

        async def shown(ip, port=22, timeout=10.0):
            assert (ip, port) == ("192.0.2.5", 22)
            return keys

        monkeypatch.setattr(fleet_ssh, "host_key_fingerprints", shown)
        for creds in (SshCredentials("bob", password=LOGIN),
                      SshCredentials("bob", key_path="/k", sudo_password=ADMIN)):
            for lines in ((), ("",), (None,)):
                result = await far.install(creds, keys=lines)
                assert (result["ok"], result["code"]) == (False, "host_key_unconfirmed")
                assert result["keys"] == keys and "fingerprint" in result["error"]
        assert far.log == []            # ssh was never started
        # Confirmed: the same call goes through.
        done = await far.install(SshCredentials("bob", password=LOGIN),
                                 keys=[keys[0]["line"]])
        assert done["ok"] is True

    async def test_a_key_that_is_not_the_confirmed_one(self, far, monkeypatch):
        async def nothing_heard(_ip, _port, _timeout):
            return ""
        monkeypatch.setattr(fleet_ssh, "_keyscan", nothing_heard)
        far.program(FAKE_SSH, "#!/bin/sh\necho 'Host key verification failed.' >&2\n"
                           "exit 255\n")
        result = await far.install(SshCredentials("bob", password=LOGIN))
        assert result["code"] == "host_key_changed" and result["keys"] == []

    def test_ssh_is_told_to_accept_no_other(self):
        options = " ".join(fleet_ssh._base_options(
            None, SshCredentials("bob", password=LOGIN), 22))
        assert "StrictHostKeyChecking=yes" in options
        assert "UserKnownHostsFile=/dev/null" in options
        assert "accept-new" not in options


SSH_ADD = COMMON + r'''
if sys.argv[1:] == ["-L"]:
    print("ssh-ed25519 AAAA bob")
    sys.exit(0)
note(run="ssh-add", argv=sys.argv[1:], sock=os.environ["SSH_AUTH_SOCK"])
if CASE.get("phrase"):
    prompt = "Enter passphrase for %s: " % sys.argv[1]
    for attempt in range(3):
        typed = ask(prompt)
        note(typed=typed, at="ssh-add")
        if typed == CASE["phrase"]:
            sys.exit(0)
        prompt = "Bad passphrase, try again for %s: " % sys.argv[1]
    sys.exit(1)
'''

SSH_AGENT = r'''
import socket, sys, time
listening = socket.socket(socket.AF_UNIX)
listening.bind(sys.argv[sys.argv.index("-a") + 1])
time.sleep(60)
'''


class TestAPassphrase:
    """Typed to `ssh-add` on this machine, before there is a connection. Any
    far machine can write "Enter passphrase for key"."""

    @pytest.fixture(autouse=True)
    def _tools(self, far, tmp_path):
        far.program("ssh-add", f"#!{sys.executable} -I\n" + SSH_ADD)
        far.program("ssh-agent", f"#!{sys.executable} -I\n" + SSH_AGENT)
        self.key = tmp_path / "id"
        self.key.write_text("key")

    def _creds(self):
        return SshCredentials("bob", key_path=str(self.key), key_passphrase=PHRASE)

    async def _run(self, far):
        return await fleet_ssh.run(
            "192.0.2.5", self._creds(), ["echo", "hello"], request_tty=True,
            known_hosts_lines=[LINE], timeout=20)

    async def test_it_opens_the_key_and_ssh_is_never_given_it(self, far):
        far.case(phrase=PHRASE)
        code, text = await self._run(far)
        assert code == 0 and "hello" in text
        assert far.typed == [("ssh-add", PHRASE)]
        added, ssh = [entry for entry in far.log if "run" in entry]
        assert f"IdentityAgent={added['sock']}" in ssh["argv"]
        named = ssh["argv"][ssh["argv"].index("-i") + 1]
        assert named.endswith(".pub") and str(self.key) not in ssh["argv"]
        assert not os.path.exists(os.path.dirname(added["sock"]))

    async def test_a_far_machine_that_asks_for_it_gets_nothing(self, far):
        """A key without a passphrase, and one typed all the same."""
        far.case(greeting=f"Enter passphrase for key '{self.key}': ")
        _code, text = await self._run(far)
        assert far.typed == [] and PHRASE not in text

    async def test_a_wrong_one_is_said_before_any_connection(self, far):
        far.case(phrase="other")
        with pytest.raises(SshError) as refused:
            await self._run(far)
        assert refused.value.code == "passphrase_refused"
        assert far.typed == [("ssh-add", PHRASE)]
        assert not any(entry.get("run") == "ssh" for entry in far.log)


def test_the_fakes_are_programs(far):
    assert all(path.stat().st_mode & stat.S_IXUSR for path in far.bin.iterdir())

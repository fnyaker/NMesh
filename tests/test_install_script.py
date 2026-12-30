"""The ./install.sh installer has to lay NMesh down cleanly on any machine.

It reimplements nothing from `start.sh`: it installs a copy of the tree and
points a service at it. The traps covered here are the ones that break a real
installation — `systemctl` present with no systemd behind it (the case for most
container images), no root, no sudo, and the node's state that has to survive an
update.

We source install.sh in library mode (NMESH_INSTALL_LIB=1): nothing is
installed, nothing is launched.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src import boot

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None,
                                reason="bash is needed to test the installer")


def run_snippet(tmp_path, snippet, *, fake_bins=(), env=None, isolate=False):
    """Source install.sh in library mode, then run `snippet`."""
    stub_dir = tmp_path / "stubbin"
    stub_dir.mkdir(exist_ok=True)
    base_path = "/usr/bin:/bin:/usr/sbin:/sbin"
    if isolate:
        for tool in ("dirname", "id", "cat", "mkdir", "rm", "tar", "env", "uname"):
            real = shutil.which(tool)
            if real and not (stub_dir / tool).exists():
                (stub_dir / tool).symlink_to(real)
        base_path = ""
    for name, body in fake_bins:
        path = stub_dir / name
        if path.is_symlink():
            path.unlink()
        path.write_text(body)
        path.chmod(0o755)
    environment = {
        "PATH": f"{stub_dir}:{base_path}" if base_path else str(stub_dir),
        "HOME": str(tmp_path / "home"),
        "NMESH_INSTALL_LIB": "1",
    }
    environment.update(env or {})
    (tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run(
        [BASH, "-c", f'. "{INSTALL}"\n{snippet}'],
        capture_output=True, text=True, env=environment, timeout=60)


class TestInitDetection:
    def test_systemctl_without_systemd_is_not_systemd(self, tmp_path):
        """The container trap: `systemctl` is there, systemd is not. Every
        command would end in "Failed to connect to bus"."""
        result = run_snippet(
            tmp_path, "detect_init",
            fake_bins=[("systemctl", "#!/bin/sh\nexit 1\n")],
            env={"NMESH_SYSTEMD_RUN_DIR": str(tmp_path / "no-systemd")},
            isolate=True)
        assert result.stdout.strip() == "none"

    def test_launchd_is_detected(self, tmp_path):
        result = run_snippet(tmp_path, "detect_init",
                             fake_bins=[("launchctl", "#!/bin/sh\nexit 0\n")],
                             isolate=True)
        assert result.stdout.strip() == "launchd"

    def test_nothing_at_all_is_none(self, tmp_path):
        assert run_snippet(tmp_path, "detect_init",
                           isolate=True).stdout.strip() == "none"


class TestPrivileges:
    def test_no_sudo_no_doas_is_refused_not_guessed(self, tmp_path):
        result = run_snippet(
            tmp_path, 'detect_sudo; echo "[$SUDO]"',
            fake_bins=[("id", "#!/bin/sh\necho 1000\n")], isolate=True)
        assert result.stdout.strip() == "[none]"

    def test_doas_is_accepted(self, tmp_path):
        result = run_snippet(
            tmp_path, 'detect_sudo; echo "[$SUDO]"',
            fake_bins=[("id", "#!/bin/sh\necho 1000\n"),
                       ("doas", "#!/bin/sh\nexit 0\n")], isolate=True)
        assert result.stdout.strip() == "[doas]"

    def test_root_needs_no_prefix(self, tmp_path):
        result = run_snippet(
            tmp_path, 'detect_sudo; echo "[$SUDO]"',
            fake_bins=[("id", "#!/bin/sh\necho 0\n")], isolate=True)
        assert result.stdout.strip() == "[]"


class TestTheCommandLine:
    """`nmeshctl` runs the script of the version in place, for an administrator
    over SSH as for anybody."""

    def test_where_it_goes(self, tmp_path):
        root = run_snippet(tmp_path, "cli_path",
                           fake_bins=[("id", "#!/bin/sh\necho 0\n")], isolate=True)
        assert root.stdout.strip() == "/usr/local/bin/nmeshctl"
        user = run_snippet(tmp_path, "cli_path",
                           fake_bins=[("id", "#!/bin/sh\necho 1000\n")], isolate=True)
        assert user.stdout.strip() == str(tmp_path / "home" / ".local/bin/nmeshctl")

    def _install(self, tmp_path, tree):
        result = run_snippet(
            tmp_path, f'install_cli "{tree}"',
            fake_bins=[("id", "#!/bin/sh\necho 1000\n")],
            env={"PATH": f"{tmp_path / 'stubbin'}:/usr/bin:/bin"})
        assert result.returncode == 0, result.stderr
        return Path(result.stdout.strip())

    def test_it_runs_the_version_in_place(self, tmp_path):
        tree = tmp_path / "it's a tree" / "current"
        for name, version in (("a", 1), ("b", 2)):
            scripts = tree.parent / name / "scripts"
            scripts.mkdir(parents=True)
            (scripts / "nmeshctl.py").write_text(f"import sys\nprint({version}, sys.argv[1:])\n")
        tree.symlink_to("a")
        placed = self._install(tmp_path, tree)
        def run():
            return subprocess.run([str(placed), "x y"], capture_output=True, text=True,
                                  timeout=30, env={"PATH": "/usr/bin:/bin:/usr/local/bin"}).stdout
        assert run() == "1 ['x y']\n"
        tree.unlink()
        tree.symlink_to("b")
        assert run() == "2 ['x y']\n"

    def test_a_link_in_its_place_is_replaced_not_followed(self, tmp_path):
        (tmp_path / "tree" / "scripts").mkdir(parents=True)
        (tmp_path / "tree" / "scripts" / "nmeshctl.py").write_text("")
        mine = tmp_path / "mine"
        mine.write_text("precious")
        bin_dir = tmp_path / "home" / ".local/bin"
        bin_dir.mkdir(parents=True)
        for name in ("nmeshctl", "nmeshctl.tmp"):
            (bin_dir / name).symlink_to(mine)
        assert not self._install(tmp_path, tmp_path / "tree").is_symlink()
        assert mine.read_text() == "precious"

    def test_the_shipped_one_starts_with_a_shebang(self):
        assert (ROOT / "scripts" / "nmeshctl.py").read_text().startswith(
            "#!/usr/bin/env python3\n")


class TestPaths:
    def test_root_installs_under_opt(self, tmp_path):
        result = run_snippet(tmp_path, "default_prefix",
                             fake_bins=[("id", "#!/bin/sh\necho 0\n")],
                             isolate=True)
        assert result.stdout.strip() == "/opt/nmesh"

    def test_a_user_install_needs_no_root(self, tmp_path):
        result = run_snippet(tmp_path, "default_prefix",
                             fake_bins=[("id", "#!/bin/sh\necho 1000\n")],
                             isolate=True)
        prefix = result.stdout.strip()
        assert prefix.endswith("/nmesh")
        assert not prefix.startswith("/opt")

    def test_root_state_lives_in_var_lib(self, tmp_path):
        result = run_snippet(tmp_path, "default_data",
                             fake_bins=[("id", "#!/bin/sh\necho 0\n")],
                             isolate=True)
        assert result.stdout.strip() == "/var/lib/nmesh"

    def test_a_user_s_state_is_apart_from_the_program(self, tmp_path):
        """And each service has its own: two nodes never share an identity."""
        fakes = [("id", "#!/bin/sh\necho 1000\n")]
        ask = lambda snippet, **env: run_snippet(
            tmp_path, snippet, fake_bins=fakes, isolate=True, env=env).stdout.strip()
        state = tmp_path / "home/.local/state/nmesh"
        assert ask("default_data") == str(state)
        assert ask("SERVICE=two; default_data") == f"{state}-two"
        assert ask("default_data", XDG_STATE_HOME="/s") == "/s/nmesh"


class TestServiceUnits:
    ROOT_UNIT = ('systemd_unit /opt/nmesh "/var/lib/my nmesh" nm "--fleet" '
                 'multi-user.target false false /usr/bin/python3')

    def test_systemd_unit_runs_start_sh(self, tmp_path):
        out = run_snippet(tmp_path, self.ROOT_UNIT).stdout
        assert 'ExecStart="/opt/nmesh/start.sh" --fleet\n' in out
        assert 'Environment="NMESH_DATA=/var/lib/my nmesh"\n' in out
        assert 'Environment="NMESH_CONFIG=/var/lib/my nmesh/nmesh.conf"\n' in out
        assert "User=nm\n" in out
        assert "Restart=always" in out
        assert "NoNewPrivileges=yes" in out
        # The node leaves to come back on another version only when it knows
        # something will start it again.
        assert "Environment=NMESH_SERVICE_MANAGED=1\n" in out
        assert "ProtectSystem=full" in out
        # Which liboqs is start.sh's to say: it goes with the version.
        assert "OQS_INSTALL_PATH" not in out

    def test_root_takes_the_step_before_the_node_starts(self, tmp_path):
        out = run_snippet(tmp_path, self.ROOT_UNIT).stdout
        step = next(line for line in out.splitlines() if line.startswith("ExecStartPre="))
        # "+": as root whatever User= says; "-": a failure is no reason not to start.
        assert step.startswith("ExecStartPre=+-/usr/bin/env ")
        assert step.endswith('/usr/bin/python3 -I -B "/opt/nmesh/boot.py" step '
                             '--prefix "/opt/nmesh" --data "/var/lib/my nmesh" --user nm')
        # Not the node's HOME, which this unit sets for everything it runs: root's
        # pip would take its settings from a file the node wrote.
        assert 'Environment="HOME=/var/lib/my nmesh"\n' in out
        home = re.search(r'"HOME=([^"]*)"', step).group(1)
        assert home and not home.startswith("/var/lib/my nmesh")
        # Compiling liboqs outlasts systemd's 90 seconds.
        assert int(re.search(r"^TimeoutStartSec=(\d+)$", out, re.M).group(1)) >= 2 * boot.BUILD_TIMEOUT
        assert "Environment=NMESH_STEP_DONE=1\n" in out

    def test_a_personal_unit_leaves_the_step_to_start_sh(self, tmp_path):
        out = run_snippet(tmp_path, 'systemd_unit /p /d "" "" default.target').stdout
        for word in ("ExecStartPre", "NMESH_STEP_DONE", "HOME=", "TimeoutStartSec"):
            assert word not in out, word

    @pytest.mark.skipif(shutil.which("systemd-analyze") is None,
                        reason="needs systemd-analyze")
    def test_systemd_accepts_it(self, tmp_path):
        prefix = tmp_path / "opt"
        prefix.mkdir()
        (prefix / "start.sh").write_text("#!/bin/sh\n")
        (prefix / "start.sh").chmod(0o755)
        unit = run_snippet(tmp_path, self.ROOT_UNIT.replace("/opt/nmesh", str(prefix))
                           .replace(" nm ", " daemon ")).stdout
        path = tmp_path / "nmesh.service"
        path.write_text(unit)
        result = subprocess.run(["systemd-analyze", "verify", str(path)],
                                capture_output=True, text=True, timeout=60)
        ours = [line for line in result.stderr.splitlines() if "nmesh.service" in line]
        assert not ours, ours

    def test_the_unit_says_nothing_about_docker_unless_granted(self, tmp_path):
        """An account that can reach the docker socket can start a privileged
        container bind-mounting `/`. That is root on the machine, so the unit
        carries the group only when this run granted it (`settle_docker`)."""
        plain = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh nm "" multi-user.target').stdout
        assert "SupplementaryGroups" not in plain
        asked = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh nm "" multi-user.target false true'
        ).stdout
        assert "SupplementaryGroups=docker" in asked
        # And it is nothing to grant when the node is already root.
        as_root = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh "" "" multi-user.target false true'
        ).stdout
        assert "SupplementaryGroups" not in as_root

    def test_systemd_unit_omits_user_when_empty(self, tmp_path):
        out = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh "" "" default.target').stdout
        assert "User=" not in out
        assert "WantedBy=default.target" in out

    def test_openrc_runs_the_wrapper(self, tmp_path):
        """supervise-daemon starts its command again without start_pre, so what it
        runs has to take the step itself, as root, before becoming the node."""
        out = run_snippet(
            tmp_path, 'openrc_service /opt/nmesh /var/lib/nmesh nm nmesh').stdout
        assert 'command="/opt/nmesh/service"' in out
        assert "command_user" not in out and "start_pre" not in out

    def test_the_wrapper_of_a_node_that_runs_as_root(self, tmp_path):
        out = run_snippet(tmp_path, 'service_wrapper /o /d "" "--fleet" python3').stdout
        assert out.endswith('exec "$prefix/start.sh" --fleet\n')
        assert "setuid" not in out

    def test_openrc_starts_the_node_again_when_it_leaves(self, tmp_path):
        """The unit tells the node something will restart it, so it must be
        true: `command_background` is start-stop-daemon's start-and-forget, and
        a node that exited to come back on an update stayed down for good."""
        out = run_snippet(
            tmp_path,
            'openrc_service /opt/nmesh /var/lib/nmesh nm nmesh').stdout
        assert "supervisor=supervise-daemon" in out
        assert "respawn_max=0" in out
        assert "command_background" not in out

    def test_runit_service_says_something_will_restart_it(self, tmp_path):
        """Android has no init a package can reach; runsv is what watches a node
        under Termux. Without this the node refuses to leave after installing an
        update and the phone keeps running yesterday's code."""
        out = run_snippet(
            tmp_path,
            'PREFIX=/data/data/com.termux/files/usr '
            'runit_service /opt/nmesh /var/lib/nmesh "--fleet"').stdout
        assert "exec ./start.sh --fleet" in out
        assert 'export NMESH_DATA="/var/lib/nmesh"' in out
        assert "export NMESH_SERVICE_MANAGED=1" in out
        assert 'export NMESH_CONFIG="/var/lib/nmesh/nmesh.conf"' in out

    def test_launchd_plist_is_well_formed(self, tmp_path):
        out = run_snippet(
            tmp_path,
            'launchd_plist /opt/nmesh /var/lib/nmesh org.nmesh.x "--fleet"').stdout
        import xml.etree.ElementTree as ET
        ET.fromstring(out)          # raises if the plist is malformed
        assert "/opt/nmesh/start.sh" in out
        assert "<string>--fleet</string>" in out
        assert "NMESH_SERVICE_MANAGED" in out
        assert "<string>/var/lib/nmesh/nmesh.conf</string>" in out

    def test_as_root_launchd_runs_the_wrapper_too(self, tmp_path):
        out = run_snippet(
            tmp_path, 'launchd_plist /opt/nmesh /d org.nmesh.x "" service').stdout
        assert "<string>/opt/nmesh/service</string>" in out and "start.sh" not in out


class TestServiceAccount:
    """The node runs under an account of its own: its identity, its session
    store and the console password's hash must be readable only by it."""

    def test_an_existing_account_is_not_recreated(self, tmp_path):
        result = run_snippet(
            tmp_path, 'SUDO=; create_service_user nmesh /opt/nmesh && echo REUSED',
            fake_bins=[("id", "#!/bin/sh\nexit 0\n"),
                       ("useradd", "#!/bin/sh\necho CREATED >&2\nexit 0\n")],
            isolate=True)
        assert "REUSED" in result.stdout
        assert "CREATED" not in result.stderr

    def test_creation_falls_through_to_the_next_tool(self, tmp_path):
        """Every distro spells "system account" differently and refuses the
        others' options: we try, we do not guess."""
        result = run_snippet(
            tmp_path, 'SUDO=; create_service_user nmesh /opt/nmesh && echo CREATED',
            fake_bins=[("id", "#!/bin/sh\nexit 1\n"),
                       ("useradd", "#!/bin/sh\nexit 1\n"),
                       ("adduser", "#!/bin/sh\nexit 0\n")],
            isolate=True)
        assert "CREATED" in result.stdout

    def test_no_tool_at_all_is_reported_not_assumed(self, tmp_path):
        result = run_snippet(
            tmp_path, 'SUDO=; create_service_user nmesh /opt/nmesh || echo NO_ACCOUNT',
            fake_bins=[("id", "#!/bin/sh\nexit 1\n")], isolate=True)
        assert "NO_ACCOUNT" in result.stdout

    def test_joining_a_group_tries_every_spelling(self, tmp_path):
        """Every distro spells this differently and most reject the others'
        flags — the same reason `create_service_user` works the way it does."""
        result = run_snippet(
            tmp_path, 'SUDO=; add_to_group nmesh docker && echo JOINED',
            fake_bins=[("usermod", "#!/bin/sh\nexit 1\n"),
                       ("gpasswd", "#!/bin/sh\nexit 0\n")],
            isolate=True)
        assert "JOINED" in result.stdout

    def test_no_tool_to_join_a_group_is_reported_not_assumed(self, tmp_path):
        result = run_snippet(
            tmp_path, 'SUDO=; add_to_group nmesh docker || echo NOT_JOINED',
            isolate=True)
        assert "NOT_JOINED" in result.stdout

    # -- docker: on for a root install, off when refused, and the refusal kept --

    _ROOT_ID = ("id", "#!/bin/sh\nif [ \"$1\" = -u ]; then echo 0; else echo root; fi\n")
    _USER_ID = ("id", "#!/bin/sh\nif [ \"$1\" = -u ]; then echo 1000; else echo me; fi\n")
    _DOCKER = ("getent", "#!/bin/sh\nexit 0\n")
    _NO_DOCKER = ("getent", "#!/bin/sh\nexit 2\n")

    def _settle(self, tmp_path, *, asked="false", wanted="false", fakes=(),
                choices=None):
        file = tmp_path / "choices"
        if choices is not None:
            file.write_text(choices)
        result = run_snippet(
            tmp_path,
            f'SUDO=; SERVICE=nmesh; WANT_DOCKER={wanted}; DOCKER_ASKED={asked}; '
            'DOCKER_DEFAULTED=false; settle_docker; '
            'echo "want=$WANT_DOCKER default=$DOCKER_DEFAULTED"',
            fake_bins=list(fakes), env={"NMESH_CHOICES": str(file)})
        return result.stdout, (file.read_text() if file.exists() else None)

    def test_a_root_install_manages_docker_by_default(self, tmp_path):
        """Whoever installs with sudo administers the machine; a node that
        cannot manage the containers beside it makes the fleet `docker` right
        a permission to ask for something it cannot do."""
        out, _ = self._settle(tmp_path, fakes=[self._ROOT_ID, self._DOCKER])
        assert "want=true default=true" in out

    def test_no_docker_on_the_machine_means_no_grant(self, tmp_path):
        out, _ = self._settle(tmp_path, fakes=[self._ROOT_ID, self._NO_DOCKER])
        assert "want=false" in out

    def test_a_user_install_is_never_granted_docker_by_default(self, tmp_path):
        out, _ = self._settle(tmp_path, fakes=[self._USER_ID, self._DOCKER])
        assert "want=false default=false" in out

    def test_a_refusal_is_remembered_across_upgrades(self, tmp_path):
        """Re-running the installer is how a node is upgraded. A default that
        quietly re-granted root to a node whose operator took it away would make
        every upgrade a security regression."""
        out, kept = self._settle(tmp_path, asked="true", wanted="false",
                                 fakes=[self._ROOT_ID, self._DOCKER])
        assert "want=false" in out and kept.strip() == "docker=no"
        out, _ = self._settle(tmp_path, fakes=[self._ROOT_ID, self._DOCKER],
                              choices=kept)
        assert "want=false" in out and "refused on an earlier run" in out

    def test_asking_again_overrides_the_refusal(self, tmp_path):
        out, kept = self._settle(tmp_path, asked="true", wanted="true",
                                 fakes=[self._ROOT_ID, self._DOCKER],
                                 choices="docker=no\nother=1\n")
        assert "want=true default=false" in out
        assert kept.splitlines() == ["other=1", "docker=yes"]

    def test_a_group_that_is_not_there_is_not_there(self, tmp_path):
        """`--docker` on a machine with no docker has to say so rather than
        create the group and hand out membership of nothing."""
        present = run_snippet(
            tmp_path, 'group_exists docker && echo YES',
            fake_bins=[("getent", "#!/bin/sh\nexit 0\n")], isolate=True)
        assert "YES" in present.stdout
        missing = run_snippet(
            tmp_path, 'group_exists docker || echo NO',
            fake_bins=[("getent", "#!/bin/sh\nexit 2\n")], isolate=True)
        assert "NO" in missing.stdout

    def test_owner_spec_without_a_group_is_the_bare_name(self, tmp_path):
        """`chown nmesh:nmesh` fails outright when the distro put the account in
        `nogroup` — and would leave the tree unreadable for the node."""
        result = run_snippet(tmp_path, "owner_spec nmesh",
                             fake_bins=[("id", "#!/bin/sh\nexit 1\n")],
                             isolate=True)
        assert result.stdout.strip() == "nmesh"

    def test_owner_spec_uses_the_group_when_there_is_one(self, tmp_path):
        result = run_snippet(tmp_path, "owner_spec nmesh",
                             fake_bins=[("id", "#!/bin/sh\necho nmesh\n")],
                             isolate=True)
        assert result.stdout.strip() == "nmesh:nmesh"


class TestDirectories:
    def test_a_writable_parent_is_never_escalated(self, tmp_path):
        """The real bug: `sudo mkdir -p ~/.local/share/nmesh/data` gave the
        directory to root, and the node died on its very first write
        ("Permission denied: …/data/node.key.tmp")."""
        marker = tmp_path / "sudo-was-called"
        target = tmp_path / "home" / "share" / "nmesh" / "data"
        result = run_snippet(
            tmp_path,
            f'SUDO=sudo; is_root() {{ return 1; }}; ensure_dir "{target}" ""',
            fake_bins=[("sudo", f"#!/bin/sh\ntouch {marker}\nexec \"$@\"\n")])
        assert result.returncode == 0, result.stderr
        assert target.is_dir()
        assert not marker.exists()

    def test_an_unreachable_parent_does_escalate(self, tmp_path):
        marker = tmp_path / "sudo-was-called"
        result = run_snippet(
            tmp_path,
            f'SUDO=sudo; is_root() {{ return 1; }}; ensure_dir /proc/nmesh-nope "" || true',
            fake_bins=[("sudo", f"#!/bin/sh\ntouch {marker}\nexit 1\n")])
        assert marker.exists()


class TestAsAccount:
    """What runs a command as the node's account, and with what."""

    _ROOT = ("id", '#!/bin/sh\n[ "$*" = -u ] && { echo 0; exit; }\n'
                   'case "$2" in nmesh) echo 996;; *) echo 0;; esac\n')
    _RUNUSER = ("runuser", '#!/bin/sh\necho "[$*]"; env\n')

    def _run(self, tmp_path, snippet, *fakes, **env):
        return run_snippet(
            tmp_path, f'RUN_USER=nmesh; DATA=/i; SYSTEM_PATH=/s; {snippet}',
            fake_bins=[self._ROOT, *fakes], env=env).stdout.strip()

    def test_it_changes_account_and_keeps_only_the_way_out(self, tmp_path):
        out = self._run(tmp_path, "as_account do it", self._RUNUSER,
                        HTTPS_PROXY="http://192.0.2.1:3128", GH_TOKEN="secret")
        command, *kept = out.splitlines()
        # What names a proxy may hold its password: never in a command line.
        assert command == "[-u nmesh -- env PATH=/s HOME=/i USER=nmesh LOGNAME=nmesh do it]"
        assert "HTTPS_PROXY=http://192.0.2.1:3128" in kept
        assert "secret" not in out and not any("()" in line for line in kept)

    @pytest.mark.parametrize("path, shared", (
        ("/var/log", 0), ("/etc/.", 0), ("there", 0), ("/srv/nmesh", 1)))
    def test_a_shared_directory_is_seen_whatever_its_spelling(self, tmp_path, path, shared):
        (tmp_path / "there").symlink_to("/etc")
        assert run_snippet(tmp_path, f"shared_dir {tmp_path / path} && echo 0 || echo 1"
                           ).stdout.strip() == str(shared)

    def test_a_refused_update_grant_stays_refused(self, tmp_path):
        run = """SERVICE=x
            again() { ALLOW_UPDATE="$1"; ALLOW_UPDATE_ASKED="$2"; settle_update >/dev/null
                      printf '%s ' "$ALLOW_UPDATE"; }
            cd "$(mktemp -d)"; NMESH_CHOICES="$PWD/choices"
            again true false; again false true; again true false; again true true; again true false"""
        assert run_snippet(tmp_path, run).stdout.split() == [
            "true", "false", "false", "true", "true"]

    def test_it_says_when_the_command_failed(self, tmp_path):
        out = self._run(tmp_path, "as_account x && echo OK || echo FAILED",
                        ("runuser", "#!/bin/sh\nexit 3\n"))
        assert out == "FAILED"

    def test_it_passes_its_input_on(self, tmp_path):
        out = self._run(tmp_path, "echo through | as_account cat",
                        ("runuser", "#!/bin/sh\nexec cat\n"))
        assert out == "through"

    def test_an_account_of_one_s_own_changes_nothing(self, tmp_path):
        out = run_snippet(tmp_path, 'RUN_USER="$(id -un)"; as_account echo direct',
                          fake_bins=[self._RUNUSER]).stdout.strip()
        assert out == "direct"

    def test_quoting_survives_a_shell(self, tmp_path):
        """`su -c` takes one string, where runuser takes the arguments."""
        out = run_snippet(
            tmp_path, """sh -c "printf '<%s>' $(shell_quote "it's" 'a b' '$HOME' '')" """)
        assert out.stdout == "<it's><a b><$HOME><>"


class TestPasswordReset:
    def test_the_flag_is_documented(self):
        import subprocess as sp
        result = sp.run([BASH, str(INSTALL), "--help"], capture_output=True,
                        text=True, timeout=30, cwd=str(ROOT))
        assert "--reset-password" in result.stdout

    def test_it_delegates_the_hashing_to_the_node(self):
        """The credential's format must exist in one place only: a second
        implementation in shell that diverged would be a silent authentication
        bug."""
        text = INSTALL.read_text()
        assert "nmesh_password.py" in text
        assert "scrypt" not in text


class TestHelp:
    def test_help_mentions_the_essentials(self):
        result = subprocess.run([BASH, str(INSTALL), "--help"],
                                capture_output=True, text=True, timeout=30,
                                cwd=str(ROOT))
        assert result.returncode == 0
        for expected in ("--uninstall", "--prefix", "--purge", "start.sh",
                         "NMESH_PREFIX"):
            assert expected in result.stdout

    def test_the_script_parses(self):
        assert subprocess.run([BASH, "-n", str(INSTALL)], timeout=30).returncode == 0

    def test_the_script_is_executable(self):
        assert os.access(INSTALL, os.X_OK)


class TestPrefixIsNotOurs:
    """Termux exports PREFIX — its own /data/data/com.termux/files/usr — and
    assigning to an inherited exported variable keeps it exported. The installer
    called its install directory PREFIX, so every child, start.sh included, was
    handed the install directory as Termux's prefix: start.sh's Android probe
    ($PREFIX/bin/pkg) found nothing and set a phone up as a Debian box, down to
    apt package names and a hunt for sudo."""

    def _code(self):
        return "\n".join(line for line in INSTALL.read_text().splitlines()
                         if not line.strip().startswith("#"))

    def test_the_installer_never_assigns_to_prefix(self):
        import re
        assert not re.search(r'(?<![A-Z_])PREFIX=', self._code())

    def test_the_installer_never_takes_its_install_dir_from_prefix(self):
        import re
        assert not re.search(r'INSTALL_DIR=.*\$\{?PREFIX\b', self._code())

    def test_prefix_is_only_ever_read_as_termux_own(self):
        """It is read again now — to find Termux's pkg, its service directory,
        its sh, and the bin directory its shell finds `nmeshctl` in — and that
        is exactly the value the rename protects."""
        import re
        termux_paths = ("bin/pkg", "bin/sh", "var/service", "var/log/sv",
                        "bin/nmeshctl")
        for line in self._code().splitlines():
            if re.search(r'\$\{?PREFIX\b', line):
                assert any(path in line for path in termux_paths), line

    def test_the_install_directory_has_a_name_of_its_own(self):
        code = self._code()
        assert 'INSTALL_DIR="${NMESH_PREFIX:-}"' in code
        assert '--prefix)     INSTALL_DIR=' in code

    def test_termux_keeps_its_prefix_when_the_installer_runs_start_sh(self, tmp_path):
        """The environment start.sh is handed must still describe the machine."""
        result = run_snippet(
            tmp_path,
            'INSTALL_DIR=/somewhere/else; echo "PREFIX=[${PREFIX:-}]"',
            env={"PREFIX": "/data/data/com.termux/files/usr"},
        )
        assert "PREFIX=[/data/data/com.termux/files/usr]" in result.stdout


class TestAndroidService:
    """A phone had "No supported init system found — nothing will start
    automatically", and the manual command it offered was `sudo -u <yourself>`,
    which on Termux prints sudo's help screen. Android has no init a package can
    reach, but termux-services runs runit inside the app."""

    def _termux(self, tmp_path):
        """A PREFIX that looks like Termux's, with the tools it ships."""
        prefix = tmp_path / "usr"
        (prefix / "bin").mkdir(parents=True, exist_ok=True)
        for name in ("pkg", "sv", "sv-enable"):
            tool = prefix / "bin" / name
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
        return prefix

    def test_termux_with_services_has_a_service_manager(self, tmp_path):
        """Isolated: on a host with a booted systemd, the host's `systemctl` on
        PATH answered first and the phone was never asked about."""
        prefix = self._termux(tmp_path)
        result = run_snippet(
            tmp_path, 'detect_init', isolate=True,
            env={"PREFIX": str(prefix),
                 "PATH": f"{prefix}/bin:{tmp_path / 'stubbin'}"})
        assert result.stdout.strip() == "runit"

    def test_a_phone_without_termux_services_is_offered_them(self, tmp_path):
        """Reporting "nothing will start automatically" while the fix is one
        package away is not a report, it is a shrug."""
        prefix = self._termux(tmp_path)
        (prefix / "bin" / "sv-enable").unlink()
        result = run_snippet(
            tmp_path, 'ensure_termux_services && echo INSTALLED || echo GAVE_UP',
            env={"PREFIX": str(prefix), "PATH": f"{prefix}/bin:/usr/bin:/bin"})
        assert "termux-services" in result.stdout + result.stderr

    def test_the_run_script_starts_the_node_in_the_foreground(self, tmp_path):
        """runsv owns the restarting: a run script that daemonises is a service
        that runit thinks died."""
        result = run_snippet(
            tmp_path, 'runit_service /opt/nmesh /var/lib/nmesh "--fleet"',
            env={"PREFIX": "/data/data/com.termux/files/usr"})
        script = result.stdout
        assert script.startswith("#!/data/data/com.termux/files/usr/bin/sh")
        assert "exec ./start.sh --fleet" in script
        assert 'cd "/opt/nmesh"' in script
        assert 'NMESH_DATA="/var/lib/nmesh"' in script
        # `exec 2>&1` is the redirect runit wants; a backgrounded command is
        # what it must never see.
        assert not [line for line in script.splitlines() if line.rstrip().endswith("&")]

    def test_the_service_says_where_its_log_is(self, tmp_path):
        result = run_snippet(tmp_path, 'service_hint runit nmesh',
                             env={"PREFIX": "/data/data/com.termux/files/usr"})
        assert "sv status nmesh" in result.stdout
        assert "/var/log/sv/nmesh/current" in result.stdout

    def test_uninstalling_does_not_install_a_package(self, tmp_path):
        """Removing NMesh from a phone is not the moment to put something new
        on it."""
        text = INSTALL.read_text()
        guard = text[text.index('INIT="$(detect_init)"'):]
        guard = guard[:guard.index("ensure_termux_services")]
        assert '"$UNINSTALL" != true' in guard
        assert '"$RESET_PASSWORD" != true' in guard


class TestOwnership:
    """A user install names itself as the owner, and the string comparison never
    noticed: owner_spec makes "name:group", `id -u`/`id -g` make numbers. So
    every user install chowned its files to itself — a no-op on Linux, a pair of
    warnings on Android, where nothing may chown anything and nothing needs to."""

    def test_my_own_account_is_recognised(self, tmp_path):
        result = run_snippet(
            tmp_path,
            'owner_is_me "$(id -un):$(id -gn)" && echo ME || echo SOMEONE_ELSE')
        assert result.stdout.strip() == "ME"

    def test_my_own_account_without_a_group_is_recognised(self, tmp_path):
        result = run_snippet(tmp_path,
                             'owner_is_me "$(id -un)" && echo ME || echo SOMEONE_ELSE')
        assert result.stdout.strip() == "ME"

    def test_somebody_else_is_not_me(self, tmp_path):
        result = run_snippet(
            tmp_path, 'owner_is_me "nmesh:nmesh" && echo ME || echo SOMEONE_ELSE')
        assert result.stdout.strip() == "SOMEONE_ELSE"

    def test_nothing_is_not_me(self, tmp_path):
        result = run_snippet(tmp_path,
                             'owner_is_me "" && echo ME || echo SOMEONE_ELSE')
        assert result.stdout.strip() == "SOMEONE_ELSE"

    def test_the_manual_hint_never_sudoes_to_yourself(self):
        """`sudo -u you` asks for a password to become who you already are, and
        on Termux it just prints sudo's help."""
        text = INSTALL.read_text()
        hint = text[text.index("No supported init system found"):]
        hint = hint[:hint.index("esac")]
        assert 'owner_is_me "$RUN_USER"' in hint
        assert "cd $INSTALL_DIR && NMESH_DATA=$DATA NMESH_CONFIG=$CONFIG_FILE ./start.sh" in hint


class TestEscalation:
    """`./install.sh --reset-password` on a phone died on "No 'su' binary
    found": Termux ships a sudo that wraps a su only a rooted phone has, and
    install.sh escalated to write a file the account already owned."""

    def test_android_never_escalates(self, tmp_path):
        prefix = tmp_path / "usr"
        (prefix / "bin").mkdir(parents=True)
        (prefix / "bin" / "pkg").write_text("#!/bin/sh\nexit 0\n")
        (prefix / "bin" / "pkg").chmod(0o755)
        # A sudo on PATH, exactly as Termux has one.
        result = run_snippet(
            tmp_path, 'detect_sudo; echo "SUDO=[$SUDO]"',
            fake_bins=[("sudo", "#!/bin/sh\nexit 1\n")],
            env={"PREFIX": str(prefix)})
        assert "SUDO=[]" in result.stdout

    def test_state_that_is_somebody_else_s_is_said_not_escalated(self):
        text = INSTALL.read_text()
        reset = text[text.index('if [ "$RESET_PASSWORD" = true ]; then'):]
        reset = reset[:reset.index("New console password")]
        assert "run_priv" not in reset
        assert 'as_account "$PYTHON" "$SCRIPT" "$DATA"' in reset


class TestTheUpdateGrantIsTheDefault:
    """A node that cannot take a security update is a worse outcome than one
    that can, and what the grant covers is one fixed script the node cannot
    rewrite. So `./install.sh` gives it, and `--no-allow-update` takes it back.

    Both halves have to move together: the sudoers rule is useless under a unit
    with `NoNewPrivileges=yes` (the kernel refuses every setuid binary, `sudo`
    included), which is the confusing failure in `FAQ.md`.
    """

    def test_the_flag_defaults_on(self):
        text = INSTALL.read_text()
        assert "\nALLOW_UPDATE=true\n" in text
        assert "--no-allow-update)" in text

    def test_saying_no_is_still_expressible(self):
        """The absence of a right has to be sayable, or it can only ever be
        added — it is just no longer said by *omitting* a flag."""
        text = INSTALL.read_text()
        assert "--no-allow-update) ALLOW_UPDATE=false" in text

    def test_the_unit_is_relaxed_for_a_node_holding_the_grant(self, tmp_path):
        result = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh nmesh "" multi-user.target true')
        assert "NoNewPrivileges=no" in result.stdout
        assert "ProtectSystem=no" in result.stdout

    def test_and_hardened_for_one_that_refused_it(self, tmp_path):
        result = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh nmesh "" multi-user.target false')
        assert "NoNewPrivileges=yes" in result.stdout
        assert "ProtectSystem=full" in result.stdout

    def test_the_relaxed_unit_names_the_way_back(self, tmp_path):
        """An operator reading the unit must be able to find the flag that
        undoes it without reading the installer."""
        result = run_snippet(
            tmp_path,
            'systemd_unit /opt/nmesh /var/lib/nmesh nmesh "" multi-user.target true')
        assert "--no-allow-update" in result.stdout

    def test_a_default_install_does_not_warn_about_what_it_did_not_grant(self):
        """Those messages are worth printing to somebody who asked for the
        grant. On every install that merely took the default they are noise —
        and one of them fires on every root-as-root install."""
        text = INSTALL.read_text()
        assert 'ALLOW_UPDATE_ASKED=false' in text
        lines = text.splitlines()
        for message in ("the node already runs as root, nothing to grant",
                        "needs root to write a sudoers rule",
                        "no package manager this node knows how to drive"):
            where = next(i for i, line in enumerate(lines) if message in line)
            assert 'ALLOW_UPDATE_ASKED' in lines[where - 1], message


class TestHomebrewIsNeverRoot:
    """`sudo brew` is refused by brew itself, and a grant to run it as root would
    be a grant to run what the account that owns it can rewrite."""

    def _facts(self, escalation):
        from src.apps import fleet_host
        return fleet_host, fleet_host.HostFacts(
            package_manager="brew", escalation=escalation,
            plan={"refresh": ["brew", "update"], "upgrade": ["brew", "upgrade"]})

    @pytest.mark.parametrize("escalation", ["sudo", "doas", "none"])
    def test_it_runs_as_the_account(self, escalation, monkeypatch, tmp_path):
        host, facts = self._facts(escalation)
        wrapper = tmp_path / "wrapper"
        wrapper.write_text("")
        monkeypatch.setattr(host, "UPDATE_WRAPPER", str(wrapper))
        assert facts.can_update and not facts.update_blocked
        assert host.update_plan(facts) == [["brew", "update"], ["brew", "upgrade"]]

    def test_a_node_that_is_root_says_why_it_cannot(self):
        host, facts = self._facts(None)
        assert not facts.can_update and "Homebrew" in facts.update_blocked
        assert host.update_plan(facts) is None

    def test_no_grant_is_written_for_it(self, tmp_path):
        import sys
        (tmp_path / "brew").write_text("#!/bin/sh\n")
        (tmp_path / "brew").chmod(0o755)
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "nmesh_sudoers.py"), "--wrapper"],
            capture_output=True, text=True, timeout=30, env={"PATH": str(tmp_path)})
        assert result.returncode != 0 and not result.stdout


def test_the_package_builds_with_a_backend_that_exists():
    """`setuptools.backends.legacy` never did."""
    import tomllib
    text = (ROOT / "pyproject.toml").read_text()
    build = tomllib.loads(text)["build-system"]
    assert build["build-backend"] == "setuptools.build_meta"
    assert tomllib.loads(text)["tool"]["setuptools"]["packages"]["find"]["include"] == ["src*"]

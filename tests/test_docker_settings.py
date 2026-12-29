"""What a container keeps, and what its environment variables decide.

`docker/entrypoint.sh` is run for real, with a stand-in for the node that prints
its arguments. The settings file used to sit outside the volume — gone at every
image update — and the variables were passed as flags, which beat the file: what
was saved in the console was accepted, then ignored.
"""
import os
import shutil
import pwd
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from src import config

ROOT = Path(__file__).resolve().parent.parent
SH = shutil.which("dash") or shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None, reason="needs a shell")


class Container:
    """One image tree; `data` is the volume, and outlives `recreate`."""

    def __init__(self, base: Path) -> None:
        self.base, self.data = base, base / "volume"
        self.bin = base / "bin"
        self.bin.mkdir()
        (self.bin / "python").symlink_to(sys.executable)
        # Beside the volume, where the node's account can read it: a checkout may
        # be its owner's alone.
        self.entrypoint = Path(shutil.copy(ROOT / "docker" / "entrypoint.sh", base))
        self.images = 0
        self.recreate()

    def recreate(self) -> None:
        self.images += 1
        self.app = self.base / f"app{self.images}"
        (self.app / "scripts").mkdir(parents=True)
        (self.app / "src").mkdir()
        for name in ("config", "pseudo", "safe_file"):
            shutil.copy(ROOT / "src" / f"{name}.py", self.app / "src")
        shutil.copy(ROOT / "scripts" / "nmesh_config.py", self.app / "scripts")
        (self.app / "scripts" / "nmesh_node.py").write_text(
            "import os, sys\nprint('NODE', os.getpid(), os.environ['NMESH_CONFIG'],"
            " *sys.argv[1:])\n"
            "print('WHO', os.getuid(), *os.getgroups(), os.environ.get('HOME'))\n")

    def start(self, *args, **env):
        process = subprocess.Popen(
            [SH, str(self.entrypoint), *args], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "NMESH_APP": str(self.app),
                 "NMESH_DATA": str(self.data), **env})
        out, self.errors = process.communicate(timeout=60)
        assert process.returncode == 0, self.errors
        self.who = out.split("WHO ", 1)[1].split()
        words = out.split("NODE ", 1)[1].splitlines()[0].split()
        self.same_process = int(words[0]) == process.pid
        self.config_path = words[1]
        return words[2:]

    @property
    def settings(self) -> dict:
        values, problems = config.load(self.config_path)
        assert not problems
        return values

    def save(self, **edits) -> None:
        """What the console does: the whole file, rewritten."""
        merged = {**config.defaults(), **self.settings, **edits}
        config.save(self.config_path, merged)


@pytest.fixture
def container(tmp_path):
    return Container(tmp_path)


class TestSettings:
    def test_the_file_is_in_the_volume_and_nothing_overrides_it(self, container):
        assert container.start() == ["--data", str(container.data)]
        assert container.config_path == str(container.data / "nmesh.conf")
        assert container.settings["listen"] == "0.0.0.0:9000"
        assert container.settings["console_host"] == "0.0.0.0"
        assert container.settings["fleet"] is False

    def test_what_the_console_saved_survives_a_new_image(self, container):
        container.start(NMESH_CONSOLE_PORT="9443")
        container.save(console_port=8900, pseudo="Alice", listen="0.0.0.0:9100")
        container.recreate()
        container.start(NMESH_CONSOLE_PORT="9443")
        assert container.settings["console_port"] == 8900
        assert container.settings["listen"] == "0.0.0.0:9100"
        assert container.settings["pseudo"] == "Alice"
        # The default host is loopback: written over ours, the console of a
        # container answers nobody.
        assert container.settings["console_host"] == "0.0.0.0"

    def test_a_variable_that_changes_is_a_decision(self, container):
        container.start(NMESH_CONSOLE_PORT="9443", NMESH_FLEET="1")
        container.save(console_port=8900, listen="0.0.0.0:9100")
        container.start(NMESH_CONSOLE_PORT="9444", NMESH_FLEET="1")
        assert container.settings["console_port"] == 9444
        assert container.settings["listen"] == "0.0.0.0:9100"
        assert container.settings["fleet"] is True

    def test_a_variable_taken_away_is_one_too(self, container):
        """Fleet can open a shell: commenting the line out has to close it."""
        container.start(NMESH_FLEET="1", NMESH_CONNECTOR_PORT="8790")
        assert container.settings["fleet"] is True
        assert container.settings["connector_port"] == 8790
        container.start()
        assert container.settings["fleet"] is False
        assert container.settings.get("connector_port") is None

    @pytest.mark.parametrize("value", ["0", "false", "no", ""])
    def test_no_is_no(self, container, value):
        container.start(NMESH_FLEET=value, NMESH_NO_TLS=value)
        assert container.settings["fleet"] is False
        assert container.settings["no_tls"] is False

    def test_a_file_from_before_the_volume_is_moved(self, container):
        old = {**config.defaults(), "pseudo": "Alice", "fleet": True}
        config.save(str(container.app / "nmesh.conf"), old)
        container.start()
        assert container.settings["pseudo"] == "Alice"
        assert container.settings["fleet"] is True
        # Loopback was the file's default, never what the node ran with.
        assert container.settings["console_host"] == "0.0.0.0"
        # And once only: the volume's own file is never replaced.
        container.save(pseudo="Bob")
        container.start()
        assert container.settings["pseudo"] == "Bob"

    def test_a_value_that_cannot_be_used_is_said_every_time(self, container):
        for _ in range(2):
            container.start(NMESH_CONSOLE_PORT="ninety")
            assert "console-port" in container.errors
        assert container.settings["listen"] == "0.0.0.0:9000"

    def test_with_nowhere_to_write_the_variables_still_count(self, container):
        (container.data / "nmesh.conf").mkdir(parents=True)
        args = container.start(NMESH_FLEET="1", NMESH_CONSOLE_PORT="9443")
        assert "--fleet" in args and "--no-tls" not in args
        assert args[args.index("--console-port") + 1] == "9443"
        assert args[args.index("--console-host") + 1] == "0.0.0.0"

    def test_a_file_that_cannot_be_read_is_not_replaced(self, tmp_path):
        if os.geteuid() == 0:
            pytest.skip("root reads everything")
        path = tmp_path / "nmesh.conf"
        path.write_text("pseudo = Alice\n")
        path.chmod(0)
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "nmesh_config.py"), str(path),
             "--fleet"], capture_output=True, text=True, timeout=30)
        path.chmod(0o600)
        assert result.returncode == 1 and result.stdout == "--fleet\n"
        assert path.read_text() == "pseudo = Alice\n"


@pytest.mark.skipif(os.geteuid() != 0 or shutil.which("setpriv") is None,
                    reason="only root can become somebody else")
class TestTheNodeIsNotRoot:
    """For real, with `nobody` as the image's account."""

    @pytest.fixture
    def container(self):
        base = Path(tempfile.mkdtemp(prefix="nmesh-docker-", dir="/tmp"))
        base.chmod(0o755)
        self.nobody = pwd.getpwnam("nobody")
        home = base / "home"
        home.mkdir()
        os.chown(home, self.nobody.pw_uid, self.nobody.pw_gid)
        self.env = {"NMESH_ACCOUNT": "nobody", "NMESH_HOME": str(home),
                    "NMESH_ROOT_SSH": str(base / "root-ssh"),
                    "DOCKER_HOST": f"unix://{base}/none.sock"}
        try:
            box = Container(base)
            # The interpreter of the tests may be where only root looks.
            (box.bin / "python").unlink()
            (box.bin / "python").symlink_to(shutil.which(
                "python3", path="/usr/local/bin:/usr/bin:/bin"))
            yield box
        finally:
            shutil.rmtree(base)

    def test_a_volume_filled_by_root_is_handed_over(self, container):
        (container.data / "deep").mkdir(parents=True)
        key = container.data / "deep" / "node.key"
        key.write_text("IDENTITY")
        key.chmod(0o600)
        outside = container.base / "outside"
        outside.write_text("root's")
        (container.data / "link").symlink_to(outside)
        assert container.start(**self.env) == ["--data", str(container.data)]
        assert container.who == [str(self.nobody.pw_uid), self.env["NMESH_HOME"]]
        assert container.same_process
        for path in [container.data, *container.data.rglob("*")]:
            assert path.lstat().st_uid == self.nobody.pw_uid, path
        assert outside.stat().st_uid == 0
        assert container.settings["listen"] == "0.0.0.0:9000"

    def test_the_docker_socket_s_group_goes_along(self, container):
        path = container.base / "docker.sock"
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            os.chown(path, 0, 4321)
            container.start(**{**self.env, "DOCKER_HOST": f"unix://{path}"})
        assert container.who[1:-1] == ["4321"]

    def test_keys_mounted_for_root_are_copied_for_it(self, container):
        mounted = container.base / "root-ssh"
        mounted.mkdir(mode=0o700)
        (mounted / "id_ed25519").write_text("KEY")
        (mounted / "id_ed25519").chmod(0o600)
        for _ in range(2):              # a restart finds the last copy there
            container.start(**self.env)
        copy = Path(self.env["NMESH_HOME"]) / ".ssh" / "id_ed25519"
        assert copy.read_text() == "KEY"
        assert copy.stat().st_uid == self.nobody.pw_uid
        assert copy.stat().st_mode & 0o777 == 0o600
        assert (mounted / "id_ed25519").stat().st_uid == 0

    def test_a_spool_it_cannot_write_is_said(self, container):
        spool = container.base / "usb"
        spool.mkdir()
        container.start(NMESH_SPOOL=str(spool), **self.env)
        assert f"cannot write in {spool}" in container.errors
        assert spool.stat().st_uid == 0

    def test_without_the_right_to_change_it_starts_and_says_so(self, container):
        (container.bin / "setpriv").write_text("#!/bin/sh\nexit 1\n")
        (container.bin / "setpriv").chmod(0o755)
        container.start(**self.env)
        assert container.who[0] == "0" and "runs as root" in container.errors

    @pytest.mark.parametrize("own", [True, False])
    def test_started_as_somebody_it_goes_straight_on(self, container, own):
        """`user:` in compose. A volume that is not that user's is said."""
        container.data.mkdir()
        if own:
            os.chown(container.data, 1234, 1234)
        result = subprocess.run(
            ["setpriv", "--reuid", "1234", "--regid", "1234", "--clear-groups",
             SH, str(container.entrypoint)], text=True, capture_output=True, timeout=60,
            env={"PATH": f"{container.bin}:/usr/bin:/bin", "NMESH_APP": str(container.app),
                 "NMESH_DATA": str(container.data), **self.env})
        assert "WHO 1234" in result.stdout, result.stderr
        assert ("cannot write in" in result.stderr) is not own


class TestTheContainer:
    def test_the_account_is_in_the_image(self):
        text = (ROOT / "docker" / "Dockerfile").read_text()
        assert "useradd --uid 9000 --user-group --create-home" in text
        script = (ROOT / "docker" / "entrypoint.sh").read_text()
        assert '${NMESH_ACCOUNT:-nmesh}' in script and "--no-new-privs" in script

    def test_the_node_is_the_process_that_gets_the_signal(self, container):
        container.start()
        assert container.same_process
        text = (ROOT / "docker" / "Dockerfile").read_text()
        assert 'ENTRYPOINT ["tini", "--", "/entrypoint.sh"]' in text
        assert " tini " in text

    def _ports(self) -> list:
        text = (ROOT / "docker" / "docker-compose.yml").read_text()
        ports = text[text.index("    ports:\n"):text.index("    volumes:\n")]
        return [line.split('"')[1] for line in ports.splitlines()
                if line.strip().startswith('- "')]

    def test_the_console_is_published_on_this_machine_alone(self):
        console = [port for port in self._ports() if port.endswith(":8787")]
        assert console == ["127.0.0.1:8787:8787"]

    def test_both_mesh_ports_are_published(self):
        tcp = config.defaults()["listen"].rsplit(":", 1)[1]
        udp = config.defaults()["udp"]
        ports = self._ports()
        assert f"{tcp}:{tcp}" in ports and f"{udp}:{udp}/udp" in ports
        exposed = (ROOT / "docker" / "Dockerfile").read_text()
        assert f"EXPOSE {tcp} {udp}/udp" in exposed


class TestYesNoOptions:
    def test_the_installer_can_say_no(self, tmp_path):
        path = tmp_path / "nmesh.conf"
        script = str(ROOT / "scripts" / "nmesh_config.py")
        for flag, expected in (("--fleet", True), ("--fleet=false", False)):
            result = subprocess.run([sys.executable, script, str(path), flag, "--other=1"],
                                    capture_output=True, text=True, timeout=30)
            assert result.returncode == 0 and result.stdout == "--other=1\n"
            assert config.load(str(path))[0]["fleet"] is expected


def test_what_is_left_over_is_said_without_touching_a_file(tmp_path):
    """install.sh asks as root, for a file root runs: nothing may be written, and
    the settings the node keeps have no say."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "nmesh_config.py"), "--unhandled",
         "--fleet", "--other", "--console-port", "9000", "--launch", "x"],
        capture_output=True, text=True, timeout=30, cwd=tmp_path)
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["--other", "--launch", "x"]
    assert not list(tmp_path.iterdir())


def test_the_public_address_reaches_the_settings(tmp_path):
    """Said to the container, kept in the file, and changed by saying another."""
    box = Container(tmp_path)
    for address in ("203.0.113.10", "203.0.113.11:9100"):
        box.start(NMESH_PUBLIC_ADDRESS=address)
        values, problems = config.load(box.config_path)
        assert values["public_address"] == address and not problems

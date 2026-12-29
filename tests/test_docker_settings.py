"""What a container keeps, and what its environment variables decide.

`docker/entrypoint.sh` is run for real, with a stand-in for the node that prints
its arguments. The settings file used to sit outside the volume — gone at every
image update — and the variables were passed as flags, which beat the file: what
was saved in the console was accepted, then ignored.
"""
import os
import shutil
import subprocess
import sys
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
            " *sys.argv[1:])\n")

    def start(self, *args, **env):
        process = subprocess.Popen(
            [SH, str(ROOT / "docker" / "entrypoint.sh"), *args], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "NMESH_APP": str(self.app),
                 "NMESH_DATA": str(self.data), **env})
        out, self.errors = process.communicate(timeout=60)
        assert process.returncode == 0, self.errors
        words = out.split("NODE ", 1)[1].split()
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


class TestTheContainer:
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


def test_the_public_address_reaches_the_settings(tmp_path):
    """Said to the container, kept in the file, and changed by saying another."""
    box = Container(tmp_path)
    for address in ("203.0.113.10", "203.0.113.11:9100"):
        box.start(NMESH_PUBLIC_ADDRESS=address)
        values, problems = config.load(box.config_path)
        assert values["public_address"] == address and not problems

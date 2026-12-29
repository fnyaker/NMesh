"""A small internet for real nodes: public machines, home boxes, laptops.

    with Lab(tmp_path) as lab:
        a = lab.public("a"); b = lab.public("b")
        home = lab.box("home")
        laptop = lab.laptop("laptop", home)
        for m in (a, b, laptop): m.start()
        b.join(a.code())

Every machine is a Linux network namespace with its own addresses and firewall,
running the real launcher and answering on its real HTTPS console. The whole lab
sits in namespaces of its own (user, network, mount, process) that has no way out: it needs no
root, two labs never share a port, no packet reaches a real machine, and closing
it (or killing the test) leaves nothing behind.

The addresses are IANA's example.com block: a node treats them as public, which
it would not do for the documentation ranges, and they belong to nobody.
"""
from __future__ import annotations

import concurrent.futures
import functools
import itertools
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
PASSWORD = "lab-password-1234"
PORT = 9000
_NET = "93.184.216"
_GATEWAY, _STUN = f"{_NET}.1", (f"{_NET}.5", f"{_NET}.6")
_STUN_NAMES = ("stun.l.google.com", "stun1.l.google.com", "stun2.l.google.com")
_TOOLS = ("unshare", "ip", "iptables", "mount")


class LabError(RuntimeError):
    pass


_PATH = os.environ.get("PATH", "") + ":/usr/sbin:/sbin"      # where Debian keeps `ip`


def _own_kernel_namespaces(user: bool) -> list[str]:
    return ["unshare", *(["--user", "--map-root-user"] if user else []), "--net", "--mount",
            "--pid", "--fork", "--mount-proc", "--kill-child"]


@functools.cache
def _find_a_way() -> tuple[list[str], str]:
    """(the command that opens a lab, why there is none).

    A user namespace first: it asks for no privilege and gives none. Some
    containers forbid one, and root there can do without."""
    missing = [tool for tool in _TOOLS if not shutil.which(tool, path=_PATH)]
    if missing:
        return [], f"missing: {', '.join(missing)} (Debian: iproute2 iptables util-linux)"
    for user in (True, False) if os.geteuid() == 0 else (True,):
        command = _own_kernel_namespaces(user)
        probe = subprocess.run(
            [*command, "sh", "-c", "mount -t tmpfs lab /run && ip netns add x"],
            env={**os.environ, "PATH": _PATH}, capture_output=True, text=True)
        if probe.returncode == 0:
            return command, ""
    return [], f"no namespaces here: {probe.stderr.strip()}"


def unavailable() -> str:
    """Why the lab cannot run on this machine, or ''."""
    return _find_a_way()[1]


def until(check, timeout: float, what: str, every: float = 0.25):
    """The first true answer of *check*, or a failure that says what was awaited."""
    deadline = time.monotonic() + timeout
    while True:
        answer = check()
        if answer:
            return answer
        if time.monotonic() >= deadline:
            raise AssertionError(f"not within {timeout:g} s: {what}")
        time.sleep(every)


class Lab:
    def __init__(self, directory: pathlib.Path) -> None:
        self.directory = pathlib.Path(directory)
        self.machines: dict[str, Machine] = {}
        self._ids = itertools.count(1)
        self._hosts = itertools.count(11)
        self._homes = itertools.count(1)
        self._waiting: dict[int, concurrent.futures.Future] = {}
        self._write = threading.Lock()

    # ── life ─────────────────────────────────────────────────────────────────

    def __enter__(self) -> "Lab":
        if why := unavailable():
            raise LabError(why)
        env = {**os.environ, "PATH": _PATH,
               "NMESH_CONSOLE_PASSWORD": PASSWORD}
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env.pop(name, None), env.pop(name.lower(), None)
        self._errors = open(self.directory / "lab.log", "w")
        self._process = subprocess.Popen(
            [*_find_a_way()[0], sys.executable, "-I", str(pathlib.Path(__file__).with_name("inside.py"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._errors, text=True, env=env)
        threading.Thread(target=self._listen, daemon=True).start()
        try:
            self._lay_the_internet()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self._process.kill()               # --kill-child takes every process along
        self._process.wait()
        self._errors.close()

    def _listen(self) -> None:
        for line in self._process.stdout:
            reply = json.loads(line)
            waiting = self._waiting.pop(reply["id"])
            if "error" in reply:
                waiting.set_exception(LabError(reply["error"]))
            else:
                waiting.set_result(reply["result"])
        for waiting in list(self._waiting.values()):
            if not waiting.done():
                waiting.set_exception(LabError("the lab stopped; see lab.log"))

    def call(self, op: str, wait_for: float = 60, /, **args):
        number, answer = next(self._ids), concurrent.futures.Future()
        self._waiting[number] = answer
        with self._write:
            self._process.stdin.write(json.dumps({"id": number, "op": op, "args": args}) + "\n")
            self._process.stdin.flush()
        return answer.result(wait_for)

    def run(self, command: str, machine: str | None = None, check: bool = True) -> dict:
        return self.call("run", command=command.split(), machine=machine, check=check)

    # ── cables ───────────────────────────────────────────────────────────────

    def _namespace(self, name: str) -> None:
        self.run(f"ip netns add {name}")
        self.run("ip link set lo up", name)

    def _cable(self, one: str, port: str, other: str, other_port: str) -> None:
        self.run(f"ip link add {port} netns {one} type veth peer name {other_port} netns {other}")

    def _lay_the_internet(self) -> None:
        self._namespace("internet")
        self.run("sysctl -qw net.ipv4.ip_forward=1", "internet")
        for address in _STUN:
            self.run(f"ip addr add {address}/32 dev lo", "internet")
            self.call("stun", machine="internet", address=address, port=19302)
        names = "127.0.0.1 localhost\n" + "".join(
            f"{address} {name}\n" for address, name in zip(itertools.cycle(_STUN), _STUN_NAMES))
        for name, text in (("hosts", names), ("resolv.conf", "")):
            path = self.directory / name
            path.write_text(text)
            self.run(f"mount --bind {path} /etc/{name}")

    def slow_names(self) -> None:
        """From now on every name lookup goes to a server that never answers."""
        (self.directory / "resolv.conf").write_text(
            f"nameserver {_NET}.200\noptions timeout:5 attempts:1\n")
        self.run(f"ip route add blackhole {_NET}.200/32", "internet")

    def _to_the_internet(self, name: str, address: str) -> None:
        """A provider's cable: a point-to-point link, no neighbour on it."""
        port = f"i{name}"[:15]
        self._cable("internet", port, name, "eth0")
        self.run(f"ip addr add {_GATEWAY}/32 dev {port}", "internet")
        self.run(f"ip link set {port} up", "internet")
        self.run(f"ip route add {address}/32 dev {port}", "internet")
        self.run(f"ip addr add {address}/32 dev eth0", name)
        self.run("ip link set eth0 up", name)
        self.run(f"ip route add {_GATEWAY} dev eth0", name)
        self.run(f"ip route add default via {_GATEWAY}", name)

    # ── machines ─────────────────────────────────────────────────────────────

    def public(self, name: str) -> "Machine":
        """A server with a public address of its own and nothing in front."""
        machine = Machine(self, name, f"{_NET}.{next(self._hosts)}")
        self._namespace(name)
        self._to_the_internet(name, machine.address)
        self.machines[name] = machine
        return machine

    def box(self, name: str, symmetric: bool = False, lenient: bool = False) -> "Box":
        """A home router: it translates addresses and lets nothing in unasked.

        *symmetric* gives every conversation a new public port, as many mobile
        networks do; an ordinary box keeps the port when it can. *lenient* lets an
        address that was written to answer the node's UDP port from any port of
        its own, which Linux boxes do not and many others do."""
        box = Box(self, name, f"{_NET}.{next(self._hosts)}", f"192.168.{next(self._homes)}")
        self._namespace(name)
        self._to_the_internet(name, box.address)
        self.run("ip link add lan0 type bridge", name)
        self.run(f"ip addr add {box.lan}.1/24 dev lan0", name)
        self.run("ip link set lan0 up", name)
        self.run("sysctl -qw net.ipv4.ip_forward=1", name)
        self.run("iptables -t nat -A POSTROUTING -o eth0 -p udp -j MASQUERADE"
                 + (" --random-fully" if symmetric else ""), name)
        self.run("iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE", name)
        for chain in ("FORWARD", "INPUT"):
            self.run(f"iptables -A {chain} -i eth0 -m conntrack --ctstate "
                     "ESTABLISHED,RELATED -j ACCEPT", name)
            self.run(f"iptables -A {chain} -i eth0 -j DROP", name)
        if lenient:
            self.run("iptables -t mangle -A FORWARD -o eth0 -p udp "
                     "-m recent --name written --rdest --set", name)
            box.answers = ("-m recent --name written --rsource --rcheck --seconds 60",)
        return box

    def laptop(self, name: str, box: "Box") -> "Machine":
        """A machine on a box's local network."""
        machine = Machine(self, name, "")
        self._namespace(name)
        self.machines[name] = machine
        machine.move(box)
        return machine

    def network(self, count: int = 4, **start) -> list["Machine"]:
        """*count* public nodes, each admitted by the first with a typed code. One
        alone starts its network all the same."""
        machines = [self.public(f"n{index + 1}") for index in range(count)]
        for machine in machines:
            machine.launch(**start)
        for machine in machines:
            machine.ready()
        invitations = [machines[0].code() for _ in range(max(1, count - 1))]
        for machine, invitation in zip(machines[1:], invitations):
            machine.join(invitation)
        for machine in machines:
            machine.linked(count - 1)
        # A membership reaches the disk some seconds after the join; a scenario
        # about a network that has been running starts from there.
        until(lambda: all(m.remembers() for m in machines), 60,
              "every node saved its membership")
        return machines


class Box:
    def __init__(self, lab: Lab, name: str, address: str, lan: str) -> None:
        self.lab, self.name, self.address, self.lan = lab, name, address, lan
        self.guests = itertools.count(10)
        self.answers: tuple[str, ...] = ()      # who a *lenient* one lets in

    def forward(self, machine: "Machine", port: int = PORT) -> None:
        """The port opened by hand on the box's own page."""
        self._let_in(machine, "tcp", port)
        self._let_in(machine, "udp", port + 1)

    def _let_in(self, machine: "Machine", protocol: str, port: int, only: str = "") -> None:
        self.lab.run(f"iptables -t nat -A PREROUTING -i eth0 -p {protocol} --dport {port} "
                     f"{only} -j DNAT --to-destination {machine.address}", self.name)
        self.lab.run(f"iptables -I FORWARD -i eth0 -d {machine.address} -p {protocol} "
                     f"--dport {port} {only} -j ACCEPT", self.name)

    def restart(self) -> None:
        """Forget every open conversation, as a rebooted box does."""
        self.lab.run("ip link set eth0 down", self.name)
        self.lab.run("iptables -t raw -A PREROUTING -j NOTRACK", self.name)
        self.lab.run("iptables -t raw -F", self.name)
        self.lab.run("ip link set eth0 up", self.name)
        self.lab.run(f"ip route add {_GATEWAY} dev eth0", self.name, check=False)
        self.lab.run(f"ip route add default via {_GATEWAY}", self.name, check=False)


class Machine:
    def __init__(self, lab: Lab, name: str, address: str) -> None:
        self.lab, self.name, self.address = lab, name, address
        self.data = lab.directory / name
        self.data.mkdir()
        self.log = lab.directory / f"{name}.log"
        self.pid: int | None = None
        self.box: Box | None = None
        self._cables = itertools.count(1)
        self._token = self.known_id = ""       # known_id: for when it is off
        self._launch: dict = {}
        self._old = False                      # a program without protocol 2

    def __repr__(self) -> str:
        return f"<{self.name} {self.address}>"

    # ── the machine ──────────────────────────────────────────────────────────

    def move(self, box: Box) -> None:
        """Leave the present network, if any, and join *box*'s Wi-Fi."""
        self.unplug()
        port = f"{self.name[:10]}{next(self._cables)}"
        self.lab._cable(box.name, port, self.name, "eth0")
        self.lab.run(f"ip link set {port} master lan0 up", box.name)
        self.address, self.box = f"{box.lan}.{next(box.guests)}", box
        self.lab.run(f"ip addr add {self.address}/24 dev eth0", self.name)
        self.lab.run("ip link set eth0 up", self.name)
        self.lab.run(f"ip route add default via {box.lan}.1", self.name)
        for only in box.answers:
            box._let_in(self, "udp", PORT + 1, only)

    def unplug(self) -> None:
        """No network at all: the Wi-Fi switched off."""
        self.lab.run("ip link del eth0", self.name, check=False)

    def block(self, rule: str) -> None:
        """Drop what an iptables rule matches: `-p udp`, `-p tcp --dport 9000`."""
        for chain in ("INPUT", "OUTPUT"):
            self.lab.run(f"iptables -I {chain} ! -i lo {rule} -j DROP" if chain == "INPUT"
                         else f"iptables -I {chain} ! -o lo {rule} -j DROP", self.name)

    def unblock(self) -> None:
        self.lab.run("iptables -F", self.name)

    def occupy(self, port: int = PORT) -> None:
        """Another program already listens there."""
        self.lab.call("hold", machine=self.name, address="0.0.0.0", port=port)

    # ── the node on it ───────────────────────────────────────────────────────

    def launch(self, *arguments: str, tree: pathlib.Path | None = None,
               python: str = sys.executable, env: dict | None = None) -> None:
        """Start the real launcher; `ready` waits for it. *tree* is another
        version of the program, run on this machine's own data."""
        assert self.pid is None or self.lab.call("status", pid=self.pid) is not None, \
            f"{self.name} is already running"
        self._launch = {"arguments": arguments, "tree": tree, "python": python, "env": env}
        tree = pathlib.Path(tree or ROOT)
        self._old = not (tree / "src" / "proto2").is_dir()
        self._token = ""
        self.pid = self.lab.call(
            "spawn", machine=self.name, log=str(self.log), cwd=str(tree),
            command=[python, "-u", str(tree / "scripts" / "nmesh_node.py"),
                     "--config", str(self.data / "nmesh.conf"), "--data", str(self.data),
                     "--listen", f"0.0.0.0:{PORT}", *arguments],
            env={"HOME": str(self.data), "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})

    def ready(self, timeout: float = 60) -> "Machine":
        def answers():
            code = self.lab.call("status", pid=self.pid)
            assert code is None, f"{self.name} stopped ({code}):\n{self.tail()}"
            try:
                return self.login()
            except LabError:
                return False
        until(answers, timeout, f"the console of {self.name}")
        return self

    def start(self, *arguments: str, **options) -> "Machine":
        self.launch(*arguments, **options)
        return self.ready()

    def stop(self, how: str = "SIGTERM", timeout: float = 30) -> int:
        code = self.lab.call("stop", pid=self.pid, how=how, timeout=timeout)
        assert code is not None, f"{self.name} did not stop on {how}:\n{self.tail()}"
        self.pid = None
        return code

    def restart(self, **changes) -> "Machine":
        options = {**self._launch, **changes}
        self.stop()
        return self.start(*options.pop("arguments"), **options)

    def tail(self, lines: int = 25) -> str:
        return "\n".join(self.log.read_text(errors="replace").splitlines()[-lines:])

    # ── its console, as a person's browser would ask it ──────────────────────

    def ask(self, method: str, path: str, body=None, timeout: float = 90) -> tuple[int, object]:
        """(HTTP status, answer) of the console, whatever the status."""
        answer = self.lab.call("http_call", timeout + 10, machine=self.name, method=method,
                               path=path, body=body, token=self._token, timeout=timeout,
                               port=8787)
        return answer["status"], answer["body"]

    def get(self, path: str, **options):
        return self._expect("GET", path, None, options)

    def post(self, path: str, body=None, **options):
        return self._expect("POST", path, {} if body is None else body, options)

    def _expect(self, method, path, body, options):
        status, answer = self.ask(method, path, body, **options)
        assert status == 200, f"{self.name}: {method} {path} -> {status} {answer}"
        return answer

    def control(self, operation: str, **params) -> dict:
        """One operation of the control plane; it must be accepted."""
        answer = self.post("/api/control", {"v": 1, "id": "lab", "op": operation,
                                            "params": params})
        assert answer.get("ok"), f"{self.name}: {operation} -> {answer}"
        return answer["result"]

    def login(self) -> bool:
        status, answer = self.ask("POST", "/api/login", {"password": PASSWORD})
        if status == 200:
            self._token = answer["token"]
        return status == 200

    @property
    def state(self) -> dict:
        return self.get("/api/state")

    @property
    def id(self) -> str:
        self.known_id = self.state["id"]
        return self.known_id

    def browse(self, *action: str) -> str:
        """What the page says once a person has done *action*; see browser.py."""
        done = self.lab.call("run", 120, machine=self.name, check=False, command=[
            sys.executable, str(pathlib.Path(__file__).with_name("browser.py")), *action])
        assert done["code"] == 0, f"{self.name}: {' '.join(action)}\n{done['err'][-1500:]}"
        return done["out"].strip()

    # ── what people do with it ───────────────────────────────────────────────

    def code(self) -> str | dict:
        """An invitation to type: the short code. The address is given, so that a
        machine alone, whose address nobody else could check, makes one too."""
        if self._old:
            return {"uri": f"tcp://{self.address}:{PORT}",
                    "code": self.post("/api/invite")["code"]}
        return self.invite("short", addresses=f"tcp://{self.address}:{PORT}")["text"]

    def ticket(self) -> str:
        """An invitation to paste: the long one, with the hosts the node chose."""
        return self.invite("long")["text"]

    def invite(self, form: str, **options) -> dict:
        """What `invite.create` answers. A machine in no network starts one."""
        if not self.control("members.status")["adopted"]:
            self.control("members.create", name="Lab")
        return self.control("invite.create", form=form, **options)

    def join(self, invitation: str | dict) -> dict:
        """Use what `ticket` or `code` returned; the join must succeed."""
        answer = self.try_to_join(invitation)
        assert answer.get("ok"), f"{self.name} was not admitted: {answer}\n{self.tail()}"
        return answer

    def try_to_join(self, invitation: str | dict) -> dict:
        """How it ended: `ok`, or `why` not."""
        if self._old:
            return dict(self.ask("POST", "/api/join", invitation)[1])
        started = self.control("join.start", text=invitation)
        if not started["ok"]:
            return started
        return until(lambda: (now := self.control("join.status")) and not now["running"]
                     and now, 90, f"{self.name} has an answer to its invitation")

    def remembers(self) -> bool:
        """Its membership is on its disk."""
        return all((self.data / name).exists() for name in (
            ("node.certs", "node.sessions") if self._old else ("node.network",)))

    def linked(self, count: int = 1, timeout: float = 45) -> None:
        """Wait for *count* neighbours it has authenticated."""
        until(lambda: self.state["node_count"] >= count, timeout,
              f"{self.name} linked to {count} node(s)")

    def neighbours(self) -> set[str]:
        """The nodes it holds an authenticated link to, now."""
        return {peer["authenticated_id"] for peer in self.state["peers"]
                if peer["authenticated_id"] and peer["has_session"]}

    def media(self, other: "Machine") -> set[str]:
        """The kinds of direct link it holds to *other*: {"udp"}, or none."""
        return {peer["transport"] for peer in self.state["peers"]
                if peer["authenticated_id"] == (other.known_id or other.id)
                and peer["has_session"]}

    def reaches(self, other: "Machine", timeout: float = 5) -> bool:
        """A question sent to *other* through the mesh, and its answer back: a
        link object can outlive the network it was made on, an answer cannot."""
        try:
            _status, answer = self.ask("POST", "/api/control", {
                "v": 1, "id": "lab", "op": "node.ping_node",
                "params": {"node": other.known_id or other.id}}, timeout=timeout)
        except LabError:                       # no answer in time
            return False
        return bool(answer.get("ok") and answer["result"].get("reachable"))

    def linked_to(self, other: "Machine", timeout: float = 45) -> None:
        wanted = other.id
        until(lambda: wanted in self.neighbours(),
              timeout, f"{self.name} linked to {other.name}")

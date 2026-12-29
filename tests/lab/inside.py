"""The half of the lab that lives inside its own kernel namespaces.

Started by `world.py` under `unshare`, as root of a user namespace that owns
nothing outside: it has no interface but the cables it lays, no process but the
ones it starts, and all of it disappears with it. Standard library only, and
nothing from this repository: it must not depend on what it tests.

One JSON object per line on standard input, one per line back, by `id`.
"""
import ctypes
import http.client
import json
import os
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading

_NEWNET = 0x40000000
_libc = ctypes.CDLL(None, use_errno=True)
_running: dict[int, subprocess.Popen] = {}
_out = threading.Lock()


def enter(machine: str) -> None:
    """Move this thread, and the sockets it opens from here on, into *machine*."""
    with open(f"/run/netns/{machine}") as handle:
        if _libc.setns(handle.fileno(), _NEWNET):
            raise OSError(ctypes.get_errno(), f"cannot enter {machine}")


def run(command, machine=None, check=True):
    if machine:
        command = ["ip", "netns", "exec", machine, *command]
    done = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(command)}: {(done.stderr or done.stdout).strip()}")
    return {"code": done.returncode, "out": done.stdout, "err": done.stderr}


def spawn(command, machine, log, env, cwd):
    with open(log, "ab") as output:
        child = subprocess.Popen(["ip", "netns", "exec", machine, *command], cwd=cwd,
                                 env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=output, start_new_session=True)
    _running[child.pid] = child
    return child.pid


def stop(pid, how, timeout):
    """Signal the whole group; the exit status, or None if it is still there."""
    child = _running[pid]
    try:
        os.killpg(pid, getattr(signal, how))
    except ProcessLookupError:
        pass
    try:
        return child.wait(timeout)
    except subprocess.TimeoutExpired:
        return None


def status(pid):
    return _running[pid].poll()


def http_call(machine, method, path, body, token, timeout, port):
    enter(machine)
    link = http.client.HTTPSConnection("127.0.0.1", port, timeout=timeout,
                                       context=ssl._create_unverified_context())
    try:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        link.request(method, path, None if body is None else json.dumps(body), headers)
        answer = link.getresponse()
        raw = answer.read()
    finally:
        link.close()
    try:
        return {"status": answer.status, "body": json.loads(raw)}
    except ValueError:
        return {"status": answer.status, "body": raw.decode("utf-8", "replace")[:2000]}


def hold(machine, address, port):
    """Keep a TCP port busy, as another program would. Never released."""
    enter(machine)
    taken = socket.socket()
    taken.bind((address, port))
    taken.listen()
    _held.append(taken)


_held: list = []


def stun(machine, address, port):
    """Answer STUN binding requests with the address they really came from."""
    enter(machine)
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind((address, port))

    def serve():
        cookie = 0x2112A442
        while True:
            data, (host, source) = server.recvfrom(2048)
            if len(data) < 20 or data[4:8] != struct.pack("!I", cookie):
                continue
            ip = struct.unpack("!I", socket.inet_aton(host))[0]
            value = struct.pack("!BBHI", 0, 1, source ^ (cookie >> 16), ip ^ cookie)
            server.sendto(struct.pack("!HH", 0x0101, 12) + data[4:20]
                          + struct.pack("!HH", 0x0020, 8) + value, (host, source))
    threading.Thread(target=serve, daemon=True).start()


_OPERATIONS = {f.__name__: f for f in (run, spawn, stop, status, http_call, hold, stun)}


def _answer(request) -> None:
    reply = {"id": request["id"]}
    try:
        reply["result"] = _OPERATIONS[request["op"]](**request["args"])
    except Exception as exc:
        reply["error"] = f"{type(exc).__name__}: {exc}"
    with _out:
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


def main() -> None:
    # `ip netns` keeps its handles in /run/netns: ours, not the machine's.
    run(["mount", "-t", "tmpfs", "lab", "/run"])
    run(["ip", "link", "set", "lo", "up"])
    for line in sys.stdin:
        # A thread each: `enter` moves a thread, and a slow call blocks nobody.
        threading.Thread(target=_answer, args=(json.loads(line),), daemon=True).start()


main()

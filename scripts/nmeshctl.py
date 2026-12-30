#!/usr/bin/env python3
"""
nmeshctl — drive an NMesh node from a terminal.

Made for an operator who reached the machine over SSH: it talks to the node's
own console on this machine, and through it to every node that granted it
``manage``, exactly as the web console does — same session, same operations,
same refusals. Nothing here is a second implementation of anything: the
commands are read from the node's control-plane catalogue, so an operation the
node gains tomorrow is a command tomorrow.

    nmeshctl login --for 8h               # sign in; stays across node restarts
    nmeshctl network create "Home"        # start a network with this node
    nmeshctl invite                       # a code to read out; --long for a text
    nmeshctl join invitation.nmesh        # or the text itself, or - to paste it
    nmeshctl members                      # who is in; then ban, accept, designate…
    nmeshctl node state                   # any operation: <module> <op> [--param value]
    nmeshctl config save --settings '{"pseudo": "box"}'
    nmeshctl ops [module]                 # what this node (or --node) can do
    nmeshctl --node <id|name> node state  # the same, on a node this one manages
    nmeshctl fleet requests               # who is asking to manage this node
    nmeshctl fleet approve <id> --caps status,manage
    nmeshctl fleet grant <id> manage apps # what an operator may do here
    nmeshctl update                       # look, show, ask, install, wait
    nmeshctl update --file nmesh-0.5.0.json
    nmeshctl update --all                 # every node this one manages, then this one
    nmeshctl rollback                     # back to the previous version
    nmeshctl keys add release-key.json    # accept one more signing key
    nmeshctl logout

The session token is kept in ``~/.config/nmesh/ctl.json`` (0600). The console's
certificate is pinned there at login — read from the node's state directory
when this account can, otherwise shown once for you to confirm, as SSH does.

Standard library only, and no import of the node's own code: a management tool
that needed liboqs to start would be one that does not start on the day it is
needed most.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import http.client
import importlib.util
import json
import os
import re
import socket
import ssl
import sys
import time
import unicodedata
from urllib.parse import urlsplit

DEFAULT_URL = "https://127.0.0.1:8787"
DEFAULT_FOR = "8h"
STATE_DIRS = ("/var/lib/nmesh",)
CERT_NAME = "console_cert.pem"
READ_MAX = 4 * 1024 * 1024
LIST_TIMEOUT = 30.0
JOB_POLL = 1.0
JOB_PATIENCE = 900.0
_NODE_RE = re.compile(r"\A[0-9a-f]{40}\Z")
_DURATION_RE = re.compile(r"\A(\d+)\s*([smhd]?)\Z")
_YES_NO = ("1", "true", "yes", "on", "0", "false", "no", "off")

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_SIGNED_OUT = 0, 1, 2, 3


class CtlError(Exception):
    """Something to say to the operator, and the code to leave with. ``kind``
    is the node's own word for it, or ``unreachable``."""

    def __init__(self, message: str, code: int = EXIT_FAILED, kind: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.kind = kind


def _password(prompt: str) -> str:
    try:
        return getpass.getpass(prompt)
    except EOFError:
        raise CtlError("nobody to type the password: run this in a terminal",
                       EXIT_USAGE) from None


# ---------------------------------------------------------------------------
# Where things are kept
# ---------------------------------------------------------------------------

def config_path() -> str:
    explicit = os.environ.get("NMESH_CTL_CONFIG")
    if explicit:
        return explicit
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config")
    return os.path.join(base, "nmesh", "ctl.json")


def load_config() -> dict:
    path = config_path()
    try:
        with open(path) as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise CtlError(f"{path} cannot be read — remove it and sign in again")
    return data if isinstance(data, dict) else {}


def save_config(data: dict) -> None:
    """Written 0600 from its first byte: it holds a session token."""
    path = config_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def parse_duration(text) -> int:
    """``8h``, ``30m``, ``1d``, ``3600`` → seconds. The node caps it anyway."""
    match = _DURATION_RE.match(str(text).strip().lower())
    if not match:
        raise CtlError(f"not a duration: {text!r} (try 8h, 30m, 1d)", EXIT_USAGE)
    value, unit = int(match.group(1)), match.group(2) or "s"
    return value * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def fingerprint_of_pem(pem: str) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def local_fingerprint() -> str | None:
    """The console's fingerprint read from the node's state directory, when
    this account can read it — which is the case that needs no question."""
    dirs = [os.environ["NMESH_DATA"]] if os.environ.get("NMESH_DATA") else []
    for directory in dirs + list(STATE_DIRS):
        path = os.path.join(directory, CERT_NAME)
        try:
            with open(path) as handle:
                return fingerprint_of_pem(handle.read(65536))
        except (OSError, ValueError):
            continue
    return None


# ---------------------------------------------------------------------------
# Talking to the console
# ---------------------------------------------------------------------------

class Console:
    """One console, reached over HTTPS with its certificate pinned.

    ``node`` and ``then`` are the console's own context headers: the node it
    should relay to, and the one beyond that (``full`` only)."""

    def __init__(self, url: str, *, token: str | None = None,
                 fingerprint: str | None = None, node: str | None = None,
                 then: str | None = None) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise CtlError(f"not a console address: {url!r}", EXIT_USAGE)
        if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "::1",
                                                             "localhost"):
            # The console serves plain HTTP on loopback only; anywhere else
            # this would be a password on the wire.
            raise CtlError("plain http is for a console on this machine only",
                           EXIT_USAGE)
        self.url = url
        self.tls = parts.scheme == "https"
        self.host = parts.hostname
        self.port = parts.port or (443 if self.tls else 80)
        self.token = token
        self.fingerprint = fingerprint
        self.node = node
        self.then = then

    def _connection(self, timeout: float):
        if not self.tls:
            return http.client.HTTPConnection(self.host, self.port,
                                              timeout=timeout)
        # Self-signed by design: trust comes from the pinned fingerprint
        # below, checked before a single byte of the request is sent.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return http.client.HTTPSConnection(self.host, self.port,
                                           timeout=timeout, context=context)

    def peer_fingerprint(self, timeout: float = 10.0) -> str:
        connection = self._connection(timeout)
        try:
            connection.connect()
            der = connection.sock.getpeercert(binary_form=True)
            return hashlib.sha256(der).hexdigest()
        except OSError as exc:
            raise CtlError(f"console unreachable at {self.url}: {exc}") from None
        finally:
            connection.close()

    def request(self, method: str, path: str, body=None, *,
                timeout: float = LIST_TIMEOUT, here: bool = False):
        """``(status, document)``. ``here`` keeps the call on this console
        whatever node is being driven — its own sessions, its own login."""
        connection = self._connection(timeout)
        try:
            connection.connect()
            if self.tls:
                der = connection.sock.getpeercert(binary_form=True)
                seen = hashlib.sha256(der).hexdigest()
                if not self.fingerprint or seen != self.fingerprint:
                    raise CtlError(
                        "the console's certificate is not the one pinned at "
                        "login — if it was regenerated on purpose, sign in "
                        "again; otherwise something is answering in its place")
            headers = {"Accept": "application/json"}
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
            if self.node and not here:
                headers["X-NMesh-Node"] = self.node
                if self.then:
                    headers["X-NMesh-Then"] = self.then
            data = None
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            payload = response.read(READ_MAX + 1)
            if len(payload) > READ_MAX:
                raise CtlError("the console's answer is too large")
            try:
                document = json.loads(payload) if payload else {}
            except ValueError:
                document = {"error": payload[:200].decode("utf-8", "replace")}
            return response.status, document if isinstance(document, dict) else {
                "result": document}
        except (OSError, socket.timeout, http.client.HTTPException) as exc:
            raise CtlError(f"console unreachable at {self.url}: {exc}",
                           kind="unreachable") from None
        finally:
            connection.close()

    # -- the control plane ------------------------------------------------

    def frame(self, op: str, params=None, *, timeout: float = LIST_TIMEOUT) -> dict:
        """One control frame; the reply document (``ok``, ``result``…)."""
        status, reply = self.request(
            "POST", "/api/control",
            {"v": 1, "id": "ctl", "op": op, "params": params or {}},
            timeout=timeout)
        if status == 401 and not self.node:
            raise CtlError("signed out — run: nmeshctl login", EXIT_SIGNED_OUT)
        if "ok" not in reply:
            reply = {"ok": False, "code": "failed",
                     "error": reply.get("error") or f"HTTP {status}"}
        return reply


def signed_in() -> Console:
    config = load_config()
    if not config.get("token"):
        raise CtlError("not signed in — run: nmeshctl login", EXIT_SIGNED_OUT)
    expires = config.get("expires_at")
    if isinstance(expires, (int, float)) and expires <= time.time():
        raise CtlError("the session has ended — run: nmeshctl login",
                       EXIT_SIGNED_OUT)
    return Console(config.get("url") or DEFAULT_URL, token=config["token"],
                   fingerprint=config.get("fingerprint"))


# ---------------------------------------------------------------------------
# Saying it
# ---------------------------------------------------------------------------

def emit(value, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, indent=2, sort_keys=True, default=str))
        return
    if isinstance(value, (dict, list)):
        print(json.dumps(value, indent=2, sort_keys=True, default=str))
    elif value is not None:
        print(value)


def plain(text) -> str:
    """Words somebody else may have chosen, without what a terminal would act on
    or a reader could not see: escapes, line breaks, marks of direction."""
    return "".join("\ufffd" if unicodedata.category(c) in
                   ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") else c
                   for c in str(text))


def table(rows, columns) -> None:
    """Aligned words, no ornament (the charter's rule for terminal output)."""
    if not rows:
        print("(none)")
        return
    cells = [[plain(row.get(key, "") if row.get(key) is not None else "")
              for key, _ in columns] for row in rows]
    widths = [max(len(title), *(len(line[index]) for line in cells))
              for index, (_, title) in enumerate(columns)]
    print("  ".join(title.ljust(width)
                    for (_, title), width in zip(columns, widths)).rstrip())
    for line in cells:
        print("  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip())


def refused(reply: dict) -> CtlError:
    code = reply.get("code") or "failed"
    message = reply.get("error") or code
    detail = reply.get("detail")
    if isinstance(detail, dict) and detail.get("why") in WHY:
        return CtlError(WHY[detail["why"]])
    if isinstance(detail, dict) and detail.get("rejected"):
        message += "\n  " + "\n  ".join(str(item) for item in detail["rejected"])
    exit_code = EXIT_SIGNED_OUT if code == "unauthorized" else EXIT_FAILED
    why = detail.get("why") if isinstance(detail, dict) else ""
    return CtlError(f"{code}: {message}", exit_code, why or code)


# ---------------------------------------------------------------------------
# Which node
# ---------------------------------------------------------------------------

def targets(console: Console) -> list:
    status, answer = console.request("GET", "/api/remote/targets", here=True)
    if status == 401:
        raise CtlError("signed out — run: nmeshctl login", EXIT_SIGNED_OUT)
    if not answer.get("available", True) and not answer.get("targets"):
        raise CtlError("the fleet app is not running on this node")
    return [row for row in answer.get("targets") or [] if isinstance(row, dict)]


def resolve_node(console: Console, wanted: str) -> dict:
    """A node this one manages, by id, id prefix, label or name."""
    wanted = (wanted or "").strip()
    rows = targets(console)
    low = wanted.lower()
    exact = [row for row in rows if row.get("id") == low]
    if exact:
        return exact[0]
    matches = [row for row in rows
               if (len(low) >= 4 and str(row.get("id", "")).startswith(low))
               or low in (str(row.get("label") or "").lower(),
                          str(row.get("pseudo") or "").lower())]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        if _NODE_RE.match(low):
            raise CtlError(f"{low} has not granted this node manage")
        raise CtlError(f"no node this one manages is called {wanted!r}")
    names = ", ".join(row.get("label") or row.get("pseudo") or row["id"][:12]
                      for row in matches)
    raise CtlError(f"{wanted!r} names several nodes: {names}", EXIT_USAGE)


def connect(console: Console, target: dict, password: str | None = None) -> None:
    """Open this console's session on ``target``, as the web console does: no
    password where the node granted ``passwordless``, the node's own console
    password otherwise — typed here, sent once, kept nowhere."""
    if target.get("connected") and password is None:
        return
    if password is None and not target.get("passwordless"):
        name = target.get("label") or target.get("pseudo") or target["id"][:12]
        password = _password(f"Console password of {name}: ")
    status, answer = console.request("POST", "/api/remote/connect",
                                     {"node": target["id"], "password": password},
                                     here=True)
    if status != 200 or not answer.get("ok"):
        raise CtlError(answer.get("error") or "that node refused the session")


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------

def catalogue(console: Console) -> list:
    reply = console.frame("control.catalogue")
    if not reply.get("ok"):
        raise refused(reply)
    return [module for module in (reply.get("result") or {}).get("modules") or []
            if isinstance(module, dict)]


def find_operation(modules: list, module: str, op: str) -> dict | None:
    for entry in modules:
        if entry.get("module") == module:
            for row in entry.get("operations") or []:
                if row.get("name") == op:
                    return row
    return None


def coerce(text: str, kind: str):
    """A value typed on a command line, as the operation declared it. JSON is
    accepted wherever a structure is expected; the node checks it again."""
    if kind == "flag":
        lowered = text.lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise CtlError(f"not a yes/no value: {text!r}", EXIT_USAGE)
    if kind == "count":
        try:
            return int(text)
        except ValueError:
            raise CtlError(f"not a number: {text!r}", EXIT_USAGE) from None
    if kind in ("document", "payload", "tokens", "nodes"):
        try:
            return json.loads(text)
        except ValueError:
            if kind in ("tokens", "nodes"):
                return [part for part in text.split(",") if part]
            raise CtlError(f"not JSON: {text!r}", EXIT_USAGE) from None
    return text


def bind_arguments(row: dict, words: list) -> dict:
    """``--name value``, ``--name=value``, ``name=value`` and a bare ``--flag``
    — against what the operation declared, so a typo is caught here."""
    declared = {param["name"]: param for param in row.get("params") or []
                if isinstance(param, dict) and "name" in param}
    params: dict = {}
    index = 0
    while index < len(words):
        word = words[index]
        if word.startswith("--"):
            name, _, value = word[2:].partition("=")
            name = name.replace("-", "_")
            spec = declared.get(name)
            if spec is None:
                raise CtlError(f"{row.get('name')} takes no --{name} "
                               f"(it takes: {', '.join(declared) or 'nothing'})",
                               EXIT_USAGE)
            if not value and "=" not in word:
                # A bare flag is "yes" unless the next word *is* a yes or no:
                # `--events node=…` must not read `node=…` as the answer.
                if spec.get("kind") == "flag" and (
                        index + 1 >= len(words)
                        or words[index + 1].lower() not in _YES_NO):
                    params[name] = True
                    index += 1
                    continue
                index += 1
                if index >= len(words):
                    raise CtlError(f"--{name} needs a value", EXIT_USAGE)
                value = words[index]
            params[name] = coerce(value, spec.get("kind", "text"))
        elif "=" in word:
            name, _, value = word.partition("=")
            spec = declared.get(name)
            if spec is None:
                raise CtlError(f"{row.get('name')} takes no {name}", EXIT_USAGE)
            params[name] = coerce(value, spec.get("kind", "text"))
        else:
            raise CtlError(f"unexpected {word!r} — arguments are --name value",
                           EXIT_USAGE)
        index += 1
    return params


def run_operation(console: Console, op: str, params: dict, row: dict | None,
                  *, quiet: bool = False) -> dict:
    """Call ``op``; when the node says it must run as a job, start it and wait.

    A console at a distance is told to use a job for anything longer than one
    relayed call (`control-plane.md`), and here the waiting is ours to do."""
    timeout = float((row or {}).get("timeout") or 15.0) + 15.0
    reply = console.frame(op, params, timeout=timeout)
    detail = reply.get("detail") if isinstance(reply.get("detail"), dict) else {}
    if not reply.get("ok") and detail.get("background"):
        started = console.frame("jobs.start", {"op": op, "params": params})
        if not started.get("ok"):
            raise refused(started)
        job = (started.get("result") or {}).get("job")
        if not quiet:
            print(f"started {op} as job {job}", file=sys.stderr)
        deadline = time.monotonic() + JOB_PATIENCE
        while time.monotonic() < deadline:
            time.sleep(JOB_POLL)
            polled = console.frame("jobs.poll", {"job": job})
            if not polled.get("ok"):
                raise refused(polled)
            state = polled.get("result") or {}
            if state.get("state") == "running":
                continue
            if state.get("state") == "failed":
                raise refused({"code": state.get("code"), "error": state.get("error"),
                               "detail": state.get("detail")})
            return state.get("result") or {}
        raise CtlError(f"job {job} is still running — check it with: "
                       f"nmeshctl jobs poll --job {job}")
    if not reply.get("ok"):
        raise refused(reply)
    return reply.get("result")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_login(args) -> int:
    url = args.url or load_config().get("url") or os.environ.get(
        "NMESH_CONSOLE_URL") or DEFAULT_URL
    probe = Console(url)
    fingerprint = None
    if probe.tls:
        seen = probe.peer_fingerprint()
        expected = (args.fingerprint or "").lower().replace(":", "") or None
        known = load_config().get("fingerprint") if load_config().get("url") == url else None
        local = local_fingerprint()
        if expected:
            if seen != expected:
                raise CtlError("the console's certificate does not match "
                               "--fingerprint")
        elif seen in (known, local):
            pass
        elif args.yes:
            print(f"warning: pinning an unverified certificate {seen}",
                  file=sys.stderr)
        else:
            print(f"The console at {url} presents a certificate this account "
                  f"cannot check against the node's own:\n  sha256 {seen}",
                  file=sys.stderr)
            answer = input("Pin it and continue? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                raise CtlError("not signed in")
        fingerprint = seen
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = os.environ.get("NMESH_PASSWORD") or _password(
            "Console password: ")
    console = Console(url, fingerprint=fingerprint)
    seconds = parse_duration(args.for_)
    status, answer = console.request(
        "POST", "/api/login",
        {"password": password, "for": seconds,
         "label": args.label or f"nmeshctl@{socket.gethostname()}"[:64]},
        here=True)
    if status == 429:
        wait = answer.get("retry_after")
        raise CtlError("too many wrong passwords from this machine — try again "
                       + (f"in {wait} s" if isinstance(wait, int) else "in a minute"))
    if status == 503 and answer.get("error") == "busy":
        raise CtlError("the console is checking other passwords — try again")
    if status != 200 or not answer.get("token"):
        raise CtlError(answer.get("error") or "the console refused the password")
    save_config({"url": url, "token": answer["token"],
                 "expires_at": answer.get("expires_at"),
                 "fingerprint": fingerprint})
    until = answer.get("expires_at")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(until)) if until else "?"
    print(f"ok  signed in to {url} until {when}")
    return EXIT_OK


def cmd_logout(args) -> int:
    config = load_config()
    if config.get("token"):
        try:
            Console(config.get("url") or DEFAULT_URL, token=config["token"],
                    fingerprint=config.get("fingerprint")).request(
                "POST", "/api/logout", {}, here=True)
        except CtlError as exc:
            print(f"warning: {exc} — the token is forgotten here anyway",
                  file=sys.stderr)
    config.pop("token", None)
    config.pop("expires_at", None)
    save_config(config)
    print("ok  signed out")
    return EXIT_OK


def cmd_status(args) -> int:
    console = signed_in()
    status, answer = console.request("GET", "/api/session", here=True)
    if status == 401:
        raise CtlError("signed out — run: nmeshctl login", EXIT_SIGNED_OUT)
    if args.json:
        emit(answer, True)
        return EXIT_OK
    until = answer.get("expires_at")
    print(f"console   {console.url}")
    print(f"node      {answer.get('node', '?')}")
    print("session   " + (time.strftime("until %Y-%m-%d %H:%M",
                                        time.localtime(until))
                          if until else "a browser-style session (ends with the node)"))
    return EXIT_OK


def cmd_ops(args, console: Console) -> int:
    modules = catalogue(console)
    if args.module:
        modules = [entry for entry in modules if entry.get("module") == args.module]
        if not modules:
            raise CtlError(f"no module {args.module!r} here", EXIT_USAGE)
    if args.json:
        emit(modules, True)
        return EXIT_OK
    rows = []
    for entry in modules:
        for row in entry.get("operations") or []:
            params = " ".join(
                ("--" + p["name"] + ("" if p.get("required", True) else "?"))
                for p in row.get("params") or [] if isinstance(p, dict))
            rows.append({"op": f"{entry['module']} {row.get('name')}",
                         "args": params, "what": row.get("summary", "")})
    table(rows, (("op", "OPERATION"), ("args", "ARGUMENTS"), ("what", "WHAT")))
    return EXIT_OK


def cmd_operation(args, console: Console) -> int:
    words = list(args.words)
    if len(words) < 2:
        raise CtlError("usage: nmeshctl <module> <operation> [--name value…]",
                       EXIT_USAGE)
    module, op, rest = words[0], words[1].replace("-", "_"), words[2:]
    modules = catalogue(console)
    row = find_operation(modules, module, op)
    if row is None:
        known = sorted({entry["module"] for entry in modules})
        if module not in known:
            raise CtlError(f"no module {module!r} here (try: nmeshctl ops)",
                           EXIT_USAGE)
        raise CtlError(f"{module} has no operation {op!r} that this console can "
                       f"reach (try: nmeshctl ops {module})", EXIT_USAGE)
    params = bind_arguments(row, rest)
    emit(run_operation(console, f"{module}.{op}", params, row), args.json)
    return EXIT_OK


def cmd_call(args, console: Console) -> int:
    """The raw door: an operation by its full name, arguments as JSON."""
    try:
        params = json.loads(args.params) if args.params else {}
    except ValueError:
        raise CtlError("--params must be a JSON object", EXIT_USAGE) from None
    if not isinstance(params, dict):
        raise CtlError("--params must be a JSON object", EXIT_USAGE)
    emit(run_operation(console, args.op, params, None), args.json)
    return EXIT_OK


def cmd_remote(args) -> int:
    console = signed_in()
    if args.action == "list":
        rows = targets(console)
        if args.json:
            emit(rows, True)
            return EXIT_OK
        table([{**row, "connected": "yes" if row.get("connected") else "",
                "caps": ",".join(row.get("caps") or []),
                "name": row.get("label") or row.get("pseudo") or ""}
               for row in rows],
              (("id", "NODE"), ("name", "NAME"), ("connected", "SESSION"),
               ("caps", "GRANTED")))
        return EXIT_OK
    if not args.target:
        raise CtlError(f"usage: nmeshctl remote {args.action} <node>", EXIT_USAGE)
    target = resolve_node(console, args.target)
    if args.action == "connect":
        connect(console, target, None if target.get("passwordless") else
                _password("Console password: "))
        print(f"ok  session open on {target['id']}")
    else:
        console.request("POST", "/api/remote/disconnect", {"node": target["id"]},
                        here=True)
        print(f"ok  session on {target['id']} handed back")
    return EXIT_OK


# -- versions -------------------------------------------------------------------
#
# One node at a time, through the restart. Nothing here decides anything: the
# node checks the signatures and says what became of the version.

UPDATE_POLL = 2.0
UPDATE_PATIENCE = 2 * 3600.0    # liboqs compiled on a small machine, then a trial
SEND_CHUNK = 12 * 1024          # what one frame carries (src/control/transfer.py)


# What takes longer than the rest, on a node this console runs on.
_SLOW = {"updates.check": 75.0, "releases.check": 45.0, "releases.apply": 1230.0}


class Node:
    """One node being updated: this console's, or one behind it."""

    def __init__(self, console: Console, target: dict | None = None) -> None:
        self.console, self.target, self._password = console, target, None
        self.refusal = ""           # why the last `look` saw nothing
        self.name = "this node"
        if target is not None:      # two machines may go by one name
            called = target.get("label") or target.get("pseudo")
            self.name = (f"{called} ({target['id'][:8]})" if called
                         else target["id"][:12])

    def open(self) -> None:
        """A session there. It ends with the node, so it is opened again after
        a restart; the password is typed once and kept in this process only."""
        if self.target is None:
            return
        self.console.node = None
        if not self.target.get("passwordless") and self._password is None:
            self._password = _password(f"Console password of {self.name}: ")
        connect(self.console, {**self.target, "connected": False}, self._password)
        self.console.node = self.target["id"]

    def ask(self, op: str, **params) -> dict:
        return run_operation(self.console, op, params, {"timeout": _SLOW.get(op, 15.0)},
                             quiet=True) or {}

    def has(self, module: str) -> bool:
        return any(row.get("module") == module for row in catalogue(self.console))

    def look(self, op: str, **params) -> dict | None:
        """``ask`` during a restart: None while the node is not there."""
        try:
            try:
                return self.ask(op, **params)
            except CtlError as exc:
                if exc.kind != "unauthorized" or self.target is None:
                    raise
                self.open()
                return self.ask(op, **params)
        except CtlError as exc:
            if exc.code == EXIT_SIGNED_OUT and self.target is None:
                raise
            self.refusal = exc.kind
            return None


def _version(tag) -> str:
    return str(tag or "").strip().removeprefix("v")


def _confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise CtlError("nobody to ask: say --yes", EXIT_USAGE)
    return input(question + " [y/N] ").strip().lower() in ("y", "yes")


def _wait_for(node: Node, wanted: str, run: str) -> None:
    """Follow an installation to its end. Returns when ``wanted`` is proven,
    raises with the reason when it is not."""
    said, deadline = "", time.monotonic() + UPDATE_PATIENCE

    def say(text: str) -> None:
        nonlocal said
        if text != said:
            said = text
            print(f"  {text}", flush=True)
    while time.monotonic() < deadline:
        state = node.look("updates.status")
        if state is None:
            if node.refusal == "not_found":     # it answers, as an older version
                raise CtlError(f"{node.name} went back to the version it had: its "
                               "log says why")
            say("restarting…")
        elif state.get("version") == wanted:
            if state.get("state") == "proven":
                return
            say(f"{wanted} runs, on trial until it has proved itself…")
        elif state.get("run") != run:
            # It came back, and not on the version asked for: that is the end.
            refused = [row.get("reason") for row in state.get("refused") or []
                       if row.get("version") == wanted]
            reason = state.get("reason") or (refused or [""])[0] or "it did not say why"
            raise CtlError(f"{node.name} is on {state.get('version')}, not {wanted}: {reason}")
        elif state.get("error"):
            raise CtlError(f"{node.name}: {state['error'].get('reason')}")
        else:
            done = state.get("progress") or {}
            say({"download": "downloading…", "install": "preparing the version…",
                 "restart": "restarting…"}.get(state.get("busy"), "waiting…")
                if not done.get("total") else
                f"downloading… {done['done'] * 100 // done['total'] // 10 * 10} %")
        time.sleep(UPDATE_POLL)
    raise CtlError(f"{node.name} has not finished: see `nmeshctl updates status`")


def _package_files(path: str) -> tuple:
    """``(envelope, directory)`` for ``--file``: either of a release's two files."""
    directory, name = os.path.split(os.path.abspath(path))
    if name.endswith(".nmpkg"):
        match = re.match(r"nmesh-(.+?)-(?:any|[a-z0-9_]+-[a-z0-9_]+)\.nmpkg\Z", name)
        if match is None:
            raise CtlError(f"{name}: give the release's .json file", EXIT_USAGE)
        path = os.path.join(directory, f"nmesh-{match.group(1)}.json")
    return path, directory


def _read_file(path: str, limit: int) -> bytes:
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError as exc:
        raise CtlError(f"{path}: {exc.strerror or exc}") from None
    if len(data) > limit:
        raise CtlError(f"{path} is too large")
    return data


def _send(node: Node, part: str, data: bytes) -> dict:
    answer: dict = {}
    for at in range(0, max(1, len(data)), SEND_CHUNK):
        chunk = data[at:at + SEND_CHUNK]
        answer = node.ask("updates.send", part=part, at=at,
                          data=base64.b64encode(chunk).decode("ascii"),
                          last=at + len(chunk) >= len(data))
    return answer


def _send_package(node: Node, path: str) -> None:
    envelope, directory = _package_files(path)
    wants = _send(node, "envelope", _read_file(envelope, 48 * 1024))
    name = f"nmesh-{wants['version']}-{wants['platform']}.nmpkg"
    data = _read_file(os.path.join(directory, name), int(wants["size"]))
    if hashlib.sha256(data).hexdigest() != wants["sha256"]:
        raise CtlError(f"{name} is not the package that was signed")
    print(f"sending {name}…", flush=True)
    _send(node, "artifact", data)


def _plain(text) -> str:
    """What another node says, without what would drive this terminal."""
    return "".join(c if c.isprintable() else " " for c in str(text))[:500]


def _show_offer(node: Node, current: str, offer: dict) -> None:
    print(_plain(f"{node.name}: {current} -> {offer['version']}  (from {offer.get('source')})"))
    for signer in offer.get("signers") or []:
        print(f"  signed by {_plain(signer.get('name') or signer['key_id'][:16])}"
              + ("" if signer.get("accepted") else "  NOT ACCEPTED HERE"))
    if not offer.get("signers"):
        print("  signed by nobody")
    for line in str(offer.get("notes") or "").splitlines():
        print(f"  | {_plain(line)}")


def _read_version(node: Node, version: str, out: str) -> None:
    """What this version changes, file by file, and a zip of it for a reviewer."""
    if out and os.path.lexists(out):
        raise CtlError(f"{out} is there already")
    node.ask("updates.review", version=version)
    print("fetching and comparing…", flush=True)
    deadline = time.monotonic() + JOB_PATIENCE
    while (state := node.ask("updates.status")).get("busy"):
        if time.monotonic() > deadline:
            raise CtlError(f"{node.name} has not finished: see `nmeshctl updates status`")
        time.sleep(UPDATE_POLL)
    review = state.get("review")
    if not review:
        raise CtlError(f"{node.name}: {(state.get('error') or {}).get('reason')}")
    seen = 0
    while seen < review["files"]:
        page = node.ask("updates.changes", at=seen)["changes"]
        if not page:
            break
        for row in page:
            flags = "  [" + ", ".join(row["flags"]) + "]" if row["flags"] else ""
            print(_plain(f"  {row['kind']:<8} +{row['plus']:<6} -{row['minus']:<6} "
                         f"{row['path']}{flags}"))
        seen += len(page)
    print(f"{review['files']} files, +{review['plus']} -{review['minus']}, "
          f"{review['flagged']} to look at closely; nothing was installed")
    if not out:
        print("the whole of it, with instructions for a language model: --review FILE.zip")
        return
    opened = node.ask("transfer.fetch", kind="review", id="-")
    data, last = b"", False
    while not last:
        piece = node.ask("transfer.take", transfer=opened["transfer"],
                         path=opened["files"][0]["path"], seq=len(data) // opened["chunk"])
        last = piece["last"]
        data += base64.b64decode(piece["data"])
    node.ask("transfer.drop", transfer=opened["transfer"])
    try:
        with open(out, "xb") as handle:
            handle.write(data)
    except OSError as exc:
        raise CtlError(f"{out}: {exc.strerror or exc}") from None
    print(f"saved {out}: start with REVIEW.md")


def _convert(node: Node, yes: bool) -> None:
    """One restart turns an installation of the layout before into this one."""
    print(f"{node.name} still has the older layout: it restarts once to change it.")
    if not _confirm("Restart it now?", yes):
        raise CtlError(f"{node.name} was not changed")
    before = node.ask("updates.status")
    _wait_for(node, before["version"], before["run"])       # no trial left open
    node.ask("node.restart", confirm=True)
    deadline = time.monotonic() + JOB_PATIENCE
    while time.monotonic() < deadline:
        time.sleep(UPDATE_POLL)
        state = node.look("updates.status")
        if state is not None and state.get("run") != before["run"]:
            if state.get("blocked") == "old_layout":
                break
            return
    raise CtlError(f"{node.name} kept the older layout: its log says why")


def _update_old(node: Node, args) -> str:
    """A node whose version has no ``updates`` yet: it follows its own rules,
    and what it installs is taken from GitHub without a signature."""
    if args.file:
        raise CtlError(f"{node.name} is too old to take a file: update it once "
                       "without --file")
    found = node.ask("releases.check")
    if found.get("error"):
        raise CtlError(f"{node.name}: {found['error']}")
    latest, wanted = found.get("latest"), _version(found.get("latest"))
    print(f"{node.name} runs {found.get('current')}, which updates the old way: "
          "from GitHub, with no signature to check.")
    if not found.get("available"):
        print(f"{node.name} is up to date")
        return ""
    print(f"{node.name}: {found.get('current')} -> {wanted}")
    if args.check:
        return ""
    if found.get("can_apply") is False:
        raise CtlError(f"{node.name}: {found.get('blocked')}")
    if not _confirm("Install it?", args.yes or wanted in args.agreed):
        raise CtlError(f"{node.name} was not updated")
    args.agreed.add(wanted)
    try:
        node.ask("releases.apply", version=latest, confirm=True)
    except CtlError as exc:
        # Its answer may be lost with the node that gave it; the version tells.
        if exc.kind not in ("unreachable", "unauthorized", "unavailable", "not_found"):
            raise
    print("  installed, restarting…", flush=True)
    deadline = time.monotonic() + JOB_PATIENCE
    while time.monotonic() < deadline:
        time.sleep(UPDATE_POLL)
        state = node.look("node.state")
        if state is not None and _version(state.get("version")) == wanted:
            if not node.has("updates"):
                print("  it runs; that version proves itself without saying so")
                return wanted
            _wait_for(node, wanted, "")
            return wanted
    raise CtlError(f"{node.name} did not come back on {wanted}")


def _update_one(node: Node, args) -> str:
    """Update one node. The version it is on now, or ``""`` if none was newer."""
    if not node.has("updates"):
        return _update_old(node, args)
    state = node.ask("updates.status")
    if state.get("blocked") == "old_layout" and not args.check:
        _convert(node, args.yes)
        state = node.ask("updates.status")
    if state.get("blocked") and not args.check:
        raise CtlError(f"{node.name}: {state.get('blocked_reason')}", kind=state["blocked"])
    if args.file:
        try:
            _send_package(node, args.file)
        except CtlError as exc:
            if exc.kind != "nothing":
                raise
            print(f"{node.name} is up to date ({state.get('version')})")
            return ""           # with --all, the next may still want it
        state = node.ask("updates.status")
    else:
        state = node.ask("updates.check")
    offer = state.get("available")
    if not offer:
        print(f"{node.name} is up to date ({state.get('version')})")
        return ""
    _show_offer(node, state["version"], offer)
    if offer.get("why") and offer["why"] != "unsigned":
        print(f"  {offer.get('reason')}")
    if args.review is not None:
        _read_version(node, offer["version"], args.review)
        return ""
    if args.check:
        return ""
    if not offer.get("can_install"):
        raise CtlError(f"{node.name}: {offer.get('reason')}", kind=offer.get("why", ""))
    if offer.get("unsigned") and not args.unsigned:
        raise CtlError(f"{node.name}: {offer.get('reason')}. To install it all the "
                       "same: --unsigned", kind="unsigned")
    wanted = offer["version"]
    if not _confirm(f"Install {wanted} and restart?", args.yes or wanted in args.agreed):
        raise CtlError(f"{node.name} was not updated")
    args.agreed.add(wanted)
    node.ask("updates.install", version=wanted, confirm=True, unsigned=args.unsigned)
    _wait_for(node, wanted, state["run"])
    return wanted


def cmd_update(args, node: Node) -> int:
    args.agreed = set()
    if not args.all:
        wanted = _update_one(node, args)
        if wanted:
            print(f"ok  {node.name} runs {wanted}, and it has proved itself")
        return EXIT_OK
    rows, without = [], []
    for row in targets(node.console):
        caps = set(row.get("caps") or [])
        if "full" in caps or {"manage", "govern"} <= caps:
            rows.append(row)
        elif "manage" in caps:
            without.append(Node(node.console, row).name)
    # This one last: it is the way to all the others.
    waiting = [Node(Console(node.console.url, token=node.console.token,
                            fingerprint=node.console.fingerprint), row)
               for row in rows] + [node]
    while waiting:
        current = waiting[0]
        try:
            current.open()
            wanted = _update_one(current, args)
        except CtlError as exc:
            left = ", ".join(entry.name for entry in waiting[1:])
            raise CtlError(f"{exc}\nstopped there; not touched: {left or 'none'}",
                           exc.code, exc.kind) from None
        if wanted:
            print(f"ok  {current.name} runs {wanted}, and it has proved itself")
        waiting.pop(0)
    if without:
        raise CtlError("not updated, they did not grant govern: " + ", ".join(without))
    return EXIT_OK


def cmd_rollback(args, node: Node) -> int:
    if not node.has("updates"):
        raise CtlError(f"{node.name} is too old for this: its version goes back on "
                       "its own only")
    state = node.ask("updates.status")
    if not state.get("can_rollback"):
        raise CtlError(state.get("blocked_reason") or
                       f"{node.name} has no version to go back to")
    print(f"{node.name}: {state['version']} -> {state['previous']}")
    if not _confirm("Go back and restart?", args.yes):
        raise CtlError(f"{node.name} was not changed")
    wanted = node.ask("updates.rollback", confirm=True)["version"]
    deadline = time.monotonic() + JOB_PATIENCE
    while time.monotonic() < deadline:
        time.sleep(UPDATE_POLL)
        after = node.look("updates.status")
        if after is not None and after.get("run") != state["run"]:
            if after.get("version") != wanted:
                raise CtlError(f"{node.name} is still on {after.get('version')}: "
                               f"{after.get('reason')}")
            print(f"ok  {node.name} is back on {wanted}")
            return EXIT_OK
    raise CtlError(f"{node.name} did not come back in time")


def _root_owned_prefix() -> str | None:
    """The installation this file is part of, when it is root's and so are we.
    What root runs is decided here, by root, and never through the console."""
    tree = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    holder = os.path.dirname(tree)
    if os.path.basename(holder) != "versions" or os.geteuid() != 0:
        return None
    prefix = os.path.dirname(holder)
    return prefix if os.stat(prefix).st_uid == 0 else None


def _key_argument(text: str, name: str) -> tuple:
    """``(hex, name)`` from a key typed out, or the file `keygen`'s line is in."""
    if os.path.exists(text):
        text = _read_file(text, 64 * 1024).decode("utf-8", "replace")
    try:
        found = json.loads(text)
    except ValueError:
        found = None
    if isinstance(found, dict):
        text, name = str(found.get("key")), name or str(found.get("name") or "")
    if not name:
        raise CtlError("whose key is it? say --name", EXIT_USAGE)
    return "".join(text.split()), name


def cmd_keys(args, node) -> int:
    prefix = None if node is not None else _root_owned_prefix()
    keys = None
    if prefix is not None:
        spec = importlib.util.spec_from_file_location("nmesh_release_keys", os.path.join(
            os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
            "src", "release_keys.py"))
        keys = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(keys)
        path = os.path.join(prefix, "keys.json")
    if args.action == "list":
        rows = node.ask("updates.keys")["keys"] if keys is None else [
            {"key_id": keys.key_id(key), "name": name, "from": "operator"}
            for key, name in keys.release_package.load_keys(path).items()]
        if args.json:
            emit(rows, True)
        else:
            table(rows, (("key_id", "KEY"), ("name", "NAME"), ("from", "COMES WITH")))
        return EXIT_OK
    if not args.key:
        raise CtlError(f"usage: nmeshctl keys {args.action} <key>", EXIT_USAGE)
    if args.action == "add":
        key, name = _key_argument(args.key, args.name or "")
        shown = hashlib.sha256(bytes.fromhex(key)).hexdigest()[:40] \
            if re.fullmatch("(?:[0-9a-fA-F]{2})+", key) else "?"
        print(f"key {shown}  {name}\nWhat it signs may replace the program here.")
    else:
        key, name = args.key, ""
    if not _confirm("Accept it?" if args.action == "add" else "Stop accepting it?",
                    args.yes):
        raise CtlError("nothing was changed")
    if keys is None and args.action == "add":
        node.ask("updates.trust", key=key, name=name, confirm=True)
    elif keys is None:
        node.ask("updates.untrust", key_id=key, confirm=True)
    else:
        try:
            keys.add(path, keys.parse_key(key), name) if args.action == "add" \
                else keys.remove(path, key)
        except keys.KeyFileError as exc:
            raise CtlError(str(exc)) from None
    print("ok")
    return EXIT_OK


# -- fleet: who may do what ---------------------------------------------------

def _fleet_state(console: Console) -> dict:
    status, state = console.request("GET", "/api/fleet/state")
    if status == 401:
        raise CtlError("signed out — run: nmeshctl login", EXIT_SIGNED_OUT)
    if status == 404:
        raise CtlError("the fleet app is not running on that node — enable it "
                       "with: nmeshctl apps set --app fleet --action enable")
    if status != 200:
        raise CtlError(state.get("error") or f"the fleet app answered HTTP {status}")
    return state


def _fleet_post(console: Console, action: str, body: dict) -> dict:
    status, answer = console.request("POST", "/api/fleet/" + action, body)
    if status == 401:
        raise CtlError("signed out — run: nmeshctl login", EXIT_SIGNED_OUT)
    if status != 200 or answer.get("ok") is False:
        raise CtlError(answer.get("error") or f"refused (HTTP {status})")
    return answer


def _caps(words) -> list:
    caps = []
    for word in words or []:
        if isinstance(word, str):
            caps.extend(part.strip() for part in word.split(",") if part.strip())
    return caps


def _node_arg(state: dict, wanted: str, section: str) -> str:
    wanted = (wanted or "").strip().lower()
    rows = [row for row in state.get(section) or [] if isinstance(row, dict)]
    exact = [row["id"] for row in rows if row.get("id") == wanted]
    if exact:
        return exact[0]
    found = [row["id"] for row in rows
             if (len(wanted) >= 4 and str(row.get("id", "")).startswith(wanted))
             or wanted in (str(row.get("label") or "").lower(),
                           str(row.get("pseudo") or "").lower())]
    if len(found) == 1:
        return found[0]
    if _NODE_RE.match(wanted):
        return wanted
    if not found:
        raise CtlError(f"no node called {wanted!r} in {section.replace('_', ' ')}")
    raise CtlError(f"{wanted!r} names several nodes", EXIT_USAGE)


def _check_caps(state: dict, caps: list) -> None:
    known = {row.get("name") for row in state.get("capabilities") or []}
    unknown = [cap for cap in caps if cap not in known]
    if unknown:
        raise CtlError(f"unknown capability {', '.join(unknown)} "
                       f"(known: {', '.join(sorted(known))})", EXIT_USAGE)


def cmd_fleet(args, console: Console) -> int:
    state = _fleet_state(console)
    action = args.action
    if action == "caps":
        rows = state.get("capabilities") or []
        if args.json:
            emit(rows, True)
        else:
            table(rows, (("name", "CAPABILITY"), ("description", "WHAT IT ALLOWS")))
        return EXIT_OK
    if action == "requests":
        rows = state.get("pending_in") or []
        if args.json:
            emit(rows, True)
            return EXIT_OK
        table([{**row, "caps": ",".join(row.get("caps") or []),
                "have": ",".join(row.get("have") or []),
                "when": time.strftime("%Y-%m-%d %H:%M",
                                      time.localtime(row.get("at") or 0))}
               for row in rows],
              (("id", "NODE"), ("label", "LABEL"), ("caps", "ASKS FOR"),
               ("have", "HOLDS ALREADY"), ("when", "ASKED")))
        return EXIT_OK
    if action in ("operators", "managed"):
        rows = state.get(action) or []
        if args.json:
            emit(rows, True)
            return EXIT_OK
        table([{**row, "caps": ",".join(row.get("caps") or []),
                "name": row.get("label") or row.get("pseudo") or ""}
               for row in rows],
              (("id", "NODE"), ("name", "NAME"), ("caps", "CAPABILITIES")))
        return EXIT_OK
    if not args.target:
        raise CtlError(f"usage: nmeshctl fleet {action} <node> …", EXIT_USAGE)
    caps = _caps(args.caps)
    if caps:
        _check_caps(state, caps)
    elif action == "approve" and (args.caps or args.caps_opt is not None):
        # "No list" is everything that was asked; an empty one is nothing.
        raise CtlError("that list names no capability — to refuse: "
                       "nmeshctl fleet deny", EXIT_USAGE)
    if action == "approve":
        node = _node_arg(state, args.target, "pending_in")
        pending = next((row for row in state.get("pending_in") or []
                        if row.get("id") == node), None)
        if pending is None:
            raise CtlError(f"{node} has not asked to manage this node")
        # Narrowing only: approving can never grant more than was asked.
        asked = pending.get("caps") or []
        wider = [cap for cap in caps if cap not in asked]
        if wider:
            raise CtlError(f"{node} did not ask for {', '.join(wider)} — an "
                           f"approval can only narrow (asked: {', '.join(asked)})",
                           EXIT_USAGE)
        _fleet_post(console, "approve", {"node": node, "caps": caps or asked or None})
        print(f"ok  {node} may now: {', '.join(caps or asked)}")
    elif action == "deny":
        node = _node_arg(state, args.target, "pending_in")
        _fleet_post(console, "deny", {"node": node, "reason": args.reason or ""})
        print(f"ok  request from {node} refused")
    elif action == "grant":
        # What an operator may do to *this* node: the set given, absolute.
        node = _node_arg(state, args.target, "operators")
        held = next((row.get("caps") or [] for row in state.get("operators") or []
                     if row.get("id") == node), None)
        if held is None:
            raise CtlError(f"{node} is not an operator of this node — it has to "
                           f"ask first (fleet requests)")
        if args.add:
            caps = list(dict.fromkeys(list(held) + caps))
        elif args.remove:
            caps = [cap for cap in held if cap not in caps]
        if not caps:
            raise CtlError("no capability left — to cut it off, use: "
                           "nmeshctl fleet revoke", EXIT_USAGE)
        _fleet_post(console, "caps-set", {"node": node, "caps": caps})
        print(f"ok  {node} may now: {', '.join(caps)}")
    elif action == "revoke":
        node = _node_arg(state, args.target, "operators")
        _fleet_post(console, "revoke", {"node": node})
        print(f"ok  {node} no longer controls this node")
    elif action == "request":
        # Asking another node for rights: a first request, or more of them.
        if not caps:
            raise CtlError("which capabilities? e.g. --caps status,manage",
                           EXIT_USAGE)
        node = _node_arg(state, args.target, "managed")
        managed = any(row.get("id") == node for row in state.get("managed") or [])
        if managed:
            _fleet_post(console, "caps-request", {"node": node, "caps": caps})
        else:
            _fleet_post(console, "enrol", {"node": node, "caps": caps,
                                           "label": args.label or ""})
        print(f"ok  asked {node} for: {', '.join(caps)} — a human there decides")
    elif action == "drop":
        node = _node_arg(state, args.target, "managed")
        _fleet_post(console, "caps-drop", {"node": node, "caps": caps})
        print(f"ok  handed back {', '.join(caps)} on {node}")
    else:
        raise CtlError(f"no fleet action {action!r}", EXIT_USAGE)
    return EXIT_OK


# -- the network: who is in, and how to get in --------------------------------

# Every `why` of `mesh/invites.py`, `mesh/network.py`, `proto2/codes.py` and
# `proto2/registry.py`, for whoever is in front of the terminal: what happened, then what to do. `tests/test_nmeshctl.py` holds
# the list to theirs.
WHY = {
    # The text itself.
    "empty": "There is nothing to read. Give the code or the invitation you received.",
    "old": "This invitation was made by an older version of NMesh and no longer "
           "works. Update the machine that made it, then ask for a new one.",
    "newer": "This invitation was made by a newer version of NMesh. Update this "
             "machine, then try again.",
    "cut": "A part of the invitation is missing. Copy it again, from \"nmesh2:\" "
           "to the \";\" at the end — or ask for it as a file.",
    "damaged": "The invitation was altered on its way. Copy it again, or ask for "
               "it as a file.",
    "length": "The code does not have the right number of characters. Compare it "
              "with the one you were given.",
    "character": "The code contains a character that no code has. Compare it with "
                 "the one you were given.",
    "address": "This address cannot be used. In a code you were given: compare it, "
               "or ask for a new one. After --address: write it as 203.0.113.5:9000.",
    "confirm": "A mistake was corrected in the code. Compare it with the one you "
               "were given, then run the command again with --yes.",
    # Joining.
    "running": "This machine is already joining a network. Wait a minute, then "
               "look with: nmeshctl join status",
    "has_network": "This machine already belongs to another network. Leave that "
                   "one first with: nmeshctl network leave",
    "unreachable": "No machine answered at the addresses of the invitation. Check "
                   "this machine's connection, and that the other one is on; then "
                   "try again.",
    "no_answer": "Something answered, but not in time. Try again in a minute.",
    "busy": "The other machine is busy. Try again in a minute.",
    "somebody_else": "Another machine answers at that address now. Ask for a new "
                     "invitation.",
    "no_invitation": "The other machine does not know this invitation: it was "
                     "withdrawn, or it ran out. Ask for a new one.",
    "used": "This invitation was already used by another machine. Each one lets a "
            "single machine in: ask for a new one.",
    "banned": "This machine was banned from that network. Only the people who run "
              "it can lift the ban.",
    "refused": "The other machine refused. Ask for a new invitation.",
    "too_old": "The two machines run versions of NMesh that are too far apart. "
               "Update both, then try again.",
    "refused_for_now": "The other machine refuses this one for a while: it sent too "
                       "many messages that break the rules. Try again in half an "
                       "hour, or have it cleared there: nmeshctl call "
                       "trust.forgive '{\"node\": \"NODE\"}'",
    "failed": "That did not work. Look again at how things stand (nmeshctl "
              "members), then try again; the log says more: nmeshctl logs query",
    # Inviting.
    "form": "An invitation is short or long.",
    "no_network": "This machine belongs to no network yet. Start one with: "
                  "nmeshctl network create NAME — or join one.",
    "not_allowed": "This machine may not invite. Ask whoever started the network "
                   "to allow it: nmeshctl members designate NODE",
    "duration": "That duration is not possible: a code lasts from one minute to "
                "one hour, a long invitation up to 30 days.",
    "no_lan": "This machine listens on no address of a local network.",
    "no_host": "No machine of the network can be reached from the Internet. On the "
               "same local network, use --lan; otherwise open a port on the router "
               "and set public_address.",
    "no_witness": "No other machine could check that the address works, so no code "
                  "was made. Connect a second machine, or use --long or --lan.",
    "no_ipv4": "A short code needs an IPv4 address, and this network has none "
               "reachable. Use --long.",
    "disk": "The disk of this machine refused to keep the invitation. Free some "
            "space, then try again.",
    "host_silent": "The machine that should welcome the newcomer did not answer. "
                   "Try again in a minute.",
    "host_full": "The machine that should welcome the newcomer holds too many "
                 "invitations. Withdraw some (nmeshctl invite list), or wait.",
    "host_refused": "The machine that should welcome the newcomer refused the "
                    "invitation. Check that it is up to date and in the network.",
    "clock": "The clocks of the two machines differ too much. Set them both right, "
             "then try again.",
    # Deciding who is in.
    "elsewhere": "This machine is in the version 1 network of another one. Create "
                 "the network on that machine: this one will follow by itself.",
    "root_only": "Only the main machine of the network, the one that started it, can "
                 "do this. Run the command there.",
    "root": "The main machine of the network already has every right, and cannot be "
            "banned.",
    "not_banned": "There is no ban of this machine's to lift. One made by another "
                  "machine is lifted there, or on the main machine.",
    "name": "This name cannot be used: it is empty, too long, or holds a character "
            "nobody can see. Choose another.",
    "changed": "The rights of that machine have changed in the meantime. Look at "
               "them with: nmeshctl members",
    "alone": "First let a second machine invite: nmeshctl members designate NODE",
    "not_ready": "Some machines would be cut off: they have not confirmed version 2. "
                 "Confirm it there (nmeshctl members commit --on), or give them up.",
    "cuts_off": "Machines still in version 1 would be cut off, and would need a new "
                "invitation. See which with: nmeshctl members list --of known. Let "
                "them in, or name each after --given_up.",
    "full": "The list is full. Take off it what is no longer needed, then try again.",
    "unknown": "This machine is not known here. Look at the list with: nmeshctl "
               "members",
    "no_key": "This machine has never been met here. Switch it on, wait until it is "
              "connected, then try again.",
}
INVITE_TIMEOUT = 75.0           # the node checks each address from elsewhere
JOIN_PATIENCE = 600.0
TEXT_MAX = 16 * 1024            # what one operation takes (`params.MAX_PASTED`)
_NODE_WORD = re.compile(r"\A(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def confirm(question: str, args) -> None:
    """A yes, or the end of the command."""
    if args.yes:
        return
    try:
        answer = input(f"{question} [y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes"):
        raise CtlError("nothing was done")


def _date(seconds) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds)) \
        if seconds else ""


def cmd_invite(args, console: Console) -> int:
    form = "long" if args.long or args.file else "short"
    if args.hours is not None and not 0 < args.hours <= 720:
        raise CtlError(WHY["duration"], EXIT_USAGE)
    made = run_operation(
        console, "invite.create",
        {"form": form, "seconds": round((args.hours or 0) * 3600),
         "lan": args.lan, "label": args.label or "",
         **({"addresses": " ".join(args.address)} if args.address else {})},
        {"timeout": INVITE_TIMEOUT}, quiet=True)
    made.pop("qr_svg", None)
    if args.file:
        try:
            fd = os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(made["file"])
        except OSError as exc:
            run_operation(console, "invite.withdraw", {"id": made["id"]}, None)
            raise CtlError(f"{args.file} could not be written "
                           f"({exc.strerror}) — the invitation was withdrawn") from None
    if args.json:
        emit(made, True)
        return EXIT_OK
    if args.file:
        print(f"ok  written to {args.file}")
    else:
        print(made["text"])
    print(f"Lets one machine into \"{plain(made['network'])}\" ({made['mark']}), until "
          f"{_date(made['expires_at'])}. Keep it private.", file=sys.stderr)
    if made["lan"]:
        print("It works on this local network only.", file=sys.stderr)
    elif args.address:
        print("warning: nobody checked the address you gave. If it is wrong, this "
              "invitation does not work.", file=sys.stderr)
    elif not all(host.get("checked") for host in made["hosts"]):
        print("warning: no other machine could check these addresses — it may not "
              "work from the Internet", file=sys.stderr)
    return EXIT_OK


def _invitation_text(words: list) -> str:
    """What was typed, what is in the file named, or what comes on stdin."""
    text = " ".join(words)
    if text == "-":
        text = sys.stdin.read(1024 * 1024)
    elif text.endswith(".nmesh") or os.path.isfile(text):
        try:
            with open(text, encoding="utf-8", errors="replace") as handle:
                text = handle.read(1024 * 1024)
        except OSError as exc:
            raise CtlError(f"{text} cannot be read ({exc.strerror})",
                           EXIT_USAGE) from None
    if len(text) > TEXT_MAX:            # a whole e-mail: from the invitation on
        text = text[max(0, text.lower().find("nmesh2:")):][:TEXT_MAX]
    return text


def _why_not(answer: dict) -> CtlError:
    why = answer.get("why") or "failed"
    message = WHY.get(why, WHY["refused"])
    count = answer.get("count")
    if why == "length" and isinstance(count, int) and count:
        message = (f"The code has {abs(count)} character(s) too "
                   f"{'many' if count > 0 else 'few'}. Compare it with the one "
                   "you were given.")
    elif why == "character" and answer.get("character"):
        message = (f"No code contains {answer['character']!r}. Compare it with the "
                   "one you were given.")
    if answer.get("detail"):
        message += f"\n  detail: {plain(answer['detail'])}"
    return CtlError(message)


def cmd_join(args, console: Console) -> int:
    text = _invitation_text(args.text)
    answer = run_operation(console, "join.start",
                           {"text": text, "confirmed": args.yes}, None)
    if answer.get("why") == "confirm":
        if args.text == ["-"] or args.json:     # nobody there to answer
            raise _why_not(answer)
        confirm(f"A mistake was corrected. Is this the code you were given?\n"
                f"  {answer['text']}\n", args)
        answer = run_operation(console, "join.start",
                               {"text": text, "confirmed": True}, None)
    if not answer.get("ok"):
        raise _why_not(answer)
    if not args.json:
        print("joining…", file=sys.stderr)
    said, deadline = 0, time.monotonic() + JOIN_PATIENCE
    while True:
        time.sleep(JOB_POLL)
        status = run_operation(console, "join.status", {}, None)
        tried = status.get("tried") or []
        if not args.json:
            for row in tried[said:]:
                print(f"  {plain(row['uri'])}  {str(row['why']).replace('_', ' ')}",
                      file=sys.stderr)
        said = len(tried)
        if not status.get("running"):
            break
        if time.monotonic() >= deadline:
            raise CtlError("still joining — look later with: nmeshctl join status")
    if args.json:
        emit(status, True)
        return EXIT_OK if status.get("ok") else EXIT_FAILED
    if not status.get("ok"):
        raise _why_not(status)
    print(f"ok  this machine is in the network \"{plain(status['network'])}\"")
    print(f"Its mark is {status['mark']}: the machine that invited you must show "
          "the same.")
    return EXIT_OK


def _network(console: Console) -> dict:
    return run_operation(console, "members.status", {}, None)


def cmd_network(args, console: Console) -> int:
    action, word = args.action, " ".join(args.words)
    if action in ("create", "rename", "adopt") and not word:
        raise CtlError(f"usage: nmeshctl network {action} "
                       + ("NETWORK" if action == "adopt" else "NAME"), EXIT_USAGE)
    if action == "create":
        run_operation(console, "members.create",
                      {"name": word, "members": _caps([args.members])}, None)
        print(f"ok  \"{word}\" is started — let machines in with: nmeshctl invite")
        return EXIT_OK
    if action == "rename":
        run_operation(console, "members.authority", {"name": word}, None)
        print(f"ok  the network is now called \"{word}\"")
        return EXIT_OK
    state = _network(console)
    if action == "adopt":
        found = [row for row in state.get("offers") or []
                 if word in (row["net"], row["mark"], row["name"])]
        if len(found) != 1:
            raise CtlError("no such network was offered" if not found else
                           "several networks have that name: use the mark")
        run_operation(console, "members.adopt", {"net": found[0]["net"]}, None)
        print(f"ok  this machine is in \"{plain(found[0]['name'])}\"")
        return EXIT_OK
    if action == "leave":
        if not state.get("adopted"):
            raise CtlError("this machine belongs to no network")
        confirm(f"Leave \"{plain(state['name'])}\"? Coming back takes a new invitation.",
                args)
        run_operation(console, "members.leave", {}, None)
        print(f"ok  this machine left \"{plain(state['name'])}\"")
        return EXIT_OK
    if args.json:
        emit(state, True)
        return EXIT_OK
    if not state.get("adopted"):
        print("This machine belongs to no network.")
        for row in state.get("offers") or []:
            print(f"  offered: {plain(row['name'])} ({row['mark']}) — "
                  f"nmeshctl network adopt {row['mark']}")
        return EXIT_OK
    print(f"network   {plain(state['name'])}")
    print(f"mark      {state['mark']}")
    print(f"members   {_count(state, 'members')}")
    print("this one  " + ("started the network" if state["is_root"] else
                          "may invite" if state["may_invite"] else "is a member")
          + (", and is banned" if state["banned"] else ""))
    print("protocol  " + ("1 and 2" if state["legacy_allowed"] else "2 only"))
    if state["unrecognised"]:
        print(f"waiting   {_count(state, 'unrecognised')} machine(s) nobody vouches "
              "for — nmeshctl members")
    if state["may_invite"] and state.get("known"):
        print(f"version 1 {_count(state, 'known')} machine(s) not let in yet — "
              "nmeshctl members, then: nmeshctl members accept NODE")
    return EXIT_OK


# The lists of machines a network has, and what a row of each is when the node
# does not say. One answer carries the first rows of each: the rest is asked for.
_LISTS = (("members", ""), ("bans", "banned"), ("unrecognised", "not recognised"),
          ("known", "version 1 only"))
_PAGE = 100                     # rows of one answer (`listing.MAX_LIMIT`)


def _count(state: dict, of: str) -> int:
    held = len(state.get(of) or [])
    return max(held, (state.get("counts") or {}).get(of) or 0)


def _rows(console: Console, state: dict, of: str, query: str = ""):
    """Every row of one list, or those ``query`` finds, however many there are."""
    rows = list(state.get(of) or [])
    if len(rows) >= _count(state, of):
        yield from rows
        return
    offset, total = 0, 1
    while offset < total:
        page = run_operation(console, "members.list", {
            "of": of, "query": query, "offset": offset, "limit": _PAGE}, None)
        yield from page["rows"]
        offset, total = offset + _PAGE, page["total"]


def _machines(console: Console, state: dict, query: str = "") -> list:
    return [{**row, "key": row.get("key") or row["node"],
             "node": row.get("node") or row["key"][:40],
             "role": row.get("role") or role}
            for of, role in _LISTS for row in _rows(console, state, of, query)]


def _machine(console: Console, wanted: str) -> str:
    """A machine by its id, the start of it, or its name."""
    low = (wanted or "").strip().lower()
    if _NODE_WORD.match(low):
        return low
    found = {row["key"] for row in _machines(console, _network(console), low)
             if (len(low) >= 4 and row["key"].startswith(low))
             or low and low == str(row.get("name") or "").lower()}
    if len(found) == 1:
        return found.pop()
    raise CtlError(f"no machine here is called {wanted!r}" if not found else
                   f"{wanted!r} names several machines — use the id")


def _confirm_drop(console: Console, key: str, args) -> None:
    """What only that machine vouched for goes with it: said before."""
    falls = run_operation(console, "members.falls_with", {"node": key}, None)
    lost = [plain(row.get("name") or row["node"]) for row in falls["members"]]
    counts = falls.get("counts") or {}
    if lost:
        print(f"Only {key[:40]} let in {counts.get('members') or len(lost)} "
              "machine(s), which will be out of the network:", file=sys.stderr)
        for name in lost:
            print(f"  {name}", file=sys.stderr)
        print("To keep one: nmeshctl members accept NODE, first.", file=sys.stderr)
    if falls["bans"]:
        print(f"{counts.get('bans') or len(falls['bans'])} ban(s) it made will be "
              "lifted.", file=sys.stderr)
    confirm(f"Take {key[:40]} off the list?", args)


def cmd_members(args, console: Console) -> int:
    if args.action == "list":
        rows = _machines(console, _network(console))
        low = (args.target or "").strip().lower()
        rows = [row for row in rows if low in str(row.get("name") or "").lower()
                or row["key"].startswith(low)]
        if args.json:
            emit(rows, True)
            return EXIT_OK
        table([{**row, "until": _date(row.get("expires_at")),
                "role": _ROLE_WORDS.get(row["role"], row["role"]),
                "name": (row.get("name") or "") + (" (this one)" if row.get("self")
                                                   else "")}
               for row in rows],
              (("node", "MACHINE"), ("name", "NAME"), ("role", "ROLE"),
               ("until", "UNTIL")))
        return EXIT_OK
    if not args.target:
        raise CtlError(f"usage: nmeshctl members {args.action} NODE", EXIT_USAGE)
    key = _machine(console, args.target)
    if args.action == "ban":
        confirm(f"Put {key[:40]} out of the network?", args)
    if args.action == "drop":
        _confirm_drop(console, key, args)
    op, params, done = {
        "ban": ("ban", {"node": key}, "is banned"),
        "unban": ("unban", {"node": key}, "is no longer banned"),
        "accept": ("accept", {"node": key}, "is a member"),
        "designate": ("authority", {"designate": [key]}, "may now invite"),
        "retire": ("authority", {"retire": [key]}, "may no longer invite"),
        "drop": ("authority", {"drop": [key]}, "is off the list"),
    }[args.action]
    run_operation(console, "members." + op, params, None)
    print(f"ok  {key[:40]} {done}")
    return EXIT_OK


def cmd_link(args, console: Console) -> int:
    key = _machine(console, args.target)
    run_operation(console, "members.forget_commit", {"node": key}, None)
    print(f"ok  protocol 1 is accepted again with {key[:40]}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

FLEET_ACTIONS = ("requests", "approve", "deny", "operators", "grant", "revoke",
                 "managed", "request", "drop", "caps")
COMMANDS = ("login", "logout", "status", "ops", "call", "remote", "fleet",
            "update", "rollback", "keys", "link")
KEYS_ACTIONS = ("list", "add", "remove")
NETWORK_ACTIONS = ("status", "create", "adopt", "rename", "leave")
MEMBER_ACTIONS = ("list", "ban", "unban", "accept", "designate", "retire", "drop")
# The role the node gives a row, for a reader.
_ROLE_WORDS = {"root": "main machine", "inviter": "may invite",
               "retired": "no longer invites", "provisional": "let in lately"}


def is_shortcut(words: list) -> bool:
    """Is this one of the short spellings, rather than ``<module> <op> --…``?

    Four of them share the name of a module, whose operations all stay
    reachable: what reads as an operation is one."""
    second = words[1] if len(words) > 1 else ""
    if words[0] == "invite":
        return second[:2] in ("", "--")
    if words[0] == "join":
        return second not in ("read", "start", "status")
    if words[0] == "network":
        return second in ("",) + NETWORK_ACTIONS
    if words[0] == "members":
        # `list` is an operation too, whose arguments have names: --of, --offset…
        return second in ("", "list") and not any(
            word.startswith("--") and word != "--yes" or "=" in word
            for word in words[2:]) or (
            second in MEMBER_ACTIONS and not any(
                word.startswith("--node") or word.startswith("node=")
                for word in words[2:]))
    return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nmeshctl", description="Drive an NMesh node from a terminal.",
        epilog="Any other command is an operation: nmeshctl <module> <op> "
               "[--name value…]. List them with: nmeshctl ops")
    parser.add_argument("--node", help="a node this one manages (id, prefix, "
                                       "label or name) — the command runs there")
    parser.add_argument("--then", help="a node *that* one manages, reached "
                                       "through it (needs its full grant)")
    parser.add_argument("--json", action="store_true",
                        help="answer as JSON, for a script")
    sub = parser.add_subparsers(dest="command")

    login = sub.add_parser("login", help="sign in to this machine's console")
    login.add_argument("--url", help=f"the console (default {DEFAULT_URL})")
    login.add_argument("--for", dest="for_", default=DEFAULT_FOR,
                       help="how long to stay signed in, across restarts "
                            "(e.g. 30m, 8h, 1d; at most 24h)")
    login.add_argument("--label", help="what this session is called on the node")
    login.add_argument("--fingerprint", help="the console certificate's sha256, "
                                             "when it cannot be read here")
    login.add_argument("--yes", action="store_true",
                       help="pin the certificate without asking")
    login.add_argument("--password-stdin", action="store_true",
                       help="read the password from standard input")

    sub.add_parser("logout", help="end the session")
    sub.add_parser("status", help="who and where this session is")

    ops = sub.add_parser("ops", help="the operations this console can reach")
    ops.add_argument("module", nargs="?")

    call = sub.add_parser("call", help="an operation by full name, JSON arguments")
    call.add_argument("op", help="e.g. node.state")
    call.add_argument("--params", help="a JSON object")

    remote = sub.add_parser("remote", help="sessions on the nodes this one manages")
    remote.add_argument("action", choices=("list", "connect", "disconnect"))
    remote.add_argument("target", nargs="?")

    invite = sub.add_parser("invite", help="let one machine into this network")
    invite.add_argument("--long", action="store_true",
                        help="a text to send rather than a code to read out")
    invite.add_argument("--hours", type=float,
                        help="how long it works (a code: 15 minutes unless told "
                             "otherwise, one hour at most; a text: a day, 720 at "
                             "most)")
    invite.add_argument("--lan", action="store_true",
                        help="for a machine on the same local network")
    invite.add_argument("--address", action="append", metavar="HOST:PORT",
                        help="where this very machine answers on the Internet, when "
                             "no other can find out. It is not checked. Up to four")
    invite.add_argument("--label", help="a note for yourself: who it is for")
    invite.add_argument("--file", help="write the text to this new file (.nmesh)")

    join = sub.add_parser("join", help="enter a network with an invitation")
    join.add_argument("text", nargs="+",
                      help="the code or the text, a .nmesh file, or - to read it "
                           "from standard input (which keeps it out of the "
                           "shell's history)")

    network = sub.add_parser("network", help="the network this node belongs to")
    network.add_argument("action", nargs="?", default="status",
                         choices=NETWORK_ACTIONS)
    network.add_argument("words", nargs="*", help="a name, or the network to adopt")
    network.add_argument("--members", help="create: the machines already linked "
                                           "that belong to it, comma separated")

    members = sub.add_parser("members", help="who is in the network")
    members.add_argument("action", nargs="?", default="list",
                         choices=MEMBER_ACTIONS)
    members.add_argument("target", nargs="?", help="an id, its start, or a name; "
                                                   "for list, what to look for")

    link = sub.add_parser("link", help="how one machine is spoken to")
    link.add_argument("action", choices=("forget-v2",),
                      help="accept protocol 1 again with a machine that went back "
                           "to an older version")
    link.add_argument("target", help="an id, its start, or a name")
    for command in (join, network, members):
        command.add_argument("--yes", action="store_true",
                             help="do not ask for a confirmation")

    fleet = sub.add_parser("fleet", help="who may manage what")
    fleet.add_argument("action", choices=FLEET_ACTIONS)
    fleet.add_argument("target", nargs="?", help="a node id, prefix, label or name")
    fleet.add_argument("caps", nargs="*", help="capabilities (or --caps a,b)")
    fleet.add_argument("--caps", dest="caps_opt", help="capabilities, comma separated")
    fleet.add_argument("--add", action="store_true",
                       help="grant: add these to what it holds")
    fleet.add_argument("--remove", action="store_true",
                       help="grant: take these away from what it holds")
    fleet.add_argument("--reason", help="deny: what to tell it")
    fleet.add_argument("--label", help="request: what to call that node here")

    update = sub.add_parser("update", help="install the newest version and see it through")
    update.add_argument("--check", action="store_true", help="look, change nothing")
    update.add_argument("--review", nargs="?", const="", metavar="ZIP",
                        help="install nothing: show what it changes, whoever signed it, "
                             "and save it all as a zip to have it reviewed")
    update.add_argument("--file", metavar="F", help="from a release's file on this "
                        "machine (its .json, with the .nmpkg beside it)")
    update.add_argument("--yes", action="store_true", help="do not ask")
    update.add_argument("--unsigned", action="store_true",
                        help="accept a version nobody signed, where no key is accepted")
    update.add_argument("--all", action="store_true",
                        help="every node this one manages, one at a time, this one last")
    back = sub.add_parser("rollback", help="go back to the previous version")
    back.add_argument("--yes", action="store_true", help="do not ask")
    keys = sub.add_parser("keys", help="whose signature may replace the program")
    keys.add_argument("action", choices=KEYS_ACTIONS)
    keys.add_argument("key", nargs="?", help="add: the key, or a file with it; "
                                             "remove: its id")
    keys.add_argument("--name", help="add: whose it is")
    keys.add_argument("--yes", action="store_true", help="do not ask")
    return parser


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    # `--json` is accepted anywhere: no operation takes an argument of that
    # name, and a script appends it where it likes. `--node` and `--then` only
    # before the command — after it, `--node` is the argument half the
    # operations take (`node ping --node <id>`).
    as_json = "--json" in argv
    argv = [word for word in argv if word != "--json"]
    head, index = [], 0
    while index < len(argv) and argv[index].startswith("--"):
        head.append(argv[index])
        if argv[index] in ("--node", "--then") and index + 1 < len(argv):
            index += 1
            head.append(argv[index])
        index += 1
    rest = argv[index:]
    try:
        if (rest and rest[0] not in COMMANDS and not rest[0].startswith("-")
                and not is_shortcut(rest)):
            args = parser.parse_args(head)
            args.words = rest
            args.command = "operation"
        else:
            args = parser.parse_args(argv)
            if args.command == "fleet":
                args.caps = list(args.caps or []) + _caps([args.caps_opt])
        args.json = args.json or as_json
        if args.command is None:
            parser.print_help()
            return EXIT_USAGE
        if args.command == "login":
            return cmd_login(args)
        if args.command == "logout":
            return cmd_logout(args)
        if args.command == "status":
            return cmd_status(args)
        if args.command == "remote":
            return cmd_remote(args)
        if args.command == "keys" and not args.node and _root_owned_prefix():
            return cmd_keys(args, None)
        console = signed_in()
        if args.then and not args.node:
            raise CtlError("--then needs --node: the node to reach it through",
                           EXIT_USAGE)
        versions = {"update": cmd_update, "rollback": cmd_rollback, "keys": cmd_keys}
        if args.node:
            target = resolve_node(console, args.node)
            if args.command in versions:
                if args.then or getattr(args, "all", False):
                    raise CtlError("--then and --all do not go with this", EXIT_USAGE)
                node = Node(console, target)
                node.open()
                return versions[args.command](args, node)
            connect(console, target)
            console.node = target["id"]
            if args.then:
                then = args.then.strip().lower()
                if not _NODE_RE.match(then):
                    raise CtlError("--then takes a full node id", EXIT_USAGE)
                if "full" not in (target.get("caps") or []):
                    raise CtlError("reaching on through that node needs its "
                                   "full grant")
                console.then = then
        if args.command in versions:
            return versions[args.command](args, Node(console))
        handlers = {"ops": cmd_ops, "call": cmd_call, "fleet": cmd_fleet,
                    "invite": cmd_invite, "join": cmd_join,
                    "network": cmd_network, "members": cmd_members,
                    "link": cmd_link,
                    "operation": cmd_operation}
        return handlers[args.command](args, console)
    except CtlError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return EXIT_FAILED


def _run() -> int:
    """`main`, for a shell: `nmeshctl ops | head` closes the pipe before the end,
    which is the reader's right and no failure of ours."""
    try:
        code = main()
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        # Python flushes stdout once more on its way out.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(_run())

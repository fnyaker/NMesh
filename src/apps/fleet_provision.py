"""
Provisioning — turn a bare SSH-reachable machine into a managed mesh node.

One SSH session does the whole job. We build a **self-extracting bootstrap**: a
small ``/bin/sh`` script carrying a gzipped tar of the NMesh tree, which we pipe
into ``sh -s`` on the target. One authentication, one connection, nothing left
behind on the operator's disk.

What the bootstrap does, in order, announcing each step so the operator watches
it happen:

  1. unpack NMesh into an install directory (``/opt/nmesh`` as root, else
     ``~/.nmesh``) after checking the payload's SHA-256 — the archive is verified
     before a single file is written;
  2. run ``start.sh`` in setup-only mode, which already knows how to install
     dependencies on every supported distribution;
  3. drop a **pre-authorisation** file (0600) naming the operator, so the new
     node knows who provisioned it and trusts that identity on first start;
  4. install a boot service for the detected init system (systemd, OpenRC,
     runit or launchd) and start it.

The trust hand-off
------------------
The point of provisioning is that the new node ends up trusting the operator who
created it — without a human clicking "accept" on a machine that has no screen.
The pre-authorisation file carries the operator's **node id and public key**
(delivered over the authenticated SSH channel, which is the root of trust here),
the **release publishers** the machine should accept, and a **single-use
token**. The publishers ride along for the same reason as everything else here:
there is nobody on that machine to paste a key into a console later, so a box
told nothing accepts no code from the mesh, for ever. On first start the new node enrols the operator with
the granted capabilities, proves possession of the token so the operator can bind
this brand-new mesh identity to the provisioning run it just performed, and then
deletes the file. The token is not a long-term secret: it exists to answer "is
the node that just appeared the one I provisioned?", once.

Nothing here ever holds the SSH credential: it belongs to
:mod:`src.apps.fleet_ssh`, lives in a pty for the length of the run, and is
wiped by the caller.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import tarfile
import time
from collections import deque

from ..proto2 import codes
from . import fleet_ssh
from .fleet_ssh import SshCredentials, SshError

# The tree we ship. Everything a node needs to run, and nothing else — no state
# directory, no keys, no venv, no git history.
# `install.sh` is not optional here: the bootstrap hands the whole install over
# to it rather than reimplementing one, so a payload without it installs nothing.
PAYLOAD_INCLUDE = ("src", "scripts", "start.sh", "install.sh",
                   "requirements.txt", "pyproject.toml", "LICENSE")
PAYLOAD_EXCLUDE_DIRS = {"__pycache__", ".git", ".venv", "data", "tests"}
MAX_PAYLOAD = 16 * 1024 * 1024        # refuse to push an implausible tree
# What a failed run keeps of the target's own output. Enough to see the error a
# package manager or a compiler printed, bounded because it comes from a machine
# we do not control.
_TAIL_LINES = 60
_TAIL_LINE_CHARS = 500
_MARKER_RE = re.compile(r"::(?:step|error|elevate)::")
_MAX_STEPS = 200                      # the script has a dozen; the target writes them
_PENDING_CHARS = 4096                 # a line the target has not finished writing
TOKEN_LEN = 32
PROVISION_TIMEOUT = 1800.0            # dependency builds are slow on small boxes
# Publisher keys the pre-authorisation may carry. A machine with no operator in
# front of it cannot be told later whose code it accepts, so it is told now —
# bounded, because this document is written once and read by a machine.
MAX_PREAUTH_PUBLISHERS = 8
MAX_PUBLISHER_KEY_HEX = 8192 * 2
MAX_PUBLISHER_NAME = 64

PREAUTH_FILENAME = "fleet_preauth.json"
INSTALL_SCRIPT = "deploy.sh"          # phase two, in the staging directory
PREAUTH_VERSION = 2                   # 1 carried addresses and a code of protocol 1
MAX_PREAUTH = 64 * 1024
# The machine uses its invitation only after installing its dependencies, which on
# a small box can take hours. It is single use and travels over an authenticated
# SSH channel, so a long window is the right trade.
INVITE_SECONDS = 3 * 3600


class ProvisionError(Exception):
    """An installation that cannot start. ``code`` names one a page can act on."""

    def __init__(self, message: str = "", code: str = "") -> None:
        super().__init__(message)
        self.code = code


class OldPreauth(ProvisionError):
    """A pre-authorisation of a format this version no longer honours."""


# ---------------------------------------------------------------------------
# Payload
# ---------------------------------------------------------------------------

def build_payload(root: str) -> bytes:
    """Gzipped tar of the NMesh tree at ``root``. Deterministic enough to hash
    and compare, bounded in size."""
    buffer = io.BytesIO()
    added = []
    # gzip stamps the current time into its header, so the same tree would hash
    # differently from one second to the next — and the bootstrap embeds that
    # hash. Pin mtime=0 so "same tree, same bytes" actually holds and an
    # operator can state exactly what they deployed.
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for entry in PAYLOAD_INCLUDE:
                path = os.path.join(root, entry)
                if not os.path.exists(path):
                    continue
                archive.add(path, arcname=entry, filter=_payload_filter)
                added.append(entry)
    # An empty tree still gzips to a valid (tiny) archive, which would push a
    # working bootstrap that installs nothing. Require the parts a node needs.
    if not {"src", "start.sh", "install.sh"} <= set(added):
        raise ProvisionError(f"no NMesh tree at {root}")
    data = buffer.getvalue()
    if len(data) > MAX_PAYLOAD:
        raise ProvisionError("payload too large")
    return data


def _payload_filter(info: tarfile.TarInfo):
    parts = set(info.name.split("/"))
    if parts & PAYLOAD_EXCLUDE_DIRS or info.name.endswith((".pyc", ".pyo")):
        return None
    # Normalise ownership/time so the same tree yields the same payload.
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    info.mtime = 0
    return info


def make_preauth(operator_id: bytes, operator_pub: bytes, *,
                 capabilities: list[str], invitation: str = "", label: str = "",
                 publishers: list[dict] | None = None) -> tuple[dict, bytes]:
    """Build the pre-authorisation document and its single-use token.

    Returns ``(document, token)``. The **operator keeps** ``sha256(token)``; the
    token itself only ever exists in the payload and on the new node, where it is
    consumed once and deleted.

    ``invitation`` is a long invitation (``Docs/Design/protocol-v2.md`` §8.3), the
    whole of what the machine needs to join; empty when none could be made.

    ``publishers`` are the release publishers this machine should accept, each
    ``{"key", "name", "auto"}``. They ride the same SSH channel as the operator's
    own key and are therefore trusted on the same grounds — and they have to
    ride *something*: a headless box has nobody to paste a publisher key into a
    console, so without this it would install nothing from the mesh, for ever."""
    token = secrets.token_bytes(TOKEN_LEN)
    document = {
        "v": PREAUTH_VERSION,
        "operator_id": operator_id.hex(),
        "operator_pub": operator_pub.hex(),
        "capabilities": sorted({str(c)[:32] for c in capabilities})[:16],
        "invitation": long_invitation(invitation),
        "label": str(label)[:128],
        "publishers": clean_publishers(publishers),
        "token": token.hex(),
        "issued_at": int(time.time()),
    }
    return document, token


def long_invitation(text) -> str:
    """``text`` when it is a whole long invitation, and nothing else than that."""
    if not isinstance(text, str) or len(text) > MAX_PREAUTH:
        return ""
    return text if isinstance(codes.classify(text), codes.LongInvite) else ""


def clean_publishers(publishers) -> list[dict]:
    """Normalise a publisher list from anywhere — a UI, a mesh request, a file.

    A key that is not hex, or is implausibly large, is dropped rather than
    carried: the node reading this document has no operator to ask, so anything
    it cannot make sense of must simply not be there. Duplicates collapse on the
    key, so one publisher cannot fill the list on its own."""
    if not isinstance(publishers, (list, tuple)):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for entry in publishers:
        if len(out) >= MAX_PREAUTH_PUBLISHERS:
            break
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        if not isinstance(key, str) or not 0 < len(key) <= MAX_PUBLISHER_KEY_HEX:
            continue
        try:
            bytes.fromhex(key)
        except ValueError:
            continue
        key = key.lower()
        if key in seen:
            continue
        seen.add(key)
        name = entry.get("name")
        out.append({"key": key,
                    "name": (name if isinstance(name, str) else "")[:MAX_PUBLISHER_NAME],
                    "auto": entry.get("auto") is True})
    return out


def token_digest(token: bytes) -> str:
    return hashlib.sha256(b"nmesh-fleet-preauth-v1" + token).hexdigest()


def read_preauth(path: str) -> dict | None:
    """Load a pre-authorisation file on the *new* node. Hostile-input safe: any
    problem yields None and the node simply starts unmanaged. Only one is worth
    telling an operator, and raises :class:`OldPreauth`."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_PREAUTH + 1)
        document = json.loads(data) if len(data) <= MAX_PREAUTH else None
    except (OSError, ValueError, RecursionError):
        return None
    return parse_preauth(document)


def parse_preauth(document) -> dict | None:
    """Validate a pre-authorisation document. Returns the decoded fields, or
    None if anything about it is off — the node then simply starts unmanaged
    rather than trusting a half-understood grant. Raises :class:`OldPreauth` for
    one written by a version whose invitations nobody honours any more."""
    if not isinstance(document, dict) or type(document.get("v")) is not int:
        return None
    if document["v"] == 1:
        raise OldPreauth("this machine was installed by an older version of "
                         "NMesh, whose invitation no longer works — install it "
                         "again from an up-to-date node, or invite it by hand")
    if document["v"] != PREAUTH_VERSION:
        return None
    try:
        operator_id = bytes.fromhex(str(document.get("operator_id", "")))
        operator_pub = bytes.fromhex(str(document.get("operator_pub", "")))
        token = bytes.fromhex(str(document.get("token", "")))
    except ValueError:
        return None
    if len(operator_id) != 20 or not operator_pub or len(token) != TOKEN_LEN:
        return None
    # The operator's id must derive from the key shipped with it, exactly as
    # everywhere else in the tree — a mismatch means a tampered file.
    if hashlib.sha256(operator_pub).digest()[:20] != operator_id:
        return None
    capabilities = document.get("capabilities")
    return {
        "operator_id": operator_id,
        "operator_pub": operator_pub,
        "token": token,
        "capabilities": [c for c in capabilities if isinstance(c, str)][:16]
                        if isinstance(capabilities, list) else [],
        "invitation": long_invitation(document.get("invitation")),
        "label": str(document.get("label") or "")[:128],
        "publishers": clean_publishers(document.get("publishers")),
        # When the invitation in it was made; 0 when the file does not say.
        "issued_at": _stamp(document.get("issued_at")),
    }


def _stamp(value) -> int:
    """A unix time from a file, or 0 for anything that is not one."""
    return (value if isinstance(value, int) and not isinstance(value, bool)
            and 0 < value < 2 ** 40 else 0)


# ---------------------------------------------------------------------------
# The bootstrap script
# ---------------------------------------------------------------------------

def _sh_quote(value: str) -> str:
    """POSIX single-quote escaping. Every interpolated value goes through this;
    none of them come from the network, and this keeps it that way even if one
    day one does."""
    return "'" + str(value).replace("'", "'\\''") + "'"


def build_bootstrap(payload: bytes, preauth: dict, *, stage: str,
                    install: str) -> str:
    """Phase one: the self-extracting delivery script, piped in on stdin.

    ``install`` is phase two (:func:`build_install_phase`), delivered as a file
    beside the tree: a script given on a command line is parsed by the login
    shell of the far machine first, whichever that is.

    Plain POSIX shell — the target may have no bash. Every step prints a
    ``::step::`` marker the caller turns into progress, and any failure exits
    non-zero at once (``set -eu``) rather than leaving a half-installed node."""
    encoded = base64.b64encode(payload).decode("ascii")
    digest = hashlib.sha256(payload).hexdigest()
    preauth_encoded = base64.b64encode(
        json.dumps(preauth, separators=(",", ":")).encode("utf-8")).decode("ascii")
    return _BOOTSTRAP.format(
        payload_b64=_wrap(encoded),
        preauth_b64=preauth_encoded,
        install_b64=_wrap(base64.b64encode(install.encode("utf-8")).decode("ascii")),
        install_name=INSTALL_SCRIPT,
        sha256=digest,
        stage=_sh_quote(stage),
        preauth_name=_sh_quote(PREAUTH_FILENAME),
    )


# What a deploy may choose about the install, and the only shapes it may be.
# Each one reaches `install.sh`'s command line on the far machine, so none of it
# is a string somebody sent: a path is checked against a charset and a bound, a
# switch is a switch, and the node arguments come from a list written here.
_PATH_RE = re.compile(r"\A/[A-Za-z0-9._/-]{1,255}\Z")
_SERVICE_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")
# Node flags a deploy may turn on. An allowlist rather than a free field: the
# other end of this is an argument vector on somebody else's machine.
NODE_FLAGS = ("--fleet",)


def clean_install_options(raw) -> dict:
    """Install options from an operator, brought inside what may be installed.

    Absent is not the same as false for the two grants: `allow_update` defaults
    to on because a machine nobody will log into again has to be able to take a
    security update. `docker` is three-valued — absent leaves it to
    ``install.sh``, whose default is to grant it on a root install of a machine
    that has docker, and an explicit no is passed on as ``--no-docker`` so the
    refusal is the machine's to remember. An account that can reach the docker
    socket is root on that machine, which is why a no has to be sayable."""
    raw = raw if isinstance(raw, dict) else {}
    flags = []
    for flag in raw.get("node_flags") or []:
        if flag in NODE_FLAGS and flag not in flags:
            flags.append(flag)
    def path(name):
        value = raw.get(name)
        return value if isinstance(value, str) and _PATH_RE.match(value) else ""
    service = raw.get("service")
    return {
        "docker": raw["docker"] if isinstance(raw.get("docker"), bool) else None,
        "allow_update": raw.get("allow_update", True) is not False,
        "install_dir": path("install_dir"),
        "data_dir": path("data_dir"),
        "service": service if isinstance(service, str) and _SERVICE_RE.match(service)
                   else "",
        "node_flags": flags,
    }


def build_install_phase(*, stage: str, install_dir: str | None = None,
                        data_dir: str | None = None,
                        service_name: str = "nmesh",
                        setup_only: bool = False,
                        mode: str = "system",
                        sudo_user: str | None = None,
                        can_sudo: bool = True,
                        options: dict | None = None) -> str:
    """Phase two: escalate **once** and install, run under a remote terminal.

    ``mode`` is ``"system"`` (a dedicated service account under ``/opt``, what a
    machine meant to host a node should get) or ``"user"`` (the login account's
    own home, where root is not available or not wanted). This script installs
    nothing itself: it calls the delivered tree's ``install.sh``, so a remote
    deploy and a local one are the same install."""
    if mode not in ("system", "user"):
        raise ProvisionError("install mode must be 'system' or 'user'")
    chosen = clean_install_options(options)
    return _INSTALL_PHASE.format(
        ask_mark=fleet_ssh.ELEVATE_ASK,
        done_mark=fleet_ssh.ELEVATE_DONE,
        install_name=INSTALL_SCRIPT,
        stage=_sh_quote(stage),
        install_dir=_sh_quote(chosen["install_dir"] or install_dir or ""),
        data_dir=_sh_quote(chosen["data_dir"] or data_dir or ""),
        service=_sh_quote(chosen["service"] or service_name),
        preauth_name=_sh_quote(PREAUTH_FILENAME),
        setup_only="1" if setup_only else "0",
        mode=_sh_quote(mode),
        sudo_user=_sh_quote(sudo_user or ""),
        can_sudo="1" if can_sudo else "0",
        want_docker={True: "1", False: "0", None: "''"}[chosen["docker"]],
        allow_update="1" if chosen["allow_update"] else "0",
        node_flags=_sh_quote(" ".join(chosen["node_flags"])),
    )


def staging_name() -> str:
    """A fresh, unguessable staging directory *name*, under the login home.

    A name rather than a path because the scripts prefix it with ``$HOME``
    themselves — quoting it here would stop the shell expanding that.
    Unguessable so a hostile local user on the target cannot pre-create it and
    have us unpack into somewhere they control."""
    return f".nmesh-deploy-{secrets.token_hex(8)}"


def _wrap(text: str, width: int = 76) -> str:
    return "\n".join(text[i:i + width] for i in range(0, len(text), width))


_BOOTSTRAP = r"""#!/bin/sh
# Phase one: deliver and verify. Runs as the login user, needs no privilege, and
# leaves everything in one staging directory the second phase consumes. It is
# piped in on stdin, so nothing here may ever want a terminal.
set -eu

say() {{ echo "::step::$1"; }}
die() {{ echo "::error::$1" >&2; exit 1; }}

STAGE="$HOME"/{stage}
PREAUTH_NAME={preauth_name}
WANT_SHA={sha256}

for tool in base64 tar gzip sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || {{
        [ "$tool" = "sha256sum" ] && command -v shasum >/dev/null 2>&1 && continue
        die "missing required tool: $tool"
    }}
done

rm -rf "$STAGE"
mkdir -p "$STAGE" || die "cannot create $STAGE"
chmod 700 "$STAGE"

say "receiving payload"
base64 -d > "$STAGE/payload.tgz" <<'NMESH_PAYLOAD_EOF'
{payload_b64}
NMESH_PAYLOAD_EOF

if command -v sha256sum >/dev/null 2>&1; then
    GOT=$(sha256sum "$STAGE/payload.tgz" | cut -d' ' -f1)
else
    GOT=$(shasum -a 256 "$STAGE/payload.tgz" | cut -d' ' -f1)
fi
[ "$GOT" = "$WANT_SHA" ] || {{ rm -rf "$STAGE"; die "payload integrity check failed"; }}
say "payload verified"

mkdir -p "$STAGE/tree"
tar -xzf "$STAGE/payload.tgz" -C "$STAGE/tree" || die "unpack failed"
rm -f "$STAGE/payload.tgz"
chmod +x "$STAGE/tree/start.sh" "$STAGE/tree/install.sh" 2>/dev/null || true
[ -x "$STAGE/tree/install.sh" ] \
    || die "payload has no install.sh — the node that sent this is too old"
say "unpacked"

OLD_UMASK=$(umask); umask 077
base64 -d > "$STAGE/$PREAUTH_NAME" <<'NMESH_PREAUTH_EOF'
{preauth_b64}
NMESH_PREAUTH_EOF
umask "$OLD_UMASK"
chmod 600 "$STAGE/$PREAUTH_NAME"
say "pre-authorisation written"

base64 -d > "$STAGE/{install_name}" <<'NMESH_INSTALL_EOF'
{install_b64}
NMESH_INSTALL_EOF
[ -s "$STAGE/{install_name}" ] || die "the install script did not arrive"
say "staged"
"""


# Phase two runs under a *remote* terminal so `sudo` and `su` can ask for their
# password there — the same local pty that answers OpenSSH answers them. That is
# the whole reason this is two invocations instead of one: embedding the
# escalation password in the script would put a secret somewhere it has never
# been, and this project's rule is that it lives in a terminal or nowhere.
#
# It escalates by running **itself** again, once, as root: `su` asks for its
# password every time it is called, and the answer is given once.
_INSTALL_PHASE = r"""#!/bin/sh
set -eu
say() {{ echo "::step::$1"; }}
die() {{ echo "::error::$1" >&2; exit 1; }}

# INSTALL_DIR, never PREFIX: Termux exports PREFIX (its own prefix), assigning
# to it keeps it exported, and install.sh and start.sh below would then be told
# an Android target is a Debian box.
INSTALL_DIR={install_dir}
DATA={data_dir}
SERVICE={service}
PREAUTH_NAME={preauth_name}
SETUP_ONLY={setup_only}
MODE={mode}
SUDO_USER_NAME={sudo_user}
CAN_SUDO={can_sudo}
WANT_DOCKER={want_docker}
ALLOW_UPDATE={allow_update}
NODE_FLAGS={node_flags}

# Started as root by the first run of this same file, it is told where the files
# are: root's home is not the login account's.
if [ "${{1:-}}" = "elevated" ]; then
    STAGE="$2"
    [ "$(id -u)" = "0" ] || die "that account did not become root"
    echo "{done_mark}"
else
    STAGE="$HOME"/{stage}
fi
[ -d "$STAGE/tree" ] || die "staging directory is gone"
cleanup() {{ cd /; rm -rf "$STAGE" 2>/dev/null || true; }}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# ---- the install itself -----------------------------------------------------
# Everything that needs the privilege, in one place, run once.
install_node() {{
    say "install dir $INSTALL_DIR (state in $DATA)"
    # The pre-authorisation goes in before install.sh runs, so its lock-down
    # hands it to the node's own account with the rest of the state directory.
    {{ mkdir -p "$DATA" && chmod 700 "$DATA" \
        && cp "$STAGE/$PREAUTH_NAME" "$DATA/$PREAUTH_NAME" \
        && chmod 600 "$DATA/$PREAUTH_NAME"; }} \
        || die "cannot write the pre-authorisation into $DATA"
    # Dependencies, the dedicated service account, file modes, the boot service,
    # the liboqs cache: all install.sh's job. Nothing here reimplements any of it
    # — a second, weaker installer is exactly how a remote deploy ends up less
    # solid than a local one.
    set -- --prefix "$INSTALL_DIR" --data "$DATA" --service "$SERVICE"
    if [ "$MODE" = "user" ]; then set -- "$@" --run-as "$(id -un)"; fi
    if [ "$SETUP_ONLY" = "1" ]; then set -- "$@" --no-start; fi
    # The options the operator chose. Each one is a switch install.sh already
    # has: the paths were charset-checked and the flags came from a list.
    if [ "$WANT_DOCKER" = "1" ]; then set -- "$@" --docker; fi
    if [ "$WANT_DOCKER" = "0" ]; then set -- "$@" --no-docker; fi
    if [ "$ALLOW_UPDATE" = "0" ]; then set -- "$@" --no-allow-update; fi
    for flag in $NODE_FLAGS; do set -- "$@" "$flag"; done
    say "running install.sh (dependencies can take a while)"
    # Streamed, not swallowed: "dependency setup failed" with nothing behind it
    # is a dead end for whoever has to fix it.
    cd "$STAGE/tree"
    ./install.sh "$@" 2>&1 || die "install.sh failed — see the output above"
    say "done"
}}

# ---- where does it go? ------------------------------------------------------
if [ -z "$INSTALL_DIR" ]; then
    if [ "$MODE" = "system" ]; then INSTALL_DIR=/opt/nmesh; else INSTALL_DIR="$HOME/.nmesh"; fi
fi
if [ -z "$DATA" ]; then
    if [ "$MODE" = "system" ]; then DATA=/var/lib/nmesh; else DATA="$INSTALL_DIR/data"; fi
fi

if [ "$MODE" = "user" ] || [ "$(id -u)" = "0" ]; then
    # install.sh may call sudo itself for the system's packages: with this
    # prompt whatever language the machine speaks.
    SUDO_PROMPT='[sudo] password for %p: '; export SUDO_PROMPT
    install_node
    exit 0
fi

# ---- how do we reach root? --------------------------------------------------
# Escalation is never guessed: the operator said whether this login can sudo and
# named another account if it cannot. Probing would mean failed sudo attempts in
# the target's own auth log.
quote() {{ printf "'"; printf '%s' "$1" | sed "s/'/'\\\\''/g"; printf "'"; }}
SCRIPT="$(quote "$STAGE/{install_name}")"
ROOT="/bin/sh $SCRIPT elevated $(quote "$STAGE")"
# The one line that is run with somebody else's rights. It is inline because the
# named account cannot read this file: it is in the login account's home, and
# only root, or its owner, can open it.
by_sudo() {{
    cat <<NMESH_BY_SUDO
command -v sudo >/dev/null 2>&1 || {{ echo '::error::no sudo on this machine'; exit 1; }}
if sudo -n true >/dev/null 2>&1; then exec sudo -n $ROOT; fi
echo '{ask_mark}'
LC_ALL=C exec sudo ${{1:-}} -p 'nmesh administrator password: ' $ROOT
NMESH_BY_SUDO
}}
if [ -n "$SUDO_USER_NAME" ]; then
    command -v su >/dev/null 2>&1 || die "no su on this machine"
    # That account is root, or one that can become root with its own password.
    # `-S`: what Linux's `su -c` starts has no controlling terminal, where sudo
    # looks for one, but its standard input is still the same terminal.
    BY_SU="if [ \"\$(id -u)\" = 0 ]; then exec $ROOT; fi
$(by_sudo -S)"
    echo "{ask_mark}"
    LC_ALL=C su - "$SUDO_USER_NAME" -c "exec /bin/sh -c $(quote "$BY_SU")" \
        || die "the install as $SUDO_USER_NAME did not finish"
elif [ "$CAN_SUDO" = "1" ]; then
    /bin/sh -c "$(by_sudo)" || die "the install through sudo did not finish"
else
    die "a system install needs root: tick 'can sudo', name a sudo account, or install under the login user"
fi
"""


# ---------------------------------------------------------------------------
# Driving one machine through it
# ---------------------------------------------------------------------------

async def provision_host(host: str, creds: SshCredentials, *,
                         payload: bytes, preauth: dict, port: int = 22,
                         known_hosts_lines: list[str] | None = None,
                         install_dir: str | None = None,
                         data_dir: str | None = None,
                         setup_only: bool = False,
                         mode: str = "system",
                         run_as: str | None = None,
                         options: dict | None = None,
                         timeout: float = PROVISION_TIMEOUT,
                         on_progress=None) -> dict:
    """Install NMesh on one machine and report what happened.

    Returns ``{"host", "ok", "steps", "status", "error", "code", "keys"}``.
    ``error`` is a sentence, ``code`` the same reason for a page to act on
    (``""`` when it worked). Never raises for a remote failure — a machine that
    refuses to be provisioned is a result, not an exception, so a batch run
    keeps going.

    With no ``known_hosts_lines`` nothing is sent: ``code`` is
    ``host_key_unconfirmed`` and ``keys`` lists what the machine presents, each
    ``{"type", "line", "fingerprint"}``. The run goes ahead once it is asked for
    again with the lines whose fingerprint a person confirmed."""
    stage = staging_name()
    install = build_install_phase(
        stage=stage, install_dir=install_dir, data_dir=data_dir,
        setup_only=setup_only, mode=mode, options=options,
        sudo_user=creds.sudo_user, can_sudo=creds.can_sudo)
    delivery = build_bootstrap(payload, preauth, stage=stage, install=install)
    steps: list[str] = []
    # The last lines the remote actually printed. Markers alone say *that*
    # something failed; this says what — "dependency setup failed" with no
    # output behind it leaves whoever has to fix it with nowhere to start.
    tail: deque = deque(maxlen=_TAIL_LINES)

    seen = {"asked": False, "root": False}
    pending = ""

    def on_line(line: str) -> None:
        # Not always at the start: what runs in between may leave its last line
        # unfinished, a prompt or a progress bar.
        found = _MARKER_RE.search(line)
        if found and line[:found.start()].strip():
            tail.append(line[:found.start()].strip()[:_TAIL_LINE_CHARS])
        marker = line[found.start():].strip() if found else line.strip()
        if marker == fleet_ssh.ELEVATE_ASK:
            seen["asked"] = True
        elif marker == fleet_ssh.ELEVATE_DONE:
            seen["root"] = True
        elif marker.startswith(("::step::", "::error::")):
            step = (marker[8:] if marker.startswith("::step::")
                    else "error: " + marker[9:])[:_TAIL_LINE_CHARS]
            if len(steps) >= _MAX_STEPS and step not in ("staged", "done"):
                return
            steps.append(step)
            if on_progress is not None:
                try:
                    on_progress(host, steps[-1])
                except Exception:
                    pass
        elif marker:
            tail.append(marker[:_TAIL_LINE_CHARS])

    def on_output(text: str) -> None:
        # A read ends anywhere, also in the middle of a marker.
        nonlocal pending
        *lines, pending = (pending + text).split("\n")
        pending = pending[-_PENDING_CHARS:]
        for line in lines:
            on_line(line)

    def failed(status, what: str) -> dict:
        on_output("\n")                         # a last line nobody ended
        result["status"] = status
        # Only on failure: a successful run's output is noise, and it is the
        # target machine's output — bounded before it is kept, like anything
        # else that arrives from outside this process.
        result["output"] = list(tail)
        said = next((s for s in steps if s.startswith("error: ")), None)
        result["error"] = said or f"{what} exited with status {status}"
        result["code"] = "install_failed"
        if status == fleet_ssh.TIMED_OUT:
            result["error"], result["code"] = "it did not finish in time", "timed_out"
        elif status == fleet_ssh.SSH_FAILED:
            result["code"] = "ssh_failed"
        elif seen["asked"] and not seen["root"]:
            result["code"] = "elevation_refused"
            if said is None or said.endswith("did not finish"):
                result["error"] = ("could not become root there: the administrator "
                                   "account's name or password is wrong, or it has "
                                   "no right to")
        return result

    result = {"host": host, "ok": False, "steps": steps, "status": None,
              "error": None, "code": "", "keys": [],
              "pinned": bool(known_hosts_lines), "output": []}
    # Two invocations, deliberately. The payload is piped into the first, which
    # needs no privilege and must not want a terminal; the second asks for one so
    # `sudo`/`su` can prompt there and the local pty can answer — the escalation
    # secret never enters a script, which is the same rule the SSH password
    # follows.
    try:
        status, _output = await fleet_ssh.run(
            host, creds, ["/bin/sh", "-s"], port=port,
            known_hosts_lines=known_hosts_lines,
            stdin_data=delivery.encode("utf-8"), timeout=timeout,
            on_output=on_output)
        if status != 0 or "staged" not in steps:
            return failed(status, "delivery")
        status, _output = await fleet_ssh.run(
            host, creds, ["/bin/sh", "-c",
                          f'exec /bin/sh "$HOME"/{stage}/{INSTALL_SCRIPT}'],
            port=port, known_hosts_lines=known_hosts_lines,
            request_tty=True, answer_sudo=mode == "user",
            timeout=timeout, on_output=on_output)
    except SshError as exc:
        result["error"], result["code"] = str(exc), exc.code
        result["output"] = list(tail)
        if exc.code in ("host_key_unconfirmed", "host_key_changed"):
            try:
                result["keys"] = await fleet_ssh.host_key_fingerprints(host, port)
            except Exception:
                pass                      # nothing to show; the refusal stands
        return result
    except Exception as exc:                      # never let one host kill a batch
        result["error"] = f"{type(exc).__name__}: {exc}"[:256]
        result["code"] = "install_failed"
        return result
    if status != 0 or "done" not in steps:
        return failed(status, "bootstrap")
    result["status"], result["ok"] = status, True
    return result

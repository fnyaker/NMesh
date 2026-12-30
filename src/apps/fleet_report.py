"""
What a managed node says about itself, made safe to keep and to draw.

A machine we manage is an adversary that happens to hold a grant. Its answers
are kept, saved, and drawn on the page that also holds the button to revoke it:
one status with a word where a number belongs stopped that whole page drawing,
and a word that reached the page unescaped could be markup. So every field a
console reads is brought to the type it is declared with here, on the way in —
and again for what an earlier version already saved.

Nothing here refuses a report. A field that is not what it says is empty, and
the rest of the machine's answer is still worth showing.
"""
from __future__ import annotations

import ipaddress
import re

MAX_TEXT = 256
MAX_NUMBER = 1 << 53              # past this a browser no longer counts exactly
MAX_DISKS = 16                    # `fleet_host` reports no more
MAX_ROWS = 512                    # rows of anything one answer may list
MAX_HOSTS = 256                   # machines one scan may offer
MAX_KEYS = 8                      # host keys on one scanned machine
MAX_RESULTS = 64                  # machines one installation may answer for
MAX_OUTPUT = 60                   # lines of what one of them printed

_CODE_RE = re.compile(r"\A[a-z][a-z0-9_]{0,47}\Z")
# Words this node says about its own waiting: a machine does not get to claim
# that it never answered.
_OURS = frozenset({"no_answer"})


def clean_code(raw) -> str:
    """The word a machine gives a refusal, for a page to act on, or ``""``.

    An older one gives none, and a page then has the sentence and nothing else."""
    return raw if isinstance(raw, str) and _CODE_RE.match(raw) \
        and raw not in _OURS else ""


def number(raw) -> int | float | None:
    """A finite number a browser can hold, or ``None``. A ``bool`` is an ``int``
    in Python and a different claim everywhere else."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    # NaN compares false with everything, so this turns it away as well.
    return raw if abs(raw) <= MAX_NUMBER else None


def _count(raw):
    return number(raw) or 0


def _text(raw) -> str:
    return raw[:MAX_TEXT] if isinstance(raw, str) else ""


def _word(raw) -> str | None:
    return _text(raw) or None


def _flag(raw) -> bool:
    return raw is True


def _texts(raw) -> list[str]:
    return [_text(entry) for entry in raw[:MAX_ROWS] if isinstance(entry, str)] \
        if isinstance(raw, list) else []


def _rows(shape: dict):
    def clean(raw) -> list[dict]:
        return [_fit(entry, shape) for entry in raw[:MAX_ROWS]
                if isinstance(entry, dict)] if isinstance(raw, list) else []
    return clean


def _table(clean_value):
    def clean(raw) -> dict:
        return {key[:MAX_TEXT]: clean_value(value)
                for key, value in list(raw.items())[:MAX_ROWS]
                if isinstance(key, str)} if isinstance(raw, dict) else {}
    return clean


def _record(shape: dict, *, optional: bool = False):
    def clean(raw):
        if optional and not isinstance(raw, dict):
            return None
        return _fit(raw if isinstance(raw, dict) else {}, shape)
    return clean


def _fit(raw: dict, shape: dict) -> dict:
    """Every field of ``shape``, each of its type. What ``shape`` does not name
    is carried along untouched: a newer node may say more than we draw."""
    fitted = {key: value for key, value in raw.items() if isinstance(key, str)}
    for key, clean in shape.items():
        fitted[key] = clean(raw.get(key))
    return fitted


# ---------------------------------------------------------------------------
# Status — kept in the ledger, so nothing it does not name is kept at all
# ---------------------------------------------------------------------------

def clean_status(raw) -> dict | None:
    """The shape of ``fleet_host.collect_status``, or ``None`` for something
    that is not a status. ``None`` in a field means that machine did not say."""
    if not isinstance(raw, dict):
        return None
    memory = raw.get("memory") if isinstance(raw.get("memory"), dict) else {}
    load = raw.get("load") if isinstance(raw.get("load"), list) else []
    load = [number(value) for value in load[:3]]
    disks = []
    for entry in (raw.get("disks") if isinstance(raw.get("disks"), list) else []):
        if len(disks) >= MAX_DISKS:
            break
        if not isinstance(entry, dict) or not _text(entry.get("mount")):
            continue
        sizes = {key: number(entry.get(key)) for key in ("total", "free", "used")}
        if sizes["total"] is None or sizes["free"] is None:
            continue
        disks.append({"mount": _text(entry["mount"]), **sizes})
    status = {
        "at": number(raw.get("at")),
        "hostname": _word(raw.get("hostname")),
        "uptime": number(raw.get("uptime")),
        "boot_time": number(raw.get("boot_time")),
        "cpu_count": number(raw.get("cpu_count")),
        "load": load if load and None not in load else None,
        "memory": {key: number(memory.get(key))
                   for key in ("total", "available", "used")},
        "disks": disks,
    }
    host = raw.get("host")
    if isinstance(host, dict):
        status["host"] = {key: _word(host.get(key)) for key in
                          ("system", "distro", "kernel", "arch",
                           "package_manager", "init_system")}
        status["host"].update({key: host[key] if isinstance(host.get(key), bool)
                               else None
                               for key in ("can_update", "update_granted")})
    return status


# ---------------------------------------------------------------------------
# A LAN scan — kept in the page's snapshot, under the same rule
# ---------------------------------------------------------------------------

def is_literal_address(value) -> bool:
    """True for an IPv4 or IPv6 address written out, nothing else."""
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def clean_keys(raw) -> list[dict]:
    """The host keys an operator is asked to compare before trusting them."""
    return [{"type": _text(key.get("type")),
             "line": key["line"][:1024] if isinstance(key.get("line"), str) else "",
             "fingerprint": _text(key.get("fingerprint"))}
            for key in (raw[:MAX_KEYS] if isinstance(raw, list) else [])
            if isinstance(key, dict)]


def clean_scan_hosts(raw) -> list[dict]:
    """A scan reply, validated before an operator can pick from it.

    The `ip` is the field that decides where a credential goes, so it has to be
    a literal address here as well as in `fleet._clean_targets` — checking only
    at the second gate would mean the console had already offered the operator a
    row naming somewhere else. The banner is the scanned machine's to choose and
    is shown beside the address, never instead of it (`Docs/Apps/fleet-internals`)."""
    out = []
    for entry in (raw[:MAX_HOSTS] if isinstance(raw, list) else []):
        if not isinstance(entry, dict) or not is_literal_address(entry.get("ip")):
            continue
        port = number(entry.get("port"))
        out.append({
            "ip": entry["ip"],
            "port": port if isinstance(port, int) and 0 < port < 65536 else 22,
            "banner": _text(entry.get("banner")),
            "keys": clean_keys(entry.get("keys")),
        })
    return out


def clean_results(raw) -> list[dict]:
    """What became of each machine an installation was asked for."""
    out = []
    for entry in (raw[:MAX_RESULTS] if isinstance(raw, list) else []):
        if not isinstance(entry, dict):
            continue
        output = entry.get("output")
        out.append({
            **{key: _text(entry.get(key)) for key in
               ("host", "label", "status", "error", "token_digest")},
            "ok": _flag(entry.get("ok")),
            "code": clean_code(entry.get("code")),
            # Why it was left alone: no invitation could be made for it.
            "why": clean_code(entry.get("why")),
            "keys": clean_keys(entry.get("keys")),
            "steps": _texts(entry.get("steps"))[:MAX_OUTPUT],
            "output": _texts(output[-MAX_OUTPUT:]
                             if isinstance(output, list) else None),
            # Absent from an older node, and then it does not count against it.
            **({"joins": _flag(entry["joins"])} if "joins" in entry else {}),
        })
    return out


def clean_networks(raw) -> list[dict]:
    return [{"cidr": _text(entry.get("cidr")), "scan": _text(entry.get("scan")),
             "ip": _text(entry.get("ip")),
             "interface": _text(entry.get("interface")),
             "hosts": _count(entry.get("hosts")),
             "narrowed": _flag(entry.get("narrowed"))}
            for entry in (raw[:32] if isinstance(raw, list) else [])
            if isinstance(entry, dict)]


def clean_texts(raw, limit: int) -> list[str]:
    return _texts(raw)[:limit]


def count(raw) -> int:
    """How many of something that machine says there are."""
    return int(max(0, _count(raw)))


# ---------------------------------------------------------------------------
# Docker — handed once to the page that asked
# ---------------------------------------------------------------------------

_PORTAINER = {"connected": _flag, "pinned": _flag, "agent": _flag, "url": _text,
              "server": _record({"id": _text, "name": _text, "image": _text,
                                 "tag": _text, "edition": _text, "state": _text,
                                 "url": _text}, optional=True)}
_STEPS = _rows({"service": _text, "result": _text, "why": _text})

# operation -> what a row of its `items` holds. Numbers are the ones to watch:
# a page writes them as they come, because a number has nothing to escape.
_ITEMS = {
    "containers": {"id": _text, "name": _text, "image": _text, "state": _text,
                   "status": _text, "created": _count, "ports": _texts,
                   "image_id": _text, "project": _text, "service": _text,
                   "own": _flag},
    "images": {"id": _text, "tags": _texts, "size": _count, "created": _count},
    "volumes": {"name": _text, "driver": _text, "mount": _text, "created": _text},
    "networks": {"id": _text, "name": _text, "driver": _text, "scope": _text,
                 "subnet": _text, "attached": _count},
    "stacks": {"name": _text, "workdir": _text, "files": _texts, "owner": _text,
               "method": _text, "why": _text, "running": _count, "total": _count,
               "portainer_id": _count, "portainer_api": _flag, "git": _flag,
               "files_ok": _flag, "nmesh": _flag, "own": _flag,
               "services": _rows({"service": _text, "container": _text,
                                  "name": _text, "state": _text, "status": _text,
                                  "image": _text, "image_id": _text})},
    "portainer": {"id": _count, "name": _text, "type": _count, "url": _text},
}
# operation -> what its `info` holds.
_INFO = {
    "overview": _record({"engine": _flag, "problem": _text, "version": _text,
                         "api": _text, "os": _text, "compose": _text,
                         "containers": _count, "running": _count,
                         "images": _count, "stacks": _count,
                         "portainer": _record(_PORTAINER)}),
    "stacks": _record({"compose": _text, "portainer_problem": _text,
                       "portainer": _record(_PORTAINER)}),
    "stats": _table(_record({"cpu": _count, "memory": _count, "limit": _count})),
    "check": _record({"containers": _table(_text),
                      "images": _table(_record({"state": _text, "why": _text}))}),
    "portainer": _record({"connected": _flag, "pinned": _flag, "url": _text}),
    "portainer_probe": _record({"url": _text, "fingerprint": _text,
                                "version": _text}),
}


def clean_docker(op: str, data: dict) -> dict:
    """One docker answer, every field a console reads of its declared type.

    Only fields that are *there* are typed at the top: whether an answer has
    `items` at all is part of what it says."""
    fitted = dict(data)
    if "items" in data:
        fitted["items"] = _rows(_ITEMS.get(op, {}))(data["items"])
    if "info" in data:
        info = data["info"] if isinstance(data["info"], dict) else {}
        info = _INFO[op](info) if op in _INFO else dict(info)
        if "steps" in info:
            info["steps"] = _STEPS(info["steps"])
        for key in ("updated", "failed"):
            if key in info:
                info[key] = _count(info[key])
        if "leftover" in info:
            info["leftover"] = _text(info["leftover"])
        fitted["info"] = info
    if "text" in data and not isinstance(data["text"], str):
        fitted["text"] = ""
    return fitted

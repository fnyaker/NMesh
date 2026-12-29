"""
The node's configuration file: everything the launcher takes as an option.

Why a file at all: a node installed as a service is started by a unit nobody
wants to edit, and its options are then invisible and unchangeable from the
console. The file is the single place those options live; the launcher reads it,
the console edits it.

Precedence is **command line > file > default**. An explicit flag always wins,
so an existing unit that passes arguments keeps behaving exactly as before.

The file is parsed defensively, like anything else that reaches this process
from outside it: bounded in size and in line count, unknown keys reported and
ignored rather than fatal, every value validated against its own rules, and a
malformed line never able to stop a node from starting. A configuration file
that cannot be understood is reported and skipped — a node that will not boot is
a worse outcome than one running on its defaults.

The console password is deliberately **not** a setting here: it would put a
credential in cleartext in a file whose whole purpose is to be edited and read.
It stays in the environment or is generated (see ``scripts/nmesh_node.py``).
"""
from __future__ import annotations

import contextlib
import errno
import os
import re
import threading
import time

FILENAME = "nmesh.conf"

# A configuration file is a handful of short lines. These bounds exist so a
# corrupted or hostile file costs a bounded amount of memory and time.
MAX_BYTES = 64 * 1024
MAX_LINES = 500
MAX_VALUE = 1024
MAX_LIST = 32
MAX_ENTRY_POINTS = 16       # `V2_INVITE_HOSTS`; `tests/test_config.py` holds the two

# `\Z`, not `$`: `$` also matches just before a trailing newline, which would
# let a value carry one into the file and split into a second line on re-read.
_HOST_RE = re.compile(r"\A[A-Za-z0-9._:\[\]-]{1,255}\Z")
_SCHEME_KEY = re.compile(r"\A[a-z0-9_]{1,32}\Z")
_ADDR_RE = re.compile(r"\A[A-Za-z0-9._:\[\]-]{1,255}:\d{1,5}\Z")
_URI_RE = re.compile(r"\A[a-z][a-z0-9]{0,15}://[!-~]{1,240}\Z")
_LAUNCH_EXAMPLE = "# launch = /path/to/app --flag"
_UNSET_RE = re.compile(r"\A# ([a-z0-9_]{1,64}) =\Z")
# Everything a value may not contain: the control characters, and the two
# Unicode separators. `str.splitlines` breaks a line on eight of them and an
# editor on others, so what one reader calls a value another calls two settings.
_CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_BRANCH_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")


class ConfigError(Exception):
    """A value that cannot be used, phrased for whoever typed it."""


def _as_bool(raw: str) -> bool:
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise ConfigError("expected true or false")


def _as_port(raw: str) -> int:
    try:
        port = int(raw.strip())
    except ValueError:
        raise ConfigError("expected a port number") from None
    if not 1 <= port <= 65535:
        raise ConfigError("port must be between 1 and 65535")
    return port


def _as_balance(raw: str) -> int:
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigError("expected a whole number between 0 and 100") from None
    if not 0 <= value <= 100:
        raise ConfigError("balance must be between 0 and 100")
    return value


def _as_percent(raw: str) -> int:
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigError("expected a whole number between 1 and 100") from None
    if not 1 <= value <= 100:
        raise ConfigError("must be between 1 and 100")
    return value


def _as_skew(raw: str) -> int:
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigError("expected a number of milliseconds") from None
    if not 1 <= value <= 10000:
        raise ConfigError("must be between 1 and 10000 milliseconds")
    return value


# The same hard limits `mlo.clamp_bounds` applies to anything a peer proposes.
# They are repeated as literals rather than imported because this module is
# loaded from its file by `scripts/nmesh_config.py` and must keep importing
# nothing of its own — `tests/test_config.py` holds the two in step.
def _as_keepalive_ms(raw: str) -> int:
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigError("expected a number of milliseconds") from None
    if not 50 <= value <= 600000:
        raise ConfigError("must be between 50 and 600000 milliseconds")
    return value


def _as_optional_port(raw: str):
    if not raw.strip():
        return None
    return _as_port(raw)


def _as_listen(raw: str) -> str:
    # "tcp://host:port" is how every other address in the project is written, so
    # it gets typed here too; the launcher accepts both and so do we.
    value = raw.strip()
    if value.startswith("tcp://"):
        value = value[len("tcp://"):]
    if not _ADDR_RE.match(value):
        raise ConfigError("expected host:port")
    if not 1 <= int(value.rsplit(":", 1)[1]) <= 65535:
        raise ConfigError("port must be between 1 and 65535")
    return value


def _as_veil_listen(raw: str) -> str:
    """Empty is "not listening on veil", which is the default — so a form that
    sends back what it was shown is not refused."""
    value = raw.strip()
    if not value:
        return None
    if value.startswith("veil://"):
        value = value[len("veil://"):]
    return _as_listen(value)


# A DNS name: labels of letters, digits and dashes. An IP address is checked as
# one before this is ever asked.
_NAME_RE = re.compile(r"\A(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z")
MAX_PUBLIC_ADDRESSES = 8


def _as_public_address(raw: str) -> str:
    """Where other nodes reach this one: ``host`` or ``host:port``, several
    separated by commas. Returned in one canonical spelling.

    Refused here rather than announced and found wrong by every node of the
    mesh: an address that is nobody's (loopback, unspecified, multicast,
    link-local) and a dotted number that is not an address."""
    import ipaddress
    out: list[str] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        host, port = item, ""
        if item.startswith("["):
            host, bracket, port = item[1:].partition("]")
            if not bracket or (port and not port.startswith(":")):
                raise ConfigError(f"'{item[:60]}': expected [address]:port")
            has_port, port = bool(port), port[1:]
        else:
            has_port = item.count(":") == 1
            if has_port:
                host, port = item.split(":")
        if has_port and not (port.isascii() and port.isdigit()
                             and 1 <= int(port) <= 65535):
            raise ConfigError("port must be between 1 and 65535")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if (item.startswith("[") or not _NAME_RE.match(host)
                    or host.rsplit(".", 1)[-1].isdigit()
                    or host.lower() == "localhost"):
                raise ConfigError(f"'{item[:60]}' is not an address or a host "
                                  "name") from None
            text = host.lower()
        else:
            if (address.is_loopback or address.is_unspecified
                    or address.is_multicast or address.is_link_local
                    or address == ipaddress.ip_address("255.255.255.255")
                    or getattr(address, "scope_id", None)):
                raise ConfigError(f"{host}: no other node can reach that")
            text = f"[{address}]" if has_port and address.version == 6 else str(address)
        text += f":{int(port)}" if has_port else ""
        if text not in out:
            out.append(text)
    if len(out) > MAX_PUBLIC_ADDRESSES:
        raise ConfigError(f"at most {MAX_PUBLIC_ADDRESSES} addresses")
    return ", ".join(out)


def _as_uris(raw: str) -> str:
    """Addresses, separated by spaces. Whether each one can be listened on is
    the transport's to say, when it is asked to."""
    uris = raw.split()
    if len(uris) > MAX_LIST:
        raise ConfigError(f"at most {MAX_LIST} addresses")
    if any("://" not in uri for uri in uris):
        raise ConfigError("expected addresses like tcp://host:port")
    return " ".join(dict.fromkeys(uris))


def _as_entry_points(raw: str) -> str:
    """Addresses to dial, separated by spaces or commas. A bare host:port is a
    TCP one, as everywhere an address is typed."""
    uris = [entry if "://" in entry else "tcp://" + _as_listen(entry)
            for entry in raw.replace(",", " ").split()]
    if any(not _URI_RE.match(uri) for uri in uris):
        raise ConfigError("expected addresses like tcp://host:port")
    value = " ".join(dict.fromkeys(uris))
    if value.count(" ") >= MAX_ENTRY_POINTS or len(value) > MAX_VALUE:
        raise ConfigError(f"at most {MAX_ENTRY_POINTS} addresses and "
                          f"{MAX_VALUE} characters")
    return value


def _as_host(raw: str) -> str:
    value = raw.strip()
    if not _HOST_RE.match(value):
        raise ConfigError("not a valid host name or address")
    return value


def _pseudo_module():
    """The rules for a pseudo, whichever way this module was loaded.

    ``scripts/nmesh_config.py`` loads this file on its own — importing the
    package would pull in the node and liboqs, whose banner would land on the
    stdout install.sh parses — and a relative import from a module with no
    package raises ImportError, not ConfigError. It was caught by the catch-all
    below, so *every* pseudo anyone set came back as "unusable value" and was
    dropped from the file install.sh had just been asked to write. Load the file
    next door when there is no package to import from."""
    global _PSEUDO
    if _PSEUDO is None:
        try:
            from . import pseudo as module
        except ImportError:
            import importlib.util
            import os
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "pseudo.py")
            spec = importlib.util.spec_from_file_location("nmesh_pseudo", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        _PSEUDO = module
    return _PSEUDO


_PSEUDO = None


def _as_pseudo(raw: str) -> str:
    """The node's display name. Validated here, in exactly the form the network
    validates it, so a name the mesh would reject never reaches a running node."""
    module = _pseudo_module()
    PseudoError, canonical = module.PseudoError, module.canonical
    value = raw.strip()
    if not value:
        return ""
    try:
        return canonical(value)
    except PseudoError as exc:
        raise ConfigError(str(exc)) from None


def _as_store_mb(raw: str) -> int:
    """Megabytes of DHT cache, bounded on both sides.

    Zero would switch the node off as a DHT participant, which is a different
    decision and not one to make by typo; the upper bound is a sanity check, not
    a policy."""
    value = int(str(raw).strip())
    if not 1 <= value <= 4096:
        raise ValueError("between 1 and 4096 megabytes")
    return value


def _as_score(raw: str) -> float:
    """An abuse threshold. Bounded on both sides: zero would hold every peer
    hostile the moment it did anything at all, and a number nobody can reach is
    the mechanism switched off by typo rather than by decision."""
    value = float(str(raw).strip())
    if not 0.5 <= value <= 10_000.0:
        raise ValueError("between 0.5 and 10000")
    return value


def _as_seconds(raw: str) -> float:
    """A half-life. One second means a complaint is gone before the next packet;
    a week means a peer never lives anything down."""
    value = float(str(raw).strip())
    if not 60.0 <= value <= 30 * 86400.0:
        raise ValueError("between 60 seconds and 30 days")
    return value


def _as_quorum(raw: str) -> int:
    """How many endorsed publishers must agree. 0 disables the route entirely.

    Bounded by `MAX_PUBLISHERS`: a quorum larger than the number of keys this
    node can even hold is the feature switched off by arithmetic rather than by
    decision, which is the worst way to switch anything off."""
    value = int(str(raw).strip())
    if not 0 <= value <= 32:
        raise ValueError("between 0 and 32 publishers")
    return value


def _as_check_minutes(raw: str) -> int:
    """How often the node looks for an update it may install. 0 turns the sweep
    off — the node still hears announcements, it just stops going to look.

    Bounded below at a minute, because a sweep is a Kademlia lookup per
    subscription and "every second" is a node that spends its link on asking."""
    value = int(str(raw).strip())
    if value != 0 and not 1 <= value <= 10080:
        raise ValueError("0, or between 1 minute and a week (10080 minutes)")
    return value


def _as_route_hold(raw: str) -> int:
    """Minutes a routed node keeps the relay it is reached through. 0 spreads
    its traffic over every relay that measures well instead."""
    value = int(str(raw).strip())
    if not 0 <= value <= 1440:
        raise ValueError("between 0 and 1440 minutes (a day)")
    return value


def _as_leaf_size(raw: str) -> int:
    """How many of the nearest nodes this one keeps a link with."""
    value = int(str(raw).strip())
    if not 2 <= value <= 32:
        raise ValueError("between 2 and 32 nodes")
    return value


def _as_finger_links(raw: str) -> int:
    """Links kept in each band of distance that has nodes in it."""
    value = int(str(raw).strip())
    if not 1 <= value <= 4:
        raise ValueError("between 1 and 4 links")
    return value


def _as_link_idle(raw: str) -> int:
    """Minutes a link nobody needs is kept. 0 keeps every link."""
    value = int(str(raw).strip())
    if not 0 <= value <= 1440:
        raise ValueError("between 0 and 1440 minutes (0 = never close one)")
    return value


# The languages the product ships, spelled out here because this module imports
# nothing of its own; `tests/test_i18n.py` holds the list to `src/i18n.py`.
LANGUAGES = ("en", "fr", "de", "ru", "zh", "pl", "sk")


def _as_language(raw: str) -> str:
    """A shipped language, or empty to follow the browser."""
    value = raw.strip().lower()
    if value and value not in LANGUAGES:
        raise ConfigError("not a shipped language (%s)" % ", ".join(LANGUAGES))
    return value


UPDATE_MODES = ("manual", "auto")


def _as_updates(raw: str) -> str:
    value = raw.strip().lower()
    if value not in UPDATE_MODES:
        raise ConfigError("expected one of: " + ", ".join(UPDATE_MODES))
    return value


def _as_branch(raw: str) -> str:
    """A branch to follow instead of the published releases. Empty = releases.

    Validated here because the name goes straight into a URL path: a value that
    could walk out of the repository's own namespace (``..``, a leading slash, a
    space) is refused rather than escaped — an update check that quietly asks a
    different address for its answer is the worst way to learn a name was
    wrong."""
    value = raw.strip()
    if not value:
        return ""
    if (not _BRANCH_RE.match(value) or ".." in value
            or value.endswith(("/", ".lock"))):
        raise ConfigError("not a usable branch name")
    return value


def _as_path(raw: str):
    value = raw.strip()
    if not value:
        return None
    if "\0" in value or len(value) > MAX_VALUE:
        raise ConfigError("not a usable path")
    return value


# name -> (parser, default, whether the console may write it, one-line help)
#
# `launch` runs a command. It is readable from the console but never writable
# there: turning an authenticated web form into a way to choose what the node
# executes is a bigger step than editing settings, and it belongs to whoever has
# the file. The console shows it so nobody is surprised by what is running.
SETTINGS = {
    "listen":          (_as_listen, "0.0.0.0:9000", True,
                        "TCP address the node listens on (host:port)"),
    "public_address":  (_as_public_address, "", True,
                        "Address other nodes reach this one at, when it cannot "
                        "see it itself (Docker, port forwarding): host or "
                        "host:port, several separated by commas. A port is the "
                        "one the outside sees for TCP; without one, each "
                        "listener keeps its own"),
    "no_listen":       (_as_bool, False, True,
                        "Do not open the TCP address above"),
    "also_listen":     (_as_uris, "", True,
                        "More addresses to listen on, as URIs separated by "
                        "spaces (tcp://host:port)"),
    "udp":             (_as_port, 9001, True,
                        "UDP port used for NAT hole punching"),
    "no_udp":          (_as_bool, False, True,
                        "Disable the UDP listener entirely"),
    # On by default because that is what every node started by start.sh has
    # always done (it used to prepend `--stun` itself). Keeping the behaviour
    # and making it visible beats a file that quietly disagrees with reality.
    "stun":            (_as_bool, True, True,
                        "Discover the public UDP address through STUN"),
    "no_punch":        (_as_bool, False, True,
                        "Never open a path through a NAT by hole punching"),
    "entry_points":    (_as_entry_points, "", True,
                        "Addresses where some member of the network can always "
                        "be found (tcp://host:port), separated by spaces or "
                        "commas; tried when no known node answers any more"),
    "transport_balance": (_as_balance, 50, True,
                        "How addresses are chosen: 0 weighs measured latency "
                        "alone, 100 the transport priority alone"),
    # Multi-link operation. Which *media* may be bundled is a per-transport
    # setting (`tcp.mlo`, `udp.mlo`) because only the operator knows whether a
    # probe ten times a second is cheap on that medium. What is decided here is
    # everything that is not the medium's business: when the node is awake
    # enough to bundle at all, and the two numbers a bundle is judged on.
    # How often a node reached through a relay moves to another one. Moving is
    # what keeps any one relay from seeing a whole conversation; moving every
    # packet is what made the map, and the relays, see a different route each
    # time. A relay that stops delivering is left at once whatever this says.
    "route_hold_minutes": (_as_route_hold, 10, True,
                        "Minutes a node reached through a relay keeps that "
                        "relay before moving to another healthy one (0 = "
                        "spread its traffic over every relay at once)"),
    "leaf_size":       (_as_leaf_size, 8, True,
                        "How many of the nearest nodes (by id) this one keeps "
                        "a permanent link with; fewer saves keepalives, more "
                        "makes it surer to be found"),
    "finger_links":    (_as_finger_links, 2, True,
                        "Permanent links kept in each distance band that has "
                        "nodes in it; they are what a packet crosses the mesh on"),
    "link_idle_minutes": (_as_link_idle, 10, True,
                        "Minutes a link that is not one of the permanent ones "
                        "is kept without a conversation on it (0 = never "
                        "close one)"),
    "mlo_always":      (_as_bool, False, True,
                        "Keep multi-link operation running even when nothing "
                        "is using this node (otherwise it wakes with the "
                        "console or an app and sleeps again afterwards)"),
    "mlo_skew_ms":     (_as_skew, 30, True,
                        "How far apart two links may measure, in "
                        "milliseconds, and still carry one node's traffic "
                        "together"),
    "mlo_drop_percent": (_as_percent, 10, True,
                        "Share of probes a bundled link may lose before it is "
                        "benched; it keeps its keepalive and rejoins at half "
                        "this"),
    # What this node offers when two of them negotiate their keepalive
    # cadences: a range per mode, four numbers. One range would leave the
    # ceiling as a lever a peer can pull — see `src/mlo.py`. All four are what
    # this node is *willing to be asked for*, never what it does unprompted:
    # every agreed cadence is a `max` over something both nodes declared, so
    # raising a floor here is an opt-out no peer can talk back down.
    "keepalive_fast_min_ms": (_as_keepalive_ms, 100, True,
                        "Fastest this node will ever be probed, striping or not"),
    "keepalive_fast_max_ms": (_as_keepalive_ms, 1000, True,
                        "Slowest cadence this node still calls fast; a peer "
                        "whose fast range does not reach it gets no bundling"),
    "keepalive_slow_min_ms": (_as_keepalive_ms, 15000, True,
                        "Fastest this node wants to be probed when idle"),
    "keepalive_slow_max_ms": (_as_keepalive_ms, 20000, True,
                        "Slowest this node can be probed before it stops "
                        "believing the link (kept under the medium's own "
                        "timeout whatever is agreed)"),
    "veil":            (_as_veil_listen, None, True,
                        "Address to also listen on as veil:// (TCP that looks "
                        "like random bytes); needs veil.key"),
    "spool":           (_as_path, None, True,
                        "Directory used as a store-and-forward link"),
    "console_host":    (_as_host, "127.0.0.1", True,
                        "Address the web console binds to"),
    "console_port":    (_as_port, 8787, True, "Web console port"),
    "connector_port":  (_as_optional_port, None, True,
                        "Loopback port exposing the data connector to apps"),
    "pseudo":          (_as_pseudo, "", True,
                        "Display name for this node, shown beside its id "
                        "(at most 50 characters)"),
    # How much of this machine the node may give to peers. The DHT is filled
    # entirely by what other nodes STORE, so its ceiling is the one an operator
    # most often wants to move — a node on a LoRa link and a node on a server
    # have no business sharing a number.
    "dht_max_mb":      (_as_store_mb, 32, False,
                        "Megabytes of DHT content this node caches for the "
                        "network (file only)"),
    # How quick this node is to stop serving a peer that misbehaves. The
    # applications decide what misbehaving *means* — only chat knows what too
    # many messages is — and report it; these say what the reports add up to.
    # A node on a hostile link wants them low, a node among machines it installed
    # itself wants them high, and neither is a default the code can guess.
    # These four literals are the *source* for the abuse thresholds:
    # `reputation.py` reads its defaults back out of this table rather than
    # keeping a second copy, so the number in the code and the number in the
    # help an operator reads can never drift apart. This module is loaded from
    # its file by `scripts/nmesh_config.py` — importing the package pulls in
    # liboqs, which prints to stdout, and stdout there is a contract with
    # install.sh — so it must keep importing nothing of its own.
    "abuse_suspect":   (_as_score, 8.0, False,
                        "Score at which a peer stops being served (file only)"),
    "abuse_hostile":   (_as_score, 20.0, False,
                        "Score at which a peer is refused outright (file only)"),
    "abuse_halflife":  (_as_seconds, 3600.0, False,
                        "Seconds for a complaint to lose half its weight "
                        "(file only)"),
    "no_abuse_gossip": (_as_bool, False, True,
                        "Neither send nor act on other nodes' abuse reports"),
    # Updating from parties none of whom you would hand the machine to alone.
    # 0 is off, and off is the default: an operator asks for this deliberately,
    # because it is the setting that lets code install itself without a key this
    # node has pinned for that. What it counts is endorsed *signatures* over the
    # same content, never nodes serving it — mirroring bytes is free.
    "release_quorum":  (_as_quorum, 0, True,
                        "Endorsed publishers that must independently sign the "
                        "same release before it installs itself (0 = never)"),
    # Publishing this node's own code, unattended. Off, and off is the only
    # sane default: a release is the one payload that replaces somebody else's
    # program, and this signs it with the identity the node keeps unlocked for
    # as long as it runs. Turning it on says "whoever holds this machine may
    # offer its code to everyone who pinned it" — which is already true of
    # anyone who can press the button, but pressing it is a decision and this
    # is a standing one. It publishes each version once and announces nothing
    # else; nobody installs it who has not pinned this key.
    "release_auto_publish": (_as_bool, False, True,
                        "Publish this node's own code to the mesh whenever its "
                        "version changes (signed with the node identity)"),
    # Where "is there a newer version?" gets its answer. Empty is the default
    # and means the published releases: a tag is something somebody decided to
    # publish. A branch is whatever was pushed to it a minute ago, so following
    # one is a deliberate choice — a test fleet tracking `main` — and the answer
    # then comes from `src/version.py` at that branch, not from a release.
    # Whether a signed release installs with nobody asking. That takes two
    # accepted signatures; a person takes one (Docs/Architecture/updates.md).
    "updates":         (_as_updates, "manual", True,
                        "Install signed releases without asking (auto), or "
                        "only when somebody does (manual)"),
    # How often this node goes looking for an update, and whether it bothers
    # when nobody is using it. Announcements still arrive and still wake the
    # pass; this is the sweep that covers what a missed announcement dropped.
    # A phone is the case that wants both: hourly rather than every five
    # minutes, and not at all while it sits in a pocket.
    "update_check_minutes": (_as_check_minutes, 5, True,
                        "Minutes between sweeps for an installable update "
                        "(0 = never go looking; announcements still arrive)"),
    "update_when_active": (_as_bool, False, True,
                        "Only sweep for updates while somebody is using this "
                        "node (a console, an app, a call)"),
    # Serving the release this node runs, and saying so — on by default, because
    # a node is meant to stand on its own and carry the mesh's updates onward
    # rather than leave every download to whoever published. It hands out bytes
    # a publisher already signed (or that pack to exactly what one signed), so
    # it authorises nothing and publishes no code of its own: nobody installs
    # anything from it that their own pins would not accept from anyone else.
    # It does say which version this node runs; an operator who would rather
    # not say that turns it off.
    "recommend_version": (_as_bool, True, True,
                        "Serve the release this node runs to nodes that ask "
                        "for it, and say so in the package directory"),
    "update_branch":   (_as_branch, "", True,
                        "Branch whose src/version.py says what the latest "
                        "version is, instead of the published GitHub releases "
                        "(empty = releases)"),
    "language":        (_as_language, "", True,
                        "Language of the console and of the apps (empty = "
                        "follow the browser): " + ", ".join(LANGUAGES)),
    "no_chat":         (_as_bool, False, True, "Disable the built-in chat app"),
    "fleet":           (_as_bool, False, True,
                        "Enable the fleet app (remote management, can open a shell)"),
    "no_tls":          (_as_bool, False, True,
                        "Serve the console over plain HTTP (loopback only)"),
    "data":            (_as_path, None, False,
                        "State directory — set by the installer, not from here"),
    "launch":          (None, [], False,
                        "Commands launched and wired to the mesh (file only)"),
}

# Settings a running node takes without a restart. Saved from the console, these
# are applied to the node first and written second; every other setting is read
# once, at startup — a socket already bound, an app already started — and the
# console says so beside it rather than letting a saved value imply it is in
# force. Names only, so this module keeps importing nothing of its own: the
# appliers live with the node they act on (`control/modules/settings.py`), and
# `tests/test_config_live.py` holds the two lists in step.
LIVE = frozenset({
    "no_punch", "entry_points", "transport_balance",
    "mlo_always", "mlo_skew_ms", "mlo_drop_percent", "route_hold_minutes",
    "leaf_size", "finger_links", "link_idle_minutes",
    "keepalive_fast_min_ms", "keepalive_fast_max_ms",
    "keepalive_slow_min_ms", "keepalive_slow_max_ms",
    "pseudo", "no_abuse_gossip", "release_quorum", "release_auto_publish",
    "update_check_minutes", "update_when_active", "recommend_version",
    "updates", "update_branch", "language",
})

# Settings of earlier versions, with the help :func:`render` wrote above them.
# Every file those versions wrote names them, and a service may still pass their
# flag: ignored and said, never a reason not to start, and gone from the file the
# next time it is written.
REMOVED = {
    "lan_discovery": "Answer LAN relay-discovery beacons",
    "dynamic_address": "Move a live link onto a lower-latency address of the "
                       "same node when one measures better",
    "punch_keepalive": "Keep the NAT mapping open so the node stays reachable",
}

# Keys the launcher takes on the command line, spelled as CLI flags.
CLI_NAMES = {name: "--" + name.replace("_", "-") for name in SETTINGS}


def no_longer_used(name: str) -> str:
    return f"{name} is no longer used — ignored"


def defaults() -> dict:
    """The configuration of a node with no file and no flags."""
    return {name: (list(spec[1]) if isinstance(spec[1], list) else spec[1])
            for name, spec in SETTINGS.items()}


def path_for(install_root: str, override=None) -> str:
    """Where the file lives: next to the installed tree unless told otherwise."""
    if override:
        return override
    env = os.environ.get("NMESH_CONFIG")
    if env:
        return env
    return os.path.join(install_root, FILENAME)


def parse(text: str) -> tuple[dict, list]:
    """``(values, problems)`` — never raises on bad input.

    Only the keys actually present are returned, so a caller can tell "not set"
    from "set to the default" and apply its own precedence."""
    values: dict = {}
    problems: list = []
    if len(text) > MAX_BYTES:
        return {}, [f"configuration file larger than {MAX_BYTES} bytes — ignored"]
    # On "\n" alone (and "\r\n", whose "\r" the strip below takes): the other
    # characters `splitlines` breaks on are how a value became a second setting.
    for number, line in enumerate(text.removesuffix("\n").split("\n"), start=1):
        if number > MAX_LINES:
            problems.append(f"more than {MAX_LINES} lines — the rest is ignored")
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            problems.append(f"line {number}: no '=' — ignored")
            continue
        key, _, raw = stripped.partition("=")
        key = key.strip().lower().replace("-", "_")
        raw = raw.strip()
        if _CONTROL_RE.search(raw):
            problems.append(f"line {number}: {key[:40]} — control characters "
                            "in the value, ignored")
            continue
        if len(raw) > MAX_VALUE:
            problems.append(f"line {number}: value too long — ignored")
            continue
        if "." in key:
            # `<scheme>.<option>`: a transport setting. Carried through as text
            # and validated by the transport itself — this file has no business
            # knowing what a medium takes, and a new transport must not require
            # a change here.
            scheme, _, field = key.partition(".")
            if not _SCHEME_KEY.match(scheme) or not _SCHEME_KEY.match(field):
                problems.append(f"line {number}: unusable transport key "
                                f"'{key[:40]}' — ignored")
                continue
            table = values.setdefault("transports", {})
            if len(table) >= MAX_LIST and scheme not in table:
                problems.append(f"line {number}: too many transports — ignored")
                continue
            fields = table.setdefault(scheme, {})
            if len(fields) >= MAX_LIST and field not in fields:
                problems.append(f"line {number}: too many settings for "
                                f"'{scheme}' — ignored")
                continue
            fields[field] = raw
            continue
        if key in REMOVED:
            problems.append(f"line {number}: {no_longer_used(key)}")
            continue
        if key not in SETTINGS:
            problems.append(f"line {number}: unknown setting '{key[:40]}' — ignored")
            continue
        if key == "launch":
            entries = values.setdefault("launch", [])
            if len(entries) >= MAX_LIST:
                problems.append(f"line {number}: more than {MAX_LIST} launch "
                                "commands — ignored")
                continue
            if raw:
                entries.append(raw)
            continue
        parser = SETTINGS[key][0]
        try:
            values[key] = parser(raw)
        except ConfigError as exc:
            problems.append(f"line {number}: {key} — {exc}")
        except Exception as exc:
            # Nothing here is expected to raise anything but ConfigError, so
            # name what did: a bare "unusable value" hid a broken import for as
            # long as it took someone to read a config file back.
            problems.append(f"line {number}: {key} — unusable value "
                            f"({type(exc).__name__})")
    return values, problems


def load(path: str) -> tuple[dict, list]:
    """Read the file at ``path``. A missing file is not a problem."""
    try:
        # newline="": a lone "\r" must reach `parse` as itself, not as a break.
        with open(path, "r", encoding="utf-8", errors="replace",
                  newline="") as handle:
            text = handle.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return {}, []
    except OSError as exc:
        return {}, [f"could not read {path}: {exc.strerror or 'error'}"]
    return parse(text)


def language(path: str | None) -> str:
    """The ``language`` stored in the file at ``path``, or ``""`` (follow the
    browser). Read each time, like ``updater.update_branch``: saving the file is
    the whole of applying it."""
    if not path:
        return ""
    values, _problems = load(path)
    value = values.get("language", "")
    return value if value in LANGUAGES else ""


_HEADER = """\
# NMesh — node configuration.
#
# Written by install.sh and by the web console (Settings → Configuration).
# Command-line flags still win over anything set here. Saved from the console,
# most settings apply to the running node at once; the console marks the ones
# that wait for a restart.
#
# The console password is NOT here on purpose: it would be a credential sitting
# in cleartext in an editable file. Use $NMESH_CONSOLE_PASSWORD, or let the node
# generate one and print it once.
"""


def _one_line(name: str, value) -> str:
    """The last door before the file, for the values no `validate` has seen (a
    transport's own fields, a caller writing a setting directly)."""
    text = str(value)
    if _CONTROL_RE.search(text):
        raise ConfigError(f"{name}: a value cannot carry control characters")
    return text


def render(values: dict) -> str:
    """The file as it should be written: every setting, with its explanation.

    Regenerated wholesale rather than patched line by line — a file this small
    is clearer when it always looks the same, and a half-edited file is the kind
    of thing nobody notices until a node comes back up wrong."""
    out = [_HEADER]
    for name, (_, default, _writable, help_text) in SETTINGS.items():
        value = values.get(name, default)
        out.append(f"\n# {help_text}")
        if name == "launch":
            entries = value if isinstance(value, list) else []
            if not entries:
                out.append(_LAUNCH_EXAMPLE)
            for entry in entries[:MAX_LIST]:
                out.append(f"launch = {_one_line(name, entry)}")
            continue
        if value is None:
            out.append(f"# {name} =")
        elif isinstance(value, bool):
            out.append(f"{name} = {'true' if value else 'false'}")
        else:
            out.append(f"{name} = {_one_line(name, value)}")
    transports = values.get("transports") or {}
    if transports:
        out.append("\n# Transport settings. Each medium declares its own; the "
                   "console\n# (Network → Reachability) renders and validates them.")
        for scheme in sorted(transports):
            fields = transports[scheme] or {}
            for name in sorted(fields):
                out.append(f"{scheme}.{name} = "
                           + _one_line(f"{scheme}.{name}", fields[name]))
    return "\n".join(out) + "\n"


# -- changing the file -------------------------------------------------------
# One lock for a whole read-change-write, held against the other threads of
# this process and against other processes (install.sh, a second node by
# mistake). Without it two tabs saving at once each wrote back what the other
# had just changed.
LOCK_SECONDS = 5.0
_thread_lock = threading.RLock()
_locks_held: dict = {}


def _safe_file():
    """:mod:`src.safe_file`, also when this file is loaded on its own by
    ``scripts/nmesh_config.py`` — see :func:`_pseudo_module`."""
    try:
        from . import safe_file as module
    except ImportError:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "safe_file.py")
        spec = importlib.util.spec_from_file_location("nmesh_safe_file", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def _like_its_owner(path: str, reference) -> None:
    """Hand a file we wrote as root to whoever owns the configuration: the
    node, running as its own account, has to read and lock it."""
    if reference is None or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    try:
        os.chown(path, reference.st_uid, reference.st_gid)
    except OSError:
        pass


def _owner(path: str):
    """The stat of the file, or of its directory before there is a file."""
    for candidate in (path, os.path.dirname(path) or "."):
        try:
            return os.stat(candidate)
        except OSError:
            continue
    return None


@contextlib.contextmanager
def locked(path: str):
    """Hold the configuration file for a read-change-write. Re-entrant."""
    path = os.path.realpath(path)
    with _thread_lock:
        if path in _locks_held:
            yield
            return
        safe_file = _safe_file()
        lock = safe_file.FileLock(path + ".lock")
        deadline = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                lock.acquire()
                _like_its_owner(lock.path, _owner(path))
                break
            except safe_file.AlreadyLocked:
                if time.monotonic() >= deadline:
                    raise OSError(errno.EBUSY, "another program is changing "
                                  "the configuration", path) from None
                time.sleep(0.02)
            except OSError:
                break       # no lock file possible here: the write will say
        _locks_held[path] = lock
        try:
            yield
        finally:
            del _locks_held[path]
            lock.release()


def _line(name: str, value) -> str:
    """One setting as the file spells it; commented out when it has no value."""
    if value is None:
        return f"# {name} ="
    if isinstance(value, bool):
        value = "true" if value else "false"
    return f"{name} = {_one_line(name, value)}"


def _spelled(line: str) -> str:
    """The setting a line is about, as :func:`parse` would name it."""
    key, separator, _value = line.partition("=")
    return key.strip().lower().replace("-", "_") if separator else ""


def _unset(line: str) -> str:
    """The setting this line shows as having no value, the way :func:`render`
    writes one. Any other comment is somebody's own, and answers nothing."""
    if line == _LAUNCH_EXAMPLE:
        return "launch"
    found = _UNSET_RE.match(line)
    return found.group(1) if found else ""


def _patch(text: str, updates: dict) -> str:
    """``text`` with only ``updates`` changed, and what :data:`REMOVED` names
    taken out. Comments, settings this version does not know and lines it cannot
    read stay exactly as they were typed."""
    wanted: dict = {}                     # name -> the lines that now say it
    for name, value in updates.items():
        if name == "launch":
            wanted[name] = [_line(name, entry) for entry in value[:MAX_LIST]]
        elif name == "transports":
            for scheme, fields in value.items():
                for field, raw in (fields or {}).items():
                    wanted[f"{scheme}.{field}"] = [_line(f"{scheme}.{field}", raw)]
        elif name in SETTINGS:
            wanted[name] = [_line(name, value)]
    gone = {f"# {help_text}" for help_text in REMOVED.values()}
    lines = [line for line in text.splitlines()
             if _spelled(line) not in REMOVED and line not in gone]
    spelled = [_spelled(line) for line in lines]
    if "transports" in updates:           # the whole table: the rest is gone
        for name in spelled:
            scheme, dot, field = name.partition(".")
            if dot and _SCHEME_KEY.match(scheme) and _SCHEME_KEY.match(field):
                wanted.setdefault(name, [])
    place: dict = {}                      # name -> where its lines go
    for number, line in enumerate(lines):
        if _unset(line) in wanted:
            place[_unset(line)] = number
    for number, name in enumerate(spelled):
        if name in wanted:
            place[name] = number          # the last one is the one that counts
    taken = {number: name for name, number in place.items()}
    out: list = []
    for number, line in enumerate(lines):
        if number in taken:
            out.extend(wanted[taken[number]])
        elif spelled[number] not in wanted:
            out.append(line)
    for name, said in wanted.items():
        if name not in place and said:
            if name in SETTINGS:
                out.append(f"\n# {SETTINGS[name][3]}")
            out.extend(said)
    return "\n".join(out) + "\n"


def update(path: str, updates: dict) -> None:
    """Change these settings in the file and nothing else in it.

    ``OSError`` when it cannot be done, and the file is then as it was — a
    file that is there and cannot be read above all: writing the defaults over
    it would answer a passing disk error by losing every setting."""
    safe_file = _safe_file()
    with locked(path):
        owner = _owner(path)
        try:
            data = safe_file.read(path, MAX_BYTES)
        except ValueError as exc:
            raise OSError(errno.EFBIG, str(exc), path) from None
        # `surrogateescape`: bytes that are not text go back as they came.
        text = (data or b"").decode("utf-8", "surrogateescape")
        if text.strip():
            text = _patch(text, updates)
        else:
            text = render({**defaults(), **updates})
        data = text.encode("utf-8", "surrogateescape")
        if len(data) > MAX_BYTES or len(text.splitlines()) > MAX_LINES:
            raise OSError(errno.EFBIG, "the configuration file would be too "
                          "large to be read back", path)
        safe_file.write_atomic(path, data)
        _like_its_owner(path, owner)


def save(path: str, values: dict) -> None:
    """Make the file say ``values``, readable only by the node's own account.

    Only what differs from the file is changed in it (:func:`update`); a file
    that does not exist yet is written whole by :func:`render`."""
    with locked(path):
        stored, _problems = load(path)
        said = {**defaults(), **stored}
        update(path, {name: value for name, value in values.items()
                      if value != said.get(name)})


def validate(name: str, raw):
    """Check one setting the way the file's parser would. Raises ConfigError.

    The console hands us strings and JSON scalars alike, so booleans and numbers
    are normalised to text first — one validation path, not two."""
    if name not in SETTINGS:
        raise ConfigError("unknown setting")
    parser, _default, writable, _help = SETTINGS[name]
    if not writable:
        raise ConfigError("this setting is not editable from the console")
    if isinstance(raw, bool):
        raw = "true" if raw else "false"
    elif raw is None:
        raw = ""
    elif not isinstance(raw, str):
        raw = str(raw)
    if len(raw) > MAX_VALUE:
        raise ConfigError("value too long")
    if _CONTROL_RE.search(raw):
        # The file is one `name = value` per line (`render`), so a line break in
        # a value does not make a longer value — it makes a **second setting**,
        # and `load` will read it. That is how a value for `spool`, which is
        # editable here, wrote a `launch` line, which deliberately is not:
        # "turning an authenticated web form into a way to choose what the node
        # executes is a bigger step than editing settings". Refused here, at the
        # one door every edit passes through, rather than in the parsers that
        # happen to strip their ends — and every control character with it,
        # because Unicode has more line breaks than "\n" and "\r".
        raise ConfigError("a value cannot span two lines or carry control "
                          "characters")
    return parser(raw)


def apply_edits(current: dict, edits) -> tuple[dict, list]:
    """``(new values, rejected)`` — validate an edit set from the console.

    Anything rejected leaves the current value untouched: a single bad field
    must not take the rest of the form down with it, and must never write a
    value the node would then refuse to start on."""
    if not isinstance(edits, dict):
        return dict(current), ["the request carried no settings"]
    merged = dict(current)
    rejected: list = []
    for name, raw in list(edits.items())[:len(SETTINGS)]:
        if not isinstance(name, str):
            rejected.append("a setting name that is not text")
            continue
        key = name.strip().lower().replace("-", "_")
        try:
            merged[key] = validate(key, raw)
        except ConfigError as exc:
            rejected.append(f"{key[:40]}: {exc}")
    return merged, rejected


_KINDS = {_as_language: "choice", _as_bool: "bool", _as_port: "int", _as_optional_port: "int",
          _as_store_mb: "int", _as_score: "text", _as_seconds: "text",
          _as_quorum: "int"}


def _kind_of(name: str) -> str:
    """How the console should render the field — from the parser, not from the
    default's Python type (``False`` and ``0`` are both falsy ints there)."""
    parser = SETTINGS[name][0]
    if parser is None:
        return "list"
    return _KINDS.get(parser, "text")


def public(values: dict) -> list:
    """The settings as the console shows them: value, editability, help."""
    shown = []
    for name, (_parser, default, writable, help_text) in SETTINGS.items():
        value = values.get(name, default)
        shown.append({
            "name": name,
            "value": value,
            "kind": _kind_of(name),
            "editable": writable,
            "live": name in LIVE,
            "help": help_text,
            "flag": CLI_NAMES[name],
            **({"choices": [""] + list(LANGUAGES)} if name == "language" else {}),
        })
    return shown

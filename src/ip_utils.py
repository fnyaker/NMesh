"""
IP addressing helpers — stdlib only.

Used to make the IP transport self-describing: enumerate the host's own
addresses, parse ``host:port`` (IPv6-safe), and expand a wildcard listen URI
(``tcp://0.0.0.0:9000``) into the concrete, connectable URIs a node should
advertise (one per local address, plus any externally-discovered address).
"""
from __future__ import annotations

import asyncio
import errno
import ipaddress
import socket
import threading

from .process_launcher import inherited_env
from .uri import _validate_uri

_WILDCARD = {"0.0.0.0", "::", ""}


async def bounded_getaddrinfo(host: str, port: int, *,
                              family=socket.AF_UNSPEC,
                              type=socket.SOCK_STREAM,
                              timeout: float = 5.0):
    """DNS resolution that can never wedge interpreter shutdown.

    ``loop.getaddrinfo`` runs on asyncio's default executor, which is *joined*
    at shutdown — a lookup that hangs on a restricted network would block it
    forever (see ``Docs/Architecture/gotchas.md`` §2). Resolve in a daemon
    thread we abandon on timeout instead."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def _worker() -> None:
        try:
            result = socket.getaddrinfo(host, port, family=family, type=type)
        except Exception as exc:
            result = exc
        if not loop.is_closed():
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(result))

    threading.Thread(target=_worker, name="nmesh-dns", daemon=True).start()
    res = await asyncio.wait_for(fut, timeout)
    if isinstance(res, BaseException):
        raise res
    return res


async def wait_closed_bounded(obj, timeout: float = 1.0) -> None:
    """``wait_closed()`` that cannot wedge the caller.

    Python 3.12 changed ``asyncio.Server.wait_closed()`` to block until every
    accepted connection has finished too, not just until the listening socket
    is shut. Awaiting it while a client is still parked in its handler never
    returns — the shutdown deadlocks, and on 3.11 the same code returned at
    once, so the trap is invisible until the interpreter moves. ``close()`` has
    already shut the listening socket, which is what the caller is really
    waiting for, so wait briefly and move on.

    Whoever owns the connections should drop them *before* calling this; the
    bound is what stops one handler that ignores its close from wedging the
    rest."""
    try:
        await asyncio.wait_for(obj.wait_closed(), timeout=timeout)
    except (asyncio.TimeoutError, Exception):
        pass


def split_host_port(opaque: str) -> tuple[str, str] | None:
    """Split ``host:port`` handling ``[ipv6]:port``. Returns (host, port) or None."""
    if opaque.startswith("["):
        end = opaque.find("]")
        if end == -1 or not opaque[end + 1:].startswith(":"):
            return None
        return opaque[1:end], opaque[end + 2:]
    if opaque.count(":") == 1:
        host, port = opaque.rsplit(":", 1)
        return host, port
    return None  # bare IPv6 without brackets, or malformed


def _fmt_host(ip: str) -> str:
    return f"[{ip}]" if ":" in ip else ip


def is_wildcard(host: str) -> bool:
    return host in _WILDCARD


def listen_families(host: str) -> tuple:
    """The address families a listener bound to ``host`` answers on.

    ``0.0.0.0`` is every IPv4 address and no IPv6 one, and ``::`` the reverse:
    asyncio opens an IPv6 stream socket with ``IPV6_V6ONLY``. A UDP socket on
    ``::`` may take IPv4 as well, and saying less than that costs an address
    where saying more costs whoever dials it a timeout."""
    if host == "0.0.0.0":
        return (4,)
    if host == "::":
        return (6,)
    try:
        return (ipaddress.ip_address(host).version,)
    except ValueError:
        return (4, 6)               # empty, or a name: both


def _in_families(ips, families) -> list[str]:
    out = []
    for ip in ips:
        try:
            if ipaddress.ip_address(ip.split("%", 1)[0]).version in families:
                out.append(ip)
        except ValueError:
            continue
    return out


def local_ip_addresses(include_loopback: bool = False) -> list[str]:
    """Best-effort list of the host's own IP addresses (v4 and v6).

    The addresses the default routes leave from come **first**, the rest
    sorted after them. Order is what a peer dials in, and what a capped list
    (`MeshNode._lan_relay_addrs` keeps eight) keeps: sorted alone, a host on
    ``192.168.x`` with Docker put its eleven ``172.x`` bridges ahead of the one
    address its neighbours could reach, and dropped that one past the cap."""
    addrs: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addrs.add(info[4][0])
    except OSError:
        pass
    return _own_addresses(route_addresses(), addrs, include_loopback)


def route_addresses() -> list[str]:
    """The addresses the default routes leave from, IPv4 then IPv6.

    Four system calls, no name lookup and no packet: cheap enough to ask every
    few seconds, which is how a change of network is noticed."""
    primary: list[str] = []
    for family, probe in ((socket.AF_INET, ("8.8.8.8", 80)),
                          (socket.AF_INET6, ("2001:4860:4860::8888", 80))):
        try:
            s = socket.socket(family, socket.SOCK_DGRAM)
            try:
                s.connect(probe)          # no packets sent; picks the outbound addr
                primary.append(s.getsockname()[0])
            finally:
                s.close()
        except OSError:
            pass
    return primary


def _own_addresses(primary: list[str], named: set[str],
                   include_loopback: bool = False) -> list[str]:
    def keep(a: str) -> bool:
        if include_loopback:
            return True
        return not (a.startswith("127.") or a == "::1")

    out: list[str] = []
    for a in primary + sorted({a.split("%", 1)[0] for a in named}):
        a = a.split("%", 1)[0]  # drop scope id
        if keep(a) and a not in out:
            out.append(a)
    return out


# What our own host name last resolved to, for the moments it cannot.
_named_addresses: set[str] = set()


async def probe_local_ip_addresses(timeout: float = 2.0) -> list[str]:
    """`local_ip_addresses` for the event loop.

    Resolving our own host name goes to a DNS server on many machines, and a
    slow one held the whole node for as long as it took. A lookup that does not
    answer leaves what it said last, minus what this machine no longer holds —
    a slow resolver must not read as a change of network."""
    global _named_addresses
    try:
        infos = await bounded_getaddrinfo(socket.gethostname(), 0,
                                          timeout=timeout)
        _named_addresses = {info[4][0] for info in infos}
    except (OSError, asyncio.TimeoutError, UnicodeError):
        _named_addresses = {a for a in _named_addresses if is_local_address(a)}
    return _own_addresses(route_addresses(), _named_addresses)


def _literal(host: str | None):
    """The IP address written in ``host``, or ``None`` for a name or nothing.

    A name must never get past here: the callers hand it to a socket call,
    which would resolve it, on the event loop."""
    try:
        ip = ipaddress.ip_address((host or "").split("%", 1)[0])
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def _uri_host(uri: str | None) -> str | None:
    parsed = _validate_uri(uri) if uri else None
    hp = split_host_port(parsed[1]) if parsed is not None else None
    return hp[0] if hp else None


def is_network_bound(uri: str) -> bool:
    """Does this address only mean something on the network it was met on?

    A literal that is not globally routable. A name, or a medium that is not
    addressed by IP, is not ours to judge: false."""
    ip = _literal(_uri_host(uri))
    return ip is not None and not ip.is_global


def is_local_address(host: str) -> bool:
    """Does an interface of this machine still hold this address?

    Asked by binding to it, which needs no list of interfaces and no lookup.
    Only a plain "no such address here" counts as no; anything else (and a
    link-local address, which needs a zone we do not have) is yes."""
    ip = _literal(host)
    if ip is None or ip.is_link_local:
        return True
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(ip), 0))
    except OSError as exc:
        return exc.errno not in (errno.EADDRNOTAVAIL,
                                 getattr(errno, "WSAEADDRNOTAVAIL", None))
    return True


# Reserved for documentation: they lead nowhere, and the tests stand on them.
_NOWHERE = tuple(ipaddress.ip_network(net) for net in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32"))
_SHARED = ipaddress.ip_network("100.64.0.0/10")
# Ports below 1024 a mesh node plausibly answers on: the two every firewall lets
# out. The rest are other people's mail, shells and name servers, where a node
# made to knock is a node reported for scanning.
_LOW_PORTS = frozenset((80, 443))


def port_worth_dialling(port: int) -> bool:
    """No node has a reason to listen lower, and other services do."""
    return port in _LOW_PORTS or 1024 <= port <= 65535
# Ends of names that mean something on one network only.
_LOCAL_NAMES = frozenset(("localhost", "local", "localdomain", "internal",
                          "intranet", "lan", "home", "corp", "private", "arpa"))


def gossip_networks(local_ips: list[str]) -> list[str]:
    """The networks this machine stands on, as `gossip_address_ok` wants them:
    the attached IPv4 ones, and the /64 around each private IPv6 of ours. A
    tunnel gives its address alone, with no network around it: what is meant is
    the shared range where that is what it is in, and the /24 elsewhere."""
    out = [entry["cidr"] for entry in local_networks()]
    known = [ipaddress.ip_network(cidr) for cidr in out]
    for own in local_ips:
        ip = _literal(own)
        if (ip is not None and ip.version == 4 and not ip.is_global
                and not (ip.is_loopback or ip.is_link_local)
                and not any(ip in network for network in known)):
            out.append(str(_SHARED) if ip in _SHARED
                       else str(ipaddress.ip_network(f"{ip}/24", strict=False)))
        if ip is not None and ip.version == 6 and ip.is_private and not (
                ip.is_loopback or ip.is_link_local):
            out.append(str(ipaddress.ip_network(f"{ip}/64", strict=False)))
    return out


def gossip_address_ok(uri: str, our_networks) -> bool:
    """May an address a *peer* named be kept and dialled?

    Whoever names an address chooses where this node knocks, from inside its
    own network: a router's page, a service on loopback, a third party. So an
    address on the internet passes; a private, shared (CGNAT) or loopback one
    only inside ``our_networks`` (CIDR strings), since elsewhere it is not the
    node that was meant; what is no single host never does.

    A port below 1024 is refused, but for 80 and 443. An operator who listens on
    another still gives it in an invitation, which nobody filters.

    A name passes when it can be a public one, because an operator may announce
    one (``public_address``). It proves nothing until it is looked up:
    `transports.resolve.pinned` does that, once, and asks here again. An address
    that is not ``host:port`` is not one of IP: a medium without it has its own
    say (`DIAL_FROM_GOSSIP`), and ours refuse to dial it."""
    parsed = _validate_uri(uri) if isinstance(uri, str) else None
    if parsed is None:
        return False
    parts = split_host_port(parsed[1])
    if parts is None or not (parts[1].isascii() and parts[1].isdigit()):
        return True
    host, port = parts
    if len(port) > 5 or not port_worth_dialling(int(port)):
        return False
    ip = _literal(host)
    if ip is None:
        return _maybe_public_name(host)
    if ("%" in host or ip.is_unspecified or ip.is_multicast or ip.is_link_local
            or ip.is_reserved or (ip.version == 4 and ip.packed[0] == 0)):
        return False
    for own in our_networks:
        try:
            network = ipaddress.ip_network(own, strict=False)
        except ValueError:
            continue
        if ip in network:
            return network.num_addresses <= 2 or ip not in (
                network.network_address, network.broadcast_address)
    return (ip.is_global and not getattr(ip, "is_site_local", False)
            or any(ip in network for network in _NOWHERE))


def is_named(uri: str) -> bool:
    """Is its host a name, to be looked up before it is anywhere?"""
    parts = split_host_port(uri.partition("://")[2])
    return (parts is not None and parts[1].isascii() and parts[1].isdigit()
            and _literal(parts[0]) is None)


def is_loopback_uri(uri: str) -> bool:
    parts = split_host_port(uri.partition("://")[2])
    ip = _literal(parts[0]) if parts is not None else None
    return ip is not None and ip.is_loopback


def _maybe_public_name(host: str) -> bool:
    """Two labels or more, the last one a word and not one of a local network's.
    ``127.1`` and ``0x7f000001`` are addresses to a resolver, and no names."""
    labels = host.lower().rstrip(".").split(".")
    return (len(labels) > 1 and len(host) <= 253 and host.isascii()
            and all(0 < len(label) <= 63 and label.replace("-", "a").isalnum()
                    for label in labels)
            and not labels[-1].isdigit() and not labels[-1].startswith("0x")
            and labels[-1] not in _LOCAL_NAMES)


def _source_towards(host: str | None) -> str | None:
    """The address this machine would send from to reach ``host``, if any."""
    ip = _literal(host)
    if ip is None or ip.is_link_local:
        return None
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((str(ip), 9))   # picks the route; sends nothing
            return probe.getsockname()[0].split("%", 1)[0]
    except OSError:
        return None


def link_source(endpoints: dict) -> str | None:
    """The address of ours a link runs from, or ``None`` where that means
    nothing. A socket bound to every address has none of its own: what counts is
    where its packets to that far end leave from."""
    local = _literal(_uri_host(endpoints.get("local")))
    if local is None:
        return None
    if local.is_unspecified:
        return _source_towards(_uri_host(endpoints.get("remote")))
    return str(local)


def link_stranded(source: str | None, endpoints: dict) -> bool:
    """Has the address a link ran from (`link_source`, when it came up) gone?

    Then its packets go nowhere, or arrive from an address the far end does not
    know. No answer is not a yes: a link that may still work is left alone."""
    if source is None:
        return False
    if not is_local_address(source):
        return True
    local = _literal(_uri_host(endpoints.get("local")))
    if local is None or not local.is_unspecified:
        return False
    now = _source_towards(_uri_host(endpoints.get("remote")))
    return now is not None and now != source


def on_a_network_of(uri: str, local_ips: list[str]) -> bool:
    """Could a private address be on a network we stand on? Judged on the /24
    (or /64) around each address of ours: good enough to order dials by, not to
    refuse one."""
    ip = _literal(_uri_host(uri))
    if ip is None or ip.is_global:
        return True
    prefix = 24 if ip.version == 4 else 64
    around = ipaddress.ip_network(f"{ip}/{prefix}", strict=False)
    return any((mine := _literal(own)) is not None
               and mine.version == ip.version and mine in around
               for own in local_ips)


# Interface / network enumeration
# ---------------------------------------------------------------------------
#
# ``local_ip_addresses`` answers "what are my addresses"; it says nothing about
# the *networks* they sit on. A LAN sweep needs the real prefix — guessing /24
# around an address misses a /22 or /16 entirely, and only sees the interfaces
# the outbound-route probe happens to reveal.
#
# There is no stdlib call for this, so we try sources in order of reliability
# and fall back until something answers. Every source is wrapped: a machine we
# cannot introspect yields fewer networks, never an exception.

_MAX_NETWORKS = 32
_PROC_ROUTE = "/proc/net/route"
_SIOCGIFADDR = 0x8915          # Linux
_SIOCGIFNETMASK = 0x891B


def local_networks() -> list[dict]:
    """Every directly-attached IPv4 network this host sits on.

    Returns ``[{"cidr", "ip", "interface"}, …]`` — ``ip`` is our own address on
    that network when known. Private networks only: sweeping a public prefix we
    happen to be inside would be scanning strangers, not a LAN. Loopback,
    link-local and point-to-point (/31, /32) networks are skipped — none of them
    is a LAN worth discovering."""
    for source in (_networks_from_proc_route, _networks_from_ioctl,
                   _networks_from_command, _networks_from_guess):
        try:
            found = source()
        except Exception:
            found = []
        if found:
            return _clean_networks(found)
    return []


def _clean_networks(raw: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        try:
            net = ipaddress.ip_network(entry["cidr"], strict=False)
        except (KeyError, ValueError):
            continue
        if net.version != 4 or net.prefixlen >= 31:
            continue
        if not net.is_private or net.is_loopback or net.is_link_local:
            continue
        text = str(net)
        if text in seen:
            continue
        seen.add(text)
        out.append({"cidr": text, "ip": entry.get("ip"),
                    "interface": entry.get("interface")})
        if len(out) >= _MAX_NETWORKS:
            break
    return out


def _networks_from_proc_route() -> list[dict]:
    """Linux: connected routes straight from the kernel's table.

    The most reliable source — a route with no gateway *is* an attached network,
    with its exact mask. Fields are little-endian hex."""
    out = []
    with open(_PROC_ROUTE, encoding="ascii", errors="replace") as handle:
        next(handle, None)                       # header
        for line in handle:
            fields = line.split()
            if len(fields) < 8:
                continue
            iface, dest, gateway, _flags = fields[0], fields[1], fields[2], fields[3]
            mask = fields[7]
            if gateway != "0" * 8:
                continue                          # via a router: not attached
            try:
                network = _le_hex_ip(dest)
                netmask = _le_hex_ip(mask)
            except ValueError:
                continue
            if netmask == "0.0.0.0":
                continue                          # default route
            out.append({"cidr": f"{network}/{netmask}", "interface": iface,
                        "ip": _iface_address(iface)})
    return out


def _le_hex_ip(value: str) -> str:
    """Decode a little-endian hex address as printed by /proc/net/route."""
    raw = int(value, 16)
    return str(ipaddress.IPv4Address(raw.to_bytes(4, "little")))


def _iface_address(name: str) -> str | None:
    try:
        import fcntl
        import struct
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            packed = fcntl.ioctl(sock.fileno(), _SIOCGIFADDR,
                                 struct.pack("256s", name.encode()[:15]))
        return socket.inet_ntoa(packed[20:24])
    except Exception:
        return None


def _networks_from_ioctl() -> list[dict]:
    """Ask each interface for its address and netmask (Linux ioctl numbers)."""
    import fcntl
    import struct
    out = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for _index, name in socket.if_nameindex():
            request = struct.pack("256s", name.encode()[:15])
            try:
                addr = socket.inet_ntoa(
                    fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, request)[20:24])
                mask = socket.inet_ntoa(
                    fcntl.ioctl(sock.fileno(), _SIOCGIFNETMASK, request)[20:24])
            except OSError:
                continue                          # down, or no IPv4 on it
            out.append({"cidr": f"{addr}/{mask}", "ip": addr, "interface": name})
    return out


def _networks_from_command() -> list[dict]:
    """Portable fallback: read what ``ip`` or ``ifconfig`` prints (macOS, BSD).

    Bounded and short-lived; a missing or slow binary just yields nothing."""
    import subprocess
    for argv, parse in ((["ip", "-o", "-4", "addr", "show"], _parse_ip_addr),
                        (["ifconfig", "-a"], _parse_ifconfig)):
        try:
            result = subprocess.run(argv, capture_output=True, text=True,
                                    timeout=5, env=inherited_env())
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0 and result.stdout:
            found = parse(result.stdout[:262144])
            if found:
                return found
    return []


def _parse_ip_addr(text: str) -> list[dict]:
    out = []
    for line in text.splitlines()[:256]:
        fields = line.split()
        if "inet" not in fields:
            continue
        try:
            cidr = fields[fields.index("inet") + 1]
        except IndexError:
            continue
        iface = fields[1].rstrip(":") if len(fields) > 1 else None
        out.append({"cidr": cidr, "ip": cidr.split("/")[0], "interface": iface})
    return out


def _parse_ifconfig(text: str) -> list[dict]:
    """BSD/macOS ``ifconfig``: ``inet 10.0.0.5 netmask 0xffffff00``."""
    out = []
    iface = None
    for line in text.splitlines()[:512]:
        if line and not line[0].isspace():
            iface = line.split(":", 1)[0].split()[0]
        fields = line.split()
        if "inet" not in fields or "netmask" not in fields:
            continue
        try:
            addr = fields[fields.index("inet") + 1]
            mask = fields[fields.index("netmask") + 1]
        except IndexError:
            continue
        if mask.startswith("0x"):
            try:
                mask = str(ipaddress.IPv4Address(int(mask, 16)))
            except ValueError:
                continue
        out.append({"cidr": f"{addr}/{mask}", "ip": addr, "interface": iface})
    return out


def _networks_from_guess() -> list[dict]:
    """Last resort: assume a /24 around each address we know of. Better than
    reporting nothing, and clearly marked as a guess by having no interface."""
    return [{"cidr": f"{address}/24", "ip": address, "interface": None}
            for address in local_ip_addresses()]


def expand_listen_uri(uri: str, local_ips: list[str], extra: list[str] = ()) -> list[str]:
    """Expand a listen URI into advertisable URIs.

    A wildcard host becomes one URI per local address **of the families it
    listens on** (plus ``extra``, e.g. a discovered public address). A concrete
    host is returned unchanged.

    Only `advertisable_ips`: a peer handed ``tcp://[fe80::…]`` can only fail
    to connect — once per address, and a host running containers has one per
    virtual interface."""
    parsed = _validate_uri(uri)
    if parsed is None:
        return []
    scheme, opaque = parsed
    hp = split_host_port(opaque)
    if hp is None:
        return [uri]
    host, port = hp
    if not is_wildcard(host):
        return [uri]
    out: list[str] = []
    seen: set[str] = set()
    for ip in _in_families(advertisable_ips(list(local_ips) + list(extra)),
                           listen_families(host)):
        u = f"{scheme}://{_fmt_host(ip)}:{port}"
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def announcement_order(uris: list[str], limit: int) -> list[str]:
    """The ``limit`` of ``uris`` worth spending a bounded announcement on.

    Every list that leaves this node is cut — eight addresses on a PING or a
    FOUND_NODE entry, sixteen in a join block — and the expansion lists one
    listener's URIs after another's, a dozen each on a host with container
    bridges. A cut by position would keep the first medium alone, so each
    medium takes its turn, in listener order, and within one a globally
    routable address (or a name the operator wrote) goes before a private one.
    Within a class the host's own order stands: it puts the addresses the
    default routes leave from first."""
    groups: dict[str, list[str]] = {}
    for uri in uris:
        parsed = _validate_uri(uri)
        if parsed is not None:
            groups.setdefault(parsed[0], []).append(uri)
    queues = [sorted(group, key=lambda u: not _uri_is_public(u))
              for group in groups.values()]
    out: list[str] = []
    while len(out) < limit and any(queues):
        for queue in queues:
            if queue and len(out) < limit:
                out.append(queue.pop(0))
    return out


def _uri_is_public(uri: str) -> bool:
    parsed = _validate_uri(uri)
    hp = split_host_port(parsed[1]) if parsed is not None else None
    if hp is None:
        return False
    try:
        return ipaddress.ip_address(hp[0]).is_global
    except ValueError:
        return True               # a name: the operator's word for where we are


def _is_link_local(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip.split("%", 1)[0]).is_link_local
    except ValueError:
        return False


def advertisable_ips(ips) -> list[str]:
    """The addresses of this machine worth telling anybody about, in order.

    Link-local ones (``fe80::/10``, ``169.254/16``) are left out: one means
    something only with the zone of the interface it sits on, which is this
    machine's and not the dialler's. The one rule for every place an address
    leaves this node — the expansion of a listener and the reachability
    descriptors that tickets and LAN discovery read — so the two cannot
    disagree about what is reachable."""
    return [ip for ip in ips if not _is_link_local(ip)]


def is_global_ip(ip: str) -> bool:
    """Is this a globally-routable address?

    The question two different callers ask for two different reasons: which of
    our addresses a stranger could dial, and whether a peer that reached us
    came from off our own networks (`node._off_our_networks`). One answer, so
    "public" cannot mean two things one module apart."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # The standard library counts multicast as global; it is nobody's address.
    return address.is_global and not address.is_multicast


# The private spelling the rest of this module already used.
_is_global_ip = is_global_ip


def ip_reachability(scheme: str, uri: str, local_ips: list[str],
                    public_addrs: list[str], confirmed: bool,
                    public_confirmed: bool | None = None) -> list[dict]:
    """Reachability descriptors for an IP-based listener (tcp/udp).

    Globally-routable addresses (a real public IP, or a discovered reflexive
    one) map to scope ``world``; RFC1918 addresses map to scope ``lan``
    anchored by our public IP — so *our* ``192.168.0.0/24`` is a different
    audience from the neighbour's identical range behind another public IP.
    Link-local addresses map to nothing (`advertisable_ips`).

    **Two audiences, two proofs.** ``confirmed`` is evidence the listener
    works — an inbound authenticated connection arrived on this transport —
    and that is what a ``lan`` descriptor needs. A ``world`` descriptor is a
    claim about the NAT in front of the listener, and only a connection from
    **off our own networks** can support it; that is ``public_confirmed``.
    Stamping one proof onto both audiences is how a node behind a NAT, reached
    once by the laptop next to it, came to announce itself as reachable by
    everybody and became a black hole for whoever routed through it.

    ``public_confirmed`` defaults to ``confirmed`` so a transport written
    against the older signature behaves exactly as it did."""
    parsed = _validate_uri(uri)
    if parsed is None:
        return []
    hp = split_host_port(parsed[1])
    if hp is None:
        return []
    port = hp[1]
    bound = hp[0].strip("[]")
    if not is_wildcard(bound):
        # A listener bound to one address is reachable on that one, as
        # `expand_listen_uri` already says of it — not on every address this
        # machine happens to hold. A loopback listener is reachable by nobody
        # else at all.
        try:
            if ipaddress.ip_address(bound).is_loopback:
                local_ips = []
            else:
                local_ips = [bound]
        except ValueError:
            local_ips = []
    anchor = next((a for a in public_addrs if _is_global_ip(a)), "")
    # An address the listener does not answer on is nobody's way in, and a
    # loopback listener has none at all.
    families = listen_families(bound)
    local_ips = _in_families(local_ips, families)
    public_addrs = _in_families(public_addrs, families)
    try:
        if ipaddress.ip_address(bound).is_loopback:
            public_addrs = []
    except ValueError:
        pass
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    public = confirmed if public_confirmed is None else public_confirmed

    def add(ip: str, scope: str, anc: str) -> None:
        key = (ip, scope)
        if key in seen:
            return
        seen.add(key)
        out.append({
            "transport": scheme,
            "scope": scope,
            "anchor": anc,
            "address": f"{scheme}://{_fmt_host(ip)}:{port}",
            "confirmed": public if scope == "world" else confirmed,
        })

    for ip in public_addrs:
        if _is_global_ip(ip):
            add(ip, "world", "")
    for ip in advertisable_ips(local_ips):
        if _is_global_ip(ip):
            add(ip, "world", "")
        else:
            add(ip, "lan", anchor)
    return out


def source_key(remote_ip: str | None) -> bytes | None:
    """What attempts from one address are counted against.

    An IPv6 /64 is one source: it is what a single customer is handed, and
    counting single addresses would give each of them 2^64 fresh budgets."""
    try:
        address = ipaddress.ip_address(str(remote_ip).split("%", 1)[0])
    except ValueError:
        return None
    if address.version == 6:
        mapped = address.ipv4_mapped
        if mapped is None:
            return b"net6:" + address.packed[:8]
        address = mapped
    return b"ip:" + address.packed

"""Names and addresses, for the media that run over IP.

Two rules, and every socket transport goes through here so that both hold in
one place:

* **A name is looked up off the event loop, bounded, and never on asyncio's
  default executor.** A resolver that answers in five seconds must cost the dial
  that asked, not every link the node holds. ``getaddrinfo`` cannot be
  cancelled, so a lookup runs in a daemon thread its caller walks away from; one
  name is looked up once however many callers want it, and only
  ``DNS_LOOKUPS_MAX`` run at a time. Names arrive in peers' addresses, so both
  bounds are against somebody announcing dead ones.
* **A socket is only ever handed a numeric address.** ``sendto`` and
  ``connect`` resolve a name themselves, on the loop, and asyncio answers an
  address it cannot encode — a port above 65535 — by closing the socket.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import ipaddress
import os
import socket
import threading

from ..ip_utils import _fmt_host, gossip_address_ok, split_host_port
from ..mesh.constants import DNS_ADDRESSES_MAX, DNS_LOOKUPS_MAX, DNS_TIMEOUT


class ResolveError(OSError):
    """A host name that gave no address, phrased for whoever typed it."""


_lock = threading.Lock()
_lookups: dict[tuple, concurrent.futures.Future] = {}


def host_port(address: str, *, listening: bool = False) -> tuple[str, int]:
    """Split ``host:port`` (IPv6-safe). ValueError on anything a socket would
    refuse; port 0, "any free one", only means something to a listener."""
    parts = split_host_port(address)
    if parts is None:
        raise ValueError(f"invalid address: {address!r}")
    host, port = parts
    if not host and not listening:
        raise ValueError(f"no host in {address!r}")
    if not (port.isascii() and port.isdigit() and len(port) <= 5):
        raise ValueError(f"invalid port in {address!r}")
    number = int(port)
    if number > 65535 or (number == 0 and not listening):
        raise ValueError(f"invalid port in {address!r}")
    return host, number


def numeric(host, port) -> tuple[int, tuple] | None:
    """``(family, socket address)`` for a literal IP and a port a datagram can
    be sent to, or None. Never resolves, never raises: the pair may come from a
    peer."""
    if (not isinstance(host, str) or isinstance(port, bool)
            or not isinstance(port, int) or not 0 < port < 65536):
        return None
    bare, _, scope = host.partition("%")
    try:
        address = ipaddress.ip_address(bare)
    except ValueError:
        return None
    if getattr(address, "ipv4_mapped", None) is not None:
        address = address.ipv4_mapped
    if (address.is_unspecified or address.is_multicast
            or str(address) == "255.255.255.255"):
        return None                 # one host is meant, never a crowd
    if address.version == 4:
        return None if scope else (socket.AF_INET, (str(address), port))
    index = 0
    if scope:
        try:
            index = int(scope) if scope.isascii() and scope.isdigit() \
                else socket.if_nametoindex(scope)
        except (OSError, ValueError):
            return None
        if not 0 < index < 2 ** 32:
            return None
    return socket.AF_INET6, (str(address), port, 0, index)


def canonical(addr) -> tuple[str, int]:
    """One spelling per remote, whatever socket it was seen on: an IPv4 host
    seen by a dual-stack IPv6 socket is its IPv4 self, and an IPv6 one is a
    ``(host, port)`` pair rather than the kernel's four-tuple. The scope is kept
    where it tells two hosts apart — on a link-local address."""
    if ":" not in addr[0]:
        return addr[0], addr[1]
    return _canonical_v6(tuple(addr))


@functools.lru_cache(maxsize=1024)      # asked once per datagram received
def _canonical_v6(addr: tuple) -> tuple[str, int]:
    host, port = addr[0], addr[1]
    host, _, named = host.partition("%")
    try:
        address = ipaddress.IPv6Address(host)
    except ValueError:
        return host, port
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped), port
    scope = (addr[3] if len(addr) > 3 else 0) or named
    if scope and address.is_link_local:
        return f"{address}%{scope}", port
    return str(address), port


def _start_lookup(host: str, family: int) -> concurrent.futures.Future:
    key = (host.lower(), family)
    with _lock:
        running = _lookups.get(key)
        if running is not None:
            return running
        if len(_lookups) >= DNS_LOOKUPS_MAX:
            raise ResolveError(f"could not resolve {host!r}: too many names "
                               "are being looked up already")
        future: concurrent.futures.Future = concurrent.futures.Future()
        # Running from the start: one caller giving up must not cancel the
        # lookup for the others waiting on it.
        future.set_running_or_notify_cancel()
        _lookups[key] = future

    def _worker() -> None:
        result, error = None, None
        try:
            result = socket.getaddrinfo(host, 0, family=family,
                                        type=socket.SOCK_STREAM)
        except Exception as exc:        # UnicodeError too: a name IDNA refuses
            error = exc
        with _lock:
            _lookups.pop(key, None)
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    try:
        threading.Thread(target=_worker, name="nmesh-dns", daemon=True).start()
    except RuntimeError as exc:         # the machine is out of threads
        with _lock:
            _lookups.pop(key, None)
        future.set_exception(exc)
    return future


async def resolve(host: str, port: int, *, family: int = socket.AF_UNSPEC,
                  timeout: float = DNS_TIMEOUT) -> list[tuple[int, tuple]]:
    """The addresses behind ``host``: ``[(family, socket address), …]``, in the
    resolver's order, never empty. :class:`ResolveError` otherwise. A literal
    address is answered at once, without a thread."""
    if host == "":
        flags = socket.AI_PASSIVE | socket.AI_NUMERICHOST
        found = socket.getaddrinfo(None, port, family, socket.SOCK_STREAM, 0, flags)
    else:
        try:
            found = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM, 0,
                                       socket.AI_NUMERICHOST)
        except (OSError, UnicodeError):
            found = None                # a name, or no literal of that family
    if found is None:
        try:
            found = await asyncio.wait_for(
                asyncio.wrap_future(_start_lookup(host, family)), timeout)
        except asyncio.TimeoutError:
            raise ResolveError(f"could not resolve {host!r}: no answer in "
                               f"{timeout:g} s") from None
        except ResolveError:
            raise
        except (OSError, UnicodeError, RuntimeError) as exc:
            reason = getattr(exc, "strerror", None) or str(exc)
            raise ResolveError(f"could not resolve {host!r}: {reason}") from exc
    out: list[tuple[int, tuple]] = []
    for kind, _type, _proto, _name, sockaddr in found:
        if kind not in (socket.AF_INET, socket.AF_INET6):
            continue
        entry = (kind, (sockaddr[0], port, *sockaddr[2:]))
        if entry not in out:
            out.append(entry)
        if len(out) >= DNS_ADDRESSES_MAX:
            break
    if not out:
        raise ResolveError(f"could not resolve {host!r}: no usable address")
    return out


async def pinned(uri: str, our_networks) -> str | None:
    """An address a peer named, ready to dial: a name replaced by one of its
    addresses that `gossip_address_ok` takes, or None if it has none.

    Dial what this returns, never the name again: whoever holds the name may
    answer the second lookup with an address of our own network."""
    if not gossip_address_ok(uri, our_networks):
        return None
    scheme, _, rest = uri.partition("://")
    try:
        host, port = host_port(rest)
    except ValueError:
        return uri                      # not an address of IP
    if numeric(host, port) is not None:
        return uri
    try:
        found = await resolve(host, port)
    except OSError:
        return None
    for _family, sockaddr in found:
        there = f"{scheme}://{_fmt_host(literal(sockaddr))}:{port}"
        if gossip_address_ok(there, our_networks):
            return there
    return None


def literal(sockaddr: tuple) -> str:
    """The host of a socket address, spelled so asyncio finds it again."""
    host = sockaddr[0]
    if len(sockaddr) > 3 and sockaddr[3] and "%" not in host:
        return f"{host}%{sockaddr[3]}"
    return host


def source_key(host: str) -> str:
    """Who a per-source limit counts ``host`` as. An IPv6 customer is handed a
    whole /64, so an address there identifies nobody."""
    host = canonical((host, 0))[0].split("%", 1)[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if address.version == 4:
        return host
    return str(ipaddress.ip_network((address, 64), strict=False))


#: On Windows SO_REUSEADDR lets a second process take a port that is in use,
#: which is the failure a listener has to report rather than cause.
REUSE_ADDRESS = os.name == "posix"

"""
Which addresses are ours: a learnt address keeps its source and its proof.

An address of this node used to be a string in one list and "somebody reached
us" a flag beside it, with nothing tying the two together. So the flag survived
a change of port, vanished when STUN answered from another port, and vouched for
whatever address a peer had put in the list — including the peer's own.

Here an address outside this machine's interfaces is held once **per source**
(an HTTPS probe, STUN, each peer that saw us, the operator), so no source can
fill the table, and a proof is held separately, for exactly what was tried: one
scheme, one port, one address, dialled back by one node at one moment. Both
expire.

Two rules decide what may be announced:

* **an address is vouched for** when something other than one peer's word says
  it is ours: a probe of our own, the operator, or two peers on two different
  networks. A single peer naming somebody else's address convinces nobody;
* **it is announced as public** only while a live proof covers it.

Nothing here touches a socket or a clock of its own, and every table is bounded.
"""
from __future__ import annotations

import ipaddress
import struct
import time
from collections import OrderedDict

from .mesh.constants import (
    _CONFIGURED_ADDRS_MAX, _MAX_EXTRA_ADDRS, _OWN_ADDR_NEWS_GAP, _OWN_ADDR_TTL,
    _PROOF_DENIALS, _PROOF_TTL, _PROOFS_MAX)
from .ip_utils import _fmt_host, is_global_ip, split_host_port

HTTP = "http"                 # what an HTTPS service saw us come from
STUN = "stun"                 # what a STUN server saw
PEER = "peer"                 # what one peer says it saw
CONFIGURED = "configured"     # what the operator wrote

_MAX_SCHEME = 16
_MAX_IP_TEXT = 45


def plain_ip(text) -> str:
    """``text`` as one canonical IP address, or ``""``. A v4-mapped v6 address
    is the v4 one it stands for: a dual-stack socket reports every IPv4 peer
    that way, and read as IPv6 it would prove the wrong family."""
    if not isinstance(text, str) or len(text) > 64:
        return ""
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0].strip("[]"))
    except ValueError:
        return ""
    mapped = getattr(ip, "ipv4_mapped", None)
    return str(mapped if mapped is not None else ip)


def family_of(ip: str) -> int:
    """4 or 6; 0 for anything that is not an address."""
    try:
        return ipaddress.ip_address(ip).version
    except ValueError:
        return 0


def network_of(ip) -> str:
    """The network a witness speaks from, coarse on purpose: two identities on
    one machine, or in one rented block, are one witness."""
    text = plain_ip(ip)
    if not is_global_ip(text):
        return "local"
    prefix = 24 if family_of(text) == 4 else 48
    return str(ipaddress.ip_network(f"{text}/{prefix}", strict=False))


def on_our_site(ip: str, local_ips, external) -> bool:
    """Is a globally routable ``ip`` nevertheless on our own networks?

    In IPv6 the laptop beside us has a global address too, so "global" does not
    mean "came from the internet": a home prefix is shared by every machine of
    the house, and is commonly a /56. In IPv4 the case is an address that is
    ours, which is what a router looping our own traffic back shows."""
    if ip in external:
        return True
    if family_of(ip) != 6:
        return ip in local_ips
    site = ipaddress.ip_network(f"{ip}/56", strict=False)
    return any(family_of(plain_ip(own)) == 6
               and ipaddress.ip_address(plain_ip(own)) in site
               for own in local_ips)


# -- the answer to a reachability probe -------------------------------------
#
# scheme length(1) | reachable(1) | scheme | [port(2) | address dialled]
#
# The part in brackets is new. An older node stops reading after the scheme, and
# its own answers end there, so both directions keep working.

def encode_reach_answer(scheme: str, ok: bool, port: int, dialled: str) -> bytes:
    name = scheme.encode("ascii")
    return (struct.pack("!BB", len(name), 1 if ok else 0) + name
            + struct.pack("!H", port) + dialled.encode("ascii"))


def decode_reach_answer(payload: bytes):
    """``(scheme, ok, port, dialled)``, or ``None``. ``port`` is 0 and
    ``dialled`` empty when the answer does not say — an older node's."""
    if len(payload) < 3:
        return None
    size, ok = payload[0], payload[1] == 1
    if not 1 <= size <= _MAX_SCHEME or len(payload) < 2 + size:
        return None
    try:
        scheme = payload[2:2 + size].decode("ascii")
        rest = payload[2 + size:]
        if len(rest) > 2 + _MAX_IP_TEXT:
            return scheme, ok, 0, ""
        dialled = plain_ip(rest[2:].decode("ascii"))
    except UnicodeDecodeError:
        return None
    if not dialled:             # not said, or not an address
        return scheme, ok, 0, ""
    return scheme, ok, struct.unpack("!H", rest[:2])[0], dialled


class _Seen:
    __slots__ = ("ip", "until", "network", "news_at")

    def __init__(self, ip, until, network, news_at):
        self.ip, self.until, self.network = ip, until, network
        self.news_at = news_at


class _Proof:
    __slots__ = ("at", "by", "local", "denied")

    def __init__(self, at, by, local):
        self.at = at            # when it was last established
        self.by = by            # who dialled us back
        self.local = local      # the interface address the path ended on
        self.denied = set()     # networks that have since failed to


class OwnAddresses:
    """What this node knows about its addresses, and how it knows it."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._seen: OrderedDict[tuple, _Seen] = OrderedDict()
        self._proofs: OrderedDict[tuple, _Proof] = OrderedDict()
        self._configured: list[tuple[str, int | None]] = []
        self._revision = 0
        self._next_expiry = float("inf")

    # -- learning -----------------------------------------------------------

    def learn(self, ip: str, source: str, *, by: bytes = b"",
              network: str = "") -> bool:
        """Remember that ``source`` says we are at ``ip``. True when that is
        news worth acting on: an address nothing here knew, from a source that
        has not just brought another one.

        One slot per source. What it said before is replaced, never added to."""
        ip = plain_ip(ip)
        if not is_global_ip(ip):
            return False            # says nothing about the internet
        known = self.knows(ip)      # and drops what has expired
        now = self._clock()
        key = (source, by if source == PEER else family_of(ip))
        before = self._seen.pop(key, None)
        if source == PEER:
            peers = [k for k in self._seen if k[0] == PEER]
            for old in peers[:max(0, len(peers) - _MAX_EXTRA_ADDRS + 1)]:
                del self._seen[old]
        quiet = before is not None and now - before.news_at < _OWN_ADDR_NEWS_GAP
        news = not known and not (source == PEER and quiet)
        self._seen[key] = _Seen(ip, now + _OWN_ADDR_TTL, network,
                                now if news or before is None else before.news_at)
        if before is None or before.ip != ip or before.network != network:
            if before is not None and before.ip != ip and source != PEER:
                self._moved(before.ip)
            self._bind(family_of(ip))
            self._changed()
        else:
            self._reschedule()
        return news

    def _moved(self, old: str) -> None:
        """A probe of ours says we left ``old``: nothing proved about it holds,
        and whoever still names it is repeating what was true before."""
        for key in [k for k, s in self._seen.items() if s.ip == old]:
            del self._seen[key]
        family = family_of(old)
        for key in [k for k in self._proofs
                    if k[2] == family and k[3] in (old, "")]:
            del self._proofs[key]

    def _bind(self, family: int) -> None:
        """A proof that arrived before we knew our address takes it now."""
        ip = self._best(family)
        if not ip:
            return
        for key in [k for k in self._proofs if k[2] == family and not k[3]]:
            self._proofs.setdefault(key[:3] + (ip,), self._proofs[key])
            del self._proofs[key]

    def configure(self, entries) -> None:
        """The operator's word: ``[(host, port or None), …]``."""
        self._configured = list(entries)[:_CONFIGURED_ADDRS_MAX]
        self._changed()

    def interfaces_changed(self, before, after) -> bool:
        """The machine's own addresses moved. True when a proof fell with them.

        A container bridge coming up changes the list and proves nothing wrong.
        What a proof rests on is the interface the path ends on: that address
        gone, the router forwards to nobody."""
        gone = set(before) - set(after)
        lost = [k for k, p in self._proofs.items()
                if (p.local and p.local in gone) or k[3] in gone]
        for key in lost:
            del self._proofs[key]
        if lost:
            for key in [k for k in self._seen if k[0] == PEER]:
                del self._seen[key]
            self._changed()
        return bool(lost)

    # -- proving ------------------------------------------------------------

    def prove(self, scheme: str, port: int, family: int, *, ip: str = "",
              by: bytes = b"", local_ips=()) -> bool:
        """``by`` dialled us back there. True when nothing proved it before."""
        self._purge()
        ip = plain_ip(ip) or self._best(family, local_ips)
        key = (scheme, port, family, ip)
        new = key not in self._proofs
        local = next((a for a in local_ips if family_of(plain_ip(a)) == family), "")
        self._proofs.pop(key, None)
        while len(self._proofs) >= _PROOFS_MAX:
            self._proofs.popitem(last=False)
        self._proofs[key] = _Proof(self._clock(), by, local)
        if new:
            self._changed()
        else:
            self._reschedule()
        return new

    def deny(self, scheme: str, port: int, family: int, *, ip: str = "",
             network: str = "") -> bool:
        """Somebody we asked could not reach us. True when that withdrew a
        proof. One "no" is one node's trouble, or its malice; it takes
        `_PROOF_DENIALS` different networks since the last success."""
        self._purge()
        ip = plain_ip(ip)
        withdrawn = False
        for key, proof in list(self._proofs.items()):
            if key[:3] != (scheme, port, family) or (ip and key[3] not in (ip, "")):
                continue
            proof.denied.add(network)
            if len(proof.denied) >= _PROOF_DENIALS:
                del self._proofs[key]
                withdrawn = True
        if withdrawn:
            self._changed()
        return withdrawn

    def keep_only(self, targets) -> None:
        """Forget what was proved about a port nothing listens on any more."""
        wanted = set(targets)
        stale = [k for k in self._proofs if k[:2] not in wanted]
        for key in stale:
            del self._proofs[key]
        if stale:
            self._changed()

    def proof_age(self, scheme: str, port: int, family: int,
                  local_ips=()) -> float | None:
        """Seconds since this was last proved, ``None`` if it is not.

        A proof about an address nothing vouches for does not count: the node
        that named it would otherwise have us stop asking anybody else."""
        self._purge()
        ages = [self._clock() - p.at for k, p in self._proofs.items()
                if k[:3] == (scheme, port, family)
                and (not k[3] or k[3] in local_ips or self.vouched(k[3]))]
        return min(ages) if ages else None

    def is_proved(self, scheme: str, port: int, ip: str, local_ips=()) -> bool:
        self._purge()
        ip = plain_ip(ip)
        return bool(ip) and (self.vouched(ip) or ip in local_ips) and any(
            k[:2] == (scheme, port) and (k[3] == ip or (
                not k[3] and ip == self._best(k[2], local_ips)))
            for k in self._proofs)

    # -- reading ------------------------------------------------------------

    def knows(self, ip: str) -> bool:
        self._purge()
        return any(s.ip == ip for s in self._seen.values()) or any(
            host == ip for host, _port in self._configured)

    def vouched(self, ip: str) -> bool:
        """Does something better than one peer's word say this is ours?"""
        if any(host == ip for host, _port in self._configured):
            return True
        networks = set()
        for (source, _by), seen in self._seen.items():
            if seen.ip == ip:
                if source != PEER:
                    return True
                networks.add(seen.network)
        return len(networks) >= 2

    def external(self) -> list[str]:
        """Every address some source gives us, our own probes first."""
        self._purge()
        out: list[str] = []
        for own_probe in (True, False):
            for (source, _by), seen in self._seen.items():
                if (source != PEER) is own_probe and seen.ip not in out:
                    out.append(seen.ip)
        return out

    def seen_by(self, by: bytes) -> str:
        """The address this peer says it sees us at, or ``""``."""
        self._purge()
        seen = self._seen.get((PEER, by))
        return seen.ip if seen is not None else ""

    def _best(self, family: int, local_ips=()) -> str:
        """The address of this family a stranger would dial, as far as we know:
        what the operator wrote, then a global one an interface holds."""
        for host, _port in self._configured:
            if family_of(host) == family and is_global_ip(host):
                return host
        for ip in local_ips:
            if family_of(plain_ip(ip)) == family and is_global_ip(plain_ip(ip)):
                return plain_ip(ip)
        return next((ip for ip in self.external()
                     if family_of(ip) == family and self.vouched(ip)), "")

    def proved_external(self, scheme: str, port: int) -> list[str]:
        """The discovered addresses this listener may be announced at."""
        return [ip for ip in self.external() if self.is_proved(scheme, port, ip)]

    def configured_uris(self, scheme: str, port: int) -> list[str]:
        """The operator's addresses, as this listener's.

        A host on its own is that host at the listener's own port, for every
        medium. A port is what the outside sees for TCP: a router's rule names
        one protocol, and there is no telling which UDP port goes with it."""
        out = []
        for host, given in self._configured:
            if given is not None and scheme != "tcp":
                continue
            out.append(f"{scheme}://{_fmt_host(host)}:{given or port}")
        return out

    def configured_port(self, scheme: str) -> int | None:
        """The port the outside sees, when the operator said it differs."""
        if scheme != "tcp":
            return None
        return next((port for _host, port in self._configured
                     if port is not None), None)

    def describe(self) -> list[dict]:
        """Every address, where it came from and what proves it — for a person."""
        self._purge()
        now = self._clock()
        rows = [{"address": host, "port": port, "source": CONFIGURED,
                 "by": "", "vouched": True, "proofs": self._proof_rows(host, now)}
                for host, port in self._configured]
        for (source, by), seen in self._seen.items():
            rows.append({"address": seen.ip, "port": None, "source": source,
                         "by": by.hex() if source == PEER else "",
                         "vouched": self.vouched(seen.ip),
                         "proofs": self._proof_rows(seen.ip, now)})
        return rows

    def _proof_rows(self, ip: str, now: float) -> list[dict]:
        return [{"scheme": k[0], "port": k[1], "age": now - p.at,
                 "by": p.by.hex()} for k, p in self._proofs.items() if k[3] == ip]

    # -- time ---------------------------------------------------------------

    @property
    def revision(self) -> int:
        """Moves whenever an answer above may have. What a cache compares."""
        self._purge()
        return self._revision

    def _changed(self) -> None:
        self._revision += 1
        self._reschedule()

    def _reschedule(self) -> None:
        self._next_expiry = min(
            [s.until for s in self._seen.values()]
            + [p.at + _PROOF_TTL for p in self._proofs.values()],
            default=float("inf"))

    def _purge(self) -> None:
        now = self._clock()
        if now < self._next_expiry:
            return
        for key in [k for k, s in self._seen.items() if s.until <= now]:
            del self._seen[key]
        for key in [k for k, p in self._proofs.items()
                    if p.at + _PROOF_TTL <= now]:
            del self._proofs[key]
        self._changed()


def parse_configured(text: str) -> list[tuple[str, int | None]]:
    """The ``public_address`` setting as ``[(host, port or None), …]``. The text
    has passed `config`; an entry that would not is dropped, not guessed at."""
    out: list[tuple[str, int | None]] = []
    for item in (text or "").split(","):
        item = item.strip()
        if plain_ip(item):
            entry = (plain_ip(item), None)
        else:
            pair = split_host_port(item)
            if pair is None:
                entry = (item, None)
            elif (len(pair[1]) <= 5 and pair[1].isascii() and pair[1].isdigit()
                  and 0 < int(pair[1]) < 65536):
                entry = (plain_ip(pair[0]) or pair[0], int(pair[1]))
            else:
                continue
        if entry[0] and entry not in out:
            out.append(entry)
    return out[:_CONFIGURED_ADDRS_MAX]

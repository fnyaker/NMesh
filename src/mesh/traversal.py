"""
A direct link between two nodes that nobody can dial (AGENTS.md §3: NAT traversal).

Each behind a box that lets in only answers, they **meet**: over the end-to-end
session they already have through some relay, each tells the other where it may be
found; both send small datagrams there at once, from the socket the UDP listener
owns; and one of them opens an ordinary sealed link by the way that turned out to
work in both directions. The relay carries a session like any other and knows
nothing of it. The messages, the datagrams and their bounds are
:mod:`src.proto2.meeting`; here are the socket, the clock and the link.

Nothing runs while no meeting is under way, and nothing keeps a box's port open
"just in case": a link has its own keepalive, and a meeting asks where we are seen
from at the moment it needs to know.
"""
from __future__ import annotations

import asyncio
import functools
import socket
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from .. import own_addresses
from ..ip_utils import (advertisable_ips, bounded_getaddrinfo, is_global_ip,
                        is_wildcard, on_a_network_of, source_key)
from ..node_id import NodeID
from ..own_addresses import family_of, plain_ip
from ..proto2 import meeting as meet
from ..proto2 import sessions as table
from ..proto2 import wire
from ..proto2.meeting import Address, Candidate, Kind, Role
from ..proto2.sessions import _Rate
from ..proto2.wire import Refused
from ..stun import (DEFAULT_STUN_SERVERS, _build_binding_request,
                    _parse_binding_response)
from .constants import (V2_EXCHANGE_SECONDS, V2_MEET_AGAIN, V2_MEET_AGAIN_MAX,
                        V2_MEET_ASKS, V2_MEET_PER_PEER, V2_MEET_SECONDS,
                        V2_MEET_TOTAL, V2_MEETINGS, V2_MEETINGS_ANSWERED,
                        V2_OUTSIDE_PER_SOURCE, V2_OUTSIDE_SECONDS,
                        V2_OUTSIDE_TOTAL, V2_OUTSIDE_WINDOW, _MAX_PEERS,
                        _PUNCH_KICK_COUNT, _PUNCH_KICK_INTERVAL)
from .invites import _endpoint, _spelled

_STUN_COOKIE = b"\x21\x12\xa4\x42"
_SESSION_SECONDS = 6.0          # to have a session with the node to meet
_ASK_GAP = 1.0                  # between two copies of a MEET
_PLACES = 2                     # ask this many who sees us, at different addresses
_PLACE_SECONDS = 1.0            # for members to answer; then the STUN servers
_STUN_SECONDS = 2.0
_REPEAT, _COPIES = 0.2, 4       # a question lost is asked again after this
_FAILED_MAX = 256


@dataclass(eq=False)
class _Meeting:
    """One under way with ``peer``. ``done`` outlives it when the other end's own
    meeting takes its place: whoever waits, waits for a link and not for this."""
    peer: NodeID
    role: Role
    probing: meet.Probing
    secret: bytes = field(default=b"", repr=False)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    theirs: tuple[Candidate, ...] | None = None
    reply: bytes = b""
    repeats: int = 0
    linked: bool = False
    since: float = field(default_factory=time.monotonic)


class _Asked:
    """A question on its way: to whom, and what they saw."""

    __slots__ = ("place", "data", "seen")

    def __init__(self, place: Address, data: bytes) -> None:
        self.place, self.data, self.seen = place, data, None


class TraversalMixin:
    """The part of ``MeshNode`` that gets through the boxes."""

    def _init_traversal(self) -> None:
        self._punch_enabled = True
        self._punch_stats = {"attempted": 0, "completed": 0, "failed": 0}
        self._meetings: dict[NodeID, _Meeting] = {}
        self._meet_rate = _Rate(V2_MEET_PER_PEER, 60.0)
        self._meet_rate_all = _Rate(V2_MEET_TOTAL, 60.0)
        # Nodes a meeting failed with -> (times in a row, not again before).
        self._meet_failed: OrderedDict[NodeID, tuple[int, float]] = OrderedDict()
        # What a STUN server may be asked; emptied by `stun = false`.
        self._stun_servers: tuple = tuple(DEFAULT_STUN_SERVERS)
        self._outside_lock = asyncio.Lock()
        self._outside_seen: tuple[Address, ...] = ()
        self._outside_until = 0.0
        self._outside_asked: dict[bytes, _Asked] = {}       # by number
        self._outside_told: dict[bytes, int] = {}           # by source, this window
        self._outside_window = 0.0

    # -- the way in ---------------------------------------------------------

    async def _meet(self, target: NodeID, timeout: float):
        """A link to ``target``, or None. The meeting goes on past ``timeout``:
        its link is worth having even if nobody waits for it any more."""
        link = self._link_to(target)
        going = self._meetings.get(target)
        if link is not None:
            return link
        if going is None:
            going = self._begin_meeting(target)
        if going is None:
            return None
        try:
            async with asyncio.timeout(max(0.0, timeout)):
                await going.done.wait()
        except TimeoutError:
            pass
        return self._link_to(target)

    def _begin_meeting(self, target: NodeID) -> _Meeting | None:
        now = time.monotonic()
        if (not self._punch_enabled or self._udp_server is None
                or target == self._id or len(self._meetings) >= V2_MEETINGS
                or now < self._meet_failed.get(target, (0, now))[1]
                or self._speaks_v1_only(target)
                or not self._may_be_v2_member(target.raw)):
            return None
        secret, name = wire.random(meet.SECRET_LEN), wire.random(meet.ID_LEN)
        going = _Meeting(target, Role.ASKER,
                         meet.Probing(name, secret, Role.ASKER), secret)
        self._start_meeting(going, self._ask_to_meet(going))
        return going

    def _start_meeting(self, going: _Meeting, work) -> None:
        self._meetings[going.peer] = going
        self._punch_stats["attempted"] += 1
        going.task = asyncio.create_task(work)
        going.task.add_done_callback(functools.partial(self._meeting_over, going))

    def _meeting_over(self, going: _Meeting, task: asyncio.Task) -> None:
        why = None                          # replaced, or the node moved or stops
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                self._note_fault("a meeting", exc)
            why = task.result() if exc is None else "a fault of ours"
        if self._meetings.get(going.peer) is going:
            del self._meetings[going.peer]
            going.done.set()
        if why is not None:
            self._note_met(going, why)

    def _note_met(self, going: _Meeting, why: str) -> None:
        """``why`` it failed, or empty."""
        node = going.peer
        if not why:
            self._meet_failed.pop(node, None)
            self._punch_stats["completed"] += 1
        else:
            self._punch_stats["failed"] += 1
            times = self._meet_failed.pop(node, (0, 0.0))[0]
            while len(self._meet_failed) >= _FAILED_MAX:
                self._meet_failed.popitem(last=False)
            self._meet_failed[node] = times + 1, time.monotonic() + min(
                V2_MEET_AGAIN_MAX, V2_MEET_AGAIN * 2 ** min(times, 8))
        self.log("met through the boxes" if not why else "no direct way found",
                 source="network", topic="reach", node=self._short_id(node),
                 why=why, asked=going.role == Role.ASKER,
                 addresses=going.probing.tried, probes=going.probing.probes,
                 seconds=round(time.monotonic() - going.since, 2))
        self._note_change("reach")

    # -- the two sides --------------------------------------------------------

    async def _ask_to_meet(self, going: _Meeting) -> str:
        reached, mine = await asyncio.gather(
            self._reach_session(going.peer, _SESSION_SECONDS),
            self._our_candidates(going.peer))
        if not reached:
            return "no session with it"
        if not mine:
            return "no address to give it"
        message = meet.Meet(going.probing.meeting, going.secret, mine).pack()
        for _copy in range(V2_MEET_ASKS):
            going.wake.clear()
            try:
                await self._send_in_session(going.peer, table.MEETING, message)
            except table.NoSession:
                return "the session ended"
            async with _at_most(_ASK_GAP):
                while going.theirs is None and not going.linked:
                    await going.wake.wait()
                    going.wake.clear()
            if going.theirs is not None or going.linked:
                return await self._find_way(going, mine)
        return "it did not answer"

    async def _answer_meeting(self, going: _Meeting) -> str:
        mine = await self._our_candidates(going.peer)
        going.reply = meet.MeetReply(going.probing.meeting, mine).pack()
        await self._send_reply(going)
        return await self._find_way(going, mine)

    async def _send_reply(self, going: _Meeting) -> None:
        try:
            await self._send_in_session(going.peer, table.MEETING, going.reply,
                                        blocking=False)
        except table.NoSession:
            pass                            # they ask again, on a new one

    async def _find_way(self, going: _Meeting, mine) -> str:
        """Send and listen until a way is found, then open the link or see it
        come. The larger id opens: both opening would race two links to one."""
        probing, opens = going.probing, self._id.raw > going.peer.raw
        now = time.monotonic()
        probing.aim(meet.worth_trying(
            going.theirs or (), mine, is_global=is_global_ip,
            is_near=self._is_near), now)
        until, found = now + V2_MEET_SECONDS, False
        while not going.linked and (now := time.monotonic()) < until:
            going.wake.clear()
            if probing.way is not None and not found:
                found, until = True, now + V2_EXCHANGE_SECONDS
                if opens:
                    return await self._open_met(going, probing.way)
            for address, data in probing.due(now):
                self._send_datagram(data, address)
            due = probing.next_at()
            async with _at_most((until if due is None else min(due, until)) - now):
                await going.wake.wait()
        if going.linked:
            return ""
        return ("the way was found and no link came" if found
                else "no datagram got through both ways")

    async def _open_met(self, going: _Meeting, address: Address) -> str:
        if len(self._peers) >= _MAX_PEERS or self._udp_server is None:
            return "no room for a link"
        if self._udp_server.holds(address):
            return "a link to that address exists"
        transport = self._udp_server.adopt(address)
        if transport is None:
            return "no room for a link"
        peer = self._new_peer(transport, is_client_side=True)
        peer.expected_id, peer.met = going.peer, True
        peer.remote_addr = _spelled("udp", *address)
        self._peers.append(peer)
        try:
            async with _at_most(V2_EXCHANGE_SECONDS):
                await peer.start(self._handle_packet)
                for kick in range(_PUNCH_KICK_COUNT):
                    if (going.linked or peer.received_challenge is not None
                            or transport.is_closed() or not transport.keepalive()):
                        break
                    going.wake.clear()
                    async with _at_most(_PUNCH_KICK_INTERVAL):
                        await going.wake.wait()
                while not going.linked and peer in self._peers:
                    going.wake.clear()
                    async with _at_most(0.2):
                        await going.wake.wait()
        finally:
            if peer.authenticated_id is None:
                self._spawn_closing(self._safe_stop_peer(
                    peer, "the node to meet did not answer there"))
        return "" if going.linked else "the way was found and no link came"

    def _note_meeting_link_up(self, peer) -> None:
        """Any link to the node ends the meeting: it was for that."""
        going = self._meetings.get(peer.authenticated_id)
        if going is not None:
            going.linked = True
            going.wake.set()

    def _meeting_sources(self) -> set[bytes]:
        """Where the node we are meeting proved to be: its link is expected."""
        return {source_key(g.probing.way[0]) for g in self._meetings.values()
                if g.probing.way is not None}

    # -- what a session brings ----------------------------------------------

    def _on_meeting(self, src: NodeID, _kh: bytes, data: bytes) -> None:
        """From a receive loop: nothing here waits."""
        if not self._punch_enabled or self._udp_server is None:
            return
        try:
            message = meet.read_message(data)
        except Refused:
            return
        going = self._meetings.get(src)
        same = going is not None and going.probing.meeting == message.meeting
        if isinstance(message, meet.MeetReply):
            if same and going.role == Role.ASKER and going.theirs is None:
                going.theirs = message.candidates
                going.wake.set()
            return
        if same:
            # The answer was lost, or is on its way.
            if going.reply and going.repeats < V2_MEET_ASKS:
                going.repeats += 1
                self._spawn_bounded(self._send_reply(going))
            return
        # Both asked at once: the larger id's meeting is the one that is held.
        if (going is not None and going.role == Role.ASKER
                and self._id.raw > src.raw):
            return
        now = time.monotonic()
        answered = sum(g.role == Role.ANSWERER and g is not going
                       for g in self._meetings.values())
        if (answered >= V2_MEETINGS_ANSWERED
                or going is None and len(self._meetings) >= V2_MEETINGS
                or self._meet_rate.full(src.raw, now)
                or self._meet_rate_all.full(b"", now)):
            self._log_throttled("meetings", "a meeting refused: too many",
                                source="network", topic="reach",
                                node=self._short_id(src))
            return
        self._meet_rate.purge(now)
        self._meet_rate.add(src.raw, now)
        self._meet_rate_all.add(b"", now)
        answer = _Meeting(src, Role.ANSWERER, meet.Probing(
            message.meeting, message.secret, Role.ANSWERER),
            theirs=message.candidates)
        if going is not None:
            answer.done = going.done
        self._start_meeting(answer, self._answer_meeting(answer))
        if going is not None:
            going.task.cancel()

    # -- datagrams that belong to no link -------------------------------------

    def _send_datagram(self, data: bytes, address: Address) -> None:
        if self._udp_server is not None:
            self._udp_server.send_raw(data, address)

    def handle_udp_datagram(self, data: bytes, addr: Address) -> None:
        """What arrived on the listener's socket and is not a link's. From
        anybody: until its tag or its number is checked it proves nothing."""
        magic = data[:4]
        try:
            if magic == meet.PROBE_MAGIC:
                self._on_probe_datagram(data, addr)
            elif magic == meet.OUTSIDE_MAGIC:
                if meet.is_ask(data):
                    self._tell_outside(meet.read_ask(data), addr)
                else:
                    self._outside_answer(*meet.read_outside(data), addr)
            elif data[4:8] == _STUN_COOKIE and len(data) >= 20:
                number = bytes(data[8:20])
                seen = (_parse_binding_response(data, number)
                        if number in self._outside_asked else None)
                if seen is not None and self._outside_answer(number, seen, addr):
                    self._own.learn(seen[0], own_addresses.STUN)
        except Refused:
            pass

    def _on_probe_datagram(self, data: bytes, addr: Address) -> None:
        name = meet.meeting_of(data)
        going = next((g for g in self._meetings.values()
                      if g.probing.meeting == name), None)
        if going is None or not self._punch_enabled:
            return
        answer = going.probing.on_datagram(data, addr, time.monotonic())
        if answer is not None:
            self._send_datagram(answer, addr)
        going.wake.set()

    # -- where we are seen from -----------------------------------------------

    def _tell_outside(self, number: bytes, addr: Address) -> None:
        """Say to whoever asks what address they have. Shorter than the question,
        so a forged source is no gain; counted all the same."""
        now = time.monotonic()
        if now - self._outside_window >= V2_OUTSIDE_WINDOW:
            self._outside_window = now
            self._outside_told.clear()
        source = source_key(addr[0]) or b""
        told = self._outside_told.get(source, 0)
        if (not self._punch_enabled or told >= V2_OUTSIDE_PER_SOURCE
                or sum(self._outside_told.values()) >= V2_OUTSIDE_TOTAL):
            return
        self._outside_told[source] = told + 1
        self._send_datagram(meet.tell_outside(number, addr), addr)

    def _outside_answer(self, number: bytes, seen: Address, addr: Address) -> bool:
        """Only to a question of ours, from the place it was put to."""
        asked = self._outside_asked.get(number)
        if (asked is None or asked.seen is not None or addr != asked.place
                or family_of(seen[0]) != 4 or not is_global_ip(seen[0])):
            return False
        asked.seen = seen
        return True

    async def _outside(self, target: NodeID | None = None) -> tuple[Address, ...]:
        """What two places see our listener come from, in the order they were
        asked. Kept a while when they agree: a box that gives each conversation a
        port of its own is asked again, and so is one nobody could compare."""
        async with self._outside_lock:
            if self._outside_seen and time.monotonic() < self._outside_until:
                return self._outside_seen
            seen = await self._ask_places(
                [(p, None) for p in self._member_places(target)], _PLACE_SECONDS)
            if len(seen) < _PLACES and self._stun_servers:
                seen += await self._ask_places(
                    [(p, _build_binding_request()) for p in await self._stun_places()],
                    _STUN_SECONDS, _PLACES - len(seen))
            self._outside_seen = tuple(seen)
            told = len(seen) >= _PLACES and not meet.allocates_per_destination(seen)
            self._outside_until = time.monotonic() + V2_OUTSIDE_SECONDS if told else 0.0
            return self._outside_seen

    async def _ask_places(self, questions, timeout: float,
                          wanted: int = _PLACES) -> list[Address]:
        asked = []
        for place, stun in questions:
            number = stun[8:20] if stun else wire.random(meet.NUMBER_LEN)
            one = _Asked(place, stun or meet.ask_outside(number))
            self._outside_asked[number] = one
            asked.append((number, one))
        try:
            start = again = time.monotonic()
            copies = 0
            while asked and (now := time.monotonic()) - start < timeout:
                if sum(one.seen is not None for _, one in asked) >= min(
                        wanted, len(asked)):
                    break
                if now >= again and copies < _COPIES:
                    again, copies = now + _REPEAT, copies + 1
                    for _, one in asked:
                        if one.seen is None:
                            self._send_datagram(one.data, one.place)
                await asyncio.sleep(0.01)
        finally:
            for number, _ in asked:
                self._outside_asked.pop(number, None)
        return [one.seen for _, one in asked if one.seen is not None]

    def _member_places(self, target: NodeID | None) -> list[Address]:
        """Members with a public UDP address, those we are linked to first."""
        linked = {p.authenticated_id for p in self._peers
                  if p.authenticated_id is not None}
        found: dict[str, Address] = {}
        for entry in sorted(self._routing.all_entries(),
                            key=lambda e: e.node_id not in linked):
            for uri in entry.addresses:
                parts = _endpoint(uri) if uri.startswith("udp://") else None
                if (parts is None or entry.node_id == target
                        or family_of(parts[1]) != 4 or not is_global_ip(parts[1])
                        or parts[1] in found or self._own.knows(parts[1])
                        or not self._may_be_v2_member(entry.node_id.raw)):
                    continue
                found[parts[1]] = parts[1], parts[2]
                if len(found) == _PLACES:
                    return list(found.values())
        return list(found.values())

    async def _stun_places(self) -> list[Address]:
        async def one(host: str, port: int):
            try:
                rows = await bounded_getaddrinfo(
                    host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM,
                    timeout=_STUN_SECONDS)
            except (OSError, TimeoutError, UnicodeError):
                return None
            return rows[0][4][:2] if rows else None
        rows = await asyncio.gather(*(one(*s) for s in self._stun_servers[:4]))
        return list({row[0]: row for row in rows if row is not None}.values())

    async def _our_candidates(self, target: NodeID) -> tuple[Candidate, ...]:
        bound = (self._udp_server.bound_endpoint()
                 if self._udp_server is not None else None)
        if bound is None:
            return ()
        host, port = bound
        ips = [plain_ip(ip) for ip in advertisable_ips(self._local_ips)]
        if not is_wildcard(host):
            ips = [plain_ip(host)]
        elif host == "0.0.0.0":
            ips = [ip for ip in ips if family_of(ip) == 4]
        outside = [(ip, port) for ip in ips
                   if family_of(ip) == 4 and is_global_ip(ip)]
        if not outside and (any(family_of(ip) == 4 for ip in ips) or not ips):
            outside = list(await self._outside(target)) or [
                # Nobody to ask: most boxes keep the port when they can.
                (ip, port) for ip in self._own.external()
                if family_of(ip) == 4 and self._own.vouched(ip)][:1]
        return meet.ours(
            outside, [ip for ip in ips if family_of(ip) == 6 and is_global_ip(ip)],
            [ip for ip in ips if ip and not is_global_ip(ip)], port)

    def _is_near(self, ip: str) -> bool:
        return on_a_network_of(_spelled("udp", ip, 1), self._local_ips)

    # -- the switch, the console, a change of network ---------------------------

    def _end_meetings(self) -> None:
        for going in list(self._meetings.values()):
            going.task.cancel()

    async def _stop_traversal(self) -> None:
        """The listener goes: nothing under way can end well."""
        tasks = [going.task for going in self._meetings.values()]
        self._end_meetings()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._traversal_moved()

    def _traversal_moved(self) -> None:
        """This machine is somewhere else: nothing learnt or failed there counts."""
        self._end_meetings()
        self._meet_failed.clear()
        self._outside_seen, self._outside_until = (), 0.0

    def console_set_punch_enabled(self, enabled: bool) -> bool:
        """Turn meetings on or off now. Off ends those under way, and answers
        nobody's question about their address."""
        self._punch_enabled = bool(enabled)
        if not self._punch_enabled:
            self._end_meetings()
        return self._punch_enabled

    def _traversal_status(self) -> dict:
        """For the console: whether a meeting could happen, and those that are."""
        now = time.monotonic()
        nodes = len(self._authenticated_peers())
        if not self._punch_enabled:
            reason = "hole punching is off"
        elif self._udp_server is None:
            reason = "no UDP listener — start UDP first"
        elif not nodes:
            reason = "no connected node to be introduced through"
        else:
            reason = ""
        seen = self._outside_seen
        return {
            "udp_port": self.udp_port(),
            "public_udp": "%s:%d" % seen[-1] if seen else None,
            "per_destination": (meet.allocates_per_destination(seen)
                                if len(seen) > 1 else None),
            "ready": not reason,
            "reason": reason or "ready: used when a node cannot be dialled",
            "relay_nodes": nodes,
            "stats": dict(self._punch_stats),
            "pending": [{"target": g.peer.raw.hex(), "asked": g.role == Role.ASKER,
                         "addresses": g.probing.tried, "probes": g.probing.probes,
                         "open": g.probing.way is not None, "age": now - g.since}
                        for g in self._meetings.values()],
        }


class _at_most:
    """``async with``: give up on the body after ``seconds``, without a word."""

    def __init__(self, seconds: float) -> None:
        self._timeout = asyncio.timeout(max(0.0, seconds))

    async def __aenter__(self) -> None:
        await self._timeout.__aenter__()

    async def __aexit__(self, *exc) -> bool:
        try:
            await self._timeout.__aexit__(*exc)
        except TimeoutError:
            return True
        return False


__all__ = ["TraversalMixin"]

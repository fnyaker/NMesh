"""
Getting links and keeping them: the one loop that dials in the background.

What is wanted, how urgently and when to try again is the book's
(:mod:`src.mesh.links`). Here are the facts that name a want — a link that died,
one that loses too much, a medium that asks to be retried — and the work each
reason calls for. Neighbour maintenance (`node.py`) and the bundles name theirs
in the same book.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from .. import logbook
from ..node_id import NodeID
from ..reputation import OK
from ..uri import _validate_uri
from .constants import (_DIRECT_PING_TIMEOUT, _FORGOTTEN_MAX,
                        _LINK_MEASURE_PINGS, _LINK_MIN_GAIN, _LINKS_IDLE_MAX,
                        _LINKS_MAX_IN_FLIGHT, _LOSS_BURST_COOLDOWN,
                        _LOSS_BURST_NODES, _LOSS_BURST_TRACKED,
                        _LOSS_BURST_WINDOW, _LOSS_RESCUE_PROBES,
                        _LOSS_RESCUE_SHARE, _MAX_MALFORMED, _RECONNECT_MIN_TICK,
                        _RECOVERY_TIMEOUT, _RESCUE_ADDRESSES,
                        _RETRY_DIAL_TIMEOUT, _RETRY_NODES_SCANNED, _RETRY_TICK)
from .links import LOST, MEDIUM, NEAR, RESCUE, SECOND, LinkBook, Reason
from .peers import _Peer


class LinksMixin:
    """Composed into ``MeshNode``."""

    def _init_links(self) -> None:
        self._link_book = LinkBook(self._never_dialled, self._no_longer_wanted)
        self._links_task: asyncio.Task | None = None
        self._links_wakeup = asyncio.Event()
        self._link_dials: dict[NodeID, asyncio.Task] = {}
        # Nodes the operator told us to forget, until one links with us again.
        self._forgotten: OrderedDict[NodeID, None] = OrderedDict()
        # When the media were last asked about their addresses, and are next.
        self._media_looked = float("-inf")
        self._media_look = 0.0
        # The identities lost recently, and when: what no single loss can say
        # is that several went at once, which is about us and not about them.
        self._recent_losses: OrderedDict[NodeID, float] = OrderedDict()
        # ``None`` and not 0.0, which `time.monotonic` counts from boot: on a
        # machine just started it would read as a burst that just happened.
        self._last_loss_burst: float | None = None

    # -- who is wanted ------------------------------------------------------

    def _never_dialled(self, node_id: NodeID) -> bool:
        """Whatever the reason. Our own evidence decides, never the crowd's: if
        accusations could stop a dial, anybody could keep two nodes apart."""
        return (node_id == self._id or node_id in self._forgotten
                or self._cert_store.is_disowned(node_id)
                or node_id.raw in self._registry.banned_ids()
                or self._reputation.direct_standing(node_id) != OK)

    def _no_longer_wanted(self, node_id: NodeID, reason: Reason) -> bool:
        """Read again when it falls due: a link may have come, gone, recovered,
        or whoever was using this node may have left."""
        link = self._link_to(node_id)
        if reason is RESCUE:
            return link is None or not self._link_is_failing(link)
        if reason is SECOND:
            ready = [peer for peer in self._direct_links_to(node_id)
                     if self._mlo_ready_link(peer)]
            return (not self.mlo_active() or len(ready) != 1
                    or self._mlo_second_address(node_id) is None)
        return link is not None or (
            reason is MEDIUM and self._address_to_retry(node_id) is None)

    def _link_came_up(self, node_id: NodeID) -> None:
        self._forgotten.pop(node_id, None)
        self._link_book.linked(node_id, time.monotonic())

    def _stop_wanting(self, node_id: NodeID, *, forgotten: bool = False) -> None:
        """Out of the book, and the dial under way with it."""
        if forgotten:
            self._forgotten[node_id] = None
            while len(self._forgotten) > _FORGOTTEN_MAX:
                self._forgotten.popitem(last=False)
        self._link_book.forget(node_id)
        dial = self._link_dials.get(node_id)
        if dial is not None:
            dial.cancel()

    # -- the loop -----------------------------------------------------------

    def _ensure_links(self) -> None:
        if self._links_task is None or self._links_task.done():
            self._links_task = asyncio.create_task(self._links_loop())

    async def _stop_links(self) -> None:
        task, self._links_task = self._links_task, None
        ending = [*self._link_dials.values(), *([task] if task else [])]
        for each in ending:
            each.cancel()
        await asyncio.gather(*ending, return_exceptions=True)

    async def _links_loop(self) -> None:
        """Start the dials that are due, and sleep until the next one is.

        Never raises: this loop dying would be a silent loss of recovery."""
        job = self._activity.register(
            "links",
            "dials the nodes a link is wanted with: lost, near, on a failing"
            " link, short of a second one, or on a medium that asks for it",
            "a link died, a dial ended, a sweep named a node, or the next is due")
        while self._running:
            self._links_wakeup.clear()
            job.ran()
            try:
                self._start_dials()
                wait = self._links_wait()
            except Exception:               # noqa: BLE001 — see above
                wait = _RETRY_TICK
            try:
                async with asyncio.timeout(wait):
                    await self._links_wakeup.wait()
            except TimeoutError:
                pass

    def _links_wait(self) -> float:
        """A ceiling, so that a wake somehow missed costs a delay and not the
        feature; a floor, because being due is not the same as being possible."""
        now = time.monotonic()
        wait = min(_LINKS_IDLE_MAX, self._media_look - now)
        if len(self._link_dials) < _LINKS_MAX_IN_FLIGHT:
            due = self._link_book.next_due(now)
            if due is not None:
                wait = min(wait, due - now)
        return max(_RECONNECT_MIN_TICK, wait)

    def _start_dials(self) -> list[asyncio.Task]:
        """One task per node that is due. Nobody waits here for any of them: a
        node that is switched off takes a minute to give up on."""
        now = time.monotonic()
        if now >= self._media_look:
            self._look_at_media(now)
        started = []
        for node_id, reason in self._link_book.due(
                now, _LINKS_MAX_IN_FLIGHT - len(self._link_dials)):
            self._link_book.started(node_id, reason)
            dial = asyncio.create_task(self._pursue(node_id, reason))
            self._link_dials[node_id] = dial
            # A callback and not a `finally`: a task cancelled before its first
            # step never runs one, and its node would never be dialled again.
            dial.add_done_callback(
                lambda done, node_id=node_id, reason=reason:
                self._dial_ended(node_id, reason, done))
            started.append(dial)
        return started

    async def _pursue(self, node_id: NodeID, reason: Reason) -> bool | None:
        """The work one reason calls for. None: there was nothing to try."""
        if reason is RESCUE:
            return await self._rescue_link(node_id)
        if reason is SECOND:
            return await self._open_second_link(node_id)
        if reason is MEDIUM:
            uri = self._address_to_retry(node_id)
            return None if uri is None else (await self._dial_uri(
                node_id, uri, _RETRY_DIAL_TIMEOUT)) is not None
        # Nothing is queued behind it, so it gets what a dial needs and not
        # what a packet can wait.
        peer = await self._ensure_route_to(node_id, _RECOVERY_TIMEOUT)
        return isinstance(peer, _Peer) and peer.session is not None

    def _dial_ended(self, node_id: NodeID, reason: Reason,
                    dial: asyncio.Task) -> None:
        self._link_dials.pop(node_id, None)
        self._links_wakeup.set()
        worked, error = None, ""
        if not dial.cancelled():
            failure = dial.exception()
            error = "" if failure is None else type(failure).__name__
            worked = False if failure is not None else dial.result()
        link = self._link_to(node_id)
        if worked and link is None:
            worked = False              # up, and gone again already
        now = time.monotonic()
        self._link_book.ended(node_id, worked, now)
        if reason is MEDIUM:
            self._look_at_media(now)            # its next address
            if worked:
                self._wake_neighbor_maintenance()
        if reason is not LOST or worked is None:
            return
        held = self._link_book.get(node_id, LOST)
        if worked:
            self.log("reconnected", source="peers", topic="reconnect",
                     node=self._short_id(node_id), link=self._label(link))
        elif held is not None:
            self.log("reconnect attempt failed", source="peers",
                     level=logbook.WARN, topic="reconnect",
                     node=self._short_id(node_id), attempts=held.attempts,
                     next_in_s=round(held.due - now), error=error)

    async def _dial_near(self, nodes: list[NodeID]) -> None:
        """Dial these for neighbour maintenance, and wait until each that was
        due has had its attempt — which may be one already under way."""
        now = time.monotonic()
        asked = [node_id for node_id in nodes
                 if self._link_book.want(node_id, NEAR, now)
                 and not self._link_book.backing_off(node_id, NEAR, now)]
        while asked := [n for n in asked if self._link_book.wants(n, NEAR)]:
            self._start_dials()
            dials = ([self._link_dials[n] for n in asked if n in self._link_dials]
                     or list(self._link_dials.values()))
            if not dials:
                return
            await asyncio.wait(dials, return_when=asyncio.FIRST_COMPLETED)

    def _links_moved(self) -> None:
        """This machine changed network. A dial under way set out from an
        address that may be gone: it is dropped, and is due again."""
        for node_id in self._link_book.moved(time.monotonic()):
            if node_id in self._link_dials:
                self._link_dials[node_id].cancel()
        self._links_wakeup.set()

    # -- a link that died ---------------------------------------------------

    def _note_node_lost(self, peer: '_Peer') -> None:
        """An established link died under us — chase that identity for a while.

        Never raises, never awaits: every caller is a teardown path and one of
        them is a receive loop.

        An identity already in the book keeps its schedule. Re-arming it on each
        loss would hand a peer that connects and drops a fresh dial per drop,
        and no loop driven by what a peer does may run flat out."""
        if peer.authenticated_id is not None and peer.session is not None:
            self._activity.note(
                "link", "link lost with " + peer.authenticated_id.raw.hex()[:16])
        # A bundle naming a link that has gone would keep handing it packets
        # until the next sweep. The sweep rebuilds it from what is left.
        self._forget_bundle(peer)
        self._wake_sealing()            # the entry points, if it was the last
        self._look_at_media_again()     # the addresses behind it can come due
        node_id = peer.authenticated_id
        if node_id is None or peer.session is None or not self._running:
            return                      # never was a link to a node we can dial
        if peer.probation:
            return                      # not this node's link to that node
        if peer.released:
            return                      # it told us it was closing this on purpose
        if peer.tarpit_until or peer._malformed > _MAX_MALFORMED:
            return                      # we cut this one; getting it back is not a goal
        if self._link_to(node_id, exclude=peer) is not None:
            return                      # still reached — the node is not lost
        known = self._link_book.wants(node_id, LOST)
        if not self._link_book.want(node_id, LOST, time.monotonic()):
            return
        # Only what is chased is counted: links this node cut on purpose say
        # nothing about its own addresses.
        self._note_loss_burst(node_id)
        if not known:
            self._links_wakeup.set()
            self.log("node lost: it will be dialled again", source="peers",
                     topic="reconnect", node=self._short_id(node_id),
                     link=self._label(peer))

    def _note_loss_burst(self, node_id: NodeID) -> None:
        """Count one node lost, and re-verify our own addressing if several
        just were. Never raises, never awaits: every caller is a teardown path
        and one of them is a receive loop.

        Losing one node says that node went away. Losing three inside twenty
        seconds says something none of the three says alone — they cannot all
        have gone down together, so what moved is **us**. A lease renewed, a
        VPN dropped, a resume on another network: our local set is stale, the
        addresses we advertise are wrong, and the reconnect ladder is about to
        spend five minutes dialling patiently out of a hole.

        The monitor answers that question already; what it will not do on its
        own is answer it *now*, because an ordinary poke is rate-limited to one
        network check every `_MIN_FULL_GAP` precisely so that a peer flapping
        its link cannot make us hammer STUN. So this asks urgently, and pays
        for the privilege with a cooldown of its own — two bounds, since the
        thing that triggers it is still something a peer can do."""
        now = time.monotonic()
        self._recent_losses.pop(node_id, None)
        self._recent_losses[node_id] = now
        for lost, at in list(self._recent_losses.items()):
            if now - at > _LOSS_BURST_WINDOW:
                del self._recent_losses[lost]
        while len(self._recent_losses) > _LOSS_BURST_TRACKED:
            self._recent_losses.popitem(last=False)
        if len(self._recent_losses) < _LOSS_BURST_NODES:
            return
        if (self._last_loss_burst is not None
                and now - self._last_loss_burst < _LOSS_BURST_COOLDOWN):
            return
        self._last_loss_burst = now
        self._activity.note(
            "link", "lost " + str(len(self._recent_losses))
            + " nodes at once — re-checking our own addresses")
        self._poke_net("links-lost-at-once", urgent=True)

    # -- a link that loses too much to be one -------------------------------
    #
    # Between "scored out of the traffic" and "cut for answering nothing" sits
    # the link that answers four probes in five (`_LOSS_RESCUE_SHARE`).

    def _link_is_failing(self, peer: '_Peer') -> bool:
        """Is this link losing more of its probes than a link may lose?

        Judged on the **recent window** and on nothing else. The lifetime share
        of a link that worked all afternoon and broke ten minutes ago is still
        near zero — a thousand good probes outvote the dead ones — so a node
        reading that never notices, which is the whole complaint.

        `None` below `_LOSS_RESCUE_PROBES` outcomes, and `None` is not a
        verdict: a link with three probes behind it has proved nothing, and a
        peer too old to echo a probe token records no outcomes at all (see
        `ping`), so it can never be called failing on evidence we do not have.
        """
        try:
            loss = peer.quality.recent_loss(minimum=_LOSS_RESCUE_PROBES)
        except Exception:
            return False
        return loss is not None and loss > _LOSS_RESCUE_SHARE

    def _note_failing_links(self) -> None:
        """Name the identities whose way there is failing. Runs on the
        keepalive sweep — the one place a link's probe history is judged —
        never raises, never awaits.

        Only an identity **every** one of whose links is failing. A node
        reached over two media still has a working way there and `_link_score`
        already sends the traffic down it; opening a third link to fix that is
        paying a handshake to solve nothing.

        One that recovered is dropped, and its backoff kept."""
        now = time.monotonic()
        live: dict[NodeID, list[_Peer]] = {}
        for peer in self._peers:
            target = peer.authenticated_id
            if target is None or peer.session is None:
                continue
            if peer.probation or peer.tarpit_until:
                continue
            live.setdefault(target, []).append(peer)
            failing = self._link_is_failing(peer)
            if failing != getattr(peer, "failing", False):
                peer.failing = failing
                if self.logs.enabled:
                    self.log("link failing: it loses too many probes"
                             if failing else "link recovered", source="peers",
                             level=logbook.WARN if failing else logbook.INFO,
                             topic="link", node=self._short_id(target),
                             link=self._label(peer), **self._link_figures(peer))
        for target, links in live.items():
            if not all(getattr(peer, "failing", False) for peer in links):
                self._link_book.drop(target, RESCUE)
                continue
            if self._link_book.wants(target, RESCUE) or not self._link_book.want(
                    target, RESCUE, now):
                continue
            self.log("every link to a node is failing: a new one will be dialled",
                     source="peers", level=logbook.WARN, topic="rescue",
                     node=self._short_id(target),
                     links=" ".join(self._label(peer) for peer in links))

    async def _rescue_link(self, target: NodeID) -> bool | None:
        """Dial that identity's addresses, and keep the better of the two links.

        This is what the console's "retry every address" does, decided by the
        node instead of by a person — working down the addresses in preference
        order and stopping at the first that authenticates.

        **The address already in use is a candidate like any other**, and often
        the only one there is. A half-open TCP connection and a NAT mapping
        that expired are both repaired by a *new* connection to the same place,
        not by a different address; the dial is marked `probe=True`, so the
        duplicate reaper leaves the pair alone and this pass closes the loser
        itself (see `_redundant_links`).

        The comparison is `_link_score` on both sides — the same rule that
        chooses which link carries traffic and which address gets dialled —
        because "this medium is preferred", "this address is faster" and "this
        link works" are one question, and a second rule here would contradict
        the first the day either changes. One verdict differs from steering's:
        an incumbent that answers **nothing** loses outright, since that
        silence is the entire reason we dialled."""
        peer = self._link_to(target)
        if peer is None:
            return None
        candidate = None
        for uri in self._known_addresses(target)[:_RESCUE_ADDRESSES]:
            candidate = await self._dial_uri(target, uri, _RETRY_DIAL_TIMEOUT,
                                             probe=True)
            if candidate is not None:
                break
        if candidate is None:
            self.log("rescue: no address answered", source="peers",
                     level=logbook.WARN, topic="rescue",
                     node=self._short_id(target), link=self._label(peer))
            return False
        if peer.session is None or peer not in self._peers:
            # It died under us while we were dialling. Nothing left to compare
            # against and nothing to close: the candidate is simply the link.
            candidate.probation = False
            self._link_came_up(target)
            self._note_change("links")
            return True
        current = await self._measure_peer(peer)
        measured = await self._measure_peer(candidate)
        better = measured is not None and (
            current is None
            or self._link_score(candidate) - self._link_score(peer)
            >= _LINK_MIN_GAIN)
        loser = peer if better else candidate
        candidate.probation = False   # whichever survives is a link like any other
        self._log_link_end(
            loser,
            f"rescue: replaced by {self._label(candidate)}, which measured better"
            if better else
            f"rescue: the new link measured no better than {self._label(peer)}")
        try:
            await loser.stop()
        except Exception:
            pass
        if loser in self._peers:
            self._peers.remove(loser)
        if better:
            self._activity.note(
                "link", "replaced a failing link to " + target.raw.hex()[:16])
            self._note_change("links")
        return better

    async def _measure_peer(self, peer: '_Peer') -> float | None:
        """Average round-trip of a few pings, in milliseconds, or None."""
        samples = []
        for _ in range(_LINK_MEASURE_PINGS):
            if peer.session is None:
                break
            try:
                await self.ping(peer)
            except Exception:
                break
            deadline = time.monotonic() + _DIRECT_PING_TIMEOUT
            while peer.ping_sent_at is not None and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            if peer.ping_sent_at is not None or peer.last_rtt is None:
                break
            samples.append(peer.last_rtt * 1000.0)
        if not samples:
            return None
        return round(sum(samples) / len(samples), 1)

    # -- the second link of a bundle ----------------------------------------

    def _mlo_second_address(self, target: NodeID) -> str | None:
        """An address of ``target`` that could carry the other half of a
        bundle, or ``None``.

        Two rules, and neither is a preference.

        **Another scheme.** Two links to one identity over one medium are
        collapsed as redundant the moment the second authenticates
        (`_redundant_links`), so dialling one is asking for the link we already
        have to be closed. This is also why a bundle is a LAN address *and* a
        punched UDP path rather than two addresses of one transport.

        **A medium that declares `mlo`.** Exactly what the link we hold had to
        prove: the second link is probed ten times a second too, and only the
        operator knows whether that is cheap on it.

        Among those, one that already failed since the last success goes
        behind every one that has not: a peer may announce an address that is
        only reachable from its own network, and taking the first every time
        would ask it alone, at every backoff, for as long as the node ran."""
        held = {self._peer_scheme(peer)
                for peer in self._direct_links_to(target)}
        asked = self._link_book.get(target, SECOND)
        failed = asked.failed if asked is not None else ()
        candidates = []
        for uri in self._known_addresses(target):
            result = _validate_uri(uri)
            if result is None:
                continue
            scheme = result[0]
            if scheme in held:
                continue
            if not self._transport_manager.is_supported(scheme):
                continue
            try:
                if not self._transport_manager.setting(scheme, "mlo"):
                    continue
            except Exception:
                continue
            if uri not in failed:
                return uri
            candidates.append(uri)
        return candidates[0] if candidates else None

    async def _open_second_link(self, target: NodeID) -> bool | None:
        uri = self._mlo_second_address(target)
        if uri is None:
            return None
        if await self._dial_uri(target, uri, _RETRY_DIAL_TIMEOUT) is None:
            self._link_book.note_failed(target, SECOND, uri)
            return False
        # A bundle is formed from measurements: start them now, not at the next
        # sweep, or the pair spends twenty seconds unmeasured.
        self._update_bundles()
        self._wake_keepalive()
        return True

    # -- an address whose medium asks to be retried -------------------------

    def _retry_interval(self, uri: str) -> float:
        """What the medium behind this address says about re-dialling it.

        Zero — the default — means "never on a timer". The core has no opinion:
        a link over a radio that costs power per attempt and one over Ethernet
        cannot share a number, so the number belongs to the medium."""
        result = _validate_uri(uri)
        if result is None:
            return 0.0
        try:
            value = self._transport_manager.setting(result[0], "retry_interval")
        except Exception:
            return 0.0
        try:
            return max(0.0, float(value or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _addresses_to_retry(self, node_id: NodeID,
                            now: float) -> list[tuple[float, str]]:
        """(when it may be dialled again, address), in the order we would try
        them, for a node we know and have no link with."""
        entry = self._routing.get(node_id)
        if (entry is None or self._link_to(node_id) is not None
                or self._routing.is_silent(entry, now)):
            return []
        tried = self._dial_log.get(node_id.raw.hex()) or {}
        return [(tried[uri]["at"] + interval if uri in tried else now, uri)
                for uri in self._known_addresses(node_id)
                if (interval := self._retry_interval(uri)) > 0]

    def _address_to_retry(self, node_id: NodeID) -> str | None:
        now = time.monotonic()
        return next((uri for at, uri in self._addresses_to_retry(node_id, now)
                     if at <= now), None)

    def _look_at_media(self, now: float) -> None:
        """Name every node with an address its medium wants retried. No medium
        does on a stock node (`retry_interval` ships at 0), so the next look is
        then a ceiling away, or at a link lost or a setting changed."""
        soonest = now + _LINKS_IDLE_MAX
        for entry in self._routing.all_entries()[:_RETRY_NODES_SCANNED]:
            rows = self._addresses_to_retry(entry.node_id, now)
            if rows:
                due = min(rows)[0]
                if self._link_book.want(entry.node_id, MEDIUM, now, due):
                    soonest = min(soonest, due)
            else:
                self._link_book.drop(entry.node_id, MEDIUM)
        self._media_looked = now
        self._media_look = max(now + _RETRY_TICK, soonest)

    def _look_at_media_again(self, _scheme: str | None = None) -> None:
        """A link dropped, or a medium's settings changed. Never awaits: one
        caller is a peer teardown and another is the console's thread. No more
        than a scan of the table per tick, however a link flaps."""
        self._media_look = self._media_looked + _RETRY_TICK
        self._links_wakeup.set()

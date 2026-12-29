# Transports, NAT & reachability

Source: `transports/` (`contract.py`, `manager.py`, `medium.py`, `registry.py`,
`tcp.py`, `udp.py`, `veil.py`, `resolve.py`, `spool.py`, `bundle.py`), `stun.py`, `net_monitor.py`, and
inside `node.py`: reachability, keepalive; and `mesh/traversal.py`, `proto2/meeting.py`: NAT traversal.

## The abstraction

- `BaseTransport`: `connect / send / receive / close` (one bidirectional link).
- `BaseServer`: `listen / close` + an `on_new_connection(transport)` callback.
- `TransportManager`: a registry **by URL scheme** (`tcp`, `udp`, `spool`, …).
  Anyone implements the two interfaces and calls `register("scheme", T, S)`.
  Listeners are keyed by exact URI (a node may listen on several addresses; a
  duplicate URI is refused).
- `src/transports/registry.py` is the single place the node declares which media
  it speaks (`BUILT_IN`), and `register_all()` is how they reach a manager. The
  core still names no concrete transport *for its own operation* — the two
  bounded exceptions are in `AGENTS.md` §3 and checked by the suite.

The transports live in one package so that everything a new medium must satisfy
is in a directory somebody can read in an evening; the old flat import paths
(`src/transport.py`, `src/udp_transport.py`, …) remain as aliases, so a
transport written against the guide keeps working.

### Registering a scheme

`src/transports/registry.py:BUILT_IN` is the **only** declaration point; the
launcher, the chat demo and the call demo all reach it through one
`register_all()`. Two properties are load-bearing and easy to lose:

- The sibling import uses `__package__`, never `__name__`. Inside `registry.py`
  `__name__` is one level too deep, so `f"{__name__}.tcp"` asks for a package
  that does not exist: every built-in is skipped, and the node starts with no
  transports and nothing on screen saying why.
- Each entry has its own guard around import, class resolution **and**
  registration, catching `Exception` (not `BaseException`). A native dependency
  that raises `RuntimeError`, a half-written file that raises `SyntaxError`, or
  a duplicate scheme that raises `TransportError` must cost that entry only —
  never an arbitrary suffix of the list.

The failure mode is silent, so a new scheme is not done until
`test_transport_registry.py` asserts it arrives:
`register_all(TransportManager())._registry` must contain what `BUILT_IN`
declares.

### A listener that cannot open

`listen()` raises **`ListenError`** (`contract.py`, an `OSError` with the
system's `errno`, the `address` asked for and a sentence to show: "cannot listen
on 0.0.0.0:9000: the port is already in use"). It holds nothing afterwards, and
the same server object, or the same URI on the manager, can be asked again once
the port is free. `ValueError` is an address that is not one; veil without a key
raises `ConnectionError`, also an `OSError`. `UDPServer.close()` waits for the
loop to really close the socket, which it does a turn later: without that, a
listener closed and opened again on its own port found it in use.

### An address that came from the network

`BaseTransport.DIAL_FROM_GOSSIP` (default `True`) says whether an address of
this medium may be dialled when a peer named it. `spool` says `False`: its
address is a path on this machine, and dialling it creates directories and
files there. Asked through `TransportManager.dialable_from_gossip(uri)`, which
also says no to an unregistered scheme, to what is not a URI, and to a medium
that answers with something other than `True`. A URI an operator typed or
configured does not go through it.

**Where it may point** is `ip_utils.gossip_address_ok(uri, our_networks)`:
whoever names an address chooses where this node knocks, from inside its own
network. Refused: anything that is no single host (unspecified, `0/8`,
multicast, broadcast, reserved), link-local, a translation prefix hiding an
IPv4 address, and loopback, private, ULA or shared (CGNAT) addresses outside
`our_networks` (CIDR strings; `gossip_networks` gives this machine's). The
documentation ranges pass: they lead nowhere and the tests stand on them. Ports
below 1024 are refused but for 80 and 443, the two every firewall lets out: the
rest are mail, shells and name servers, where a node made to knock is reported
for scanning. A public-looking name passes, because `public_address` may be one,
but proves nothing: `resolve.pinned(uri, our_networks)` looks it up once and
returns the address to dial, or `None`. Dial that, not the name: a second lookup
may answer otherwise. Addresses from the configuration or an invitation go
through neither.

The node asks it in one place, `_where_to_dial`, **when it dials and not when it
learns**: an address that is of no use here may be the one the next node needs, so it
is kept and passed on. Three things pass besides: an address this node was already
reached at, another port or medium of a private machine it was reached on, and one a
person chose on the console (*try this address*). `our_networks` is
`_home_networks`: the networks this machine stands on, and loopback for a node that
listens on it. **A private network behind a router, on which no machine of ours
stands, is not among them**: the two sides meet through a relay until one address is
tried by hand, or was given by an invitation; it is remembered from then on.

### The way out of a link (`mesh/sending.py`)

`Outgoing` stands between a link and its medium, which takes one packet at a time.

- `peer.send(packet)` waits: for a turn (`_TURN_WAIT`, then `LinkBusy`), then for the
  medium. For whoever has nothing else to do meanwhile.
- `peer.post(packet)` **never waits**: the packet goes now if there is room, or stays
  in the link's box (`_OUTBOX_PACKETS`, `_OUTBOX_BYTES`), which one task empties.
  False when the box is full. Every handler that answers uses it.
- `peer.pass_on(packet, came_by)` is `post` with a wait for room, for traffic carried
  for others: a sender is slowed to the pace of the link its packets leave by. The
  wait is charged to the link the packet **came by** (`Patience`): `_ROOM_WAIT` (1 s),
  given back at `_ROOM_WAIT_REFILL` a second. What a working link takes for a packet
  (`_ROOM_FREE`, `_ROOM_PACE`) is not counted. A link that takes one packet now and
  then would otherwise hold everybody who sends to it, for ever.
- **What a link lives on goes first** (`peers._URGENT`): probes, handshakes, new keys,
  membership. It has its own places in the box (`_OUTBOX_URGENT`): a link full of data
  still answers a PING, or it reads as dead when it is only busy. Routed types are not
  in it, or a stranger's would push ours back.

A medium with room it can tell of answers `offer(packet)`; without it, a packet left
on an idle link costs one task.

### Names and numbers (`transports/resolve.py`)

- **A name is looked up off the loop, bounded** (`resolve`). `getaddrinfo`
  cannot be cancelled, so it runs in a daemon thread the caller walks away from
  after `DNS_TIMEOUT` — never asyncio's default executor, which a few dead names
  fill and which is joined at shutdown. One lookup per name however many callers
  want it, `DNS_LOOKUPS_MAX` names at a time, `DNS_ADDRESSES_MAX` addresses kept:
  the name may be a peer's. A literal address costs no thread. A failure is a
  `ResolveError` (an `OSError`) that names the host.
- **A socket is only ever given a number.** A dial tries the addresses in the
  resolver's order; a TCP one shares its `connect_timeout` between the lookup
  and them.
- `numeric(host, port)` is the check on an address a peer may have chosen: a
  literal, unicast IP and a port from 1 to 65535, or `None`.
- `canonical(addr)` gives a remote one spelling whatever socket saw it (IPv4
  mapped into IPv6 is IPv4; the scope stays only on a link-local address), and
  `source_key(host)` is who a per-source limit counts: an IPv4 address, or an
  IPv6 /64.

## Configuring itself: `OPTIONS` / `configure()`

The same principle as observability: **the medium declares, everything else is
written once.** A transport sets two class attributes and writes no validation:

```python
class TCPTransport(BaseTransport):
    OPTIONS = (
        option("connect_timeout", "float", 4.0, "…", minimum=0.5, maximum=60.0, unit="s"),
        option("families", "multi", ["ipv4", "ipv6"], "…",
               choices=[{"value": "ipv4", "label": "IPv4"},
                        {"value": "ipv6", "label": "IPv6"}]),
        option("source_address", "text", "", "…", placeholder="192.168.1.20"),
    )
    SETTINGS: dict = {}          # the values in force, at class level
```

Kinds: `bool`, `int`, `float`, `text`, `choice`, `multi` — exactly the
checkboxes, multi-choice lists and free fields an interface knows how to render.
`restart=True` marks a value the live process cannot pick up: saying so is the
difference between a broken setting and one that is simply not live yet.

- `coerce()` translates and **bounds** (min/max, length, membership of a choice
  list, single line) with a message a human can act on. Written once: a medium
  validating for itself would validate slightly differently.
- `configure()` applies **partially**: one bad field does not throw away the four
  good ones typed with it, and it returns
  `{"applied": …, "rejected": {name: reason}}`. `SETTINGS` is **replaced**, never
  mutated — a class dictionary shared by instances is not a place to edit under a
  live link.
- `TransportManager.options() / configure() / setting() / settings()` is pure
  pass-through: it knows which class answers for a scheme, and nothing more.
  `setting(scheme, name)` is what the core calls when it needs a value from a
  medium (the re-dial cadence, say) without knowing which class serves it.

### Persistence

The configuration file accepts **namespaced** `scheme.option` keys and carries
them **as text, without validating them**: the medium is what knows. At startup
`_apply_transport_settings()` distributes them before anything listens or dials;
a refused value is reported on the banner and left at its default — a node that
refuses to start because a timeout was mistyped is a worse outcome than a node
running on its default.

The console (Network → Reachability) renders the form **from the declaration**,
applies first and writes afterwards: a value the transport refuses never reaches
the file, or the next startup would refuse it in turn with nobody at the
keyboard to read why.

Current settings: TCP (connect timeout, read timeout, `TCP_NODELAY`, unsent
limit, address families, source address), UDP (keepalive interval and timeout,
reorder buffer depth), spool (poll interval).

## Observing itself: `endpoints()` and `stats()`

Two optional hooks on `BaseTransport`, shaped like `reachability()`: **the
medium describes itself, the core interprets nothing.**

```python
def endpoints(self) -> dict:      # {"local": uri|None, "remote": uri|None}
def stats(self) -> dict:          # {"retransmits": 12, "rto ms": 50.0, …}
```

- `endpoints()` is **not** the URI we dialled: it is the endpoint as the medium
  sees it now. On an *accepted* link it is the only address there is, and it is
  what tells an operator which of a peer's addresses actually carries the
  traffic.
- `stats()` is free-form by construction: a UDP link has retransmits and a
  reorder buffer, a serial link has a baud rate, a LoRa link has an SNR. The
  console **renders the names it is given**, so a transport the console has never
  seen becomes observable with no console-side code.

Two rules, because this is *polled*: the values are JSON-safe scalars, and
reading them never blocks. The core protects itself anyway, and where it does
that is worth knowing.

Two more hooks say what happened rather than what is, and both exist because
the line in the node's log that said a link dropped could only ever name an
exception class:

- `note(message, level, **fields)` — called *by* the medium, as it happens: a
  retransmit timeout, a peer gone silent, a send refused for lack of room. The
  node wires it (`BaseTransport.on_event`, set in `_new_peer`) to its log under
  the link's name, **capped at `_LINK_NOTES_PER_MINUTE` per link** — a medium is
  not trusted to be brief. Our own throttle themselves further (`_NOTE_GAP`).
- `end_reason()` — once the link has ended, why, in the medium's words. Read
  through `medium.end_reason` when the receive loop stops.

And `stats()` is written into that same line, zeros left out, so the counters
an operator would have wanted to see at the moment of the drop are there.

## Everything the core asks a medium goes through `src/transports/medium.py`

A transport is **somebody else's code** — that is the whole third principle — so
the core runs beside implementations it has never seen. It always wrapped these
calls in `try`. That is half the job, and the missing half is the one that bit:
**it guarded the call and trusted the answer.**

`remote_ip` is annotated `str | None`, so the core did `remote.encode(…)`.
`idle_timeout` is annotated `float | None`, so it did `timeout <= 0` — a
`TypeError` on a string, *inside the sweep that decides when to probe*, which is
how a lying medium stops a node noticing dead links. `receive` is annotated
`Packet`, so the receive loop did `len(packet.payload)` outside its own guard,
and a transport answering `None` ended the link with an exception nobody
retrieved. An annotation is a note between people who agree; a bad
implementation is not disagreeing with it.

So every question the core asks a medium is asked in one place and comes back as
the type it was asked for, or as the safe default:

| Asked | Comes back as | Otherwise |
|---|---|---|
| `remote_ip()` | a non-empty string, ≤ `MAX_ADDRESS` | `None` — "does not know", which every caller already handles |
| `endpoints()` | always `{"local", "remote"}`, string or `None` under each | both `None` |
| `idle_timeout()` | a positive finite float | `None` — never reaps |
| `stats()` | ≤ `MAX_STATS` scalar entries, keys and text bounded | `{}` |
| `reachability()` | ≤ `MAX_DESCRIPTORS` mappings | `[]` |
| `receive()` | a `Packet` | `None`, charged to the peer like a frame that would not decode |

Three properties that follow, and each one is the point:

- **Nothing raises**, so a caller needs no guard of its own — which is what
  stops the next reader adding a seventh unguarded call site.
- **The lookup is inside the guard.** `getattr` happens in `medium._ask`, not
  at the call site: every one of these is *optional*, and a minimal transport
  that implements none of them is correct. Writing it the other way round is a
  mistake this module made on its first draft and the suite caught at once.
- **Every answer is bounded.** "Bounds everywhere" applies to what comes back
  from a plug-in exactly as it applies to what arrives on a socket: a medium
  must not be able to put a megabyte into a console page, a log line or a
  counter key.

A failure is written down (`src/faults.py`) rather than swallowed — a transport
that throws on every call is broken, and nobody ever finds out about one that
fails politely. `tests/test_hostile_plugins.py` runs the whole surface against a
transport that throws, one that lies about types, one that answers enormously,
and one that implements the bare minimum.

Current implementations: TCP reports the write buffer's fill (a number that
stays high means that peer is not draining, which no packet counter shows) and
`TCP_NODELAY`; UDP reports retransmits, reorderings, unacknowledged frames, the
current RTO, the smoothed round trip, the congestion window and what is in
flight against it, and missed keepalives.

**Closing is bounded** (`medium.close`, `CLOSE_TIMEOUT`, 3 s). A `close()` that
never returned blocked the node's stop. Past the bound it is cancelled and left
behind, whether it takes the cancellation or not; `faults` has the reason. The
manager closes everything through it, and its listeners together, so a bad one
costs its bound once.

## Link quality (`metrics.LinkQuality`)

A single RTT cannot tell a steady 40 ms link from one oscillating between 5 and
400 ms. Every link therefore keeps the **last 32 samples** (bounded, tiny)
reduced to the four numbers people actually read: last, best, worst, **jitter**
(the mean of consecutive differences). **Loss** is counted separately — a probe
that never comes back has no round trip to average — and is `None` while only
one probe is in flight: a pending probe is not 100% loss.

## The status of each address (`node._dial_log`)

A node advertising four addresses of which one works is the normal case on a
real network, and "which one, and why not the others" is the first question
anybody asks. Every attempt is therefore recorded: `connected`, `no-answer`,
`wrong node`, `timeout`, `refused`, with the reason and the duration. A live link beats the
log (an address carrying traffic is `in-use`, whatever it did last week), and an
address never tried is `untried`, not broken. Bounded twice over: 128 nodes,
8 addresses each.

`wrong node` is the one that used to hide: an address that connects, completes
the handshake and turns out to belong to somebody else — or to this node itself
— failed in a way `no-answer` describes as its opposite. The reason names the
identity actually reached, and the address is dropped from the entry **and
remembered** (`note_wrong_address`; a private address is only suspended until
this machine changes network, see `routing.md`), because that entry is wrong rather than
slow and forgetting it only lasts until the next answer re-advertises it (see
`gotchas.md` and `routing.md`).

Three of its reasons say three different things, and the difference is what may
be held against the address:

| Reason | What proved it | Address struck off |
|---|---|---|
| `answered as <id>` | a signature over our own challenge | yes |
| `this address is this node itself` | our own advertised address list | yes |
| `answered claiming our own identity` | nothing — a `CHALLENGE` on a link that has authenticated nothing | **no** |

`answered as <id>` is also recorded **without dialling** when one of our
authenticated links to another node already runs to that address — dialled
there, or reached from there (`_address_held_by`). The proof is the same
signature, made on that link. Dialling it anyway is refused at the handshake,
but only after the far end has answered and counted the new link as its own —
and its reaper then closes the older, healthy link to us as redundant
(`BUGSVULNS.MD` 71). A second link to the *same* node is still dialled:
multi-link operation and the rescue loop do that on purpose.

The third is the net for a self-dial at an address we did not recognise as ours:
it ends the link before a 21 kB handshake is built for it, but a *claim* must
never be what strikes an address off — otherwise saying "I am somebody else"
would be how you get a third party's address forgotten.

Three further outcomes never reach the medium and are recorded anyway, because
a blank line next to an address that does not work teaches nothing: `invalid`
(the URI is not one), `no transport` (no registered transport serves that
scheme — the reason carries the scheme) and `peer limit` (`_MAX_PEERS` reached
— a ceiling on open **links**, not on distinct nodes; one node may hold several).

**A single dialling path.** `node._dial_uri(node_id, uri, timeout)` is the only
place an outgoing link is opened: the routing-table walk, the console's *Retry*
button, the periodic loop and the latency probe all go through it. They
therefore apply the same timeout, tear a failed attempt down the same way, and —
the part that matters to an operator — record the same outcome against the same
address. It never raises: a dial that fails is the normal case, not an error.

**One dial per address at a time.** Those callers do not know about each other:
the loop that dials in the background, the console and a routed packet's upgrade can all
pick the same unlinked node in the same second, and each walks its addresses.
`_dial_uri` keeps `_dials_in_flight`, keyed by node and address, and a caller
arriving while that dial is open waits for its outcome — under its *own*
timeout — instead of opening a second socket. A probe dial
(`probe=True`) is exempt: it is a deliberate second link. The entry lives for
one dial and is released even when the first caller is cancelled, which hands
the waiters `None`.

## Re-dialling an address

Four mechanisms, one dial function (above). The first exists so that an operator
can *watch* one address; the others run by themselves, from one book and one loop
that never dials a node twice at once (see
[`routing.md`](routing.md#one-owner-per-node-the-book-of-wanted-links-meshlinkspy-meshkeepingpy)).

**By hand** — `console_retry_addresses(node_hex, uri="")` replays one specific
address, or all of them (stopping at the first that works: "give me back a
link", not "open four"). It only dials **addresses already known for that
identity**: the console is authenticated, but "type an address and the node
connects to it" is a different feature with a different threat model. The reply
says what each address did, in the words of the table above.

**Periodically** — `MEDIUM` (`_look_at_media`). A node that dropped because its ISP
hiccuped, its laptop slept or a switch rebooted comes back on its own address;
without this, nothing tries again until something needs a route. The **cadence
belongs to the medium**: `retry_interval` is an option declared by the transport
(0 = never, the default), because a radio that costs a battery per attempt and
an Ethernet have no business sharing a number. What is fixed in the core is the
**shape**, so that an operator's setting cannot turn it into a
flood:

| bound | value | what it prevents |
|---|---|---|
| `_RETRY_MAX_PER_PASS`, `_RETRY_TICK` | 4 dials per 5 s | a node with 200 known peers dialling 200 times |
| `_RETRY_NODES_SCANNED` | 64 | the scan growing with the table |
| `_RETRY_DIAL_TIMEOUT` | 8 s | a dead address holding its place |

One address per dial, so a node with many of them takes its turn like the others.
A node already linked is never re-dialled.

**When a link dies** — `LOST` (see
[`routing.md`](routing.md#getting-back-a-node-whose-link-just-died-lost)).
This is the one that covers a stock node, since the retries above are off on every
transport by default: an established link lost *involuntarily* enrols its
identity and `_ensure_route_to` works down every address we hold for it and
then tries a hole punch — hard for two minutes, patiently for as long as we
want that node. A link **we** cut (tarpit, noise, a revocation enforced) never
enrols: dialling it back undoes the cut and tells it what we noticed.

**When a link stops working without dying** — `RESCUE`, below. Neither of
the two above covers it: the link is up, so nothing died, and a node already
linked is never re-dialled.

### A recovery dial is not an on-demand dial

`_ensure_route_to(target, timeout)` covers the whole acquisition — a Kademlia
lookup if the id is unknown, then `_connect_routing` walking the addresses,
then a hole punch — and `_connect_routing` splits what is left across **every**
address. Both recovery loops passed the default, `_ON_DEMAND_TIMEOUT = 5 s`,
which is the right number for its name: a packet is queued behind an on-demand
dial and an app is waiting.

A peer advertising four addresses therefore gave each of them **1.25 s** —
less than opening a socket and finishing a ~21 kB post-quantum handshake takes
on any real WAN link. The recovery loops dialled and failed *on time rather
than on merit*; the operator then pressed **Retry every address**, where each
address gets `_RETRY_DIAL_TIMEOUT = 8 s` to itself and no shared budget, and
watched it connect first go. The button looked cleverer than the node. It was
only more patient.

So a dial nobody is waiting on says so: `_RECOVERY_TIMEOUT`
(`_RETRY_DIAL_TIMEOUT × _DIAL_LOG_ADDRESSES`) is what `LOST` and `NEAR`
pass (`_pursue`), so a whole walk can give every address what the
button gives it. Nothing is blocked meanwhile — `_pending_connections` makes a
concurrent on-demand caller wait on its *own* timeout, not on this one.

And `_connect_routing` gives each address the **smaller** of its fair share of
what is left and one whole `_RETRY_DIAL_TIMEOUT`: the share is what stops a
transport that accepts but never authenticates from hiding fresher URIs behind
it, the cap is what stops one dead address from eating a whole recovery budget
and leaving nothing for the punch. On an on-demand dial the share is the
smaller of the two and nothing changes. It also walks `_known_addresses` rather
than sorting `entry.addresses` a second time — "the addresses we hold for this
node, in the order we would try them" is one claim, and the table, the button
and this walk can no longer show one order and dial another.

## Choosing between a node's addresses: priority × latency

Two things decide, and they are not the same kind of thing.

- **What the medium is worth** — `priority`, an option declared by every
  transport, from −254 to 254. Shipped defaults: `tcp` **0**, `udp` **−10**,
  `spool` **−50**. The core has no opinion about *your* media: only the
  operator knows whether their LoRa link is the precious one or the last
  resort. What it does have an opinion about is the two it ships — UDP used to
  ship *above* TCP, and it is the wrong way round. UDP is what reaches a node
  no listener can be opened to, which is worth a great deal; but a datagram
  path loses where a stream does not, and a link losing probes is a link
  somebody ends up reconnecting by hand. So UDP is the fallback it actually is,
  and an operator who knows better raises it.
- **What the address measures** — the last duration recorded for that URI in
  `_dial_log`.

The `transport_balance` slider (0..100, default 50) says how much each half
weighs: `0` = latency alone decides, `100` = priority alone.

```
score(uri) = w · (priority + 254) / 508  +  (1 − w) · 25 / (25 + ms)
                                                          w = balance / 100
```

Two intended properties:

- **Both halves are mapped onto 0..1 absolutely**, not against each other. A
  score therefore means the same thing on every pass: two addresses compared
  today and tomorrow give the same answer.
- **Latency *curves*, it does not scale.** 0 ms is worth 1, 25 ms 0.5, 4 s still
  something. A linear scale would let one absurd measurement flatten every real
  difference between 5 and 50 ms.

An address **never measured** is worth the middle: neither rewarded nor punished
for being new. A medium that cannot answer (no `setting()`) is worth neutral —
that is no reason to stop dialling.

`node._preferred(uris, node_hex)` sorts by descending score; a **global IPv6**
address breaks a tie (reachable end to end, it avoids NAT entirely). That is the
sort *every* path choosing an address uses: the routing-table walk, the re-dial,
the hole punch. `node.transport_preference()` returns the order
of the schemes alone, so the console can show it without reimplementing the rule
in JavaScript.

### Choosing between the links a node already holds

An address score answers "which of these would I dial?". A node reached over
`tcp` **and** `udp` at once needs the other question — "which of these do I
send down?" — and every place that asked it wrote
`next(p for p in self._peers if p.authenticated_id == …)`: *the first link
opened*, which with two links is a coin toss. One of the two may be losing every
probe, and half the traffic went down it.

`node._link_to(target)` answers it once, by `_link_score`: the address score,
**multiplied** by what the link is losing.

```
_link_score(peer) = _address_score(uri, rtt) × (1 − loss) ** _LOSS_PENALTY_EXP
```

**`loss` here is the recent window, not the lifetime share** (`_loss_factor`
reads `recent_loss()` and falls back to `loss()` only while the window holds
fewer than two outcomes). Every question this factor is asked is about *now* —
which link do I send down, is this one worth replacing, did the candidate beat
the incumbent — and the lifetime share answers none of them: a link that
carried traffic for an hour and then died still shows a share near zero,
because a thousand good probes outvote the dead ones. Read that way it was the
better-behaved link on every screen and in every choice, right up to the point
where nothing came back from it at all. The console shows both, named for what
they are (`loss` and `recent_loss`).

Multiplied, not shifted, because loss is not "a slower link" — it is a link that
does not work. At `_LOSS_PENALTY_EXP = 4`, one probe in ten lost costs about a
third of the score (0.9⁴ ≈ 0.66), which is more than any latency difference a
real network produces; and a link nothing comes back from scores **exactly
zero**, so it is never chosen while anything else exists. Loss below two probes
is `None` — unknown, not zero — and an unproven link is neither rewarded nor
punished for being new.

`_authenticated_peers()` returns the **best** link per identity by the same
score (identities keep the order they were first seen in, so a list on a screen
does not reshuffle when two links swap rank), which puts routing, gossip
fan-out and the neighbourhood on it too.

### Cutting a link that answers nothing (`_reap_silent_links`)

Scoring a dead link at zero keeps it out of the traffic; it does not get rid of
it. A half-open TCP connection and a UDP mapping the NAT has forgotten both look
alive from here — nothing errors, nothing closes — so the link stays listed,
stays counted, and stays in the way. Worse, the far end has no such link and is
dialling us to get one, and until this one goes the two ends disagree about
what exists between them.

The link keepalive (every `_LINK_KEEPALIVE_INTERVAL`, 20 s) cuts any established
link that has gone `_DEAD_LINK_PROBES` probes with no answer — four in a row,
over a minute of one-way silence. The evidence is a **run**, not the lifetime
share:

| | what it answers | what it misses |
|---|---|---|
| `loss()` | what an operator reads: how good has this link been | a link that worked for an hour and then died — a thousand good probes outvote the dead ones, so the share never rises |
| `since_pong` | is this link still a link | nothing; it is reset by any answer |

Three things keep it from cutting something that works:

- **any answer resets the run**, including one that arrived too late to be
  timed. Only the latest probe is kept for the round-trip measurement, so a
  link slower than the keepalive interval has its answers arrive unmatched —
  counting those as silence is how a slow medium gets cut for being slow
  (`LinkQuality.on_answer`).
- **each link is judged on its own probes**, so a node reached over `tcp` and
  `udp` loses only the medium that stopped answering.
- **relayed and `probation` links are left alone** — the first carries no probes
  of its own, the second belongs to the rescue pass.

Cutting heals the link rather than losing the node: the identity, its addresses
and the routes through it are untouched (`_safe_stop_peer`, not `_reap_peer`),
maintenance is woken, and the next pass dials it again.

## Replacing a link that is losing too much to be one (`RESCUE`)

Scoring loss keeps a rotten link out of the traffic; `_reap_silent_links` cuts
one that answers **nothing**. Between the two sits the link an operator
actually complains about: it answers four probes in five, so it is never cut —
and when it is the only link to that node, a score has nothing to prefer over
it. Nothing in the node dialled anything, and getting a working link back meant
pressing "retry every address" by hand, over and over.

So the node presses it. The keepalive sweep names the identity and a bounded
pass does exactly what the button does.

1. **Naming it** (`_note_failing_links`, on the sweep, where every other
   judgement of a link's probe history already lives). A link is *failing* when
   `recent_loss(minimum = _LOSS_RESCUE_PROBES = 10) > _LOSS_RESCUE_SHARE`
   (**20 %**). Only the recent window: the lifetime share of a link that worked
   all afternoon and broke ten minutes ago is still near zero, which is the
   whole complaint. Below ten outcomes the answer is `None` — *unknown*, never
   a verdict — and a peer too old to echo a probe token records no outcomes at
   all (see `ping`), so it can never be called failing on evidence we do not
   have.
2. **Only an identity every one of whose links is failing.** A node reached
   over two media still has a working way there and `_link_score` already sends
   the traffic down it; opening a third link to fix that is paying a handshake
   to solve nothing. An identity that recovers leaves the book, and its backoff
   stays: the link may only be flapping round the threshold.
3. **Dialling** (`_rescue_link`). Down that identity's addresses in preference
   order, at most `_RESCUE_ADDRESSES = 4`, stopping at the first that
   authenticates. **The address already in use is a candidate like any other**,
   and is often the only one there is: a half-open TCP connection and a NAT
   mapping that expired are both repaired by a *new* connection to the same
   place, not by a different address. The dial is `probe=True`, so it is
   `probation` before its handshake can finish and the duplicate reaper leaves
   the pair alone (see `_collapse_redundant_links` below).
4. **Keeping the better one.** Both links are measured with real probes
   (`_measure_peer`) and compared on `_link_score` — the same rule that chooses
   which link carries traffic and which address gets dialled, because those are
   one question and a second rule here would contradict the first the day
   either changes. An incumbent that answers **nothing** loses outright, since
   that silence is the entire reason we dialled. The loser is closed either way.

Every bound is one the MLO second-link dial already uses, because it is the
same risk — a loop that a peer's behaviour can start:

| bound | value | what it prevents |
|---|---|---|
| `_RESCUE_PER_PASS` | 1 | a bad minute on the network costing a dial per node |
| `_RESCUE_FLOOR` | 5 s | a link flapping around the threshold buying a handshake per sweep |
| `_RESCUE_MIN` … `_RESCUE_MAX` | 60 s → 900 s | re-dialling a node whose every address is as bad as the link we hold |
| `_RESCUE_TRACKED` | 16 | the book growing with the network |

A node whose links all work never wakes the loop for this.

## One link per node per medium (`_collapse_redundant_links`)

Two nodes that dial each other at the same moment end up with **two** links
each: same pair, same transport, both authenticated. Nothing used to look, so
both stayed — the console showed one node twice on one port, the keepalive paid
for both, and half the traffic went down a link the far end was not using.

Which of the two survives cannot be decided locally: if each end drops the
other's, the pair is left with none. So it is decided from the two identities,
which both ends already know:

> **The canonical link is the one dialled by the larger node id.**

The same rule as the side that opens in a meeting (`_find_way`), for the same
reason: one comparison, one answer, no exchange. Each end runs it at the moment
a link authenticates (both handshake handlers) and closes what the new link
supersedes — with `_safe_stop_peer`, not `_reap_peer`, because the *node* is
still reachable and forgetting the routes through it would cost real traffic.

Two guards keep it from eating something legitimate:

- **only the same scheme**. A node reached over both `tcp://` and `udp://` holds
  one link on each and that is the design; two `tcp://` links to one node is the
  accident.
- **never a `probation` link**: a second one opened on purpose by the rescue pass,
  which closes the loser itself.

A sealed link is kept before one that is not, whichever end dialled it, and a link on
which a machine is still entering is not judged before its `JOINED`
([`links-and-sessions.md`](links-and-sessions.md#sealed-frames)).

When both links run the same way round (we dialled twice, or were dialled
twice), direction cannot choose, and the **older** one wins: the far end sees
the same pair in the same order.

### The rule only holds while both ends see both links

The canonical rule settles a **simultaneous dial**, and that is bounded in time:
two dials that cross begin within `_CROSSED_DIALS` (10 s), since nobody dials a
node it has a link to. A link older than that when a new one authenticates is not the other half of anything — it is a link the far end
no longer has (it restarted, its address moved, its TCP went half-open), and it
is dialling us again precisely because it has none.

Applying the rule there was an outage, not a tidy-up. The far end dialled, we
answered its `CHALLENGE`, it sent its `HANDSHAKE` — and the rule kept the ghost
and closed the link that had just proved itself. From the dialler, over two
minutes: eleven `HANDSHAKE` out, eleven `CHALLENGE` in, **no `HANDSHAKE_ACK`
at all**, for ever.

So when the keeper the rule chooses is more than `_CROSSED_DIALS` older
than the newest link, the newest one is kept instead: it is the one that has
just been proved, and the other is the one nobody on the far side has. A pair
that really did cross is still settled by the two ids. The bound was 60 s, which
kept a laptop that changed network a moment after linking out for the minute.

**Both ends must order the same two links alike.** Two sealed links that run the same
way are ordered by `SealedLink.tag`, a number derived from the keys, and not by age,
which each end measures for itself. When the ages differ by about `_CROSSED_DIALS`, one
end may find them crossed and the other not: the lower id then waits
`_COLLAPSE_LATER` for the other's choice.

The `_reap_silent_links` sweep above is the other half of this: the ghost that
made the rule misfire is exactly a link that stopped answering, and it now goes
on its own within a couple of minutes rather than waiting for a dial to trip
over it.

## TCP (`transports/tcp.py`)

- Framing: a **2-byte** prefix (uint16 big-endian) = the size of the `Packet`
  that follows.
- `_CONNECT_TIMEOUT = 4 s`: a `connect()` with no answer fails fast (instead of
  hanging on the OS SYN timeout) — indispensable when dialling unproven
  addresses (the private IPs of a NATted peer learned by gossip). Through
  `asyncio.timeout`, never `wait_for` (cancellation, see `gotchas.md` §3b).
- `_READ_TIMEOUT = 60 s`: a `receive()` with no data for 60 s raises → the link
  is treated as dead and reaped. **An idle link therefore dies without a
  keepalive** (see §keepalive). The link says so (`end_reason`: "nothing
  received for 60 s"), as it says "the peer closed the connection" on EOF and
  names the error on a reset.
- **A send is bounded** (`_SEND_WAIT`, 10 s). It waits for room *before* it
  writes — only when the buffer is past asyncio's high-water mark, so the path
  of every packet awaits nothing — and raises `LinkBusy` if none comes. There
  was no bound at all: a peer that stopped reading held every coroutine writing
  to it, the keepalive loop probing every other link included. Room first, then
  the write, so a refused packet never touched the stream and a frame can never
  be half-written.
- **The kernel holds little unsent data** (`unsent_limit`, 128 kB,
  `TCP_NOTSENT_LOWAT`). Left alone Linux holds up to `tcp_wmem`'s ceiling,
  4 MB, and a probe queued behind that waits four seconds on a 1 MB/s uplink —
  past the probe deadline, so a link that lost nothing reads as losing, gets
  benched, and gets "rescued" by a new link that drops the transfer it was
  carrying. Bounded, the backlog waits in the node's own buffer, where `send`
  sees it and pushes back. Best effort; zero leaves the kernel's limit.
- **Bulk traffic asks for BBR** (`set_profile`, `_BULK_CONGESTION`). A link
  carrying traffic an app declared bulk sets `TCP_CONGESTION` to `bbr`, and
  sets back what it had when the declaration goes. A loss-based controller
  (CUBIC) halves on every loss, so one connection over a long wifi or VPN path
  that drops a little at random never fills the pipe — which is why a
  multi-stream speed test beats a single stream there. Asked for, never
  required: a kernel without it, or one that will not let an unprivileged
  process choose it (`net.ipv4.tcp_allowed_congestion_control`), leaves the
  link as it was and the log says so. `stats()` shows `congestion` and
  `profile`.
- `stats()` adds the kernel's own view on Linux (`TCP_INFO`, `TIOCOUTQ`): its
  round-trip estimate, retransmissions, lost segments, window and queue —
  retransmissions climbing on a link whose probes look fine is a lossy path,
  and nothing above the socket can see it otherwise.
- **`wait_closed_bounded`** (`ip_utils.py`, shared with the data connector):
  Python 3.12 changed `Server.wait_closed()` — it now blocks until **every
  accepted client connection** is closed, not only the listening socket.
  Closing a port while a peer stayed connected never returned (a hang). We bound
  the wait (the listening socket is already closed by `close()`, which is what
  matters). It lived here as `_wait_closed_bounded` until a second caller needed
  it and the connector was found still awaiting bare — see `gotchas.md` §1.

## Veil: TCP with nothing recognisable on the wire (`transports/veil.py`)

`tcp://` opens with a fixed pattern — the listener speaks first, and its first
packet carries the version byte and a destination of twenty `0xff` bytes
(BUGSVULNS 107). A censor needs no cryptanalysis to match that, and a prober
confirms it by connecting. `veil://` is the same stream with that removed:

* **The dialler speaks first**: `salt(16) | tag(16) | ChaCha20(padding)`, where
  `tag` is an HMAC of the salt and the current minute under the circle's key and
  the padding is 0–512 random bytes behind a two-byte length. Both directions'
  stream keys come from HKDF over the key and the salt. After the hello, the
  ordinary TCP framing runs inside the stream, so lengths are hidden as well.
* **The listener adds a salt before a link exists.** Its answer is
  `salt(16) | mark(16)`, the mark an HMAC over both salts; everything after, both
  ways, is under keys from the two salts, and the listener hands the link to the
  node only once the dialler has sent its own mark under them. A copied hello
  opens no link on any listener, and never draws the same key stream twice. It
  used to work, once per listener or restart, within the clock window. What is
  left: such a listener still *answers* a copied hello once, so somebody who
  recorded one can find, for five minutes, another port of the same circle.
  Closing that needs the listener to speak first or the dialler to name an
  address the listener knows itself by, and behind a NAT it does not.
* **Nodes from before that still connect, both ways.** The dialler says it
  expects a salt in the last six bytes of its own (an HMAC of the first ten,
  `_new_salt`), which an older listener takes for random and answers as it did;
  the mark tells the two answers apart. In the salt and not in the padding: the
  tag covers it, whereas a stream cipher lets anybody flip a bit and turn a hello
  into an old one. An old dialler's hello can still be copied.
* **A listener answers only a hello that proves the key.** A wrong tag, a salt
  already seen (only proved hellos are remembered, `MAX_SEEN`, so the table
  cannot be filled by someone without the key), a minute outside
  `CLOCK_WINDOW` either side, or a truncated hello gets no byte back: the
  connection is read and discarded for 10–40 s and closed. The tag comparison
  does not exit early on a match.
* **Silence does not take the door.** Connections that have not proved the key —
  from accept until proved or closed — are held to `VEIL_SILENT_MAX` in all and
  `VEIL_SILENT_PER_SOURCE_MAX` per source. Past either, the **oldest** goes: of
  the source over its share, or of the one holding the most (`_hold`). A
  newcomer is never refused, because a hello takes a round trip and silence
  costs nothing: refusing it let one address hold every place and shut out
  everybody who had the key, without knowing it.
* **The key is a setting of the medium** (`key`, at least 12 characters), the
  same on every node of a circle, read at each hello so a change applies to the
  next one. It is a network-wide secret: whoever holds it can recognise the
  traffic, so it hides the mesh from a censor outside the circle, not from the
  circle. The node-to-node authentication and encryption run inside, unchanged.

A veil link says `veil` wherever it is named: `TransportManager.scheme_of` takes
the class of the link before the one it is built on, and `endpoints()` uses its
own scheme. An accepted one used to be counted as `tcp`.

It is `TCPTransport` with a cipher between the socket and the framing
(`_SealedReader`, `_SealedWriter`), so every TCP setting applies. What it does
not do: hide the traffic's timing and volume, or look like a protocol (it looks
like nothing), which some networks block for that reason alone.

## UDP (`transports/udp.py`)

UDP is connectionless and unreliable → a **reliability layer**:
- Frame: `NUDP` (4-byte magic) + seq(4) + ack(4) + sack(4) + flags(1) +
  payload_len(2) + payload. Cumulative ACK + SACK, retransmission with backoff
  (`_RTO_*`), bounded reordering, keepalive (25 s), all bounded. Flags: `0x01`
  ACK-only, `0x02` keepalive, `0x04` data, `0x08` FIN, `0x10` more (segment),
  `0x20` segments (this side reassembles).
- **The sender paces itself, with no change to the wire format**, so a node
  with this layer and one without still talk. Four rules, each one a collapse it
  ended (`gotchas.md`, "A burst that collapsed the UDP transport"):
  - the retransmit timer is **measured** (RFC 6298: smoothed round trip plus
    four deviations, `_RTO_INITIAL` before the first sample, never timed off a
    resent frame — except below) and **backs off once per timeout of the oldest
    frame** — never once per frame lost. Its **floor depends on the traffic**
    (`set_profile`): 50 ms (`_RTO_MIN`) for a link carrying traffic declared
    realtime or bulk, 200 ms (`_RTO_FLOOR`) otherwise. A wifi or VPN path
    stalls for a few hundred milliseconds now and then, and any timer shorter
    than the stall resends frames that were only late; an idle link at a 50 ms
    floor resent 12 % of its frames for nothing. Waiting longer costs the
    recovery of a frame that really was lost (p99 78 → 237 ms on a 2 % lossy
    path) and, on a very lossy one, throughput (−21 % at 10 % loss) — which is
    why the traffic that cares keeps the short floor (`gotchas.md`, "A timer
    that fired on every stall");
  - **a late original is timed**: an ACK for a resent frame that arrives sooner
    after the resend than half the shortest round trip the link has made
    (`_min_rtt`) cannot answer the resend, so it answers the original. It is
    timed, the cut that resend paid for is undone, and it is counted against
    what made it: `spurious timeouts` for a timeout, `spurious fast
    retransmits` for a SACK hole the original then filled (Allman & Paxson,
    1999). F-RTO needs a second frame in flight to decide, and an idle link
    rarely has one;
  - a **congestion window** in bytes (`_CWND_*`): slow start from 64 kB, one
    `_CWND_STEP` per round trip past the threshold, **halved once per loss
    event** — a loss among frames sent before the last reduction is the same
    event — and dropped to its floor on a timeout. What a timeout resends at
    once is bounded by the window too;
  - **Every timer restarts when the far end's cursor moves** (RFC 6298, 5.3). A
    frame waiting behind others that are being acknowledged is in a queue, not
    lost. Judged on its own age, a 125 kB/s line had whole windows resent into
    it, none of which could be timed, and carried 10 kB/s of new data;
  - **the window is bounded by delay too** (`_watch_delay`). A router that queues
    megabytes before dropping gives loss nothing to say while every packet waits
    seconds. The path's round trip is the shortest of the last five to ten
    minutes (`_BASE_BUCKET`); once per round trip (50 ms at least) the shortest
    trip of the frames sent in that round is compared with it, and `_DELAY_TARGET`
    (150 ms) above, twice running, is a queue of ours: the window is cut in
    proportion and slow start ends. The round's shortest, and twice, because one
    wifi stall delays everything in flight. When a bucket ends, a window in use
    drops to a quarter for two round trips, so our own queue is not taken for the
    path. A wait that a cut did not shorten, or that stands with the smallest
    window, is not ours and becomes the path;
  - **the send queue is bounded in bytes** (`_MAX_SEND_QUEUE_BYTES`, 128 kB, one
    packet more at most) as well as packets: it is first in, first out, and 128
    packets of 60 kB are eight seconds of a 1 MB/s line.

    Measured with `tests/test_udp_bottleneck.py` (two real transports in simulated
    time, 20 ms round trip, 4 MB buffer, 16 kB packets, 2026-12-29), a one-byte
    packet sent every 250 ms during the transfer:

    | line, frames | before | after |
    |---|---|---|
    | 1 MB/s, split | 0.94 MB/s, median wait 2.3 s | 0.98 MB/s, 0.36 s |
    | 1 MB/s, whole | 0.28 MB/s, 5.0 s | 0.99 MB/s, 0.37 s |
    | 125 kB/s, split | 0.01 MB/s, 195 s | 0.12 MB/s, 1.8 s |
    | 1 MB/s, split, 1 % loss | 0.86 MB/s | 0.89 MB/s |
    | 10 MB/s, whole, 1 % loss | 7.6 MB/s | 7.9 MB/s |

  - **F-RTO** (RFC 5682) on a first timeout: the oldest frame is resent
    **alone**, and the next two ACKs decide. Two in a row that move the cursor
    are originals arriving late — the cut to the window is undone
    (`spurious timeouts` in the link's stats) and those frames, sent once, are
    timed, so the estimate learns how slow the path has become. A duplicate
    ACK at either step is a real loss and the rest goes as before. Frames
    held back by that recovery coming due later neither count as a new timeout
    nor back the timer off again, and a backed-off timer comes down only on a
    measurement — never because the window emptied (`gotchas.md`, "A timer
    that could only learn that the path was fast");
  - **fast retransmit**: a hole with `_DUP_THRESHOLD` selectively acknowledged
    frames above it is resent at once, not after the timer;
  - **SACK bit `i` is sequence `ack + 1 + i`**, on both sides. Bit 0 is the
    hole the receiver's cursor waits on, so a receiver never sets it; what sits
    from `ack + 2` to `ack + 32` is what the bitmap can name. The receiver used
    to set bit `i` for `ack + 2 + i`, so a sender retired the missing frame as
    delivered whenever a later one arrived (`gotchas.md`, "A SACK one bit
    off"). The meaning is the one senders always read, so a fixed receiver is
    right with every sender, old or new;
  - **never a frame untracked**: the send loop waits for room
    (`can_send`) below both the window and `_MAX_UNACKED`, woken by the ACK that
    frees it. `send()` waits up to `_SEND_WAIT` for room in the queue instead of
    refusing the packet — and when it does refuse, it raises **`LinkBusy`, not
    `ConnectionError`**. It used to raise the second, and `_send_to_candidates`
    tore the link down for it: under load, which is when a queue is full, a
    congested link became a dropped link, a reconnect, a catch-up burst of every
    announce the node holds, and a congested link again.
- **A reader that is behind refuses a frame before acknowledging it.** The
  decode queue used to accept, acknowledge, then drop past its bound — a packet
  lost on a link that promises not to, invisible to both ends. Now the sender
  keeps it, resends it, and reads the refusal as a loss, which slows it down:
  backpressure, the way TCP's window gives it. The queue may pass its bound only
  by the reorder buffer a gap-filling frame releases, which is bounded too.
- Socket buffers are asked for `_SOCK_BUFFER` (4 MB), best effort: the kernel
  caps them at `net.core.rmem_max`, and the default of 208 kB is exactly what a
  256 kB burst overflowed.
- **These signals ride on the unauthenticated frame header** (`BUGSVULNS.MD`
  finding 13, still partly open). Somebody who can spoof the peer's address
  and guess the 32-bit cursor can forge a SACK pattern that triggers one fast
  retransmit per frame (each frame at most once) and halves the window — a
  slowdown. That is no wider than what the same forger could already do with a
  forged cumulative ACK, which drops frames from the book outright; closing
  either means authenticating the header, the design change finding 13 names.
- A **modular** receive window (RFC 1982) around the delivery cursor: in order →
  delivered; ahead → a bounded buffer (`_MAX_REORDER`); behind → a duplicate,
  re-ACK. No set of seen sequence numbers (bounded state whatever a hostile peer
  sends; the 2³² wrap no longer freezes the link).
- **Both buffers are bounded in bytes as well as in entries**, whichever binds
  first: `_MAX_REORDER_BYTES` for the out-of-order buffer and
  `_MAX_DECODED_BYTES` for the decoded packets waiting on `receive()`. A frame
  count is not a memory bound — a frame carries up to 60 000 bytes, so 256 of
  them is 15 MB per link, and the sender chooses every byte by sending sequence
  numbers ahead of the cursor and never filling the gap. The decode queue has
  the same shape from the other side: nothing couples arrival to consumption, so
  a sender faster than `_Peer._loop` — or a transport whose consumer has not
  started yet — grew it without limit. Overflow **drops**: `_process_frame` runs
  inside `datagram_received`, a synchronous callback that must never block, and
  UDP promises no delivery anyway.
- `receive()` waits on an `asyncio.Event`, not on a poll. The poll cost up to
  10 ms of latency per packet and 100 timer wakeups a second **per link** at
  complete rest; with `_MAX_PEERS_UDP` links that is 12 800 wakeups a second
  doing nothing. `close()` and the keepalive's death verdict both set the event,
  so a parked `receive()` is never left waiting for a link that has gone.
- Link death: `_KEEPALIVE_TIMEOUT = 75 s` (3 × the 25 s interval, and above the
  20 s mesh PING cadence) — below that, a healthy but silent punched link was
  killed when the phases lined up (route flapping). Measured on the monotonic
  clock, which stops while the machine sleeps: a node that slept past
  `_SLEEP_ENDS_LINKS` ends its links itself on waking (`node._check_slept`).
- **A packet larger than `_SEGMENT_PAYLOAD` is split across frames** that each
  fit a `_SEGMENT`-byte datagram (1 200: every path IPv6 allows, under its
  headers), each one a sequence number of its own, tracked, acknowledged and
  resent like any frame. Every frame but the last carries `FLAG_MORE`; the
  receiver rebuilds the packet as frames reach its cursor (`_reassemble`), so
  reordering and loss are the reliability layer's business as before. One
  datagram per packet made a 16 kB packet a dozen IP fragments, and one lost
  fragment lost the frame (`BUGSVULNS.MD` 63, `gotchas.md` "A packet that was a
  dozen fragments").
  - **Negotiated, per link.** Every frame this side sends carries
    `FLAG_SEGMENTS`; it splits only towards a far end whose frames carry it
    too (`note_segments`). A node predating it never sets the bit, ignores it,
    and keeps getting whole packets. The bit is believed only on a frame inside
    the far end's window, like a FIN — a spoofed one would have us split towards
    a node that delivers each piece as a packet — and is never unlearnt.
  - **Bounded.** What is being rebuilt never exceeds one packet
    (`HEADER_SIZE + _MAX_PAYLOAD`). A far end flagging every frame `more` gets
    that packet dropped up to its last segment; the frames after it are
    untouched.
  - **The cost is per datagram.** Over loopback, 16 kB packets cross at
    ~21 MB/s split against ~176 MB/s whole: Python handles every datagram, and
    its acknowledgement, one at a time. It buys a link that holds on a path
    that drops fragments — through a VPN, 16 kB pings lost 62 % where 1.1 kB
    pings lost 6 %. `_MAX_UNACKED` frames of 1 200 bytes also cap what is in
    flight at ~300 kB, so a split link carries at most ~300 kB per round trip.
- **A FIN ends the link** — on the side that receives it, at once
  (`_peer_finished`). It used to be counted as an *arrival*, like a keepalive:
  it refreshed the liveness it announced the end of. The side that missed a
  close then held a zombie, and the far end made it worse — our frames, from an
  address whose transport it had just closed, opened a **new** one there, which
  acknowledged them and kept them alive with its keepalives while the node
  dropped every packet on it as unauthenticated. Both ends held a link that
  carried nothing, until our probes gave up a minute and a half later. Three
  pieces close it:
  - a FIN is believed only **inside the window** (`accepts_fin`): its sequence
    is the sender's next, so it sits at most `_MAX_UNACKED` ahead of our
    cursor. Somebody spoofing the peer's address blind is guessing the same
    32-bit number a data frame needs (finding 13 in `BUGSVULNS.MD`) — and a
    FIN before any frame, or outside the window, earns not even liveness;
  - `close()` sends it **twice**: it is one unacknowledged datagram;
  - the server **remembers what it closed** (`remember_closed`, `_CLOSED_MEMORY`
    30 s, `_CLOSED_TRACKED` entries) and answers a frame from that link with a
    FIN the far end will believe, at most once a second per address
    (`_answer_closed`) — never a new connection. A frame is from the old link
    when its sequence sits near the cursor we stopped at; a genuinely new dial
    from the same port starts from a fresh random cursor and is accepted as
    before. A FIN from anybody is never a new connection. A link the *far
    end* closed is remembered too (`_peer_finished`): a frame it sent just
    before its FIN can arrive after it on a path that reorders, and taken for
    a new dial it opens a transport whose fresh random cursor the far end, in
    turn, takes for a new dial of its own (`gotchas.md` "Two listeners
    accepting each other").
- **A frame that is not the link's earns nothing** (`_ReliableLink.owns`, `_WINDOW`
  either side of the cursor): no acknowledgement read, no liveness. Any frame
  from the address used to keep a dead link alive.
- **A far end that crashed gets its link back at once**, not after the 75 s of the
  keepalive. Both ways need the link to have been silent for `_LINK_SILENT` (2 s),
  so one in use cannot be touched:
  - it took our frames for a new link, and what it answers has a foreign sequence
    *and acknowledges what we sent last* (`answers`, one guess in 2^24, as for a
    FIN). The old link can work on neither side, so it ends on both
    (`_far_end_restarted`, on dialled and accepted links alike), its FIN being in
    the window the far end took from our frames, and a dial finds the way clear;
  - it dials us from the same port. Its frames open **one successor** beside the
    old link (`_successors`), announced as a new connection. Each frame goes to
    the link whose window it is in; the old one is not touched, since a source
    address proves nothing, and the successor takes its place when it ends
    (`remove_transport`). `holds` and `adopt` speak of the first. A successor
    counts in the table and can be evicted like any unanswered link; a stranger's
    gives way to another after `_SUCCESSOR_GAP` (5 s).
- **A far end whose NAT changed its port keeps its link** (`_moved`). A frame from
  an unknown port of the same address, with a sequence in the window *and* an
  acknowledgement of what we sent last (2^46 for a blind guess) of exactly one
  link, silent for `_LINK_SILENT`, moves that link there, once per `_MOVE_GAP`
  (5 s). Until it may, the frame is dropped rather than taken for a new link, which
  would acknowledge the old one's data. Somebody who sees the traffic can copy a
  frame and move a quiet link away until its far end next speaks after the gap;
  they could already cut it, and they read nothing of it.
- **It says what happens to it** (`note`): a retransmit timeout that dropped the
  window to its floor (once per `_NOTE_GAP`, with how many since), a send
  refused, the peer going silent, the peer closing — each with the round trip,
  timeout, window and queue at that moment. `stats()` carries `timeouts`.
- **Every frame is an arrival, not only the ones carrying data.** The death
  verdict above is measured from the last frame `process_incoming` saw, and
  `_process_frame` used to hand it the data frames alone — so a link was judged
  on the traffic *above* it while the keepalives the timeout is named after were
  dropped on the floor. An idle link, which sends nothing else, died after 75 s
  with a peer answering every one of them; the 20 s mesh PING is what hid it,
  which is why the timeout had to be stated against a *traffic* cadence rather
  than against three missed keepalives. A keepalive, an ack and a fin now record
  the arrival and deliver nothing — the branch in `process_incoming` that says
  so was unreachable from the transport until they did. A DATA frame declaring
  no payload is the one frame dropped before it is seen: no sender builds one.
- **Opening survives a loss, with no change to the wire format.** Three pieces,
  each a single lost datagram that used to end the connection:
  - `connect()`'s keepalive is what makes the far side create the link, and
    nothing acknowledges it. It is sent again after each of `UDP_OPENING_WAITS`
    until the far end is heard (`_opening_loop`);
  - the receiver takes its cursor from the first frame it sees, so a second
    frame that overtakes a lost first one put the cursor past it, and the resend
    was then refused as old *and acknowledged as delivered*. Until the far end
    is known to have a cursor (`_ReliableLink.opened`: it acknowledged a frame,
    or the point just before the first), **one data frame is in flight at a
    time** (`opening_clear`), which costs one round trip once per link;
  - a frame without data carries the next sequence, and could do the same. While
    the opening frame may be lost it carries that frame's own (`_control_seq`).
  All of it is on the sending side: an old receiver is protected too, and an old
  sender facing a new receiver behaves as it did.
- **A finished link gives back its socket and its tasks when it ends**
  (`_release`), not when somebody calls `close()`: a link the far end closed, or
  that went silent, was "closed" already, so `close()` returned at once and the
  descriptor was never freed.
- **The listener cannot be closed by an address.** `_wire` turns every
  destination into what this socket can be given, or refuses it: asyncio answers
  a port it cannot encode by closing the socket, and a host name would be
  resolved by `sendto` on the loop. If the socket goes away all the same
  (`_socket_lost`), it is opened again on the same port (`_reopen`,
  `UDP_REOPEN_FIRST` doubling to `UDP_REOPEN_MAX`), its links move to the new one
  and `faults` has the reason; `bound_endpoint()` is `None` meanwhile.
- **IPv6.** Bound to `[::]` the listener is dual-stack; bound to one address it
  has that family. Its table is keyed by `canonical` addresses, and a raw
  datagram's source is handed on as the same `(host, port)` pair. `dial()`
  picks, among a name's addresses, one its socket can reach.
- **A full table makes room** (`_make_room`): one datagram opens a link, so when
  `_MAX_PEERS_UDP` is reached the oldest link the far end opened and never
  acknowledged anything on is let go, from the source holding the most. A link
  that answered, or that this node opened, never is.
- `UDPServer`: **one shared socket**, multiplexed by source `(ip, port)`. A
  datagram from an unknown source creates a `UDPTransport` +
  `on_new_connection` — like a TCP accept. `NPPB`/`NPAK`/STUN datagrams are
  routed to `on_raw_datagram` (hole punch), not to a reliable transport. The
  dispatch table counts **live** transports: a closed one releases its slot
  (`remove_transport` on close and on the keepalive's death verdict,
  `_reap_closed` when the table is read), because counting the dead meant 128
  datagrams from 128 source ports disabled UDP for the life of the process,
  including for a known peer whose link had died and wanted to come back.
- **Sequence numbers start random**, and the receiver learns the peer's starting
  point from the first frame of any kind — which is the keepalive `connect()`
  sends before any data, so the cursor is set before a data frame can arrive.
  The frame header is *not* authenticated (only the mesh Packet inside it is)
  and a link's endpoints are public gossip, so a cursor starting at zero was a
  free target: one spoofed frame at the next expected sequence advanced it, and
  the real peer's next frame was then dropped as a duplicate. Randomising does
  not make the header authentic — that would be a design change — it removes the
  guess. A delivered payload that is not a decodable packet is counted
  (`undecodable`, visible in `stats()`): a real peer's frames decode, so it is a
  fault worth seeing rather than silence.

## Store-and-forward (`transports/spool.py`)

A `spool://` address is taken from this node's configuration only
(`DIAL_FROM_GOSSIP`, above).

The mesh also runs over a **directory/file** (`spool://DIR`): each node writes
its outgoing packets to a file and polls (`_POLL = 0.02 s`) the peer's file. For
offline / very high latency links ("a USB stick carried on foot"). The same
handshakes and sessions, with no socket. It does not keep order
(`ORDERED = False`), so a version-2 link over it accepts frames in any order inside its
window.

**Whoever can write to that directory chooses what its names lead to**, so
`_open` takes a spool file only if it is a plain file with one name, in a session
directory that is not a link (`O_NOFOLLOW` on both, opened relative to the
directory, then `fstat`; `O_NONBLOCK`, or a pipe would hold the thread). Anything
else ends that link, or leaves that session unaccepted, and the listener goes on.
A symbolic or hard link there had this node write its packets into, and read them
from, any file it could open. The path of the spool itself is the operator's, links
included. A file is read `_MAX_READ` (256 kB) at a time and parsed off the loop.

They also decide how many sessions appear, so
`SpoolServer` bounds both: `_MAX_SESSIONS` live links at once, `_MAX_SEEN`
remembered names, and a directory whose name is not exactly what `connect`
writes (`sess-` + 16 hex characters, `_SESSION_RE`) is not a session at all.

**Records keep the order they were sent in.** Each write and its `fsync` run in a
thread, one at a time per link (`_writing`). Two at once could swap an end-to-end
answer and the first message it unlocks, and a message no session can open is
dropped. The descriptor is never closed under a write (`_close_out`): its number
would go to the next file the process opens, with the rest of the record.

## NAT traversal: meetings (`mesh/traversal.py`, `proto2/meeting.py`)

> This is the one place the core knows a concrete medium, and it is declared as
> such in `AGENTS.md` §3 rather than admitted in a heading. A hole is punched
> through a stateful datagram NAT by sending from the very socket the listener
> owns; there is no transport-agnostic way to say that.
> `tests/test_medium_agnostic.py` holds the exception to exactly UDP, and holds the punch path to the interface: it
> reads **no** private of a medium.

What the punch path actually needs is declared on `BaseServer`, so the core asks
rather than inspects (`src/transports/contract.py`):

| capability | who calls it | why |
|---|---|---|
| `bound_endpoint()` | `udp_port`, the join check | the port a peer must reach — read off the socket, so a port-0 listener reports the real one |
| `send_raw(data, remote)` | meeting datagrams, questions about our address, hole-openers | signals that have no link yet, so no `send()`; best-effort, never raises |
| `holds(remote)` | the hole-opener | "is a link forming?" — so opening stops the moment one is |
| `dial(address)` | join | `adopt` for `host:port` as a person writes it: resolves a name off the loop, and answers `None` when the listener's socket cannot reach it, so the caller dials an ordinary link |
| `adopt(remote)` | `dial`, `_open_met` | a link over the *listener's* socket (a fresh socket traverses nothing); idempotent, so one link per address |

A medium that cannot punch inherits the defaults, which make the traversal
simply not happen — the honest answer for a stream or a file. This is why the
exception is one of *naming* a class and not of knowing its privates.

Two further capabilities are declared on `BaseTransport`, because the keepalive
bursts that open a punched link are the other place that used to reach in. They
prod a link that cannot yet speak packets, so they are not `send()`:

| capability | who calls it | why |
|---|---|---|
| `scheme()` | `_peer_scheme` | "what medium is this link?" — the replacement for an `isinstance`, carried by the *link* rather than the listener |
| `is_closed()` | `_udp_join_bridge`, `_open_met` | stop the burst the moment the link dies, instead of sleeping out the count on a dead socket |
| `keepalive()` | the same two | one link-level keepalive on the wire, before there is a session; returns False on a medium with no such notion, ending the burst |

`scheme()` is on the transport, not the server, and that placement is the
whole point: a link may be *dialled* (`UDPTransport.connect`), in which case no
listener made it and asking a server which links it owns answers "no". An
earlier draft of this contract asked `owns(transport)` of `BaseServer` and it
was wrong for exactly that reason — the initiator half of every punch stopped
being counted. A dialled link still knows what it is.

The invariant watches the *name being read*, not the owner: the first sweep's
reach-keyed-on-owner check missed `transport._closed` and `transport._link`
inside a loop whose parameter was an unannotated local, so those two survived
until the check was widened.

### How two nodes meet

Between two version-2 members only. Everything is said inside the end-to-end
session they have through some relay, which sees one more session message and no
address. A version-1 node cannot be met; packet types 0x10 to 0x13 are ignored and
never reused.

1. `_ensure_route_to` found nothing to dial, or `_maybe_upgrade_path` wants better
   than a relay (at most once per `_UPGRADE_COOLDOWN`): `_meet(target, timeout)`.
   The meeting is a task of its own and goes on past `timeout`: its link is worth
   having even late.
2. Each side gathers up to 8 **candidates**: its address seen from outside, the next
   ports when its box counts, its global IPv6 addresses, its local ones.
   A sends `MEET(meeting 8, secret 32, candidates)`, B answers
   `MEET_REPLY(meeting, candidates)`. A repeats, `V2_MEET_ASKS` in all. No clock is
   involved.
3. Both send at once, **from the listener's socket**, to the addresses worth trying
   (below): 9 rounds in 5 s, close together at first. A datagram that comes from an
   address nobody announced makes it a candidate too, 4 at most.
4. An address is **the way** when it answered a number we had sent *to it*. Then the
   larger `NodeID` opens the link there (`adopt`), and knocks until the other end
   challenges it; the smaller one waits for it. From there it is an ordinary link,
   sealed and authenticated like any other, with the identity we meant to meet
   (`expected_id`).

A datagram has 38 bytes:

```
"NPPB" ‖ meeting(8) ‖ role(1) ‖ seen(1) ‖ number(8) ‖ tag(16)
tag = HMAC-SHA256(HMAC-SHA256(secret, L ‖ "meeting" ‖ meeting), all before)[:16]
```

`seen = 0` asks and `seen = 1` repeats the number asked with. A copy sent on from
elsewhere may add a candidate; it never makes a way, because the answer has to come
back from where the number was sent.

`worth_trying` chooses among the candidates of the other end, who may lie: a private
address on a network we stand on, two others at most when both seem to be behind one
box, and no port below 1024 but 80 and 443.

**Both ask at once**: the meeting of the larger id stands, and whoever waited for the
other waits for this one. **It fails**: the relay goes on serving, and that node is
not tried again for 60 s, doubling to 15 min, until this machine changes network.

### Where we are seen from

Only our own listener's socket can ask, since a box gives each socket its own
mapping, and only when a meeting needs it: nothing runs and nothing is kept open
between meetings. Two places at different addresses are asked: members of the
network with a public UDP address first (`"NPAK"`: 36 bytes asked, 24 or 36
answered, so a forged source is no gain), then STUN servers for what is missing.
`stun = false` leaves the members alone. The answer is kept 30 s when both agree,
since some boxes forget a silent mapping after that; and dropped when we move.

Two different ports mean a box that gives **each conversation its own**. If they are
at most 16 apart it counts, and the next four are announced as well.

| box A | box B | |
|---|---|---|
| one port for all (ordinary) | the same | a way |
| each conversation its own, at random | lets an address answer from any port | a way: B learns A's port when it arrives |
| the same, counting | anything ordinary | a way, if nobody else took the next ports |
| each its own, at random | lets in only address **and port** written to (Linux) | none: relayed |
| each its own, at random | the same | none: relayed |
| none, IPv6 with a firewall | the same | a way, with a listener on `[::]` |

### What a member can make us send, and where

A `MEET` names addresses, so a bad member can name somebody else's.

- **Which**: never loopback, link-local, multicast, reserved, unspecified, a
  private `.255`, or IPv4 written as IPv6: the message is refused. A private address
  is tried only when both are seen at one outside address, or when it is on a
  network we stand on.
- **How much**: 12 addresses × 9 rounds = 108 datagrams of 38 bytes for a meeting,
  7 kB with headers; 4 meetings a minute for one member and 30 for all; 8 answered at
  once. Answers are one for one, 64 at most, to authentic datagrams only. So one bad
  member buys less than 0.5 kB/s towards somebody else, and the whole network less
  than 4 kB/s from one node.
- **For nothing**: a datagram of no meeting under way costs a comparison of 8 bytes,
  and one with a wrong tag costs an HMAC. No signature is ever checked.

## Address discovery & reachability

**A STUN response is only believed if we sent that request.**
`_ask_places` keeps the transaction id it drew and the address it wrote to;
`_outside_answer` requires both and takes one answer. `stun._parse_binding_response` *does* compare
the transaction id — but it was handed `data[8:20]`, the id out of the datagram
being checked, which makes the comparison a tautology. The listener socket is
unconnected, so that left any host able to set the address this node believes it
has, and then advertises to the mesh. The lookup also goes through
`ip_utils.bounded_getaddrinfo`, not `loop.getaddrinfo`: this was the one call
site in the tree still using the executor asyncio joins at shutdown (gotchas §2).

**An AutoNAT answer is only believed if we asked the question.** `probe_reachability`
records `(peer id, scheme)` with the port asked about and a short TTL
(`_note_reach_probe`), and `_handle_reach_probe_ack` requires a match, consumes
it, and ignores anything else. What a node advertises and whether it offers
itself as a relay rests on this, so an unsolicited "yes" from one peer could make
a NATted node announce itself as reachable — a black hole for everyone who then
routes through it.

### Which addresses are ours (`own_addresses.py`)

An address of this node that no interface holds keeps **its source and its
proof**. They are two tables, because they answer two questions.

| source | who says it | slot |
|---|---|---|
| `http` | an HTTPS service we asked | one per address family |
| `stun` | a STUN server we asked | one per address family |
| `peer` | `OBSERVED_ADDR`, or the address a peer dialled back | one per peer, `_MAX_EXTRA_ADDRS` peers |
| `configured` | the operator, `public_address` | `_CONFIGURED_ADDRS_MAX` |

A source replaces its own slot and can fill nobody else's. It used to be one
list of eight strings where the first eight won for good: one peer could send
all eight. Addresses the internet does not route are refused. A slot expires
after `_OWN_ADDR_TTL`.

**A peer's word alone is never enough.** An address is *vouched for* when a probe
of our own or the operator says it, or two peers on two different networks do
(a /24, or a /48 in IPv6: two identities on one machine are one witness). Until
then it is known and never announced. What a member answers about our outside UDP
address is used for one meeting and never kept as an address of ours.

**A proof covers exactly what was tried**: scheme, port, address family, address.
It records who dialled us back and when.

| what happens | what falls |
|---|---|
| STUN answers from another port, the internet comes back, a container bridge appears | nothing |
| our own probe finds another public address | proofs about the old one, and whoever still names it |
| the interface address the path ended on is gone | that proof: the router forwards to nobody |
| nothing listens on the port any more | that proof (`keep_only`) |
| `_PROOF_DENIALS` = 2 networks fail to reach us since the last success | that proof. One "no" is one node's trouble, or its malice |
| nobody renews it for `_PROOF_TTL` = 1 h | that proof |

A discovered address is advertised while a live proof covers it and it is
vouched for, and stops the moment either ends. Pairing an address with our own
listener port on no evidence is a claim about somebody else's NAT: two nodes
behind one public IP used to announce the same URI and strike each other's entry
off (`note_wrong_address`, "it answers as somebody else").

- **Two audiences, two proofs** (`ip_utils.ip_reachability`). A `lan`
  descriptor is confirmed by any inbound authenticated link: the listener
  works. A link-local address is no audience at all and gets no descriptor
  (`advertisable_ips`). A descriptor follows the **bind host**, as
  `expand_listen_uri` does: a wildcard listener has one per address the machine
  holds, one bound to an address has that one, a loopback listener has none. A
  `world` descriptor is a claim about the NAT, and `node._name_sources` holds
  each one to a proof of its own address and port, whatever the medium answered
  for its scheme as a whole.
- **Only the families a listener is bound to** (`ip_utils.listen_families`).
  `0.0.0.0` is IPv4 and `[::]` is IPv6 (`asyncio` sets `IPV6_V6ONLY`). The
  default listener is IPv4 only and its port used to be announced on the
  machine's IPv6 addresses too, which dialers try first. Announcing less was
  chosen over listening on both: an IPv6 address has no NAT in front of it, and
  opening a port on it is the operator's decision (`tcp://[::]:9000` as a second
  listener).
- **"Off our own networks"** (`node._off_our_networks`) is a globally routable
  source address that is not on our site: not our own public address looped back
  by the router, and in IPv6 not in the same /56 as an address of ours. The
  laptop beside us has a global IPv6 address too. A relayed link is never
  evidence: nothing was opened to us.
- **Interface addresses need no proof to be advertised.** A peer that cannot
  reach one simply fails to.
- **The operator's word** is the `public_address` setting (`host` or
  `host:port`), for what the machine cannot see: a container knows only its
  bridge address. A host alone is announced at each listener's own port; a port
  is the one the outside sees **for TCP**, and it is then that port AutoNAT asks
  about. It is announced without proof, with `source: "configured"`, and is not
  called confirmed until somebody has dialled it. A concrete listen URI
  (`tcp://their.public.ip:9000`) is still returned unchanged.
- **What an invitation names** (`InvitesMixin._addresses_of`,
  [`network.md`](network.md#inviting)): the addresses a node announces, each dialled by
  another member before a short code is made of one.
- **When a collision happens anyway, the cause is named.** "It answers as
  somebody else" is true and useless; `_wrong_node_detail` says *both nodes are
  behind 93.184.216.33, and one port can only reach one of them*.

`console_snapshot` carries the whole table under `own_addresses`.

### The proof is produced rather than waited for

`_autonat_loop` asks a peer to dial us back. It waits on an event and on nothing
else, because a probe costs that peer a connection:

| bound | value | what it is for |
|---|---|---|
| `_AUTONAT_FIRST` | 5 s | after start, once there is somebody to ask |
| `_AUTONAT_RETRY_MIN` … `_MAX` | 30 s → 900 s | per round that proved nothing new — an ACK saying "no" is a complete answer, and asking again in thirty seconds will not change it |
| `_AUTONAT_REFRESH` | 1800 s | a proof older than this is asked about again |
| `_AUTONAT_IDLE_MAX` | 300 s | nothing to ask, or nobody to ask: a wake ends it, the ceiling only bounds a wake we miss |

**Whom it asks**: a peer off our own networks, the one asked longest ago. It used
to be the first in the list every time, so one node decided alone. A peer proves
only the family it reaches us over, and is asked only about listeners of that
family. It is not asked about UDP when we have been sending datagrams to its
address: our NAT lets that address in whatever the router forwards.

**What it asks**, `REACH_PROBE`: `scheme length(1) | port(2) | scheme`. The
responder dials the address it observes us at, never one we name.

**What comes back**, `REACH_PROBE_ACK`:
`scheme length(1) | reachable(1) | scheme [| port(2) | address dialled]`. The
bracketed part is newer; an older node stops reading before it and its own
answers end there (`decode_reach_answer` reads both).

**Who answered matters.** Two nodes behind one router share an address, and the
port leads to one of them. The responder used to say yes when any NMesh node
picked up; it now compares the id in the challenge with the node that asked. An
older responder still says yes for anybody, so the node that asked holds every
yes against its own listener (`_reach_witnessed`): it must have accepted a
connection since the question, and from off its networks when the answer does not
come from a responder that checks.

**An inbound connection from the internet is a reason to ask, not a proof.** It
shows that some port of some address leads here, and a router may forward 19000
to 9000. The peer that just arrived is asked at once instead
(`_ask_autonat_soon`, never more often than `_AUTONAT_RETRY_MIN`).

### A listener that did not start

A taken port does not stop the node: it can still dial, relay and serve its
console. `start()` and the launcher's UDP listener record what failed
(`_note_listen_failure`): in the snapshot under `listen_failures` (`uri`,
`reason`, `retrying`, `age`), as an alert, and on the startup banner, which lists
what the listeners themselves answer. The failed address is never announced. It
is tried again from `_LISTEN_RETRY_MIN` to `_LISTEN_RETRY_MAX`, and by
`retry_listeners()`; removing the listener ends that. A `start_udp` that fails
leaves nothing behind, so the next one starts afresh. A listener asked for from
the console fails to the person asking and is not retried.

### Where addresses come from

- `OBSERVED_ADDR`: a peer accepting our connection sends back the source IP it
  sees. One slot for that peer. A new address makes us re-check our addressing,
  at most once per `_OWN_ADDR_NEWS_GAP` for one peer whatever it invents.
- STUN (`stun.py`): the public reflexive UDP address. Only its **address** is
  compared between two checks: each request leaves from a new socket, so its port
  differs every time. Bounded DNS resolution (`_bounded_getaddrinfo`, a daemon
  thread abandoned on timeout — otherwise a stuck DNS freezes shutdown, see
  `gotchas.md`).
- **Our own addresses are read without holding the loop**
  (`ip_utils.probe_local_ip_addresses`). Part of the list comes from resolving
  our host name, which asks a DNS server on many machines; that runs in an
  abandoned daemon thread with a two-second limit. When it does not answer, the
  last answer stands, minus what this machine no longer holds: a slow resolver
  must not read as a change of network.
- **A change of route is noticed within `_ROUTE_INTERVAL = 2 s`**
  (`route_addresses`: four system calls, no lookup, no packet), and
  `on_change` is told **before** the network probes run, which are slowest on
  the network that has just changed. What the node does with it is in
  [`routing.md`](routing.md#this-machine-changed-network-_network_moved).
- `NetMonitor` (`net_monitor.py`): re-checks local addressing on a short timer
  and re-runs the network probes (public IP over HTTP, STUN) on a *trigger* (a
  changed local IP, a clock jump = suspend/resume, a `poke` from the node, a
  periodic refresh). Bounded probes, silent failure, **never blocks the loop**
  (`discover_public_ip` in a daemon thread, see `gotchas.md`).
- **An urgent poke** — `poke(reason, urgent=True)`. An ordinary poke says our
  addressing *might* have moved (a peer connected, an observed address
  arrived), and is rate-limited to one network check per `_MIN_FULL_GAP = 30 s`
  precisely because pokes are reachable from what a peer does. One caller has
  evidence rather than a suspicion — links to several nodes lost at once, see
  [`routing.md`](routing.md#several-nodes-lost-at-once-is-evidence-about-us) —
  and for it the gap becomes `_MIN_URGENT_GAP = 10 s`. It **shortens** a bound,
  it never lifts one: a peer flapping its link must not buy a STUN request and
  an HTTPS fetch per flap. The flag is read and consumed at the top of the
  pass, so an urgent poke landing mid-check arms the next one instead of being
  swallowed by a check that had already decided what it was doing.

## Link keepalive (`_link_keepalive_loop`)

A healthy but **idle** link is reaped at `_READ_TIMEOUT` (TCP 60 s). The node
therefore PINGs every established peer every **20 s**
(`_LINK_KEEPALIVE_INTERVAL`), well below it. The links of the **maintained set**
(`_neighbor_slots`, the `_NEIGHBOR_FLOOR = 3` nearest — see `routing.md`) are
pinged **first**: those are the ones the node commits to holding, and they must
never be starved by a slow or dead peer placed earlier in the list. If the count
of live links falls below the floor at the end of a cycle, neighbourhood
maintenance is woken immediately. Both ends do this → traffic in both
directions; any incoming frame rearms the timeout. Started in `start()`/`join()`,
stopped in `stop()`. Never raises. (That PING also carries `announced_uris` →
address gossip, see `routing.md`.)

**Two clocks, not one.** Since multi-link operation (below) a link may need a
probe every hundred millisecond, and every other link must go on costing one
wake-up every twenty seconds. So the loop is a **due-time** loop: each link
carries its own `ka_due`, the loop sleeps until the soonest of them (never less
than `_KA_TICK_FLOOR`, and woken early by `_keepalive_wakeup`), and the *sweep*
— reaping the silent, expiring tarpits, re-forming the bundles, judging
behaviour — stays on `_LINK_KEEPALIVE_INTERVAL`, because none of that is
per-link work.

At rest nothing changed: every link is due in twenty seconds, so the loop
sleeps twenty seconds. The gotchas' "timers that exist to find nothing" budget
is unaffected.

**One probe may wait `_KA_SEND_WAIT` (1 s), no longer.** The links are probed
one after another, so a probe that waits is a wait every link after it pays: a
UDP link whose queue stayed full stopped every probe on every link for ten
seconds — seen in a trace as ten seconds with no `PING` to anybody. A probe that
could not be queued is not withdrawn; it expires as lost, which is what it is.
The link says so in the log, once a minute at most.

The same sleep measures the **event loop's lag**: how much later than asked it
woke. Past `_LOOP_LAG_WARN` (250 ms) that is logged — every link on the node
waited that long too, and the far ends read it as loss. A timer that already
runs, so measuring costs no wake-up.

### A probe count stopped being a duration

`_reap_silent_links` cut a link after `_DEAD_LINK_PROBES = 4` unanswered
probes, and the comment explaining the number said "over a minute of one-way
silence" — true only while every link was probed on one interval. On a bundle
member probed ten times a second, four probes is **four hundred milliseconds**,
and cutting a link for a hiccup is exactly the thing benching exists to avoid.

So the run is joined by the time it always stood for
(`_DEAD_LINK_SILENCE = _DEAD_LINK_PROBES × _LINK_KEEPALIVE_INTERVAL`, read off
`LinkQuality.answered_at`) and a link has to fail **both** tests. The verdict
then means the same thing at any cadence — which is the point, and neither half
alone gets there: the run alone cuts a fast-probed link for a hiccup, and the
silence alone cuts a link on a very slow medium that nobody has probed yet.

## Traffic profiles (`mesh/traffic.py`, `MeshNode.set_traffic_profile`)

A call and a file want opposite things from a link, and the node cannot tell
them apart: both are encrypted DATA to one peer. So an app **says** what its
traffic to one node needs — `realtime` (a lost packet back fast, no
reordering) or `bulk` (the most a long path carries) — for a while
(`DEFAULT_TTL` 60 s, at most `MAX_TTL` 600 s, renewed by declaring again), over
the data connector's `PROFILE` frame or `ConnectorClient.set_profile`.
**Optional by design**: each mechanism costs something somebody else pays, so
nothing changes for traffic nobody declared.

| profile | UDP | TCP | MLO |
|---|---|---|---|
| none | timer floor 200 ms | as configured | striped |
| `realtime` | timer floor 50 ms | as configured | best link alone |
| `bulk` | timer floor 50 ms | `bbr` congestion control | striped |

- **Which links.** A profile is declared for a *target*; the links told are all
  the links to whichever node leads the way there — the target itself when we
  hold a link to it, the first hop otherwise (`_apply_traffic_profiles`). Run
  when a declaration changes, when a link comes up, and on the keepalive sweep,
  which is where expiry and a changed route are noticed. A link is told only
  when what it carries changed (`medium.set_profile`, `BaseTransport.set_profile`:
  a hint any medium may ignore).
- **Bounded, never evicting.** `MAX_PER_APP` targets per app, `MAX_TARGETS` in
  all; a full table refuses rather than pushing another app's declaration out.
  The last client of an app disconnecting takes its declarations with it.
- **Local.** Nothing is sent to the peer: each side's sender is the one that
  decides how it resends, so each side's app declares for its own direction —
  a call is placed on both ends.
- **Who declares.** `call` declares realtime while it streams; chat's file
  transfer declares bulk while a file of more than one chunk goes; the speed
  test declares bulk while it loads a link (`profile: "default"` measures the
  link as undeclared traffic finds it).

## The keepalive accord (`mlo.accord`, `KA_PROPOSE` / `KA_REQUEST`)

A cadence is a cost, and it is paid by **both** ends: the prober spends the
packet, the answerer spends the answer. So neither may simply choose it, and
neither may be made to spend more than it offered to.

Each node declares **four** numbers — a range per mode — in a `KA_PROPOSE` sent
once the link authenticates, beside the capability record:

| | what it says | default |
|---|---|---|
| `keepalive_fast_min_ms` | the fastest I will ever be probed, striping or not | 100 ms |
| `keepalive_fast_max_ms` | the slowest that is still worth calling *fast* to me | 1 s |
| `keepalive_slow_min_ms` | the fastest I want to be probed when nothing is happening | 15 s |
| `keepalive_slow_max_ms` | the slowest I can be probed before I stop believing the link | 20 s |

A peer's four arriving out of order are sorted (and judged, `well_formed`).
An operator's through `network.mlo` are **refused** instead, naming the order —
they used to be swapped without a word. `config.save` still sorts and reports
what it stored (`adjusted`), and the start-up path sorts and logs it, because a
node that will not start over a hand-edited file is worse.

Both ends then apply `mlo.accord` to the two declarations and get the same
answer, so **nothing is exchanged to settle it** and there is no state where one
end thinks something was agreed and the other does not (the same trick as the
canonical link and who opens in a meeting).

```
fast = max(the two fast floors)          … and a fast mode exists only if
                                           fast ≤ min(the two fast ceilings)
slow = max(the two slow floors, min(the two slow ceilings))
```

### Why four and not two

One range was the obvious shape and it is short by half. With a single
`[min, max]` only the **floor** protects anybody: it is a `max` across the two
nodes, so nobody can be dragged below what they declared. The ceiling is a
`min` — and a `min` is a lever anybody can pull. A peer proposing `(100, 150)`
pulled the shared ceiling to 150 ms, and this node, which clamps its cadence
into the accord, would have probed that link six times a second for as long as
it stayed open. Eight bytes, once, per link an adversary opens.

There is no way to write the two-number model where the ceiling is not either a
lever or ignored. Four numbers give each *mode* its own floor and ceiling, and
then **both agreed cadences are a `max` over something each node declared**:

> There is no expression in `accord` a peer's number enters where being smaller
> helps it. **Nothing a peer sends lowers this node's own probe interval** — not
> bounded by a constant, not clamped afterwards; it is the shape of the
> arithmetic. `test_no_declaration_at_all_can_lower_either_cadence` sweeps every
> corner of the hard range against a node on defaults and says so.

The two ceilings still do real work, and it is the honest kind:

- **`fast_max` decides whether striping happens at all.** A phone offering
  `fast = [2 s, 5 s]` and a server offering `[100 ms, 500 ms]` have no cadence
  both would call fast, so `fast_ok` is false and the pair is **not bundled** —
  rather than one of them paying for the other's idea of it. That is the whole
  of "do not drain the other's battery for something neither of us gets
  anything from", and it is a node's strongest opt-out: raising `fast_min` past
  a peer's `fast_max` ends the question, and no request can override it.
- **`slow_max` is how a node says a link has gone too quiet to believe.** It
  loses to a peer's `slow_min` when the two disagree, because at rest the
  cheaper answer is the right one — but see the medium's own timeout below,
  which is the constraint that actually binds.

### A busy node offers a higher fast floor

A relay pays for other nodes' consoles: every link a peer probes at the fast
cadence costs it ten answers a second, and nothing it configured could bound
the total. So what a node *offers* is its configured bounds with the fast floor
raised to keep the links probing it fast under `mlo.FAST_PROBE_BUDGET`
answers a second (`mlo.loaded_bounds`), recomputed on the keepalive sweep
(`_rebalance_probe_floor`) and re-proposed only when the rounded floor moves.
`accord` takes the higher floor of the two ends, so every peer follows without
being asked — and since the floor never passes `fast_max - 1`, bundling with a
busy node gets slower, never impossible. Measured: twenty leaves awake on one
relay, 810 → 400 packets a second, every bundle still active. The configured
bounds stay in `_ka_configured`; `keepalive_bounds()` is what is offered.

### The medium has the last word on going quiet

Two nodes can agree to idle at five minutes over a transport that reaps a
silent link at sixty seconds, and neither can see that from the accord: it is a
fact about the wire, not about the pair. So the medium declares
(`BaseTransport.idle_timeout` — TCP reports its `read_timeout`, UDP its
`keepalive_timeout`, a spool directory reports nothing) and the core keeps the
idle cadence to `mlo.IDLE_TIMEOUT_SHARE` of it: the same three-to-one margin the
UDP keepalive already holds itself to, read backwards.

Applied **locally**, not folded into the accord, because the two ends may run
different transport settings and each is right about its own — and it may only
ever take back what the medium cannot afford, never push the cadence below what
the pair agreed. Which is why a node wanting a genuinely deep sleep raises
`tcp.read_timeout` as well as its own `slow_max`.

Everything the pair does afterwards sits inside that accord, and three things
follow from it.

- **Every PING says when the next one is due.** The tail is
  `next_ms(4) ‖ token(8)`, appended after the address list — a trailer, which is
  the whole compatibility story: `_decode_addresses` has always stopped at the
  last address, so a build without this reads a tailed PING as the PING it
  always read. The tail is only *sent* to a peer that announced the `keepalive`
  feature, which is a different question — see **What silence means** below.
- **…and carries the addresses only when the peer might not have them.** See
  *What a probe weighs* below: at ten a second, an unchanged address list is
  most of the packet and most of the work.
- **The answer echoes the token.** `on_ping`/`on_pong` keep only the latest
  probe, which is right at twenty seconds and useless at a hundred
  milliseconds: with several probes in flight, every answer but one arrives
  unmatched. `LinkQuality.sent`/`answered`/`expire` resolve each probe
  individually, which is what makes the recent window honest.
- **A `next_ms` outside the accord is a finding** (rule K1), not an error. The
  two agreed cadences *are* the two ends of the window it is judged against —
  nothing between striping and idling is out of bounds, nothing outside them is
  in — and that window is what makes "faster than we agreed" a thing that can be
  *said* about a peer at all. Nothing is counted for `_KA_GRACE` after an accord
  moves: a proposal crosses the link at the speed of the link.

### Asking a peer to slow down (`KA_REQUEST`)

`request_keepalive(target, wanted_ms)` asks the far end to probe this link less
often — "I am going to sleep". It is **deliberate, never automatic**, and that
is a decision rather than an omission: a node that asked automatically would
meet a node that automatically takes the fast lane back, and the pair would
spend the link arguing about how often to probe it.

> **A request can only ever ask for less.** One that asks for more is dropped.
> Granting it would make a four-byte packet a way to spend somebody else's
> battery and bandwidth, on the one plane that exists to stop exactly that.

It is clamped into the accord in both directions, so a peer can neither speed
this node up nor slow it past the idle cadence the two of them already agreed.

> **A request is a "go quiet for now", never a setting.** It is honoured in
> *both* modes — "stop probing me so hard" is worth nothing if striping ignores
> it — and it lapses at `_KA_TOLD_TTL`; a peer that still wants the quiet says
> so again. The **durable** way not to be probed hard is the declared fast
> range, which no request can override and which a peer cannot ask us to widen.
> Keeping those two apart is what stops a four-byte packet becoming a
> configuration change somebody else made.

Once the request has lapsed, the next probe carries the fast cadence again —
which is the announcement that legitimately refuses it.

The peer has two correct answers, and only two:

| what it announces | what it means | finding |
|---|---|---|
| `next_ms ≥ what was asked` | honoured | none; the request is cleared |
| `next_ms = the accord's floor` | "I want the fast lane back" | none; the request is cancelled |
| anything else, after the grace | a third cadence | **K2** |

The floor announcement is what keeps a refusal from looking like silence: the
peer is entitled to want the fast lane, it is only not entitled to say nothing.

A proposed window whose floor sits above its own ceiling is **K3** — a claim
that cannot be true — and the proposal is dropped rather than adopted: believing
a window we have just called impossible would be the accusation and the
compliance in one breath. See `behaviour-rules.md`.

### What silence means, in both directions

`peer_speaks` answers "may we use this plane with a peer that has said
nothing?", and the answer is **yes**: every name in the classic set predates the
negotiation, and a node from before it must keep receiving exactly what it
received before (`features.py`, rule 2).

A name added *after* the negotiation is the opposite case, and reading it the
same way is a bug with no error message. Silence about `keepalive` is a peer
that will not echo the token — so every probe would be unmatched and `expire`
would charge every one of them as a **loss on a link answering perfectly**.
Those names are listed in `features.SINCE_NEGOTIATION` and asked through
`peer_announces`, which requires the name to have been said.

## What a probe weighs

The PING carries our addresses (`announced_uris`) because liveness and address gossip happened
to want the same packet. That was free at one probe per link per twenty seconds.
At ten a second it is the packet — measured on a node advertising five
addresses:

| | before | after |
|---|---|---|
| PING on the wire | 312 B | **92 B** |
| PONG on the wire | 87 B | 87 B |
| `_handle_ping`, receiving one | 30.2 µs | **6.4 µs** |
| `ping()`, sending one | 22.1 µs | **6.3 µs** |

Three changes, and none of them touches the wire format.

**The addresses go out when the peer might not have them** — our set changed,
or `_ADDR_GOSSIP_INTERVAL` has passed for that link — and the rest of the time
the probe is a probe. The interval is a *duration*, not "every Nth probe", for
the same reason `_DEAD_LINK_SILENCE` is: a probe count means one thing at rest
and another while striping. It equals `_LINK_KEEPALIVE_INTERVAL`, so a link
nobody is bundling carries them on every probe exactly as before, and it is
also the net under a lost PING — a peer that missed an update is told again
within it rather than never.

Sending none is **not a new kind of packet**: a node with nothing announceable
has always sent exactly this, so there is nothing to negotiate and no build
anywhere that reads it as unusual. On the receiving side an empty list takes
`RoutingTable.touch` instead of `add` — `add` merges and re-filters everything
already held, which is four microseconds of work to learn nothing — and falls
back to `add` for an id we have never heard of, because `touch` will not invent
an entry and this is the one path that may create one.

Both are cheap because the bucket is keyed by id rather than held as a list:
refreshing an entry is a `move_to_end`, not a scan under dataclass equality.
Restoring the second of the two below cost 11.7 µs a probe until that changed —
a security fix that ate the whole optimisation, which is its own lesson
(`gotchas.md`).

Two things `add` did are kept, and both are load-bearing rather than
bookkeeping. **An authenticated PING still proves recency**, which is what
keeps a live NATted peer with nothing to announce from being purged for having
nothing to say. And **`touch` re-appends the entry to its k-bucket**: bucket
position is the eviction order, so being heard from is what keeps a node out of
the firing line. Refreshing `last_seen` alone — which is what the first version
of this did — left the peer we probe ten times a second first in line to be
evicted while an id a stranger merely mentioned was promoted past it. See
`gotchas.md`.

**`advertised_uris()` is memoised on the lists it derives from** — the listen
URIs, the local IPs, the discovered ones, and the set of schemes proved
reachable from the internet. It was 15 µs of regex and per-character work per
call, recomputed on every probe, every `FIND_NODE` answer and every announce, to
produce the same five strings. The key is the whole of the input, so there is no
further thing to forget to invalidate — the failure a cache normally buys. (It
was three lists until the proof above became a fourth input; the key is written
as "whatever it reads" for exactly that reason.)

**`Packet.create` builds the packet once and draws its nonce in blocks.** It
used to construct one `Packet` purely to ask it for its own id and then a
second one to keep, and to make a `getrandom` syscall for every packet. Neither
is a property, both were on the send path of *every* packet this node emits:
3.34 µs → 2.40 µs each. A slice of a CSPRNG draw is CSPRNG output, so the block
buys a syscall and never a shortcut — and the nonce has to stay unpredictable,
because it feeds `msg_id` and a guessable `msg_id` is a way to seed a relay's
dedup window so a *later* legitimate packet is dropped as a replay. The pool is
dropped in a forked child, or both sides would hand out the same bytes.

## What choosing a link costs

`_route_candidates` runs per packet sent or forwarded, and it scores **every**
authenticated link to keep the best one per identity (`_authenticated_peers` →
`_link_score`). Two pieces of that score were doing per-packet work that only
changes per probe or never:

- **The medium's priority re-parsed the link's URI** — `_validate_uri`, a regex
  and a walk over every character — to recover a scheme that is a pure function
  of the string. `uri.uri_scheme` remembers it. There is nothing to invalidate:
  the priority *setting* is still read live, so an operator moving it is obeyed
  on the next packet; only the parse is kept. Bounded twice, because the strings
  can come from the network: nothing longer than `_MAX_URI_LEN` characters is
  stored, and a full table (`_SCHEME_MEMO_MAX`) is dropped rather than walked.
- **`recent_loss` counted the lost probes in the window** on every read — fifty
  outcomes, per link, per packet. It now keeps the count as outcomes go in and
  fall out (`LinkQuality._record`), and a test holds the count against a
  recount through every way an outcome enters.

Measured on the same VM (`_route_candidates`, links with a measured RTT):

| links | before | after |
|---|---|---|
| 1 | 11.4 µs | **6.4 µs** |
| 10 | 84.0 µs | **26.4 µs** |
| 40 | 230.1 µs | **95.7 µs** |

What remains is linear and is plain arithmetic, about 2.4 µs a link. Caching
the whole score would remove it, at the price of an invalidation on every probe,
every setting and every link that comes or goes — the kind of cache that is
wrong the day somebody adds a fourth input. Not taken.

## Multi-link operation (`mlo.py`)

A node holds several links to one peer as a matter of course — a LAN address
and a punched UDP path, IPv4 and IPv6. Exactly one of them carried anything:
`_link_to` picked the best by score, `_authenticated_peers` reduced each
identity to that one, and the other sat there being kept alive at our expense.

MLO spends both. Packets go down the members in turn, so the pair carries what
neither carries alone, and a link that starts losing is left behind in seconds
instead of at the next reap.

### Who may be bundled

Six tests, and each one is a way this could otherwise break a mesh.

| test | why |
|---|---|
| the **medium** declares `mlo` | `tcp.mlo` / `udp.mlo`, **on by default**: a probe every hundred milliseconds on a socket over IP is cheap, and the throughput and the reaction to a link going bad are what the node is for. Turn it off on a metered or battery-powered medium. A transport that does not declare the option at all (spool) can never be bundled, and that absence is the right answer rather than a gap |
| the **node** is awake | `mlo_active()`: somebody is using it, or `mlo_always` |
| the **peer announced** `mlo` **and** `keepalive` | one end missing is no MLO — which is the backward-compatibility story, and it is the negotiation's, not a special case |
| the accord has a **fast mode** (`fast_ok`) | a cadence *both* call fast. Without one the pair would be measured at whatever the slower tolerates and called multi-link operation: fifty probes at twenty seconds is seventeen minutes of history. Either end declaring a fast range that does not reach the other's is how a node opts out, and that opt-out has to work |
| the link is **direct** | not relayed, not `probation`, not tarpitted: a tunnelled link has no medium of its own to be a second one |
| there are **two of them** to one identity | one link is not a bundle and must not pay for one — and the node opens the second one itself, see [below](#where-the-second-link-comes-from) |

A link that passes is a **candidate**, and candidacy is what buys the fast
probe — not membership. A link only earns its place by being *measured* at that
cadence, so waiting for membership first waits for something that can never
happen. `_update_bundles` decides this once per sweep and writes the answer onto
the link (`ka_wanted_ms`), because `_keepalive_interval` runs per probe and must
stay O(1).

### What a bundle decides

Every number comes from the last `LinkQuality.WINDOW` (50) probes of *that*
link — the window the request named, stated once so the console and the bundle
cannot read two different ones.

- **Skew.** Members must measure within `mlo_skew_ms` (default 30 ms) of the
  fastest. Striping across 5 ms and 300 ms does not double anything: it delivers
  half the packets a third of a second late, which every consumer above reads as
  loss.
- **Reordering budget** = `2 × skew`. Deliberately generous: the skew is a
  difference of *round trips*, so the one-way spread it stands for is about half
  of it, and doubling again leaves the budget at roughly four times what a
  healthy pair produces. A budget that is too small is a consumer dropping
  packets that did arrive. Readable per node as `reorder_budget_ms(target)`.
- **Benching.** A member losing `mlo_drop_percent` (default 10%) of its window
  carries nothing — and **keeps its keepalive**, which is how it measures its
  way back in.
- **…and coming back needs half that.** One number in both directions is a link
  that flaps: with a fifty-probe window, one answer moves the share by 2%, so a
  link at the threshold would rejoin, drop, leave and rejoin about ten times a
  second — spraying traffic down the one link known to be losing it. The window
  damps nothing on its own; the margin (`mlo.RECOVER_SHARE`) is what does.
- **Two members**, `mlo.MAX_MEMBERS`. A third adds a second skew that nothing
  measures against the first.

An **unmeasured** link (fewer than `mlo.MIN_PROBES` outcomes) is never eligible:
unproven is not good, and handing half the traffic to a link nothing has come
back from yet is the failure the whole mechanism exists to avoid.

### Where the second link comes from

MLO worked, and *started* by accident.

A bundle is two links to one identity, and a node holds one. `_ensure_route_to`
stops at the first address that answers; a medium's retries skip a node
we are already linked to. Neither is wrong — one link is all routing needs — so the
second one existed only when the pair happened to dial each other over two
media, or when an operator pressed **Retry every address** by hand. A node could
sit next to a perfectly bundleable peer for a week and never bundle.

So MLO asks for it (`SECOND` in the
[book of wanted links](routing.md#one-owner-per-node-the-book-of-wanted-links-meshlinkspy-meshkeepingpy)).
`_update_bundles` is already the one place that decides who could be bundled, so
it is the one place that notices an identity **one link short** and names it.

Two rules pick the address (`_mlo_second_address`), and neither is a preference:

- **Another scheme.** Two links to one identity over one medium are collapsed as
  redundant the moment the second authenticates (`_redundant_links`), so dialling
  one is asking for the link we already hold to be closed. This is why a bundle
  is a LAN address *and* a punched UDP path, never two addresses of one
  transport.
- **A medium that declares `mlo`.** Exactly what the link we hold had to prove:
  the second link is probed ten times a second too.

Among the addresses that pass both, one that has **failed since the last
success** goes behind every one that has not (the failures ride the backoff
book, bounded at `_MAX_ADDRESSES` per identity); once all have failed it starts
round again. Always taking the first sent a live node back to one private
address of a peer's, unreachable from here, at every backoff, and never to the
peer's other address of the same medium.

And the bounds are the ones every other dial in the node obeys: it dials only
addresses **already known for that identity** (like the retry loop and the
console's button — "type a host and the node connects to it" is a different
feature with a different threat model), the far end must still prove it is that
identity, one dial at a time, `_MLO_DIAL_FLOOR` between two, an exponential
backoff per identity from `_MLO_DIAL_MIN` (10 s) to `_MLO_DIAL_MAX` (15 min),
doubling — a single lost handshake retries within a sweep, a dead address soon
costs one dial a quarter hour (it started at a minute, and one lost handshake
cost a minute of bundle, then two, then four: `BUGSVULNS.MD` 73) — and a book
bounded at `_MLO_DIAL_TRACKED`. It asks for nothing at all while the node is
asleep: the link it would open exists to be probed ten times a second.

What it does not do is close one. A link opened is a link the node has, and MLO
never takes one away — a node that goes back to sleep keeps both, at one probe
per link every twenty seconds.

> A peer only reachable through a meeting is the one case this cannot serve: one
> is held when there is **no** direct link, and by then there is one.

`mlo_status()["waiting"]` is the same book, for an operator: what is one link
short, and the address MLO would open it on — which is what the console's
multi-link table says when it is empty.

### Where the traffic is actually spread

One place: `_route_candidates`, through `_stripe`, which swaps the **head** of
the candidate list for whichever member's turn it is. That puts app data,
routed traffic and everything else on one rule, and `_authenticated_peers` has
already reduced each identity to its best link — which is exactly the list a
bundle exists to widen again. The loser of a turn stays in the list as a
fallback, so a send that fails still has somewhere to go. When nothing is
bundled the cost is one truthiness test on an empty dict.

Round robin rather than weighted: the members are inside one skew of each other
by construction, so there is nothing left to weigh, and a rule recomputed per
packet is a rule on the hot path.

**The turn is filtered by `exclude` too**, and that is not tidiness. A forward
excludes the link the packet arrived on; a bundle knows which links reach an
identity and knows nothing about where a packet came from. Without the filter
the turn could land on exactly that link and send the packet straight back the
way it came — a loop, added by the one thing in the path that *adds* a
candidate rather than removing one.

### Being awake

MLO is a trade, and it is only worth making while somebody is using the node —
which cannot be read off traffic, since a relay carries plenty and wants none of
this. Two shapes say so, because "somebody is here" arrives as two different
facts:

- `note_awake(source)` — a **moment**. The console calls it for **every**
  authenticated request it serves (`WebConsole._authed`), because a page asking
  for anything is what a page being open *is*. Not `/api/state` alone, which is
  where it used to be: the chat and fleet pages never read the node's state, so
  a console open on chat looked like an empty room. It wears off after
  `_MLO_AWAKE_TTL`.
- `hold_awake(source, probe)` — a **state**. Two are registered. The console
  holds one over the change streams it is serving (`open_streams`): a page with
  its refresh interval turned off asks for nothing until something moves, and
  the connection it is holding open is what says it is still there. The data
  connector holds one over its **attended** clients: an app somebody is at,
  with nobody typing, is still a window open, and a timestamp would have been
  the wrong shape for it.

### …and what is not somebody

Two things look exactly like a person and are not. Both were counted once, and
each one on its own is enough to keep a node bundling for ever.

- **A socket this node opened for itself.** The node attaches its own built-in
  apps to the connector at boot — chat is enabled by default — so "a client is
  attached" is true on a machine nobody has touched in a week. Those clients
  declare themselves unattended (`ConnectorClient(attended=False)`, the
  `ATTENDED` frame in [`Docs/DataConnector/guide`](../DataConnector/guide)) and
  `DataConnector.attended_clients` counts what is left. What says a person is
  at chat is the chat *page*, and the console sees that.
- **A page on somebody else's machine.** A peer holding the fleet's `manage`
  right drives this console by replaying HTTP calls against it
  (`fleet_console.LocalConsole`), which is authorised and is still not somebody
  *here*: waking this node must not be something the network can do to it. Each
  replayed call carries `fleet_console.REPLAY_HEADER` and the console does not
  count it. The marker can only ever ask for less, so nothing that can set it
  gains anything by lying.

An operator who wants a node bundling regardless of any of this says so:
`mlo_always`.

Realtime traffic is **not striped** (`_stripe`): striped packets arrive out of
order, and whatever plays them in order waits for the slower link's, which a
call hears as jitter. A target whose traffic an app declared realtime
(`set_traffic_profile`) goes down the best link of its bundle alone; the bundle
is still formed and measured, and every other target still spreads.

### What the map says about a link

`node.state` carries, on each direct node of `topology.direct`, a `state`
decided by `_link_state` from the same places the node acts on — never
re-derived by the page:

| field | values |
|---|---|
| `quality` | `clean`, `lossy` (≥ `_LINK_LOSSY_SHARE` of recent probes lost, or jitter past `_LINK_JITTER_MS`), `failing` (the sweep's own `_link_is_failing`) |
| `mlo` | `null`, `seeking` (one link, a second one asked for; `retry_in` seconds after a failed ask), `forming` (two links or more, the bundle still measuring them), `apart` (two measured links further apart than `mlo_skew_ms`; `apart_ms` says by how much), `active` (the bundle carries on every member), `degraded` (a member benched), `parallel` (several links, none bundleable) |
| `loss` | the recent share lost, the figure every label on the map reads |
| `links`, `carrying` | how many links there are, and how many carry |
| `profile` | the traffic profiles declared for that node |

The map draws `lossy` amber and `failing` red and dashed, and a second line
beside the link for MLO: solid for `active`, dashed amber for `degraded`, dashed
for `forming`, dotted for `seeking`, and plain grey — like `parallel` — for
`apart`, whose label reads `MLO too far apart` and whose words give the gap.

### The contract this puts on apps

> **An app must tolerate receiving out of order**, and this is not new — a mesh
> routes, and a routed reply has never been obliged to arrive after the one
> before it. MLO makes the overtaking *deliberate* and gives it a number.

Each app decides how. The built-ins: `call` orders audio frames by `seq`, chat's
file transfer is indexed by chunk, and chat's edits, deletions and reactions
now **wait** for the message they name rather than being dropped when it has not
arrived yet (`chat_web._park` / `_release`, bounded in number and in time).

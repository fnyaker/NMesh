# Traps & lessons (read BEFORE debugging a hang or a flaky test)

Real bugs, hit and fixed. Each one was expensive to diagnose. If you touch the
area, keep the fix — and if you add one, document it here.

## Start here

- Nothing connects any more → [Handshakes that never complete ("nothing connects any more")](#handshakes-that-never-complete-nothing-connects-any-more)
- A machine cannot join, or does not come back after changing network → [Joining and moving: what kept a laptop out](#joining-and-moving-what-kept-a-laptop-out)
- A link keeps coming back or being rebuilt → [A link that keeps being rebuilt](#a-link-that-keeps-being-rebuilt)
- A timer fires for nothing, or a loop spins → [Timers that exist to find nothing](#timers-that-exist-to-find-nothing), [A probe count is not a timeout](#a-probe-count-is-not-a-timeout)
- Routing works at three nodes and not at six → [Routing: the "works at 3 nodes, not at 6" bugs](#routing-the-works-at-3-nodes-not-at-6-bugs)
- It delivered once and never again → [E2E sessions & liveness (the "it never delivers again" bugs)](#e2e-sessions--liveness-the-it-never-delivers-again-bugs)
- A test hangs, a worker dies, integration is flaky → [Hangs (the job/node "never finishes")](#hangs-the-jobnode-never-finishes), [Tests: parallelism & not blocking](#tests-parallelism--not-blocking)
- The console page is blank or resets → [The console's pages: what a repaint quietly destroys](#the-consoles-pages-what-a-repaint-quietly-destroys), [A window opened with `noopener` starts with an empty sessionStorage](#a-window-opened-with-noopener-starts-with-an-empty-sessionstorage)
- An update installed and did not come back → [Self-update: installing is not updating](#self-update-installing-is-not-updating)
- Too many open files → [Running out of descriptors](#running-out-of-descriptors)

> Section numbers written as `§N` in code comments are historical: they name
> entries in the numbered lists below. Where the same rule appears in more
> than one place, its title is the authority, not the number.

## Contents

- [Handshakes that never complete ("nothing connects any more")](#handshakes-that-never-complete-nothing-connects-any-more)
- [A link that keeps being rebuilt](#a-link-that-keeps-being-rebuilt)
- [Timers that exist to find nothing](#timers-that-exist-to-find-nothing)
- [A probe count is not a timeout](#a-probe-count-is-not-a-timeout)
- [Adding a message to a plane everybody already speaks](#adding-a-message-to-a-plane-everybody-already-speaks)
- [The two ends of a link do not agree at the same moment](#the-two-ends-of-a-link-do-not-agree-at-the-same-moment)
- [A `min` in a negotiated pair is a lever anybody can pull](#a-min-in-a-negotiated-pair-is-a-lever-anybody-can-pull)
- [The number that binds is not always in the negotiation](#the-number-that-binds-is-not-always-in-the-negotiation)
- [A cheaper path has to keep the side effects, not just the answer](#a-cheaper-path-has-to-keep-the-side-effects-not-just-the-answer)
- [An exact length check reads like rigour and is a compatibility bug](#an-exact-length-check-reads-like-rigour-and-is-a-compatibility-bug)
- [What rides along becomes the cost when the cadence changes](#what-rides-along-becomes-the-cost-when-the-cadence-changes)
- [A threshold with no margin is a switch that flaps](#a-threshold-with-no-margin-is-a-switch-that-flaps)
- [A feature whose precondition nothing produces](#a-feature-whose-precondition-nothing-produces)
- [A recovery phase that ends hands the work on — to nobody](#a-recovery-phase-that-ends-hands-the-work-on--to-nobody)
- [An accusation needs somebody to accuse](#an-accusation-needs-somebody-to-accuse)
- [The address that works for us is not the address to hand out](#the-address-that-works-for-us-is-not-the-address-to-hand-out)
- [A send that returns is not a delivery](#a-send-that-returns-is-not-a-delivery)
- [Two nodes, one public IP, one advertised URI](#two-nodes-one-public-ip-one-advertised-uri)
- [A timeout named for one caller, spent by every caller](#a-timeout-named-for-one-caller-spent-by-every-caller)
- [A lifetime average cannot notice what it is being asked about](#a-lifetime-average-cannot-notice-what-it-is-being-asked-about)
- [A publish path that only the test suite ever called](#a-publish-path-that-only-the-test-suite-ever-called)
- [Two signers, and the record signed by the wrong one](#two-signers-and-the-record-signed-by-the-wrong-one)
- [A bounded bucket that evicts the record instead of the pointer](#a-bounded-bucket-that-evicts-the-record-instead-of-the-pointer)
- [A gather is as slow as its slowest, and loses the rest with it](#a-gather-is-as-slow-as-its-slowest-and-loses-the-rest-with-it)
- [A round trip with no timeout is a lock held for ever](#a-round-trip-with-no-timeout-is-a-lock-held-for-ever)
- [A lockout everybody shares is a switch anybody can press](#a-lockout-everybody-shares-is-a-switch-anybody-can-press)
- [A browser's idea of "the same site" has no port in it](#a-browsers-idea-of-the-same-site-has-no-port-in-it)
- [A value with a newline in it is not one value](#a-value-with-a-newline-in-it-is-not-one-value)
- [Waiting on the loop you are running on](#waiting-on-the-loop-you-are-running-on)
- [Two layers with different opinions about "too much"](#two-layers-with-different-opinions-about-too-much)
- [A socket the process opened for itself is not a user](#a-socket-the-process-opened-for-itself-is-not-a-user)
- [Hangs (the job/node "never finishes")](#hangs-the-jobnode-never-finishes)
- [A safety net borrowed from the interpreter is not a bound](#a-safety-net-borrowed-from-the-interpreter-is-not-a-bound)
- [Routing: the "works at 3 nodes, not at 6" bugs](#routing-the-works-at-3-nodes-not-at-6-bugs)
- [E2E sessions & liveness (the "it never delivers again" bugs)](#e2e-sessions--liveness-the-it-never-delivers-again-bugs)
- [Hole punching (see also `transports.md`)](#hole-punching-see-also-transportsmd)
- [A test that corrupts something must corrupt it whatever was there](#a-test-that-corrupts-something-must-corrupt-it-whatever-was-there)
- [Two tests, one port, one worker apart](#two-tests-one-port-one-worker-apart)
- [Tests: parallelism & not blocking](#tests-parallelism--not-blocking)
- [The app layer: a reply's silent failures](#the-app-layer-a-replys-silent-failures)
- [Guarding the call is half the job; the answer is the other half](#guarding-the-call-is-half-the-job-the-answer-is-the-other-half)
- [A bundle member is not always a peer, and one name for two things went dark](#a-bundle-member-is-not-always-a-peer-and-one-name-for-two-things-went-dark)
- [A diagnostic must not be able to end the surface it is diagnosed through](#a-diagnostic-must-not-be-able-to-end-the-surface-it-is-diagnosed-through)
- [A failure nobody is told about is a failure nobody can fix](#a-failure-nobody-is-told-about-is-a-failure-nobody-can-fix)
- [A window opened with `noopener` starts with an empty sessionStorage](#a-window-opened-with-noopener-starts-with-an-empty-sessionstorage)
- [A link cannot carry a header, so a download went to the wrong machine](#a-link-cannot-carry-a-header-so-a-download-went-to-the-wrong-machine)
- [A request is stale when it *fails*, not only when it succeeds](#a-request-is-stale-when-it-fails-not-only-when-it-succeeds)
- [Driving another node: a console that threw its own operator off](#driving-another-node-a-console-that-threw-its-own-operator-off)
- [The log: five bugs that all looked like "there is nothing there"](#the-log-five-bugs-that-all-looked-like-there-is-nothing-there)
- [The console's pages: what a repaint quietly destroys](#the-consoles-pages-what-a-repaint-quietly-destroys)
- [A measurement that showed nothing, and a burst that measured itself](#a-measurement-that-showed-nothing-and-a-burst-that-measured-itself)
- [A burst that collapsed the UDP transport](#a-burst-that-collapsed-the-udp-transport)
- [A timer that could only learn that the path was fast](#a-timer-that-could-only-learn-that-the-path-was-fast)
- [A packet that was a dozen fragments](#a-packet-that-was-a-dozen-fragments)
- [A timer that fired on every stall](#a-timer-that-fired-on-every-stall)
- [A first backoff of a minute](#a-first-backoff-of-a-minute)
- [Console layout: four rules that undid another](#console-layout-four-rules-that-undid-another)
- [Routes that changed with every packet, and dials to nodes that had gone](#routes-that-changed-with-every-packet-and-dials-to-nodes-that-had-gone)
- [A machine that slept, and links that did not know](#a-machine-that-slept-and-links-that-did-not-know)
- [A page following another node, and the things that cannot carry a header](#a-page-following-another-node-and-the-things-that-cannot-carry-a-header)
- [A grant read in more places than it is checked](#a-grant-read-in-more-places-than-it-is-checked)
- [A SACK one bit off: the lost frame retired as delivered](#a-sack-one-bit-off-the-lost-frame-retired-as-delivered)
- [Links that came and went under load, and a log that could not say why](#links-that-came-and-went-under-load-and-a-log-that-could-not-say-why)
- [A loop over blocks that assumes every block is the same](#a-loop-over-blocks-that-assumes-every-block-is-the-same)
- [The terminal in a browser](#the-terminal-in-a-browser)
- [The internal API: a call that waits on the socket it came in on](#the-internal-api-a-call-that-waits-on-the-socket-it-came-in-on)
- [A package seen on a node's page that could not be fetched](#a-package-seen-on-a-nodes-page-that-could-not-be-fetched)
- [Self-update: installing is not updating](#self-update-installing-is-not-updating)
- [Running out of descriptors](#running-out-of-descriptors)
- [Miscellaneous](#miscellaneous)
- [Eight addresses, all TCP](#eight-addresses-all-tcp)
- [Integration tests that shared a port](#integration-tests-that-shared-a-port)
- [Joining and moving: what kept a laptop out](#joining-and-moving-what-kept-a-laptop-out)
- [Version 2: links, sessions and documents](#version-2-links-sessions-and-documents)
- [Neighbourhood maintenance](#neighbourhood-maintenance)
- [Docker: who owns a stack, and what an update must keep](#docker-who-owns-a-stack-and-what-an-update-must-keep)

## Handshakes that never complete ("nothing connects any more")

### The answer must leave before the bookkeeping runs
`_handle_handshake` used to set `peer.session`, then do its bookkeeping —
collapse duplicate links, note the change, wake maintenance, schedule three
syncs — and *then* build and send the `HANDSHAKE_ACK`. Every one of those lines
is a chance to fail, and one of them **closed the link the answer was about to
go down** (see below). The far end saw its `CHALLENGE` answered, sent its
`HANDSHAKE`, and waited for ever.

> A peer that has just proved who it is is owed its answer. Send the
> `HANDSHAKE_ACK` first; everything else is bookkeeping and goes after it.

The receive loop swallows handler exceptions (`except Exception: pass` — one bad
packet must never kill a link), so any bug in that block is invisible. That is
the reason to order it this way rather than to trust it.

### Both ends accepted the link, and both wait
Seen on a live node: a UDP link 9001↔9001 accepted 0.2 s after a restart and
never authenticated, 2 packets and 322 bytes each way — each end's capabilities
and `CHALLENGE`. The far end had been talking to the process before the restart;
the closed-link memory that would have answered it with a FIN
(`remember_closed`) is in RAM, so the new process took its frames for a new
connection, and the far end did the same with ours. `_handle_challenge` ignored a
challenge on an accepted link, both ends' keepalives held the link up, and the
only sweep (`_reap_stale_unauthenticated`) runs at the unauthenticated ceiling,
which a quiet node never reaches.

A `CHALLENGE` arriving on a link we accepted and challenged ourselves is proof
neither end will dial, so `_end_double_accept` ends it: the FIN tells the far
end, and the next dial opens the link the normal way. **Not** by taking the
dialler's part instead — that answers a datagram from any source address with a
~21 kB handshake, a reflector.

### Two listeners accepting each other, without end
The guard above ends a double accept once. Seen live (`BUGSVULNS.MD` 70): two
UDP listeners kept ending one every round trip, ~70 a second for half an hour,
130 000 link serials, until the route between them went away. Each new link was
opened by a frame that carried no packet.

One way a round starts again was found in the transport: the end that *receives*
the FIN forgot the link entirely (`_peer_finished` did not `remember_closed`;
only `close()` did). On a path that reorders — internet, wifi — a frame the far
end sent just before its FIN can arrive after it, and with nothing remembered
it is a new dial: a fresh transport with a fresh random cursor, whose first
frames the far end, remembering its own close, takes for a new dial in turn.
Both challenge, both end it, and the leftovers of that round start the next.
Both ends now remember the link, whichever of them ended it.

The live pair was not reproduced locally — two nodes with jitter and reordering
converge after one link on the old code too — so the guard has a second half
that does not depend on the cause: after a double accept, a link accepted from
the **same address** is closed for `_DOUBLE_ACCEPT_HOLD` before this node sends
a capability or a challenge on it. Our side then gives the far end nothing to
accept. The key is the full address, so a normal dial (from a fresh source
port) is not held, and a punched link is adopted, not accepted.

### Reading a trace that stops at `HANDSHAKE`
`Trace.record("in", …)` runs in the receive loop **before** the handler, and
`record("out", …)` after `transport.send()` returned. So:

- a packet in the trace as `in` arrived on the wire, whatever the handler then
  decided about it;
- a missing `in HANDSHAKE_ACK` means no ACK arrived — not that one was rejected.

A trace of `out HANDSHAKE ×11 / in CHALLENGE ×11` and nothing else is therefore
a statement about the **far end**: it is refusing, or something closed the link
before it answered. Do not go looking at the dialler's parsing.

### Refusals are recorded now — look there first
Every rejection in `_handle_handshake` and `_handle_handshake_ack` was a bare
`return`. Reject by default is right and stays; refusing *in silence* is what
made a mesh that would not connect unreadable. Both handlers now call
`_refuse_handshake(packet, reason)`, which counts the reason (never the peer —
the vocabulary is ours, so nothing a peer sends can grow the store) and shows it
in the console under **Advanced → Trust → Refused connections**.

Start there. "The certificate chain reaches no root we trust" and "no
certificate chain was presented" are the two that mean the two nodes are not in
the same network any more; the rest are a stranger knocking.

### A chain of one certificate means two opposite things
Read the sizes before reading anything else: a `HANDSHAKE` is
`6 + kem_pub + dsa_pub + chain + sig`, so with ML-KEM-768 and ML-DSA-65 a
certificate is 7275 bytes and the packet is 13808 for a chain of one, 21085 for
two, 28362 for three. A trace gives the chain length without a single log line.

A chain of **one** is a lone self-signed root, and whether that works depends
entirely on whose root it is. A network's founder presents exactly that and
authenticates everywhere its members are; a node that never joined — or whose
membership lapsed — presents exactly that too and authenticates nowhere.
`CertStore.__init__` puts our own id in `_roots` unconditionally, so the second
kind still completes a handshake **with itself**, which is the one link it can
ever form and looks in a trace like proof that everything works.

`trust_status()["standing"]` is the word that separates them: `member`, `root`
(we have issued memberships, so our root is a root out there), `expired` (we
still trust an anchor we did not sign, so we were let in once), `none`. Told
apart by the anchors we trust and the certificates we have issued — both
persisted — never by the expired certificate, which is kept only in case the
clock was wrong.

### The address that answers as somebody else
Routing entries come from gossip and an entry can name the wrong machine —
including this one. `_wait_for_peer_authenticated` only says yes or no, so
"nobody answered" and "somebody else answered" arrived at the dial log as the
same word, `no-answer`, against an address that had connected on every single
attempt. Nothing about it is hostile, which is why it went unnoticed for so
long.

Both halves of the handshake now refuse our own identity, `_dial_uri` records
`wrong node` with the identity it actually reached, and the address is dropped
from the entry: it is the wrong address, not a slow one, and left in it buys a
whole post-quantum handshake per pass to learn the same thing. `answered_as` on
the peer is what carries the proven identity past a refusal — `authenticated_id`
is only set for a link we keep.

### …and neither of those was the fix
A later trace showed the same loop still running, every ten seconds, for as long
as the node ran. Two reasons, and both are the same mistake: **refusing late, and
forgetting rather than remembering.**

*Refusing at the handshake refuses after the handshake.* A self-connection was
caught by the identity guard — after both halves of this node had built, sent
and read a 21 kB post-quantum handshake. 42 kB to learn what a list lookup knows.
`_dial_uri` now checks `_is_own_address(uri)` before opening a socket, and
`_handle_challenge` ends a link whose challenge names our own id one message
before the handshake is built.

*Dropping an address forgets it until the next answer.* `RoutingTable.add`
merges `new + existing`, so the very next `FOUND_NODE` from anybody put the bad
address straight back — at the **head** of the list, because fresh observations
are preferred — and the next pass paid another handshake. `note_wrong_address`
now records the `(node, address)` pair with what it answered as, `add` filters
merged addresses through it, and the record expires (`WRONG_ADDRESS_TTL`)
because an address is a lease and the machine may change hands.

The pair, never the address alone: in the trace the address was perfectly good —
for the node that actually answers there. Holding it against everyone would have
cut us off from the machine we could reach.

### …and the gossip did not stop
`WRONG_ADDRESS_TTL` assumed the gossip that taught us a wrong address stops
repeating it. Between two nodes behind one public IP it never does: each keeps
advertising it. A live node dialled the same `(node, address)` pair every ten
minutes, to the second, and each dial cost more than a handshake: the answer
came from a node we already had a link to, so the link **came up** as one to
that node — `link up`, a catch-up burst of every announce we hold, each way —
and was closed as redundant a tenth of a second later. The dial's clean-up
then stopped the link it had opened without a line in the log, so a healthy
link to a live node seemed to vanish (`BUGSVULNS.MD` 64, 65).

Now a dial carries the id it is for (`_Peer.expected_id`) and
`_handle_handshake_ack` refuses an answer from anybody else before the link
counts; `_wait_for_peer_authenticated` gives up the moment another identity has
answered instead of waiting out its timeout; and the same pair answering as the
same node again doubles how long it is held (`WRONG_ADDRESS_TTL_MAX`). Every
path that takes a link out of the list writes its line.

That still cost a link. Re-tested live, the refusal fired as designed — and the
far end had already answered the handshake, counted the new link as its own and
closed its *older* link to us as redundant: a 220 s and a 528 s link lost, 2 ms
and 33 ms beside the two `dial wrong node` lines (`BUGSVULNS.MD` 71). Refusing
at the handshake is refusing after the far end has acted. An address one of our
authenticated links to another node already runs to is now known to be that
node's before any socket opens (`_address_held_by` in `_dial_uri`).

### The id that answers nobody, asked after for ever
The same trace: one id was queried in every lookup round of the whole capture
and never appeared as the source of a single packet. Every answer from every
peer re-taught it, every round asked after it again, every retry pass tried to
dial it — at an address that turned out to be this very machine's. That is what
a routing table looks like when it is still carrying somebody's **previous
identity**: same address, new key, so the old id answers nowhere and nothing
ever retires it.

Kademlia's own answer is liveness, and this table had none: `last_seen` was set
by `add`, so *being talked about* refreshed an entry exactly as being reachable
would. `note_answered` / `note_unanswered` now count answers to our own lookups,
`is_silent` retires an entry that has never once answered, and `get_closest`
leaves it out — of what we ask, what we dial, and what we tell others. The
counters live on the `NodeEntry` and survive `add`, because an entry rebuilt
with a clean sheet on every re-advertisement never reaches any threshold.

**Only what we established ourselves may strike an address off.** Our own
address list, and an identity proved by a signature over our own challenge. A
`CHALLENGE` naming an id is a claim on a link that has authenticated nothing, so
it ends the link and names the dial outcome — and does *not* touch the entry. If
a claim could have an address forgotten, "I am somebody else" would be how you
get a third party's address dropped.

### A trusted root can be evicted out from under you
`CertStore._pinned` protected the roots and our own certificates, and its
comment claimed it protected "our own chain". It did not protect the
**intermediates** — the issuer that invited us, and its issuer, up to the root.
Evict one under store pressure and `get_chain_to_root(own_id)` falls back to our
self-signed chain, which nobody trusts: we go on authenticating everyone else
while nobody can authenticate us, and nothing errors anywhere. `_pinned` now
covers every subject the chain runs through, and the per-subject trim never
drops the certificate the chain is using.

## A link that keeps being rebuilt

### A link about to close is owed nothing
Both handshake handlers ended with the same five lines: announce capabilities,
then schedule the catalog, release, pseudo and revocation syncs. Unconditional,
and **per link** rather than per node.

`_collapse_redundant_links` runs three lines above them and already knows the
answer. When the far end holds the canonical link — `_redundant_links` gives it
to the larger id's dial, and falls back to the oldest when both links run the
same way — every link this side opens is the loser. So a node that kept
redialling a peer it already held paid a full handshake *and* resent its whole
catalogue, ~60 kB out and ~33 kB in, five times in twenty seconds, for links
closed moments later. Two thirds of everything that node sent; with the
Kademlia lookups it was 98% of the trace and none of it was work.

`_collapse_redundant_links` returns whether `peer` survived, and the handlers
give a fresh link what it is owed only if it will be there to use it.

> Anything a handshake hands out, ask first whether the link will still exist.

## Timers that exist to find nothing

A node at rest woke **58 times a minute**, and 55 of those were timers whose
whole job was to discover there was nothing to do: three booleans to test every
two seconds, two empty dictionaries to walk every five, sixty-four routing
entries to scan every five and rediscover each time that no medium had asked to
be retried (`retry_interval` ships at 0 on every transport, so a stock node can
never act on that loop at all). It is now **3.2**, and three of those are the
link keepalive, which has to exist — its job *is* to emit traffic.

The half that actually cost something was the other direction. A change waited
out whatever remained of the tick it landed in: a state change up to two seconds
unwritten, a stalled E2E handshake up to five before anything re-drove it.
Waiting for a clock to come round is not the same as waiting for the thing you
are waiting for.

So each of these waits on an `asyncio.Event`, or on the moment the next piece of
work is genuinely due (`_e2e_retry_wait`, `_links_wait`) — the shape
the reconnect loop and `_neighbor_maintenance_loop` already had. Three traps come
with it, and all three are cheap to hit.

### A due-time loop with no floor is a busy loop
The work being due is not the same as the work being possible.
`_initiate_e2e_handshake` returns without recording an attempt when this node
has no chain to present, so the target stays due for ever — and a loop that
sleeps "until the next due time" then sleeps for zero, wakes, fails again, and
burns a whole core. On exactly the node that was already broken, and silently.

> Every due-time wait takes `max(due, floor)`, and a pass that could not act
> still waits the floor.

### Clear the event *before* reading the state
`clear()` then compute then `wait()`. The other order loses a wake that lands
between the read and the clear, and the loop then sleeps through the very thing
it was told about. Anything mutated before the wake is visible to a read that
happens after the clear, so this order cannot miss one.

### A loop asleep on "nothing can ever be due" still needs a ceiling
The retry of quiet addresses has nothing to wait for when no medium wants it — which
is true until somebody changes a setting, through a path that has to remember to
wake it (`TransportManager.on_settings_changed`). A path that forgets is a
feature that never turns on, with nothing anywhere saying why.
`_LINKS_IDLE_MAX` bounds that to a delay instead of a fault. The wake is what
makes it prompt; the ceiling is what makes it recoverable.

## A probe count is not a timeout

`_reap_silent_links` cut a link after `_DEAD_LINK_PROBES = 4` unanswered
probes, and the comment next to the number explained it as "over a minute of
one-way silence on a link whose own transport reaps at sixty seconds". That
sentence was true, and it was true *because every link was probed on one
interval*. Nothing in the code said so.

The moment a link could negotiate its own cadence (`mlo.py`), four probes on a
bundle member became **four hundred milliseconds**, and the sweep that exists to
cut half-open sockets would have cut a healthy link for a hiccup — undoing the
whole point of benching a lossy member instead of losing it. The failure would
have been a link that drops and comes back every few seconds under load, which
reads as a bad network rather than as a bug.

The run is now joined by the duration it always stood for (`_DEAD_LINK_SILENCE`,
off `LinkQuality.answered_at`) and a link has to fail **both**. Neither half
alone is right: the run alone cuts a fast-probed link for a hiccup, and the
silence alone cuts a link on a slow medium that nobody has got round to probing.

> **Any threshold expressed in "how many times" carries an unwritten "how
> often".** When the cadence becomes a variable, go and find every count that
> was silently a duration.

## Adding a message to a plane everybody already speaks

The PING gained a trailer (`next_ms ‖ token`, see `protocol.md`). Two questions
look like one and are not, and answering only the first is a bug with no error
message anywhere.

1. **Will a build without this break on it?** No — `_decode_addresses` has
   always stopped at the last address. That is what makes it a trailer, and it
   is the same reasoning as `_HINTS_OK` on a `FOUND_NODE`.
2. **May it therefore be sent to anybody?** *No.* The answer has to echo the
   token back, and a peer that does not know that sends an empty PONG. Every
   probe would then be unmatched, and `LinkQuality.expire` would charge every
   one of them as a **loss on a link answering perfectly** — which would bench
   a healthy link, or with the old reaper, cut it.

So the trailer only goes to a peer that *announced* `keepalive`. And that
exposed a second trap in the negotiation itself:

`peer_speaks` reads silence as **yes**, and that is right and stays right: every
name in the classic set predates the announcement, and a node from before it
must keep receiving exactly what it received before. For a name added *after*
the negotiation, the very same sentence gives the opposite answer — silence
there is a peer that has never heard of it, and sending it the new thing is not
what it received before. Those names are listed in
`features.SINCE_NEGOTIATION` and asked through `peer_announces`, which requires
the name to have been said.

> **"Silence means yes" is a statement about names that are older than the
> question.** A new name asked through the old predicate is a feature switched
> on for every peer that has never heard of it.

## The two ends of a link do not agree at the same moment

`msgid_b2b` changes what a receiver *verifies* — the hash behind a `msg_id` —
and the obvious design holds both ends to the agreement: send BLAKE2b ids once
the peer announced the name, verify BLAKE2b ids once we announced it too. That
loses packets with no error anywhere. Each end learns the other's record when it
arrives, not when it was sent: A has B's record and starts sending BLAKE2b ids
while A's own record is still on the wire to B, so B — which still believes A
silent — verifies SHA-256 and drops everything in between. On a lossy or
asynchronous medium the gap is not a moment, it is however long the record
takes.

So the agreement only ever decides what a node **sends**, and the receiver
accepts either id whatever it believes (`Packet.replay_key`). The sender needs
the peer to have *said* the name (`peer_announces`, not `peer_speaks` — the
previous section), because a peer that has not said it may be one that drops the
new id; the receiver needs nothing, because accepting a second equally strong
hash costs no safety.

The second trap was the replay window. Keyed on the header, one packet that
reached a node once down a SHA-256 link and once down a BLAKE2b one was two
packets — a replay that dedup let through. It keys on the BLAKE2b id the node
computes itself, whichever header arrived.

> **A negotiated change to what a receiver checks has to be accepted before it
> is agreed.** And anything keyed on a value the negotiation can change has to
> be keyed on something it cannot.

## A `min` in a negotiated pair is a lever anybody can pull

The keepalive accord first took `max` of two floors and `min` of two ceilings,
which reads as obviously symmetric and is not. The floor is a `max`, so nobody
can be dragged below what they declared — that half defends itself. The ceiling
is a `min`, and this node clamped its own cadence into the accord: a peer
proposing `(100, 150)` pulled the ceiling to 150 ms and bought **six probes a
second on that link for as long as it existed**. Eight bytes, once, per link an
adversary opens.

It looks like a fair intersection because both ends compute it identically.
Symmetry in the *arithmetic* says nothing about symmetry in the *cost*: one
side spends the packets.

The first fix was a constant floor under the ceiling, and it worked — but it was
a patch on a shape that should not have existed. What removed the lever was
changing the shape: a range **per mode** (`mlo.Bounds`, four numbers) instead of
one range across both. Then every agreed cadence is a `max` over something each
node declared, and the property stops needing a constant to hold:

> There is no expression in `accord` a peer's number enters where being smaller
> helps it.

The two ceilings still do work, and it is the honest kind — `fast_max` decides
whether striping is worth it *to each node*, so a peer whose fast range does not
reach ours simply is not bundled. A bound that answers "is this worth doing"
cannot be turned into one that answers "how hard will you work".

> **On any negotiated pair of bounds, ask which side pays for each half.** If
> the extreme of one half costs the *other* party, no constant will fix it
> honestly — the model needs a bound that side declared for itself.

## The number that binds is not always in the negotiation

Two nodes can agree, correctly and symmetrically, to idle at five minutes over a
transport that reaps a silent link at sixty seconds. Both computed the same
accord, both are honouring it, and the link dies anyway. Nothing in the
negotiation is wrong: the binding constraint is a fact about the wire under it,
and neither node put it there.

So the medium declares it (`BaseTransport.idle_timeout`) and the core keeps the
cadence to a third of it — the same margin the UDP keepalive already holds
itself to, read backwards. Applied **locally** rather than folded into the
accord, because the two ends may run different transport settings and each is
right about its own; and only ever able to take back what the medium cannot
afford, never to push a cadence below what the pair agreed.

> **When a negotiated value has to survive contact with something neither party
> negotiated, clamp it where that thing is known** — and make the clamp
> one-directional, or it becomes a second way to impose a cost.

## A cheaper path has to keep the side effects, not just the answer

`RoutingTable.add` was how a peer's recency got refreshed, and most probes now
carry no addresses at all — so `touch` was written to refresh `last_seen` and
skip the merge. It returned the same answer for a fraction of the cost, and it
quietly dropped something `add` was also doing: **re-appending the entry to its
k-bucket.**

Bucket position *is* the eviction order (among the entries that may go,
`RoutingTable._make_room` takes the front one). So being heard from is what has always kept a node
out of the firing line. After the change, the peer we probe ten times a
second — the one we have the most evidence is alive — sat first in the queue
while an id a stranger merely *mentioned* was promoted past it. In a table
where identities are free to mint, that is proof being outranked by hearsay,
and it is the exact inversion the charter names.

Reproduced in four lines against a full bucket, which is the only reason it was
found: the visible behaviour was identical.

> **When you replace a call with a cheaper one, diff what the old one *did*,
> not what it returned.** A function that also reorders, also filters, also
> marks something is three contracts wearing one name.

And then the fix was measured, because a correctness fix on a path that runs
ten times a second is a performance decision whether or not anybody treats it
as one. Putting the re-append back cost **11.7 µs** on a full bucket — it had
undone the entire probe optimisation, quietly, in the name of security.

The cause was not the fix: a bucket held its twenty entries in a *list*, so
both `add` and the restored re-append scanned it under `NodeEntry.__eq__` — a
dataclass comparison over eight fields including two lists. Keyed by the raw id
in an insertion-ordered map instead, nothing compares two entries at all:
`touch` went to **0.72 µs** and `add` — which was never part of any of this,
and is paid on every `FOUND_NODE`, every address gossip and every probe that
carries one — went from **13.3 µs to 2.95 µs**.

> **A security fix that costs a hot path is not finished.** The choice is
> almost never "safe or fast": it is usually a data structure that was wrong
> for both, and the fix is what makes you finally look at it.

## An exact length check reads like rigour and is a compatibility bug

Three new messages checked `len(payload) != SIZE` and charged abuse otherwise.
That is right for a body too *short* to hold the message — it is not there. It
is wrong for a body that is longer, which is what a build newer than this one
looks like, and charging it means every node running tomorrow's code is
reported by every node running today's. Exactly what the capability negotiation
exists to prevent, written by hand three times, in the same commit as a PING
trailer that got it right.

> **Too short is malformed; longer than you understand is a newer build.**
> Apply it to every message with a fixed-size body, not only the ones designed
> to grow.

## What rides along becomes the cost when the cadence changes

The PING carried `advertised_uris` because liveness and address gossip happened
to want the same packet, and at one probe per link per twenty seconds nobody
could tell. At ten a second the unchanged address list was **71% of the packet
and half of what answering one costs** — 312 bytes and 30 µs, to re-learn five
strings the peer already had, ten times a second, per link, for ever.

Nothing was wrong with the old code. What changed was a *rate*, and a rate
turns "free, and tidy to send together" into the whole bill.

> **When you make something run two hundred times more often, go and look at
> what it was carrying for somebody else.** The passenger is what gets
> expensive, not the thing you sped up.

The same pass found two more of these, both hiding behind their own tidiness:
`advertised_uris()` recomputing 15 µs of regex per call to return the same five
strings, and `Packet.create` building the packet twice — once to ask it for its
own id, once to keep — and making a `getrandom` syscall per packet. Neither was
visible at the old rate. Neither was a property, so both are gone.

## A threshold with no margin is a switch that flaps

A bundle member is benched at `mlo_drop_percent` of its last fifty probes.
Reading the requirement literally — bench above X, rejoin below X — gives a
link at the threshold one *probe* of hysteresis: an answer displaces an old
loss, the share drops by 2%, the link rejoins, loses one, and leaves again.
About ten times a second, spraying traffic down the one link known to be losing
it.

The fifty-probe window looks like it damps this and does not: it bounds how far
the share can move, not how often. `mlo.RECOVER_SHARE` is what does — leaving
costs the threshold, coming back costs half of it.

> **Whenever a measurement crosses a line in both directions, ask what the
> smallest observation that can move it is.** If one sample can flip the
> verdict, the verdict flaps at the sampling rate.

## A feature whose precondition nothing produces

MLO bundles two links to one node. Every rule about *which* two was written,
tested and documented; what nobody wrote was the thing that makes there be two.
A node holds one link to a peer — the routing walk stops at the first address
that answers, and the retry loop skips a node it is already linked to, both
correctly — so a bundle formed only when the pair happened to dial each other
over two media, or when an operator pressed "Retry every address" by hand and
accidentally supplied the missing step. The feature worked perfectly and started
by luck, which reads from the outside as "it works sometimes".

It is a shape worth recognising because every test passes: each rule is right,
the integration test opened the second link itself in its setup, and the
precondition looked like part of the world rather than part of the work.

> **For anything that acts on a state, ask what puts the system in that state.**
> If the answer is "something else, usually" — or if your own test has to arrange
> it by hand — that arrangement is a piece of the feature you have not written.

## A recovery phase that ends hands the work on — to nobody

The reconnect book chased a lost identity hard for `_RECONNECT_WINDOW = 120 s` and
then dropped it, and the comment said what the handover was: *after that the
ordinary machinery still holds the identity, its addresses and its on-demand
path*. Every word of that is true and none of it dials. The "ordinary
machinery" was the address-retry loop, which runs only on a medium that
declared a `retry_interval` — `0` on every transport in the tree — and
on-demand routing, which wakes when an app sends. A peer that came back four
minutes later therefore stayed unreached until a person pressed **"retry every
address"**, and pressed it again the next time, and the next.

That is the tell. When a self-repairing system has a button an operator learns
to press on a schedule, the repair is not slow — it is **not there**, and the
operator is standing in for it. The phase did not hand the work on, it dropped
it, because the thing it named was off by default.

> **A phase that ends must name the thing that takes over, and that thing must
> be running.** Follow the handover in the code — not in the comment — until
> you reach something that actually dials, writes or sends on a stock node.

The chase now slows instead of stopping (`LinkBook.ended`: one ladder, two
ceilings). The same reading applies to a bounded book: sixteen identities at
one dial per five minutes is what being ready for a node that vanished for an
afternoon costs, and it does not grow with the network.

## An accusation needs somebody to accuse

`RELEASE_DATA` carries one slice of a release, and an unmatched one was charged
as a protocol violation against the link it arrived on. The comment above it
explained a real attack — any peer racing the real answer with rubbish can make
every download of a release fail for ever, one packet per slice — so the charge
looked like the defence against it.

It was not, twice over.

- The message is **routable**. The link it arrives on is usually a relay, and
  `src_id` on a routed packet is not authenticated, so the charge landed on
  whoever *carried* it. The attacker it describes sets `src_id` to the real
  source anyway, so the charge never reached them.
- The common unmatched answer is not an attack at all. It is a slice that
  arrives after `_pull_slice` timed out and popped its key — which over a slow
  multi-hop path, exactly the path a mesh update takes, happens once per slice.
  A hundred-slice download handed an honest relay a hundred violations, past
  the *suspect* threshold, whereupon its traffic is dropped, its link is cut,
  and the reconnect book refuses to chase it. **Two nodes could take each other
  off the mesh by updating from each other.**

> **Before charging abuse, ask who the counter names.** On a routed plane the
> link and the sender are different parties, and a rule that cannot tell them
> apart punishes the one doing the work.

It is charged only where the attribution holds — a direct link from the node
claiming to be the source — and dropped in silence everywhere else, which is
what every other "an answer to a question we did not ask" handler in the node
already did. The neighbouring key-share handlers had the right version the
whole time, three hundred lines away.

## The address that works for us is not the address to hand out

(The mechanism is gone with version 1's invitations; the mistake is not.) A
relay-invite block carried "relays the joiner can reach us through", and it was
filled with the `remote_addr` of the links *this* node had
dialled — commented "we reached them, so a joiner likely can too". On a mesh
whose peers are mostly on the same LAN, that is a list of `192.168.x.y`, posted
to somebody on a different network. The joiner tried each one, could not
connect to any, and reported "no relay found"; the operator went and joined
directly against a node with a public IP, and relayed join was written off as
broken.

The design document for the feature had already said what to do — *candidates =
nodes with a `confirmed`, scope `world` descriptor* — two sections above where
it describes the block. The code did something else, and nothing compared them.

> **An address is relative to who is holding it.** Before putting one in
> something that travels, ask which network the reader will be on. "It worked
> from here" is evidence about here.

Same reading as the public-IP entry below: the rule existed, one caller applied
it and another did not. When a feature has a design note, diff it against the
function that implements it — that is a cheaper review than reading the
function twice.

## A send that returns is not a delivery

`_send_to_candidates` tried up to five first hops and looked like failover. It
was not. The only thing that made it move to the next candidate was
`peer.send()` *raising* — a local write failing — and the failure that actually
happens on a mesh is the one where the write succeeds: the relay accepts the
packet and then drops it, or its own next hop is dead, or it forwards into a
partition. From here those are identical to delivery.

So a routed path had no liveness of its own at all. The first hop was picked by
`_route_hints` (wherever traffic last arrived from) and then by XOR distance,
both of which are guesses about topology and neither of which can be *wrong* in
a way this node can observe. A direct link had a probe, a window, a run of
silence, and a reaper. A path through one hop had none of it, and "the node I
was talking to stopped answering" had no mechanism anywhere that could notice.

> **A send path whose only failure signal is a local exception cannot fail
> over.** Ask what the medium does when the far end is broken but the near end
> is fine — if the answer is "returns normally", the retry above it is
> decoration.

`routed.py` gives a path the same three questions a link answers, and the send
path then prefers what it has measured over what it guessed. Two things fell
out of writing it that are worth keeping:

- **Giving up has to be remembered.** The first version dropped a dead path and
  the very next pass re-opened it, because the thing that had chosen that hop —
  a hint, XOR proximity — had not changed and could not. A decision that the
  next pass reverses is a loop, not a decision (`PathBook.shunned`).
- **A key that is "the target" only sometimes.** `_stripe` looked the bundle up
  by `peers[0].authenticated_id`, which is the destination only while the head
  is a direct link to it. That was true of every bundle that could exist at the
  time and silently false of every routed one, where the head is a neighbour
  that is not the destination at all. It is keyed by the target now — the thing
  it was always meant to be keyed by, spelled as itself.

## Two nodes, one public IP, one advertised URI

The two reports were "dropped an address of 2df868… — it answers as somebody
else", constantly, and "handshake refused: the challenge presents our own
identity". They read as routing bugs. They are one line of arithmetic.

`_extra_addrs` holds IPs somebody reported seeing us at. `advertised_uris()`
paired each with the **local listener port**. `93.184.216.33` + `:9000` is not an
address — it is a claim that this machine's NAT forwards 9000, made from no
evidence — and every node behind that router makes the *same* claim. The router
forwards to one of them. So:

- a third node dials the URI in B's entry, reaches A, proves A's identity
  against its own challenge, and strikes the address off B — **correctly**;
- A dials the URI in B's entry, hairpins back to itself, and refuses its own
  handshake — **correctly**.

Every component behaved exactly as designed. The input was a lie, and nothing
in the pipeline was in a position to notice, because the lie was manufactured
locally by string concatenation and then gossiped as fact.

> **Before trusting a value, ask what *produced* it, not what carries it.** An
> address that arrived over the network has at least been asserted by somebody;
> one this node assembled from two facts it holds has been asserted by nobody,
> and it is the second kind that travels furthest before anyone doubts it.

The tell that it was always known: `public_endpoints()`, four hundred lines
away, already refused to put an unconfirmed address in an invitation, and said
why — *we think this address is public is not the same as an inbound connection
arrived on it*. The rule existed; one caller applied it and the other did not.
When you find a rule stated in one place, grep for the other places that need
it before assuming it is local.

Two smaller traps came out of the same fix:

- **One proof, two audiences.** `ip_reachability` stamped a single `confirmed`
  onto both the `lan` and the `world` descriptor, so the laptop next to us
  reaching our LAN address made us announce ourselves as a relay for the
  internet — the black hole `_note_reach_probe` was written to prevent, reached
  by a different door.
- **The responder dials back the address it observed.** Asking a peer on our own
  LAN to confirm our reachability gets a truthful "yes" about our LAN address,
  which is not the question. Only a peer off our networks can answer it, so
  `probe_reachability` asks one of those by preference and only that answer may
  widen what we advertise.

## A timeout named for one caller, spent by every caller

`_ensure_route_to(target, timeout=_ON_DEMAND_TIMEOUT)`. Five seconds, and the
name says exactly who that is for: a packet is queued behind an on-demand dial.
Both recovery loops — reconnection and `_maintain_neighbors` — took the
default, because a default is what you take when you have no opinion, and
neither of them had been asked to have one.

Underneath, `_connect_routing` splits whatever it is given across **every**
address of the node. So a peer advertising four addresses got 1.25 s each,
which does not open a socket and finish a ~21 kB post-quantum handshake on any
real WAN link. The dials failed **on time, not on merit** — and the retry log
recorded `timeout` against every address, which reads like four bad addresses
rather than one bad budget.

What made it invisible for so long is that the workaround worked perfectly:
the console's "retry every address" gives each address `_RETRY_DIAL_TIMEOUT`
(8 s) to itself with no shared budget, so it connected first go, every time.
The button looked cleverer than the node. It was only more patient, and its
reliability is what kept the operator pressing it instead of reporting a bug.

> **A constant named for a caller is a constant every other caller inherits by
> accident.** When one is a default, read its name as a question to each call
> site — *is a packet waiting on this one?* — and give the ones that answer no
> a number of their own.

`_RECOVERY_TIMEOUT` is that number, and `_connect_routing` now caps each
address at one whole dial as well as sharing the remainder, so a large budget
cannot be eaten by the first dead address.

## A lifetime average cannot notice what it is being asked about

`_loss_factor` — which decides which of a node's links carries traffic, whether
a link is worth replacing, and whether a candidate beat the incumbent — read
`LinkQuality.loss()`: probes lost over probes sent, for the life of the link.
`LinkQuality`'s own docstring says why that cannot work ("a link that carried
traffic for an hour and then died never shows a high lifetime share — a
thousand good probes outvote the dead ones"), and the class had already grown
the window that can (`recent_loss()`, the last fifty outcomes) for MLO. The
choice function was simply never moved onto it.

So a link that had been perfect all afternoon and broke ten minutes ago kept a
loss factor of about zero. It stayed the *preferred* link of the pair, on every
screen and in every routing decision, while nothing came back from it — and the
only thing that could dislodge it was `_reap_silent_links`, which needs total
silence and does not fire on a link that answers one probe in five.

> **A number computed over "ever" cannot answer a question about "now".** When
> a metric feeds a decision, read the decision's tense off the sentence it is
> in, and check the metric has the same one.

Both readings are kept and both are shown, named for what they are (`loss` and
`recent_loss`): the lifetime share is what an operator wants when asking how
good a link has *been*.

## A publish path that only the test suite ever called

`publish_pseudo()` replicated this node's name claim into the keyed directory.
It was written, documented, and covered by four tests. Nothing in the product
ever called it. So "ask the network" asked the `_DIR_K` nodes closest to the key
— nodes that had been told nothing — and the only reason the search ever
returned anything is that gossip had already filled the local book, which is the
half that was working all along.

Every test passed, because every test called it. The integration test named the
call in its own setup, which reads as arranging a precondition rather than as
supplying the feature.

> **Grep for who calls it, not for whether it works.** A public method whose only
> callers are under `tests/` is a feature that has not been wired up, however
> green it is. `grep -rn "publish_pseudo" src/` was the whole diagnosis.

And the sibling trap: **a hash of a whole name cannot answer half of one.** The
same search offered a partial match locally (rank the book) and an exact one over
the network (hash the query), and the difference lived in one word of a
docstring. Somebody typing three letters got nothing from the network and no
indication why. The fix is on the publishing side — file a claim under the whole
name *and* each word's prefixes — because the query side has no room to
manoeuvre: it has a hash, and a hash is all or nothing.

## Two signers, and the record signed by the wrong one

`publish_release(key_path=…)` signs the release with a detached publisher key —
the whole point of `publisher_key.py`, since that key decides what every node
pinning it will run. The directory record was signed with the node identity
anyway, because that is what `sign_package_record` had to hand.

Nothing failed. The card said `Publisher: <this node>` while the descriptor it
pointed at carried a different key; pinning from the card pinned the node; and
the install then refused with *"that publisher is not trusted here"* — naming a
key the operator had never seen, one action after they had pinned something.

> **When one operation has two signers, every artefact it produces has to say
> which one.** A record names its signer, and that name is what a reader acts
> on: sign it with the convenient key and the label is a lie that only shows up
> two clicks later, as a refusal about a third party.

The fix also moved *where* the record is signed — inside the block that holds
the unlocked key, because it cannot be signed after the key is closed. A
lifetime is part of an interface.

And the honest half: a record can only name its own signer, so while records
were signed by the *publisher key*, the detached key was genuinely not the node
and no amount of care made `packages_of(node_id)` find it. That took a second
artefact — a pairing — until the record's subject changed to the node itself
(see "An index by publisher is not a directory of packages" below). Then the
same signature answers both questions and nothing is left to pair.

## A bounded bucket that evicts the record instead of the pointer

Both directories index one record under several keys. `_MAX_PER_KEY` caps a
bucket, and the pseudo book enforced it by *forgetting the claim* whose pointer
was oldest. With one key per claim that was the same thing. With prefix keys it
is not: `al` is shared by every second name, so a crowded prefix would evict
somebody who was still the only answer to their own exact name.

> **When an index grows a second key, re-read every bound written for one.** The
> bucket is a search term; the record is a thing. Dropping the pointer costs a
> hit on one crowded term. Dropping the record costs the whole entry, and the
> memory bound that actually matters (`_enforce_bounds`, in bytes) was never the
> one doing the evicting.

The next one down the same road was `del bucket[:-8]`: a bucket cut **when it is
written** is cut by whoever writes last. Eight identities made for the purpose
took a real package out of every search for its name, and each identity costs
nothing. A bucket now holds every record filed under the term and is judged when
somebody asks (`SignedBook.get`).

> **A least-recently-used list is an attacker's list.** Whoever sends most is
> most recent. Before bounding anything a stranger fills, ask whose entry goes
> when the stranger's comes in; the answer has to be "the stranger's".

## A gather is as slow as its slowest, and loses the rest with it

`asyncio.gather` under a deadline looks like "whatever came back in six
seconds". It is all or nothing: one mute node and the deadline discarded every
answer that had already arrived, after making everybody wait for it. The same
deadline also covered the lookup that finds whom to ask, so one mute node there
was enough for nobody to be asked at all. `dht.ask_all` takes each answer as it
comes. `tests/test_directory_bounds.py::TestAsking` holds it.

## A round trip with no timeout is a lock held for ever

`ConnectorClient._roundtrip` held a lock so one question was in flight at a time
— replies carry no request id, so they are matched by order — and then awaited
the answer with no bound at all. Every question an app would ever ask sat behind
whichever one did not come back. A directory lookup on a mesh with one slow peer
is exactly that question.

Three layers had to agree, and they did not: the node bounded nothing, the
connector bounded nothing, and the chat bridge gave up at ten seconds and
swallowed the `TimeoutError`. So a search that was merely slow reached the user
as a search that found nothing.

> **A bound at one layer is not a bound.** When a call crosses a thread bridge, a
> socket and an event loop, each hop needs its own ceiling *and* the outer ones
> have to be larger than the inner ones — otherwise the caller gives up on an
> answer that was about to arrive, and the work carries on with nobody waiting
> for it.

## A lockout everybody shares is a switch anybody can press

Five wrong passwords locked the console for a minute — for everyone, the person
with the right one included. So the protection was the attack: any machine that
could reach the port kept the owner out of their own node for as long as it kept
typing. And "too many attempts" was also the answer when four checks merely
happened to be running.

> **A counter that refuses is kept per whoever is refused.** What is shared may
> make a stranger's next try dearer; it may never refuse somebody who has done
> nothing. And "you are locked out" and "we are busy" are two answers.

`src/console_throttle.py`, `tests/test_console_throttle.py`.

## A browser's idea of "the same site" has no port in it

Cookies are kept per host, and `SameSite` compares sites; neither looks at the
port. So two consoles on one address, `:8787` and `:8788`, overwrote each other's
cookie — signing in to one signed the other out — and a page served by *anything*
on that host could post to a signed-in console with its cookie attached.

> **`SameSite=Strict` is not an origin check.** The cookie carries the node's own
> name (`webconsole._cookie_name`), and a request that changes something on the
> strength of a cookie says where it came from (`_foreign_page`).

## A value with a newline in it is not one value

`nmesh.conf` is written one `name = value` per line, and read back the same
way. So a newline inside a value does not make a longer value — it makes a
**second setting**, and the loader reads it as one.

`spool` is editable from the console. `launch` deliberately is not: it chooses
what the node executes, and "turning an authenticated web form into a way to
choose what the node executes is a bigger step than editing settings". But
`spool = /tmp/s\nlaunch = /bin/sh -c …` renders as two lines, loads as two
settings, and the launcher runs the second on the next start. Every layer did
what it said: the path parser strips the *ends* of its value and checks for a
null byte, `render` writes what it is given, `load` parses what it finds.

> **Whoever owns the format owns the character that ends a record.** A value is
> checked for a newline at the door every edit passes through
> (`config.validate`), not in the parsers that happen to trim theirs — and the
> field that declared it refuses one too (`control.params`, the `document`
> kind), because a check in one layer is a check somebody can route around.

It came back through the same door, because "newline" was checked and
`str.splitlines` was reading: it also breaks on `\v`, `\f`, `\x1c`–`\x1e`,
`\x85`, U+2028 and U+2029, and Python's text mode turns a lone `\r` into `\n`
before anybody looks. Every control character is refused now, `render` refuses
what no `validate` has seen, and the reader splits on `\n` alone.

> **The writer's idea of a record and the reader's must be the same function**,
> not two lists of characters that agreed the day they were written.

The same trap with a different terminator is a header (`_safe_filename` was
written for it), a log line, or a CSV cell. The question to ask of any value
being written anywhere: **what character ends a record in this format, and can
this value contain it?**

## Waiting on the loop you are running on

`Context.call` is how a control operation reaches the node: it marshals a
coroutine onto the loop with `run_coroutine_threadsafe` and blocks on the
future. That is correct from the console's server threads, which is where every
real call comes from — and a **freeze** from the loop itself, because the thread
that would run the coroutine is the thread now waiting for it. Nothing runs
until the ceiling expires, and what the operator sees is a console that took ten
seconds to answer and then said the node was unavailable.

The first test written against the plane did exactly this, which is the point:
the trap is invisible until the caller happens to be on the loop, and by then it
reads as slowness rather than as a deadlock.

> **A bridge that blocks must refuse to be crossed from the far side.**
> `Context.call` compares the running loop with the node's and raises
> immediately — naming the fix — rather than waiting for a ceiling it can never
> reach. A hang that names itself is a bug report; a hang that does not is a
> week.

## Two layers with different opinions about "too much"

The trace clamps: ask for a week-long recording of a million packets and you get
the largest one the node is willing to hold (`MAX_SECONDS`, `MAX_EVENTS`). The
control plane bounds its arguments, and its generic `count` refuses anything
over a million. Put them together naively and the same field behaves two ways —
clamped just above the trace's ceiling, refused higher up — with nothing on
screen to explain either.

> **When something downstream owns a bound, defer to it and say so.** A `count`
> declared with `limit=trace.MAX_SECONDS` is clamped, from *the same constant*
> the trace uses; a `count` with no limit is refused, because then nothing
> downstream has an opinion to defer to. Re-deriving the ceiling in the outer
> layer is how the two come to disagree.

## A socket the process opened for itself is not a user

MLO only runs while somebody is using the node, and the data connector answered
that question with `bool(self._clients)` — is an app attached? It reads right
until you notice **who attaches**: the node opens a connector client for each of
its own built-in apps at boot, and chat is enabled by default. So the answer was
yes on a machine with no page open, nobody typing, and nothing to carry — every
node, for ever, probing ten times a second on every bundled link and never going
back to sleep. The count was never wrong; the question it was answering was.

The other half of the same bug was the console: only `/api/state` said "somebody
is here", and the chat and fleet pages never ask for it. A console open on chat
was an empty room. It is now every authenticated request, in one place
(`WebConsole._authed`), plus a hold over the change streams — a page with its
refresh interval off asks for nothing until something moves.

> **A signal that means "a person is here" must be one only a person can
> produce.** Before trusting one, name everything that produces it: your own
> process wiring itself up, a health check, a peer's request replayed against
> your own front door (`fleet_console.REPLAY_HEADER` — waking this node must not
> be something the network can do to it). Anything left is the signal.

## Hangs (the job/node "never finishes")

### 1. asyncio 3.12: `Server.wait_closed()` waits for client connections
Python 3.12 changed the semantics: `wait_closed()` blocks until **every accepted
connection** is closed, not only the listening socket. Closing a server
(`remove_listen`, `close`) while a peer stayed connected **never returned** → an
infinite hang (5 h in CI before the kill).
→ Fix: `wait_closed_bounded()` (`ip_utils.py`) bounds the wait. **Never
`await server.wait_closed()` bare** on a server that may have live clients.

**It happened a second time, in `DataConnector.stop()`.** The rule above was
written down and the transport was fixed; the connector kept a bare
`await self._server.wait_closed()`, and it closed the server *before* dropping
the clients it owns. That is not a slow wait, it is a deadlock with two halves
facing each other: the wait needs the handlers to end, and the only thing that
ends them is the close that comes after it. It stayed invisible for as long as
CI ran 3.11, where `wait_closed()` returned at once; the day the image moved to
3.13 it hung one worker for the full `--timeout=120`, and pytest-timeout's
thread method answers a hang with `os._exit(1)` — which xdist reports as
`[gwN] node down: Not properly terminated`, with no traceback and no failing
test name. A whole CI run diagnosed as "flaky infrastructure".

Two lessons, and the second is the one that generalises:
- **Order first, bound second.** Whoever owns the connections drops them
  *before* waiting on the server. `wait_closed_bounded` is then only defence
  against a handler that ignores its close — not the thing holding shutdown
  together. Closing a `StreamWriter` shuts the transport both ways, so the
  handler's read returns EOF and it unwinds by itself.
- **A rule written down is not a rule applied.** When a version change breaks
  an idiom, grep for *every* use of it, not just the one that surfaced. One
  shared helper (here, moved to `ip_utils.py` so both callers use the same
  implementation) is worth more than a note, because a second copy is a second
  chance to miss the fix.

### 2. Blocking network probes → a frozen loop/shutdown
`discover_public_ip` did **blocking** socket work (`getaddrinfo` with no
timeout, `connect`) directly on the asyncio loop. On a restricted network (CI) →
a freeze. The subtle trap: `loop.run_in_executor(None, …)` **does not solve** the
problem — asyncio **joins the default executor at shutdown**, so a thread stuck
in `getaddrinfo` freezes `asyncio.run()` on the way out.
→ Fix: the probe runs in a **daemon thread abandoned on timeout** (never
joined), bounded (`_PUBLIC_IP_TIMEOUT`). Same for STUN DNS
(`_bounded_getaddrinfo`).
**Any potentially slow blocking network I/O must be bounded AND off the loop AND
not joined at shutdown.**

### 3b. `asyncio.wait_for` can *lose* a cancellation (Python 3.11)
`TCPTransport.receive` used `asyncio.wait_for(readexactly, timeout)`. If the
inner read completes in the same loop step as the cancellation of the enclosing
task, `wait_for` can **swallow** the `CancelledError`: the receive loop does not
exit and **blocks again** on the next `receive()` → `peer.stop()` (which does
`await self._task`) waits for a task that never dies. Symptom: a `stop()` that
freezes, revealed by concurrent traffic (address gossip producing a PING/PONG
just before shutdown).
→ Fix: `async with asyncio.timeout(...)` instead of `wait_for` — it propagates
the cancellation cleanly. **Do not reintroduce `wait_for` on a path that must
stay cancellable.**

### 2b. Reading a pty in a thread freezes shutdown again (the same trap as 2)
The Fleet app's remote shell and its driving of OpenSSH both read a **pty
master**. The temptation is `loop.run_in_executor(None, os.read, fd, n)` — and
that is exactly trap 2 wearing another face: reading a pty whose peer never
closes **never returns**, the thread stays in the default executor, and asyncio
**joins that executor at shutdown** → `stop()` never comes back.
→ Fix: `fleet_ssh.watch_pty()` — `os.set_blocking(fd, False)` +
`loop.add_reader(fd, …)`. No thread to join, no read to get stuck in, and EOF
(EIO on Linux when the child hangs up) removes the reader cleanly.
**Any fd that may never return is read with `add_reader`, never in a thread.**

A corollary in the same area: the task pumping a pty closes its own session at
the end of the stream. If `close()` cancels that task without a guard, it
cancels itself mid-teardown and never finishes its cleanup — hence the
`task is not asyncio.current_task()` in `_Shell.close()`.

### 3. An idle TCP link dies on its own
TCP `receive()` raises at `_READ_TIMEOUT` (60 s) with no data → the link is
reaped. Without a keepalive, a healthy but silent link goes down. →
`_link_keepalive_loop` (a PING every 20 s). If you see links "dropping after a
while", look at the keepalive first.

### 4. A TCP `connect()` with no timeout hangs for minutes
Dialling an unreachable address (a NATted peer's private IP learned by gossip, a
dead host) with no bound lets the OS exhaust its SYN timeout (~2 min) **inside**
`_ensure_route_to` — which is awaited by `_forward_packet` (freezing the
incoming link's receive loop) and by `console_ping_node`'s fallback.
→ Fix: `_CONNECT_TIMEOUT` (4 s) through `async with asyncio.timeout(...)`
(cancellable, see 3b) in `TCPTransport.connect`. **Every connection opened
towards an unproven address must be bounded.**

### 4b. `peer.stop()` waited without a bound for a cancelled task that never dies
`_Peer.stop()` did `task.cancel()` then `await task` **with no bound**. When the
cancellation lands on a read whose future was already cancelled, the task stays
marked "cancelling" and waits for a wake-up that never comes → `stop()` never
returns. Observed on roughly one teardown in three as soon as a node has several
peers (the hang predated the routing fixes, it was simply rare).
→ A bounded wait (`_PEER_STOP_TIMEOUT`): closing the transport afterwards
destroys the link anyway. `MeshNode.stop()` also stops its peers **in parallel**
(`gather`), or 128 links stack 128 bounds.
**No task wait at teardown may be unbounded.**

### 12. An answer that triggers the next question — the link saturated at rest
`_maintain_neighbors` sent a `FIND_NODE`; `_handle_found_node` woke maintenance
as soon as the answer held valid entries; the `await self._neighbor_wakeup.wait()`
therefore returned **immediately** and started again. Since a `FOUND_NODE`
carries certificate chains (~15 kB, see §9), two joined and **idle** nodes
exchanged 3 Mbit/s measured over loopback — on a real link, everything the link
can carry, permanently.

Three stacked causes, all three fixed:
1. **Our own id counted as a discovery.** The routing table refuses to store
   `self._id`, so `contains(self._id)` is false *forever*: every answer that
   mentioned us back looked like news and woke maintenance. We now only wake on
   a genuinely new id, and never on our own.
2. **No floor between two cycles.** `_NEIGHBOR_MIN_INTERVAL`: a wake-up may
   shorten the wait, never remove it. **No loop driven by what a peer sends us
   may run unbounded** — that is as much about amplification as about
   throughput.
3. **A search that cannot succeed never stopped.** A mesh smaller than
   `_NEIGHBOR_FLOOR` (3) is below the floor forever, so `searching` stayed true.
   Unproductive cycles now back off exponentially up to `_NEIGHBOR_IDLE_MAX`
   (5 min), and the keepalive stops pushing a search with nothing left to find.
   Any real event (a peer lost or gained, an unknown identity) wakes it and
   resets the backoff.

Before/after on two joined nodes at rest: **3036 kbit/s → 2.1 kbit/s**. Found
with `src/trace.py` (Advanced → Diagnostics), locked down by
`tests/integration/test_idle_chatter.py` — which includes a "discovery still
works" test, because a bound must not switch off what it protects.

### 8b. Two readers on one socket — the connector request that never answers
`ConnectorClient` let `recv()` and `_roundtrip()` both read `self._reader`
directly. An app parked in `recv()` (which every app is, always) read the
**reply to somebody else's request** and, seeing it was not a `RECV` frame,
**threw it away**. The requester then waited for a frame that no longer existed.

It stayed invisible while every request happened to run before the receive loop
started. The moment one ran on a timer — chat re-reading the node's pseudo every
30 s — the app's name silently stayed empty forever. No error, no traceback: a
hang inside a coroutine nobody was awaiting with a timeout.
→ Fix: **one reader**. `_pump()` is the only coroutine that touches the stream;
`RECV` frames go to the inbox and wake `recv()`, everything else is handed to
the future a `_roundtrip` registered. Replies carry no request id, so
`_roundtrip` also takes a lock to keep one question in flight at a time, and a
dead link fails every waiter instead of leaving them parked.
**Never add a second `await _read_frame(self._reader)` to that class.**
Locked down by `TestOneReader` in `tests/test_data_connector.py`.

## A safety net borrowed from the interpreter is not a bound

`control.frame.decode_request`/`decode_reply` promise "no recursion of our
own": `json` still recurses once per nesting level, so a frame of nothing but
opening brackets was refused by *letting it* — the parser hit the
interpreter's own recursion limit before any of this module's own checks ran,
and the `RecursionError` was caught and turned into the `FrameError` the
docstring promises. `tests/test_control_plane.py` proved it with 5 000
brackets, comfortably under `MAX_FRAME` (24 kB).

CI went red on a base-image bump to Python 3.13 with `Failed: DID NOT RAISE
FrameError` — the same 5 000-bracket document that raised on 3.11 now parses
clean. Reproduced directly: `json.loads` on nested arrays needs roughly *ten
thousand* levels to hit `RecursionError` on 3.13, not the low thousands 3.11
needed, even though `sys.getrecursionlimit()` reports the same `1000` on
both — the C-accelerated decoder's own recursion check moved independently of
the documented, Python-level limit. Ten thousand levels still fits inside
`MAX_FRAME`, so the hole was in what protected a 24 kB frame from ever
reaching the parser at all, not in the size cap.

> **An implicit safety net inherited from the interpreter can move without
> the code that relies on it changing at all.** `RecursionError` was never a
> bound this module declared — it was a property of `json` and of
> `sys.getrecursionlimit()`, neither owned here, and the interpreter is free
> to change how generous it is between minor versions without breaking its
> own contract. The same trap as `asyncio.Server.wait_closed()` widening its
> own promise under §Hangs 1 above: a version bump changed behaviour nothing
> in this codebase asked it to keep.

The fix is `frame._shallow_enough`: an explicit, iterative bracket-depth scan
over the raw bytes (`MAX_NESTING = 24`, comfortably above `control.catalogue`
— the deepest legitimate reply, at nine levels — and nowhere near what an
attack needs), run *before* `json.loads` rather than relying on how it fails.
`RecursionError` is still caught afterwards, belt and braces, but the frame's
own promise no longer depends on knowing where the interpreter's ceiling is
this month.

> **When "malformed input crashes the parser, and we catch that" is the
> design, ask what decides *where* it crashes.** If the answer is anything
> outside this codebase's own constants, the bound moves whenever that thing
> does, silently, and the first sign is a hostile input that used to be
> refused and is not any more.

## Routing: the "works at 3 nodes, not at 6" bugs

### 9. A `FOUND_NODE` that does not fit in a packet — Kademlia dies silently
An ML-DSA-65 certificate weighs ~7.3 kB, so a chain up to a root ~14.6 kB.
`_handle_find_node` packed Kademlia's `k = 20` entries → ~292 kB, far beyond the
60 000-byte ceiling. `Packet.create` raised `PacketError`, `_Peer._loop`
swallowed the exception ("a malformed packet does not kill the link"), and **no
reply ever left**. From the **fifth** certified node in the table onwards, every
`FIND_NODE` on the network went unanswered: no more lookups, so no more
`_ensure_route_to` towards an unknown id, so a mesh that "worked at first" and
degraded to direct peers only as it grew. No log, no red test — the test
topologies had 2-5 nodes, just under the cliff.
→ A **budgeted** reply (`_FOUND_NODE_MAX_BYTES`) and certificates shared through
a pool (`_EntryPacker`); entries with no chain skipped unless a version-2 document
speaks for the node. See `routing.md`.
**Anything packing N certificates into a packet must be bounded in bytes, and
checked by a test with N > 5.**

### 10. Acquiring a route from a receive loop: a freeze plus a deadlock
`_forward_packet` and the reply handlers (`_handle_find_node`,
`_handle_find_value`, `_handle_dir_find`, `_handle_echo_request`, E2E) awaited
`_ensure_route_to` — lookup + dial + hole punch, several seconds — **inside**
`_Peer._loop`. Two consequences:
1. the incoming link processes nothing for that whole budget (a peer sending
   packets towards unreachable ids can freeze the link at will: PINGs/PONGs
   lost, RTT ruined, "the ping stopped answering");
2. the lookup started waits for a `FOUND_NODE` that often has to come back **over
   that very link** — when it is our only peer, the wait is lost before it
   begins.
Measured: a single unroutable packet froze the link for 4.95 s.
→ `_defer_route` / `_route_outbound(blocking=False)`: the fast path inline,
acquisition in a bounded background task (`_MAX_DEFERRED_ROUTES`, cancelled by
`stop()`). **Never await `_ensure_route_to` from a packet handler.**

### 10b. Four more handlers were still doing the slow thing inline

§10 named the rule — **never await `_ensure_route_to` from a packet handler** —
and four places still broke it, each in its own way, long after the rule was
written:

- `_handle_release_fetch` called `_route_outbound` **without `blocking=False`**,
  the one sibling handler that did not pass it. `src_id` is not authenticated,
  so a stranger's unroutable id was exactly the packet that cost most: up to
  `_ON_DEMAND_TIMEOUT` of frozen link, `_RELEASE_SERVE_MAX` times per window.
- `_handle_reach_probe` awaited the AutoNAT dial-back: two bounded waits of
  `_REACH_DIAL_TIMEOUT` each, five allowed per window — so the peer's link was
  held busy for longer than its own rate window lasts, and never caught up.
- `_send_to_candidates` awaited `_drop_failed_peer`, which awaited
  `peer.stop()` (bounded at `_PEER_STOP_TIMEOUT`) and then closed the
  transport. A forward tries up to `_ROUTE_SEND_FANOUT` candidates, so one
  packet could spend ~10 s tearing links down *inside an unrelated peer's*
  receive loop. It removes the peer from routing synchronously now — which is
  what correctness needs — and stops it in the background.
- the three gossip handlers fanned out with `await p.send(...)` over every peer,
  so one peer's full send buffer stalled the link the announce arrived on.

The last case of it was the ordinary one: a forward, or a `PONG`, awaited the send on
a full link for up to ten seconds while the link it came from read nothing.
`_Peer.post` never waits and `_Peer.pass_on` waits a second at most, once per stuck
link ([`transports.md`](transports.md#the-way-out-of-a-link-meshsendingpy)).

**The rule generalises: a handler's job is to decide, not to wait.** Anything
that dials, stops a link, writes to disk or talks to every peer goes through
`_spawn_bounded` / `_track_route_task`.

Two of those were also `fsync`s. `_persist_state` (every handshake, both E2E
handlers, `_handle_data`, `send_data`) and `_cert_add` (per certificate, so six
times for one chain) each serialised their whole store and wrote it
synchronously on the loop — and the cost grew with the state, so a node that
had been up a while stalled longer per handshake. Both mark a dirty flag now;
one bounded task writes at most every `_STATE_WRITE_INTERVAL`, off the loop
thread, and `stop()` flushes whatever is pending. **A snapshot the node never
wrote is a restart that re-handshakes everything, so the flush at teardown is
not optional.**

### 11. Replies were routed by a fresh XOR guess
A reply (`FOUND_NODE`, `ECHO_REPLY`, an E2E ACK, `DATA`) left again by a greedy
choice recomputed from scratch, while the path the request had just taken was
the only *proven* information available. On a chain that works by accident; as
soon as a node has several neighbours, the reply can go into a dead end and the
seeker sees only a timeout.
→ `_learn_reverse_path` / `_route_hints` (bounded, dated, forgotten at the first
silence), consulted by `_route_candidates`. Detail and the accepted attack
surface in `routing.md`. **A direct link to the target always keeps priority.**

### 12. A rate limit set at normal traffic breaks normal traffic
The anti-reflection guard on `FIND_NODE`/`FIND_VALUE` was first set at
64 requests / 10 s per link. The measured **legitimate** peak is ~66 (α × a
lookup's rounds, plus a few concurrent lookups): the limit therefore refused
real requests and made lookups random — exactly the failure we were fixing.
→ `_QUERY_RATE_MAX = 512`: an anti-flood valve, not shaping.
**Measure the legitimate peak before setting a rate bound; the peak does not
necessarily grow with the network (here it is flat, bounded by a lookup's
behaviour, not by the number of nodes).**

## E2E sessions & liveness (the "it never delivers again" bugs)

### 5. Answering an E2E_HANDSHAKE by overwriting the session poisons the link
The E2E retry re-sends a handshake every 5 s while data is queued. On a slow
path (a relay), a duplicate arrives **after** establishment. Answering naively =
overwriting the responder's session with a new key, while the initiator has no
pending state for that duplicate, **ignores the ACK** and keeps the old key →
the two ends encrypt with different keys → every DATA fails at the GCM → a
**silent, permanent drop** (neither re-initiates: each one "has" a session). The
same effect in a glare when the ACK doubles the losing handshake in flight.
→ Fix: with a session already live, the responder derives a **candidate** key
(bounded by `_E2E_REKEY_MAX`, TTL `_E2E_REKEY_TTL`) and ACKs anyway, but only
promotes it if a DATA **decrypts** under it (proof that the peer really
completed that handshake — the case of a peer that lost its session). A
duplicate never produces such a packet → the candidate expires. Tests:
`tests/test_nat_relay_fixes.py`, `tests/integration/test_nat_relay_e2e.py`.
**Never reinstall an E2E session without proof that the peer holds the key.**

### 6. The PONG is unconditional
`_handle_ping` only answered if the PING carried valid URIs. A NATted node with
no listeners (or with no announceable address) therefore **never** got a PONG:
its `ping_sent_at` stayed armed forever (the RTT never resolved) and a direct
peer's console ping looked dead. → The PONG always follows the gates (a non-empty
payload, src = an authenticated peer, decodable addresses).
The merge into the routing table, on the other hand, **always** happens for the
authenticated sender (a PING proves its freshness even with no announceable
address — otherwise a live NATted peer is purged from the table for lack of one),
but **only valid URIs** are added to `addresses`: an entry may therefore exist
with `addresses == []` (recency with no usable address), never with a malformed
URI inside it.

### 7. The UDP keepalive timeout was shorter than the traffic cadence
`_KEEPALIVE_TIMEOUT = 15 s` with a keepalive every 25 s and mesh PINGs every 20 s
(the comment said "3 missed keepalives") → as soon as the phases lined up, a
**healthy** punched link was declared dead → route flapping: `_route_outbound`
prefers the dying direct peer → ECHO/DATA sucked into a black hole → an
intermittent "ping stopped working" in both directions.
→ `_KEEPALIVE_TIMEOUT = 75 s` (3 × the interval). **A death timeout must always
be ≥ 3 × the largest legitimate traffic cadence.**

### 7b. …and the keepalives it was named after were never counted
The rule above is right, and it was written against the wrong cadence, because
of the bug underneath it: `_process_frame` called `process_incoming` under
`if flags & FLAG_DATA and payload`, and `process_incoming` is the only place
`_last_recv_time` is set. So the timeout named "3 missed keepalives" never saw a
keepalive at all — it measured the **mesh traffic above the link**, and a link
with nothing but the 25 s keepalives crossing it died after 75 s with a peer
answering every single one. The 20 s PING is what kept ordinary links up and
what made the symptom intermittent, which is why §7 had to phrase the bound
against a traffic cadence instead of against the keepalives.

Two tells, both visible without a packet capture:

- `process_incoming` opens with `if flags & (FLAG_ACK_ONLY | FLAG_KEEPALIVE |
  FLAG_FIN): return []`. A branch written for frames that can never arrive is a
  caller that disagrees with its callee — one of the two is wrong, and the
  branch says which.
- `tests/test_udp_transport.py::_opened_link` feeds `process_incoming` a
  keepalive directly, with a docstring saying the cursor is learned "from the
  first frame of any kind". The whole suite exercised the reliability layer on a
  path the transport never took, so every test agreed with the design and none
  of them touched the bug.

→ Every frame reaches `process_incoming`; it already returns nothing to deliver
for a keepalive, an ack and a fin. **A test helper that reaches past the caller
tests the callee's design, not the caller's behaviour** — when a fixture has to
hand-feed an input production would have supplied, ask who was meant to supply
it.

### 8. UDP sequence window: modular comparison, not an infinite set
Receiver deduplication used an **unbounded** `_recv_seen` (a spray of sequence
numbers → memory) and broke the link at the 2³² wrap (every post-wrap sequence
already "seen").
→ `process_incoming` reasons in modular distance (RFC 1982) around the delivery
cursor: in order → deliver; ahead → a bounded buffer (`_MAX_REORDER`); behind →
a duplicate, re-ACK. No set, bounded state by construction.

### 9. A probe that reads packet *position* makes ordering an invariant
`_dial_back` (AutoNAT) opened a connection, read **exactly one** packet and
asserted it was a `CHALLENGE`. That quietly turned "nothing may ever precede the
challenge on the wire" into a protocol invariant nobody had written down — and
the first thing that ever did precede it, the capability announcement, made
every reachability probe fail. The node then believed itself unreachable,
stopped advertising as a relay, and nothing named the cause: a probe that
answers `False` looks exactly like a peer that is genuinely not there.
→ Look for the packet **by type, among the opening packets**, bounded in count
*and* under one deadline for the whole exchange. The same rule caught two tests
asserting on `sent[0]`. Anything that reads position rather than type is an
ordering constraint in disguise, and it will be violated by whatever gets added
to the opening exchange next.

### 10. "Find a free port, close it, then bind it" is a race, not a helper
A test helper bound port 0, read the number back, **closed the socket** and
returned the number for the node to bind a moment later. Between the close and
the bind, anything on the machine can take that port — and under `pytest-xdist`
the thing that takes it is another worker running the same helper. CI went red
on `test_join_with_no_shared_relay` with `OSError: [Errno 98] Address already in
use`, in a commit that touched neither UDP nor ports: the worst kind of red,
because it points at the innocent and invites the reviewer to call it a flake.
→ Ask for port **0** and read back what was actually bound (`node.udp_port()`).
The port is never released, so there is no window at all. The general rule: a
helper that hands out a *number* for somebody else to bind later is handing out
a promise the kernel never made.

### 11. A retry that invalidated the answer to the attempt it retried
The E2E retry re-sends a handshake every 5 s while data is queued, with a fresh
nonce and a fresh ML-KEM keypair — it has to, an identical packet is dropped by
the receiver's `msg_id` dedup. It wrote both straight over
`_e2e_pending_nonce` / `_e2e_pending_kem`, so the attempt it replaced could no
longer be answered: an ACK carrying the first nonce failed the "is this the
nonce we sent?" gate and was dropped. Meanwhile the far end had answered that
first handshake, installed the session, and **flushed everything it had queued
for us under it** — payloads nothing in the E2E plane ever retransmits. The
result is one direction of a healthy link losing its first message for good,
while the other direction heals itself through the responder's re-key candidate
(§5): the two ends disagree about whether the message arrived, and neither ever
says so.
It needs the answer to be slower than the retry cadence, which never happens on
a developer's machine and does happen on a loaded runner. That is the shape of
the failure `main` showed twice in a week — CI red on
`TestSpoolMesh::test_bidirectional_over_directory`, each time on a commit that
touched nothing near it, each time one direction timing out on a link whose
other direction had already delivered. Both ends send their first message at the
same moment there, over the slowest medium in the suite, so it is the test most
exposed to it; the mechanism itself belongs to no transport, and reproducing it
takes no timing at all once the retry is made explicit (the test below).
→ A replaced attempt stays answerable for `_E2E_ATTEMPT_TTL` (bounded by
`_E2E_ATTEMPT_MAX`, both alongside the re-key candidates it mirrors), and an ACK
is matched against the attempts still in flight rather than against the newest
one alone. A replaced attempt only ever **fills a gap**: with a session already
live it is refused, because installing an older key with no proof the peer holds
it is the poisoning of §5 seen from the other side. Test:
`tests/test_nat_relay_fixes.py::TestE2ERetriedAttempts`.
**A retry must never invalidate the answer to what it is retrying.**

### 12. A first handshake that goes round in a circle is lost with its only copy
Seen on real nodes in one process, then on 120 spread over eight: the first
message between two nodes that share no link is sometimes late by one or two
retry intervals (5, 10, 15 s), or is not delivered at all. The trace shows why.
`_forward_packet` sends to the XOR-nearest neighbour except the one the packet
came from, and nothing else stops a cycle: relay A sent it to B, B to C, and C —
whose nearest neighbour other than B was A — back to A, where the replay table
dropped it. The route that A's background acquisition then learned made the
*next* attempt arrive in milliseconds, and the only thing between the two was the
5 s wait.

Fixed by `_reroute_looped` (see `routing.md`): a duplicate that comes in over a
link the packet had not used here is sent down a neighbour it had not taken.

Two things that did not work, kept because each looked right:
- **A shorter handshake retry** (0.75 s doubling to 5 s). It does not touch the
  cause, and the figure that first seemed to confirm it came from the next point.
- **Measuring at 100 and 200 nodes in one process.** The event loop ran hundreds
  of milliseconds late and the retries came every 8 s instead of 5: the failures
  were the simulator's CPU. `tests/tools/mesh_sim.py` spreads the nodes over
  processes and prints the loop's lateness beside the result; trust a figure
  only where that lateness is small.


## Hole punching (see also `transports.md`)

- **A relay cannot say where to look.** It sees one TCP connection of ours, whose
  port says nothing of our UDP one. The first version sent each node the other's
  address *as its relay saw it* and never worked between two ordinary boxes; on
  loopback, where every port is reachable, its tests passed. Test this with boxes:
  `tests/boxes.py`, `tests/lab/test_boxes.py`.
- **Ask from the socket that will be used.** A box maps sockets, not machines.
- **An answer must repeat what was sent to that address.** Otherwise a copy sent on
  from elsewhere names a way that leads nowhere.
- **One side opens.** Both opening gives two transports to one address, and neither
  authenticates.
- **Knock more than once**: one lost datagram must not be a lost link.
- **A task cancelled before its first step runs no `finally`.** Clean up in a done
  callback (`_meeting_over`).

## A test that corrupts something must corrupt it whatever was there

`test_file_roundtrip` wrote `\x00` over a bundle's last byte and asserted the
read was then refused. The last byte is part of a digest over random packet
ids, so about once in a hundred and seventy runs it was **already** `\x00`: the
file was untouched, the read succeeded, and pytest reported `DID NOT RAISE
BundleError` — which reads as "the checksum is broken" rather than as "the
corruption never happened". A red suite pointing at the innocent, on a commit
that touched nothing near it.

Flip the byte (`^ 0xFF`) instead of assigning a constant.

> **Any test that damages data has to damage it unconditionally.** Writing a
> fixed value is a no-op exactly as often as that value comes up, and the
> failure it produces accuses the code under test.

## Two tests, one port, one worker apart

The integration suite runs under `-n auto`, so two tests in the *same file* are
routinely alive at once on different workers. Two of them binding one loopback
port is a race, and the loser does not fail on what it was testing: it fails
fifteen seconds later inside `wait_for_session`, which reads as "the mesh is
flaky" rather than as "somebody reused a number".

It hides, too. Locally the pair may never overlap and the suite is green for
weeks; on a busier runner it overlaps, and the failure lands on whatever change
happened to be in flight. Three tests in `test_chat.py` and three in
`test_pseudo_dir.py` had been sharing 19170-19172 that way for a while.

> **A convention nobody can check is a convention that has already been
> broken.** `tests/test_integration_ports.py` maps every literal
> `127.0.0.1:<port>` to the test function that encloses it and refuses a port
> claimed twice — and it lives in the **fast** suite, because a guard you only
> run alongside the thing it guards is one CI tells you about.

## Tests: parallelism & not blocking

The suite runs in parallel (`pytest-xdist`, `-n auto`, configured in
`pyproject.toml`). Traps when you add or move a test:

- **Fixed ports = a collision between workers.** A *fixture* shared by several
  tests must bind an **ephemeral** port (`:0`) and then read the port back (see
  the TCP/UDP fixtures in `tests/test_*_transport.py`). One fixed port for one
  unique test is fine; a shared fixed port is not.
- **A broadcast, or any well-known port, is shared with the host.** Workers hear each
  other, and a developer machine that runs a real NMesh node answers too: the test
  then fails for the host, not for the code. Patch the port to a free one per test;
  the suite must not assume an idle machine.
- **No real network in tests.** The autouse fixture `_no_public_network_probes`
  (`tests/conftest.py`) neutralises `discover_public_ip` and the STUN probe → no
  Internet dependency, no risk of a freeze. Do not work around it without a
  reason.
- **A hang net**: `--timeout=120 --timeout-method=thread` — any test exceeding
  120 s fails with a traceback (instead of 5 h). If a legitimate test approaches
  that limit, there is a real problem, not a limit set too low.
- **The console holds the loop: do not call it from the loop.** The HTTP server
  runs in a thread and marshals every action onto the asyncio loop
  (`run_coroutine_threadsafe(...).result()`). A test (or a script) making a
  **synchronous HTTP call from the loop** blocks it while the server thread waits
  for it to run its coroutine → a hard deadlock that looks like a network
  timeout. Every console test goes through
  `await asyncio.to_thread(_request, …)`; keep that pattern.
- **Wait for a condition, do not sleep.** Replace `await asyncio.sleep(0.1)` "to
  let it propagate" with a poll on the observable state (in-memory transports
  propagate in milliseconds). Negative tests ("nothing happens") keep a short
  timeout, but a bounded one.

## The app layer: a reply's silent failures

- **Never cut JSON at a byte offset.** The Fleet app's `_dump_json` truncated at
  `MAX_BODY` to fit a DATA frame. The result is not a short reply: it is invalid
  JSON, which the recipient drops silently. From the operator's side, the command
  "does nothing". We now remove **entries** (named lists) until it fits, with a
  `truncated` counter. **Any variable-size reply must be trimmed by elements,
  never by bytes.**
- **An asynchronous action must have an observable state.** A scan asked of a
  remote node did come back over the wire, but the interface never redrew the
  tab concerned: the result landed in the state and was never shown. A polling
  loop must redraw *everything* that can change, not only what the user just
  triggered.
- **A completion can precede its own registration.** The bridge records the
  operation after the call returns; a nearby peer answers before that. Closing
  must be idempotent and order-independent, or the operation stays "running"
  forever. (Symptom: a test green on its own, red in parallel.)

## Guarding the call is half the job; the answer is the other half

The `mlo` crash was one instance of a shape that was all over the boundary with
pluggable code. A scan of every call the core makes into a transport, a server,
an app or a bridge found the rest of it, and they all read the same way:

```python
try:
    timeout = peer.transport.idle_timeout()   # guarded
except Exception:
    return None
if not timeout or timeout <= 0:               # TypeError on a string
```

The `try` is there. It ends one line too early. `BaseTransport.idle_timeout` is
annotated `float | None` and the code below the guard believed the annotation —
which is a note between people who agree, and a plug-in is not bound by it. The
same shape, four more times:

| Where | Trusted | What a wrong answer did |
|---|---|---|
| `_rate_key` | `remote_ip()` is a `str` | `AttributeError` on the pre-auth rate limiter |
| `_idle_ceiling` | `idle_timeout()` is a number | `TypeError` inside the keepalive sweep |
| `_Peer._loop` | `receive()` is a `Packet` | link down, task exception nobody retrieved, peer never charged |
| `reachability()` | a server answers descriptors | a `TypeError` in the console, the invitation and the addressing logic |
| `AppHost._start` | a factory answers `(app, bridge)` | `app, bridge = built` raised through `apply()`, which on start-up is the node |

All of them now go through one reader — `src/transports/medium.py` for a medium,
an explicit shape check for a factory — which guards the call *and* the answer,
bounds it, and writes the failure down. The rule to carry:

> **A type annotation on a plug-in's method is a request, not a guarantee.**
> Anything that crosses that boundary is checked on the way back exactly as
> bytes off a socket are checked on the way in.

And one more, learned immediately and the hard way: `medium._ask` was first
written `_ask("endpoints", transport.endpoints, default)`. The attribute is read
**before** the call, so a transport that does not implement an optional method —
every minimal implementation, which is a *correct* implementation — raised an
`AttributeError` the guard never saw. The `getattr` belongs inside the `try`.
The suite caught it on the first run, which is the whole argument for having one
reader: the mistake is available once instead of at every call site.

## A bundle member is not always a peer, and one name for two things went dark

Every `node.state` on a live node answered
`{"code": "failed", "error": "node.state failed: AttributeError"}`. The console
was completely dead — not a slow panel, not a wrong number: nothing at all,
because `node.state` is what every page reads first.

```
node.py:6123 console_snapshot   "mlo": self.mlo_status(),
node.py:4066 mlo_status         members = [{"scheme": self._peer_scheme(peer), …
node.py:7244 _peer_scheme       addr = peer.remote_addr
AttributeError: 'Path' object has no attribute 'remote_addr'
```

`_member_peer` states the rule in its own docstring: *a bundle member is a way
to reach an identity, and there are two kinds — a direct link, which is the
link; and a routed path, which is a first hop.* The send path honours that. The
console read did not: it called every member `peer` and asked each one for
`remote_addr`. So the day a node formed a **hybrid** bundle (`routed.py`,
MRLO/HMLO) its whole management surface stopped answering, and stayed stopped
for as long as that bundle existed.

This is the charter's *name the thing* rule with the volume turned up. The
comprehension variable was the bug: `for peer in list(bundle.keys) + …` reads
as a fact and is a guess. It is `member` now, and `_mlo_member_row` describes
each kind as what it is — a routed member's numbers come off the path's own
`LinkQuality`, its "remote" is the first hop *as a node id* rather than a socket
it does not have, and a cadence is read from the link it rides, because an
accord is a property of a link and a bundle can be entirely routed.

The same row then said `"remote": null` for a **direct** member that the far end
had opened — a UDP link accepted on our listener. It read `remote_addr`, which is
what we *dialled*, and an accepted link dialled nothing. A direct member's
`remote` is now the far end its transport reports (`medium.endpoints`), the
`remote_addr` only as a fallback for a medium that reports none —
`tests/test_mlo.py::TestAMemberSaysWhereItGoes`. Two fields, `dialled` and
`remote`, already exist on a link's own view for exactly this reason.

## A diagnostic must not be able to end the surface it is diagnosed through

The same failure, one layer out, and the more serious half: **one field out of
forty took the whole snapshot with it.**

`console_snapshot` builds about forty independent sections. Any one of them
raising left the node with no readable state at all — the console painted
"unreachable", every page stood empty, and the one thing an operator needed
(*which* part is broken) was the one thing nobody could see. For a project whose
first rule is that no input may kill a node, a management surface that a
diagnostic can end is the same shape of bug.

Every section that *asks a subsystem a question* now goes through one local
`section()` guard: the field degrades to its empty value, the rest of the
snapshot answers, and — this is the half that keeps it honest — its name lands
in `snapshot["broken"]` and its traceback in the node's log
(`src/faults.py`). The console says so once per change rather than once per
tick. A section that returns `null` and says nothing is how a bug lives for
months.

## A failure nobody is told about is a failure nobody can fix

A console stopped working entirely: every `node.state` came back
`{"ok": false, "code": "failed", "error": "node.state failed: AttributeError"}`,
and that sentence was the whole of what anybody, anywhere, could know about it.

The plane replaces a module's exception with its **type name** on purpose: on
some channels the reader is a peer, and an exception's text is a description of
this machine — a path, a field name, a value. That rule is right and it stays.
What was missing is the other half: nothing in this project has ever written a
traceback down, so the one machine able to fix the bug was the one machine not
told about it.

`src/faults.py` — `note(where, exc)` — writes the operation and its traceback to
stderr, where a node already says what it has to say, bounded to `MAX_FRAMES`.
One function rather than one per guard: the plane's two catch-alls and the
snapshot's section guard are three readers of one rule. And the refusal says
where the rest of it went, because "AttributeError" with nowhere to go is not an
answer.

**The reply is still not where it goes — not even to a page on this machine.**
That is the part worth not getting wrong twice: a first attempt handed the
sentence and the `file:line` to `Origin.LOCAL`, on the reasoning that somebody
at the machine is not a peer. A test caught it
(`test_a_frame_is_answered_however_hostile_and_says_nothing_extra`), and the
test is right: a reply is relayed, pasted into an issue, and read by scripts, so
"nothing of this machine travels in one" is an invariant about the *document*
and not about who asked for it. A log is the machine's own; a reply never is.

The shape to remember: **an error path that produces no evidence anywhere is
worse than one that crashes.** A crash leaves a traceback. Swallowing leaves a
type name and a person reloading the page.

## A window opened with `noopener` starts with an empty sessionStorage

"The package window is not in the remote node's context." It was not, and neither
was the node card, and the cause is one line neither of them contains.

`openLinked` opens these pages with `window.open(url, name, "noopener")`.
`noopener` severs the link the new window would otherwise have to the page that
opened it — which is the point, and is also what stops the browser copying that
tab's **sessionStorage** into it. `CONTEXT` lives there, deliberately (it is the
same lifetime as the session token it travels with, and never `localStorage`).
So a window opened from a console driving another machine came up knowing
nothing, described the *local* node, and had no strip to say which — three
pages, one truth, and the satellite ones quietly told a different one.

The context travels in the address now (`?node=<hex>`), and three things make
that safe and legible rather than merely working:

- **A node id in a URL is a claim, never a grant.** `CONTEXT.confirm()` checks
  it against the console that actually holds the remote session — the same check
  a context restored from a reload already went through — and drops it if that
  session is gone. Nothing becomes reachable because a link said so.
- **The page draws once, after the claim is settled.** Drawing the local node's
  card first and correcting it is how somebody reads a number that was never
  true.
- **The satellite pages embed the strip too**, without its *Back to this node*
  button (`ui.ctx_bar(leave=False)`): they follow a context, and handing the
  remote session back from a satellite would end it under the console that
  opened it. One place changes a context on purpose.

## A link cannot carry a header, so a download went to the wrong machine

The same report, the other half, and the more serious one. The package card's
Download was an `<a class="btn" download href="/api/packages/<id>/download">`.
That is a browser **navigation**: it carries cookies, and nothing else this page
decided. `X-NMesh-Node` — the whole of how the console says which machine it is
driving — is set by `fetch`, and a navigation has no `fetch` to set it on.

So the button fetched the bytes of *this* node's copy while the page around it
described another machine's, with no error anywhere, which is the worst shape a
bug can have. It is a button on the channel now
(`CHANNEL.download` → `transfer.fetch`/`take`), and the bytes are handed to the
browser from a `Blob` we are already holding.

The rule that generalises: **anything that leaves the page by a route the
channel did not open is outside the context.** A navigation, an `<img src>`, a
form post, an `EventSource` — none of them can carry what `fetch` carries. If it
has to follow the node being driven, it goes through `CHANNEL`.

## A request is stale when it *fails*, not only when it succeeds

"Switching from a remote node back to my own turns the console *unreachable* —
but I can still connect to another one." Both halves were true and neither was
about the console.

Every call the page makes records the context epoch it was made in and drops its
answer when that epoch has moved (`CONTEXT.epoch`, `StaleContext`) — which is
what makes the switch atomic instead of eventual. The check sat **after the
fetch resolved**. A call to a node that had gone quiet sits on the relay for its
whole ceiling — `fleet.CONSOLE_TIMEOUT`, 25 s — and then fails at the transport
rather than answering, so it left through the `catch` with the epoch never
consulted. The operator, long since back on their own machine, got that
failure painted over it. `tick()` then wrote `railState("danger", "Console
unreachable")` about a console that was answering perfectly well, and nothing
repaints the rail except a tick that *succeeded* — so with the interval set to
zero, it stayed.

Three fixes, and only the first is the bug:

- **The epoch is checked on the failure path too**, in `api()` and in
  `CHANNEL.frame()`. A request for a node we have left is stale however it
  ended.
- **The rail names the node it is about.** It is a verdict on the machine on
  screen; "Console unreachable" over a node being *managed* reads as this
  console having died. And it is reset on a switch, because a verdict about the
  machine you left has no business surviving into the one you arrived at.
- **A managed node's 401 is not ours.** On the older routes the console relays
  and hands back the far node's status untouched, so `api()` read *that* node's
  expired session as this console signing us out — `SESSION.clear()`, straight
  to the gate. The control plane had already fixed this for frames by never
  letting a remote refusal travel as a status; the routes that have not moved
  onto the plane had not. It now hands the context back with a sentence, the
  way a refused frame does.

The shape to remember: **anything a page decides from a reply must be decided
from a failure as well.** An error path that skips a check the success path
makes is a check that does not exist on the day it matters, because the day it
matters is the day something failed.

## Driving another node: a console that threw its own operator off

"The remote console keeps dropping" and "my links are unstable" turned out to be
one chain, and every link in it was a reasonable decision on its own.

- **A poll that outlived its `stop()`.** `CHANGES` re-armed itself after each
  answer. `stop()` cleared the *timer*, but a question already on the relay came
  back afterwards and armed a fresh one — so every switch between two remote
  nodes, or a remount while a call was out, left one more loop running. Each
  run now carries a number and a late answer from an old run arms nothing.
  **A loop that re-arms from its own callback has to know whether it is still
  the loop.**
- **Every read is a signed frame the far node counts.** Fleet held every sender
  to 64 signed requests per 10 s — the stranger's ceiling — and reported each
  spent window as a flood. A console page, a node card and the change poll at
  two seconds were most of that; a second window, the duplicated polls above, or
  a file of a few megabytes in 24 kB slices were the rest. Four reports and the
  managed node held its own operator *suspect*: their traffic dropped in
  silence and their links let go at a random moment — by design, against an
  adversary. A node a human here granted anything now has a ceiling of its own
  (`MAX_OPERATOR_REQUESTS`), read from the ledger and never from the frame, and
  a remote page asks less (5 s floor, 3 s change poll). **Before a limit reports
  abuse, compute what the product's own heaviest legitimate user sends.**
- **Two misses in a row is not "gone".** A page asks several things at once,
  so one link being rebuilt failed two of them in the same second and the
  context was handed back. It takes 90 seconds with nothing answering now.
- **A restart is not a refusal.** A node coming back from an update has no
  sessions, so the next call answered 401 and the page read it as being thrown
  out. A node that granted `passwordless` is now asked for a fresh session by
  the same grant, and silence while it is still starting is *unavailable*, not
  *lost*.
- **A counter that restarts with the process.** The change counter starts at
  zero in every run, so a page that reconnected with yesterday's
  `Last-Event-ID` was answered "nothing moved" (clamped to now), and the remote
  poll asked "since 5000" of a node at 3. Both now read a counter that went
  backwards as a restart and replay this run from zero; and a stream that comes
  back after any gap repaints every view.

## The log: five bugs that all looked like "there is nothing there"

Every one of these showed an empty log or a log that stopped, and none raised.

- **An envelope read as the answer.** The fleet Logs panel did
  `LOGS = await apiJson(...)`, and `apiJson` answers `{ok, status, data}`. Every
  field the panel read was `undefined`, so it said "Nothing collected yet" over a
  node holding thousands of lines. **A helper that wraps its answer is a helper
  every caller has to destructure** — `const {ok, data} = …`, then check both.
- **A cursor that was the last line *returned*.** With a filter that matched
  nothing, `since` answered `seq: 0`, and a reader following it asked for the
  whole ring again, every time. The number a reader asks from next is the last
  line the answer *looked at*.
- **Numbers that start again.** A process numbers its lines from one; a node
  restarts on every update. The operator's copy dropped every line numbered at or
  below the highest it had seen, so after the first restart of a managed machine
  nothing was ever kept again — and a follow asked "since 5000" of a ring at 3.
  **A sequence number is only a cursor together with the run it came from.**
- **One switch, three owners.** Stopping a trace stopped a log an operator had
  started; a trace running out left the log on for ever; and a follower got
  nothing because recording was off and following did not turn it on. Each owner
  holds the ring under its own name now, and releases only its own hold.
- **A bound that left out what it was bounding.** `used_bytes` counted packed
  blocks only: a fresh ring read "0 B of 8 MB", and the open block — up to 512
  uncompressed lines — sat outside the limit, so a 64 kB ring held a few hundred
  kB. Room for the open block is reserved now, and it is packed early when it
  grows.

And the one that was not a bug but a gap: the node's own log had a control plane
and **no page**. Advanced → Diagnostics is that page; it was verified in Chromium against
a node writing lines, not only in the suite.

## The console's pages: what a repaint quietly destroys

Four bugs of one family, all invisible until somebody is *using* the page while
it repaints. Each was measured with a `MutationObserver` over eight seconds
before and after.

- **`setHTML` was comparing a built string against a serialised one.** It exists
  to skip the write when nothing changed, and it did — for markup with no
  apostrophe in it. `esc()` writes `&#39;`; `innerHTML` hands back `'`. So every
  string carrying an apostrophe compared unequal to itself and `setHTML` became
  plain `innerHTML`: the chat list's empty state was replaced by an identical
  copy of itself about twice a second. It now parses the candidate into a
  detached element and compares the form the element would actually hold.
- **…and the detached element it parsed into was a `<div>`, which cannot hold a
  `<tr>`.** The fix above created a second bug the same size. What
  `setHTML` writes into the page is the *probe's* readback, and the HTML parser
  drops every `<tr>` and `<td>` assigned to a `<div>`, keeping only what was
  inside the cells. So every table on these pages was painted as a run of loose
  text: the releases list rendered `…13m agopublisher not pinned` — two cells,
  with the boundary that separated them gone. Eight row builders were affected
  (peers, refusals, releases, publishers, pseudo results, the empty and error
  states that span a row).

  The probe is a **`<template>`**: its contents are parsed in a mode that keeps
  table markup, which is what a template is for. Checked against Chromium — for
  `<li>`, `<option>`, `<div>` and `<img>` a div and a template agree exactly, and
  only `<tr>` separates them. Clear it with `innerHTML = ""`, never
  `textContent`: a template's parsed nodes live in its `.content` fragment,
  which `textContent` does not reach, so the last row would stay in the probe
  for ever.

  > A probe that parses markup has to be able to *contain* it. "Detached" is
  > not the same as "neutral".
- **A repaint on the cadence must leave alone what it did not change.** Painting
  a live container with `innerHTML` replaces its buttons between the press and
  the click, drops the text somebody selected, and closes an open `<select>` —
  the fleet page rebuilt its node picker every two seconds, so a dropdown opened
  to choose a node shut itself a moment later, for ever. Measured before:
  metrics 8/8 elements replaced per tick, addressing 6/6, the app tiles, the
  transport listener chips (each carries a button), the fleet pickers. After: 0,
  and the only thing that moves is the text of a number that moved.
- **Skipping an identical write leaves a control the operator just changed
  showing their change.** `checked` is a property, not an attribute, so a box
  somebody ticked serialises exactly as it did before: the repaint after a
  subscribe compared equal, wrote nothing, and left the tick on screen with
  nothing behind it. It read as "the toggle works" until the next load, and as
  "it forgot everything" after — which is what a card that could never learn it
  was watching anything looks like from the outside. **A repaint is not how you
  find out what the node stored.** The state has to come off the row *and* be
  able to change the markup; here the card was asking for its subscription under
  the wrong id, so the two paints were identical for a reason.
- **`mountShell`, `REFRESH.mount` and `ROUTER.start` must be idempotent.** The
  apps call them from the function that runs after signing in, and that runs
  again whenever a session is lost and taken up again. Every listener was then
  registered twice: the theme button toggled twice and looked dead, the palette
  moved two rows per arrow, a subtab routed twice. `PACKAGES.mount` is the same
  shape — `/package` remounts on every `hashchange` — and guards its element
  with `dataset.pkgWired`, as the node view does with `nvWired`. **Any wiring
  inside a function that can run twice needs a guard.**
- **An SVG rebuilt on the cadence loses the keyboard.** The topology graph
  called `replaceChildren()` every tick, so a node dot — `tabindex="0"`,
  `role="button"` — could be tabbed to and never pressed: measured, focus was
  gone within two ticks. It now rebuilds only when the drawing is a *different*
  drawing (which nodes, where, what they are called) and writes the numbers into
  the one already on screen.
- **A camera outlives the panel it belongs to.** The QR scanner kept the stream
  and its detection interval running after the operator left the section — a
  light on somebody's phone with nothing on screen to explain it. It is stopped
  on the route change and on a context switch, beside the trace polling that
  already was.

## A measurement that showed nothing, and a burst that measured itself

- **The speed test measured and the card said it failed.** The node card read
  the answer with `const {ok, error, data} = await this.op(...)` — the shape
  `CHANNEL.ask` returns — but `op` is `CHANNEL.call`, which hands back the data
  itself. `data` was `undefined`, `data.ok` threw, and the `catch` painted "the
  speed test failed" over a result the node had produced correctly. **`call`
  returns the answer or throws; `ask` returns `{ok, code, error, detail,
  data}`.** Destructure only what `ask` gave you. The result is also a block of
  its own now, kept per node id and redrawn with the card, rather than a status
  line the next message overwrote.
- **One lost probe held the test until its deadline.** Probes went out in
  batches of eight and the batch waited for each member with the deadline as
  its timeout, so a single dropped datagram stalled everything and the figure
  was the clock rather than the link. Now a sliding window, with a per-probe
  timeout (`_SPEED_PROBE_TIMEOUT`).
- **Sixteen in flight collapsed UDP** — see the next section. The speed test
  found it; the fix is in the transport, not in the test.

## A burst that collapsed the UDP transport

Sixteen 16 kB packets in flight (256 kB at once) took a loopback UDP link from
~100 MB/s to 4 MB/s with 80 % of a speed test lost; thirty-two took 83 seconds
to move 20 MB, and sixty-four never finished. TCP did not notice. Three faults
in `transports/udp.py`, one feeding the next:

- **Nothing paced the sender.** Everything queued went on the wire at once, and
  the kernel's default socket buffer is 208 kB (`net.core.rmem_default`) — a
  quarter-megabyte burst plus its echoes overflows it and the kernel drops
  datagrams silently.
- **The retransmit timer doubled once per frame lost.** `get_retransmit_frames`
  doubled the link-wide RTO for *every* expired frame, so a burst of sixteen
  losses took it from 50 ms to its two-second ceiling in one pass, and every
  frame after that waited two seconds before being resent. It halved only on an
  ACK, which a stalled link was not getting.
- **Past `_MAX_UNACKED`, a frame was sent and forgotten.** `build_frame` tracked
  a frame only if there was room in the book, and sent it either way. Lost, it
  was never resent, and the receiver's cursor waited for it for ever with every
  later frame piling up behind it. A reliable link that silently is not one.

And on the receiving side, one more of the same family: a full decode queue
**acknowledged** a frame and then dropped it, so a slow reader lost packets the
sender believed delivered.

The fix is TCP's, minus what a 32-bit SACK cannot carry: a measured timer
backed off once per timeout of the oldest frame, a congestion window halved
once per loss event, fast retransmit on three frames past a hole, a send loop
that waits for room rather than overrunning or forgetting, and a reader that
refuses before it acknowledges. Same wire format, so old and new nodes still
talk. After it, the same bursts run at 65–90 MB/s with no retransmit at all.
`tests/test_udp_transport.py::TestABurstDoesNotCollapseTheLink` holds each
fault, and every one of its tests fails on the old transport.

> A test that is lowered until it passes has measured the test. When a
> measurement shows a medium falling over, fix the medium — and say so.

## A timer that could only learn that the path was fast

During a speed test a live UDP link logged a smoothed round trip of 29 ms and a
retransmit timeout of 1.6 s — thirty-two times its base — with up to 28 % of
its probes taking over two seconds. Both figures were right, and the gap between
them was the bug. Three faults in `transports/udp.py`, one feeding the next:

- **A timeout resent the whole window.** Once the path's round trip grew past
  the timer (a queue filling under load), every frame in flight expired, every
  one was resent — and Karn's rule forbids timing a resent frame. Nothing could
  be measured, so the estimate kept the idle 29 ms, and the next frames
  expired in their turn. The estimator was censored: it saw only answers
  faster than its own timer.
- **Frames a timeout held back doubled the timer again.** What a timeout
  resends is bounded by the window; the rest waited a round and then, being the
  oldest by then, counted as a fresh timeout and backed the timer off once
  more. A loss of one burst walked the timer to its ceiling.
- **An emptied window reset the backoff** onto the base estimate that had
  just fired too early, with nothing measured in between — contrary to the
  code's own comment and to RFC 6298.

The fix is F-RTO (RFC 5682): a first timeout resends the oldest frame alone;
two ACKs in a row that move the cursor are the originals arriving late, and
the cut is undone while those frames — sent once — are timed. A duplicate ACK
is a real loss, and the held-back frames go at once without counting as a new
timeout. The backoff comes down only on a measurement. Same wire format.
`tests/test_udp_transport.py::TestATimeoutOnALatePathIsFoundOut` holds each
fault; all six of its tests fail on the old transport.

What was **not** done, on evidence: raising `_RTO_MIN` to TCP's 200 ms. It
would have silenced the frequent timeouts an idle link logs (a far end whose
event loop is busy for a moment), and a model of the path showed it cost
20–45 % of the throughput on a genuinely lossy one, for 2–3 % on a jittery
one. Those idle timeouts are cheap; the collapse was the censored estimator.

## A packet that was a dozen fragments

A speed test through a VPN carried 0.06–0.24 MB/s over UDP and reported up to
36 % of its probes unechoed, where TCP to the same node, on the same path, a
minute apart, carried 0.42 MB/s and lost nothing. The UDP layer sent one
datagram per mesh packet, so a 16 kB probe left as a dozen IP fragments, and
IP delivers a datagram only if every fragment arrives. The path measured it
directly: 16 kB pings lost 62 %, 1.1 kB pings lost 6 % — one fragment's loss,
compounded twelve times. TCP segments at the MSS and never meets it.

The fix splits a packet across frames of at most `_SEGMENT` bytes
(`transports.md`, UDP), each tracked and resent on its own, so a loss costs one
1.2 kB frame instead of a 16 kB one. It changes what a frame may contain, so it
is negotiated per link and an old node keeps whole packets.

The price is per datagram, in Python: loopback falls from ~176 MB/s to
~21 MB/s with 16 kB packets. A UDP link mostly exists to cross a NAT on the
internet, where that ceiling is far away, and the LAN has TCP, preferred by
default. A medium that is fast on loopback and loses a third of its frames on
the path it exists for has been measured on the wrong path.

While profiling it: `process_ack` still copied the whole window's key list on
every ACK, under a comment saying that copy had been removed. It walks the
prefix it clears, now.

## A timer that fired on every stall

An idle UDP link through a VPN logged 404 retransmit timeouts in 575 s, 239 of
them found spurious, with the timer at 55 ms beside probe round trips up to
288 ms. Two things kept it there:

- **The late frames were the ones it could not time.** With one frame in
  flight — an idle link carries one probe at a time — a frame slower than the
  timer is resent, Karn's rule forbids timing it, and F-RTO needs a second
  frame to decide anything. The estimate only ever saw answers faster than the
  timer. An ACK that arrives sooner after the resend than half the shortest
  round trip the link has made cannot be the resend's, so it is the original's:
  it is timed now, the timeout counts as spurious and the window cut is undone
  (Allman & Paxson, 1999).
- **A stall overruns any short timer.** That helped less than expected (a model
  of the path, with the real `_ReliableLink` on a simulated clock: 1.05 → 0.97
  timeouts a second), because in a wifi or VPN stall the resend waits in the
  same queue as the original and the ACK comes long after both. Nothing below
  the stall's length avoids that timeout.

So the floor is chosen by the traffic. The same model, five seeds of five
minutes each:

| floor | idle, stalling path: useless resends | lone lost frame recovered, p99 (2 % loss) | bulk at 3 % / 10 % loss |
|---|---|---|---|
| 50 ms | 11.1 % of frames | 78 ms | 2.42 / 1.47 MB/s |
| 200 ms | 2.8 % | 237 ms | 2.47 / 1.16 MB/s |

Realtime and bulk traffic keep 50 ms — a gap in a call, a fifth of the
throughput on a lossy path — and everything else waits 200 ms
(`transports.md`, Traffic profiles). The earlier rejection of a 200 ms floor
for everybody was right about the lossy path, and is why this is per traffic
and not a constant.

## A first backoff of a minute

An integration test waiting thirty seconds for the MLO second link failed once
in a full run on a loaded machine, and never again in sixty runs of its file.
Read rather than rerun: one failed second-link dial set a backoff of
`_MLO_DIAL_MIN` = 60 s before the next, so any lost first handshake made the
test fail, and in the field cost a lossy pair a minute of bundle, then two, then
four. The backoff now starts at 10 s and still doubles to fifteen minutes, so a
dead address still costs little. `test_a_first_dial_that_fails_is_tried_again`
fails on the old constant and passes on the new one; the original test also
waits a sweep plus that first backoff, and says what it was waiting on when it
gives up.

## Console layout: four rules that undid another

A pass over the console with a headless browser, at desktop and phone width,
found every misalignment came from one rule silently overriding another:

- **`.brand span` matched the mark.** The rule meant the subtitle ("Console");
  the logo tile is a `span` too, so its `display:grid` became `block` and the
  letters fell out of the tile, on every page. Now `.brand span span`.
- **A `td` set to `display:flex`** (the fold button beside the node name) is no
  longer a table cell: it kept its own height, its border ended short of the
  row's, and its text sat off its neighbours' line. The flex box is a `span`
  inside the cell now.
- **`text-align:left` on a button does nothing**: buttons here are flex boxes,
  so the node name in the top bar stayed centred and clipped at both ends on a
  phone ("Running s d1d24a…" — the tail of "Atlas"). It is a block now, which
  also lets the ellipsis appear.
- **`dialog.full` out-ranked the phone rule** for a bare `dialog`, so the
  full-screen map kept its desktop margin and a strip of page beside it.

And one that is not a cascade: the map's edge labels sat two thirds out, where
they ran into the names of the nodes at their ends; with few links they sit
halfway, on a wider ring.

## Routes that changed with every packet, and dials to nodes that had gone

Watching a live node, routed nodes kept "changing route" on the map, and the
activity feed gave up on the same three nodes through both relays every few
minutes. Three separate things:

- **The map drew the last ingress**, `_route_hints`: the relay the far end's
  last packet came by. Two relays and a far end spreading its replies over
  both is a map that flips every refresh, whatever this node sends through.
  It now draws the relay held (`_route_lead`).
- **The traffic really did change relay every packet**: two measured routed
  paths formed a bundle (MRLO) and were striped. A relay held for
  `route_hold_minutes` replaces that by default; zero brings striping back.
- **Lookups bought dials.** `_route_outbound` asked for a direct link (dial
  every address, then a punch) and opened measured paths for *any* routed
  packet — and a Kademlia lookup addresses FIND_NODE to every node near its
  target, including nodes that went away hours ago, because peers still name
  them in their answers. 22 of 24 punch attempts on the live node had failed.
  A lookup does not ask an id it already knows to be silent now, no dial goes
  towards one, and only a conversation (`_CONVERSATION_TYPES`) buys measured
  paths. The first version of the fix let only conversations dial at all, and
  `test_idle_chatter` failed every time: the dial a lookup buys is how two
  nodes that share only a relay become neighbours.

## A machine that slept, and links that did not know

A laptop resumed after 6 872 s asleep. The node's two UDP links looked a second
old — `time.monotonic()` stops during a suspend — so it kept sending down them
for 96 s, to nodes that had dropped them an hour and a half earlier, before
each link's own 75 s keepalive horizon ran out (measured from the wake). The
TCP link to the same node lasted its 60 s read timeout the same way; the rescue
loop dialled replacements in between and they queued behind the dead ones.

The machine *can* tell: `CLOCK_BOOTTIME` keeps counting through a suspend and
`CLOCK_MONOTONIC` does not, so their difference grows by exactly the time spent
asleep. `node._check_slept` reads it once per keepalive wake; past
`_SLEEP_ENDS_LINKS` (90 s, above every default horizon on the far end) every
link is ended as the loss it is, the reconnect book dials the nodes again, and
the network monitor re-checks our addressing at once. Both clocks are read by
name, so a test that pins `time.monotonic` does not look like a machine that
slept. Where there is no boot clock, nothing changes. Test:
`tests/test_reconnect.py::TestAMachineThatSlept`.

The network monitor already noticed the same wake ("clock-jump", wall clock
against monotonic) — and only re-checked the addresses. A detector that tells
one consumer is a detector the next consumer does not know exists.

## A page following another node, and the things that cannot carry a header

When `/chat` follows a node that granted `apps`, every call goes through `api()`,
which adds `X-NMesh-Node` — except the ones the browser makes on its own. An
`<img src="/api/chat/avatar…">`, an image in a message, a download link: none
can carry a header, so each asked the console serving the page, and a chat
showing another node's conversation showed **this** node's pictures beside it.
`MEDIA.attr(path, "src")` is the one way a page writes such an attribute: here
it *is* the attribute, there it is `data-media`, fetched through `api()` and
shown from memory (bounded, dropped on a context switch). One observer for the
document, so a view added later cannot be the one that forgot.

The same family, already met: a window opened with `noopener` starts with an
empty `sessionStorage`, which is why the context travels in the address — and
`/term` already used `?node=` for the shell's target, so the driven node rides
beside it as `ctx`, a claim `CONTEXT.confirm()` checks before believing.

## A grant read in more places than it is checked

`full` means every capability. The ledger had two gates (`allows`, `may_use`)
— and six other places that read `"x" in entry["caps"]` straight from the list,
deciding which nodes appear in the context selector, which may be asked for
links, which can mint an invitation. Teaching only the gates would have made a
node holding `full` drivable and invisible. `fleet_state.effective_caps` is the
one expansion, and every reader goes through it; the list itself keeps what a
human ticked.

> Before giving a name a new meaning, grep every place that reads the name,
> not only the function that is supposed to.

The browser was one of those places, and the sweep above stopped at Python.
The fleet snapshot and `fleet.relation` handed pages the ticked list, and every
page decided its buttons with `caps.includes("shell")`: a node holding `full`
showed its badge and offered nothing but Groups, Rights and Revoke — no shell,
no docker, no logs, missing from the shell and scan pickers and from `/term`.
The bridge now sends `allows` beside `caps`, filled by `effective_caps`, and a
page gates on `allows` only (`test_no_page_gates_an_action_on_the_ticked_list`);
`caps` stays what is shown and what the rights dialog edits.

## A SACK one bit off: the lost frame retired as delivered

Seen on a live node: a UDP link with its reorder buffer full (256 of 256), its
`reordered` count frozen, 803 probes unanswered — and alive by every measure the
transport had, because keepalives kept arriving. The mesh probes cut it after
81 s of nothing.

The receiver set SACK bit `i` for `ack + 2 + i`; the sender reads bit `i` as
`ack + 1 + i`. One frame lost and the next one arrived: the receiver said "I
hold `ack + 2`" in bit 0, the sender read "`ack + 1` arrived" and dropped the
missing frame from its book. Never resent, so the cursor waited on it for ever
and everything behind it piled into the reorder buffer until that was full.
Only a loss *followed by other frames* did it — an isolated loss on a quiet
link was resent by the timer before any successor — so it struck under load,
which is when it matters.

It lived since the first version of the transport because **each half was
tested alone**, against its own idea of the bitmap, and the two ideas were one
apart. `TestTheTwoHalvesAgreeOnTheSack` drives a real sender against a real
receiver, including over loopback with a frame dropped on the wire.

> A protocol tested one end at a time is two protocols. When a field is
> written in one function and read in another, one test must run both.

The fix is on the receiver, to the meaning senders always used: a fixed node is
right at once with every peer for what it receives, and an old peer stays wrong
only for what *it* receives, until it updates.

## Links that came and went under load, and a log that could not say why

A node working over the internet reported its links "hyper unstable, above all
when loaded, UDP worst, TCP too". Its log held six lines — `link dropped`, an
id, an address — and its trace showed two things: one link to a peer answering
**nothing** for a quarter of a minute (74 `PING` out, 0 `PONG` in) while that
peer's own probes still arrived, and then **ten seconds in which no `PING` left
for any peer at all**. Five faults lined up behind those two pictures.

### A FIN that refreshed the link it ended
`_process_frame` handed a FIN to `process_incoming`, which records an arrival
for every frame that is not data. A FIN therefore *renewed* the liveness it
announced the end of, and the side that missed the close kept the link. Then
the far end made it worse: our next frames came from an address whose transport
it had just closed, so `_dispatch_datagram` took them for a **new connection** —
a fresh transport adopted our cursor, acknowledged our frames, kept us alive
with its keepalives, and the node above it dropped every packet as
unauthenticated. Both ends held a link that carried nothing, for as long as our
probes took to give up (`_DEAD_LINK_SILENCE`, 80 s). Every close of a UDP link —
a rescue's loser, a redundant twin, a tarpit let go — could leave one.

A FIN now ends the link at once, believed only inside the peer's sequence
window (the same 32-bit guess a data frame costs a spoofer), sent twice, and a
server answers frames from a link it closed with a FIN instead of a welcome.
`tests/test_link_stability.py::TestAFinEndsTheLink` and
`…::TestAClosedLinkIsNotReopenedByItsOwnFrames`.

> A control frame is not "an arrival with nothing in it". Each flag means
> something, and a branch that lumps them together is a branch that does the
> opposite of one of them.

### Full is not gone
A UDP queue that stayed full for `_SEND_WAIT` raised `ConnectionError("udp send
queue full")` — the exception every caller reads as "the link died" — and
`_send_to_candidates` tore the link down for it. Under load, which is precisely
when a queue is full, a working link became a dropped link, a reconnect, a
~400 kB catch-up of every announce the node holds (`catchup.py` ended that one), and a
congested link again. The medium now raises `LinkBusy` (not a
`ConnectionError`), and routing tries the next candidate and keeps the link.

> Two failures that call for opposite handling cannot share an exception. The
> medium is the only one that knows which it was; make it say.

### One send that waits is a wait every link pays
The keepalive loop probes its links one after another and awaited each send
with no bound — and a TCP send had **no bound at all** (`drain()` waits for as
long as the peer does not read). One stuck link held every probe on every link:
the ten silent seconds in the trace are `_SEND_WAIT`. A probe now waits
`_KA_SEND_WAIT` (1 s) at most and expires as lost; a TCP send waits for room
*before* writing, bounded, and raises `LinkBusy`.

### A kernel buffer is a queue nobody sees
Linux keeps up to `tcp_wmem`'s ceiling (4 MB) of unsent data per socket. A
`PONG` queued behind that on a 1 MB/s uplink arrives four seconds late — after
the three-second deadline that counts it lost. A TCP link carrying a big
transfer therefore *looked* lossy, got benched by MLO, and got "rescued" by a
fresh idle link that won the comparison and closed the loaded one mid-transfer.
`unsent_limit` (`TCP_NOTSENT_LOWAT`, 128 kB) keeps the backlog in the node's own
buffer, where `send` sees it and pushes back. The kernel's own counters
(`TCP_INFO`: round trip, retransmissions, lost) are now in `stats()`, so a path
that really is lossy is told apart from one that is only full.

### An export that kept the newest two fifths
`Trace.export` said "everything held" and returned `events(limit=2000)` — the
page size of a screen. A 5 000-event trace exported the newest 2 000 and said
nothing about the rest, which is the opening of the incident. It now exports
everything to a page on this machine and, to a console driving the node from
elsewhere (a reply there is capped at `frame.MAX_REPLY`), the newest that fit,
with `omitted` saying how many did not.

### …and the log that would have said all of this
Every one of these was invisible from the node: it wrote two kinds of line.
Each decision about a link now writes one where it is taken, under a label
(``L17/udp``) the trace carries too — see `logging.md`, "What the core writes".

## A loop over blocks that assumes every block is the same

`paintTransportLive` walks every transport block and, at the end of each, sets
the UDP controls' labels whenever *any* scheme can punch. The tcp block has no
such controls, so `querySelector(...)` returned `null`, the assignment threw, and
the `forEach` ended there — every block after tcp kept whatever it showed last.
It now returns early unless *this* block carries the controls. **In a loop over
heterogeneous blocks, ask the block, not the snapshot.**

## The terminal in a browser

- **A count in an escape sequence is the program's.** `CSI 999999999 b` is a dozen
  bytes and asked for a billion characters; scroll, insert and tab counts looped
  the same way, and the tab froze for a minute. Bound the work by the screen, in
  the one function that moves rows, and let the page through while drawing.
- **Stripping a marker can make one.** Pasted text had `ESC[201~` removed, and
  `ESC[20` `ESC[201~` `1~` came out as `ESC[201~`. Take out every control character
  instead: without an escape no marker can exist.
- **One request per keystroke delivers them out of order.** Every key fired its
  own `POST /api/fleet/input`, and two of those in flight reach a threaded
  server in whichever order they finish: typing quickly produced `panle` instead
  of `panel`, and only when typing quickly — which is to say, only for a real
  user. The session driver now drains a buffer instead of firing per key, which
  keeps the order and coalesces a burst into one request. **Anything that turns
  a stream of user input into independent HTTP requests has this bug.**
- **A phone's keyboard needs a focused editable element, and reports nothing
  useful.** `display:none` cannot take focus, so the field that raises the
  keyboard sits *behind* the screen rather than being hidden; and an Android IME
  sends `keydown` as `229` with no usable `key`, so what was typed is read from
  `input`/`beforeinput` events. Backspace on an empty field fires no `input` at
  all — it exists only as `beforeinput` with `deleteContentBackward`, and
  without that branch a soft keyboard cannot erase anything.
- **A button press folds the keyboard away.** Any control the user taps while
  typing (the key row, a toolbar) must cancel the default on `pointerdown`, or
  it takes focus, the keyboard closes, and every second tap is spent bringing it
  back.
- **`visualViewport`, not `100dvh`.** Android shrinks the visual viewport when
  the keyboard opens; viewport units keep describing the screen behind it, so a
  layout built on them puts the key row under the keyboard.
- **`TERM` is the far end's, never the node's.** The shell inherited the node
  process's `TERM`; a node started from a Linux console passed on `linux`, and
  `top` set its cursor shape with `CSI ? 1 c`. The emulator read every `… c` as
  "who are you?", answered `CSI ? 1 ; 2 c` into `top`'s input, and `top` filled
  its status line with "Unknown command" until it was killed — while every
  keystroke the operator typed competed with the answers. Two fixes, and each
  would have hidden the other: the shell is started with `xterm-256color`
  whatever the node has, and the emulator answers only the questions themselves
  (`CSI c`, `CSI 0 c`, `CSI > c`), never a sequence that shares a final byte
  with one. **A prefix (`?`, `>`, `=`, `<`) or an intermediate makes it a
  different sequence**: `CSI > 4;2 m` is vim's keyboard negotiation, not "dim".
- **Replayed history must not be answered.** Re-attaching replays the recent
  output into a fresh screen, questions included; answering them types the
  answers into whatever runs *now*. The replay is written with `term.quiet`.
- **A held read outlives the session that asked.** The read is parked while the
  shell is quiet, so closing one shell and opening another left the first read in
  flight: its answer gave the new session the old one's `sid` and drew one
  machine's output under another's name, and the "already reading" flag kept the
  new session from reading at all until then. Keys queued behind a slow `POST`
  followed the same way, to the other machine. Every session now has a turn, and
  everything asynchronous compares its own before it touches the screen. **A flag
  that says "busy" without saying for whom has this bug.**
- **A dialog that closes gives back the focus without a caret.** Chromium
  refocuses the terminal's field, fires `keydown` in it, and delivers no `input`:
  every key pressed, none typed. The caret is set on `focus`.
- **A click is not an empty selection.** A press and release on one spot kept
  `{from, to}` equal and non-null, and the cursor is hidden while a selection
  exists — so focusing the pane with a click hid the cursor for good.
- **AltGr is Ctrl+Alt.** On Windows the composed character arrives with both
  flags set; a key handler that treats Ctrl as a control chord drops `|`, `#`,
  `{` on an AZERTY keyboard. Text goes through the `input` event of a focused
  field; only non-text keys are read off `keydown`.

## The internal API: a call that waits on the socket it came in on

- **A control call is never awaited inside the connector's read loop.** A call
  whose operation is modded waits for the mod's `RETURN` — which arrives on the
  same socket, and is read by the very loop that would be parked awaiting the
  call. Awaited in place, every modded call from the app that mods it was a 5 s
  stall ending in the native answer. `CONTROL` is answered from a task, its reply
  matched by the request's id, and the read loop moves on at once.
- **A task nobody holds can be collected mid-flight.** `asyncio.create_task`
  keeps only a weak reference; a fire-and-forget control call or `CALL` answer is
  added to a set and discarded when done, never left to the garbage collector.
- **A reply can be larger than a request.** A client accepted frames up to the
  request ceiling (70 kB) while a control reply may be 512 kB; the first large
  `node.state` would have ended the connection as a protocol violation. A client
  reads with `_MAX_REPLY_FRAME`; the node still reads requests with the smaller one.
- **A reply matched by order is matched to whoever asks next.** A client that
  timed out on one question left its answer in flight, and the next question of
  that kind was handed it; every one after was one behind. The client now lets a
  `WHOAMI` go past before it asks again (`ConnectorClient._catch_up`). Cancelling
  a question is giving up on it too — `wait_for` around a client call is enough.
- **The shared token is not an identity.** Grants keyed by an app id the client
  merely *declared* were grants to anyone holding the shared token. Only an app's
  own token (`token_for`) is answered anything above the normal set. The normal
  set was not harmless either: it is the drawer, the messages and the signature of
  whichever id was claimed, chat's included. A known app's id now takes its own
  token, and a test in which two clients merely *declare* different ids proves
  nothing about impersonation.

## A package seen on a node's page that could not be fetched

Reported from a console driving another node: the package is listed on the
publishing node's page, opening it fails, and the update check beside it is
refused "by an old message". Three faults, one feeding the next.

- **The descriptor was only asked of strangers.** Publishing keeps the signed
  descriptor in the publisher's own store and nowhere else until the directory
  sweep replicates it (`_DIR_REPUBLISH`, 15 min); the record pointing at it
  travels at once. `dht_get` asks the nodes closest to the key — never the node
  that had just signed "I hold this and I serve it". So the record resolved to
  nothing, and each attempt spent up to six sequential `_DHT_QUERY_TIMEOUT`s
  finding out. `_descriptor_for` asks the record's holders first.
- **Opening a package was a job.** The card mounted with `packages.describe`
  (background, 60 s ceiling) to fetch a descriptor it never drew. From a console
  at a distance every background operation is a job, and such a console may run
  **two** at once (`MAX_RUNNING_REMOTE`), each holding its slot until it ends —
  open page or not. One package opened, "Ask the network" pressed, and the
  update check was refused. The card now reads the record (`packages.entry`,
  inline); downloading and installing fetch what they need when pressed.
- **Every refusal said less than it knew.** The card said "Package not found"
  whatever had failed; the download said "no such package" about a package on
  screen, or "the node did not answer" once its 60 s ran out; the job refusal
  named nothing it was waiting on. Each now says what it is: no such record, or
  nobody holding it sent it; and which jobs hold the slots, for how long more.

Two smaller ones on the same page: switching the node being driven dropped the
offer from the last check but not its words, so "0.4.57 is available" and an
**Install** button that did nothing stood under the new node's name; and
"Installed X — restart the node to run it" stayed up when the node was already
running X.

> A page that starts work it does not need spends a budget somebody else on the
> page needs. Count what a click costs *from a distance*, not only here.

## Self-update: installing is not updating

- **A tree written and never started is an update that did not happen.**
  Replacing the files changes nothing in a process that already loaded its code,
  so the automatic installer has to end in a restart. It did not, and the symptom
  was "auto-update does not work": the release installed, the log said
  `installed`, and the node went on serving the old version until somebody
  restarted it by hand — which on an unattended machine is never.
- **Install-then-restart needs a record that outlives the exit.** The dangerous
  release is not a broken one; it is one that installs cleanly and never becomes
  the running version, because the pair then repeats for ever. `_release_tried`
  cannot see it — it lives in the process that exits. The attempt is written to
  `<data>/autoinstall.json` **before** leaving and read back on the way in
  (`core_release.AutoInstallJournal`), and a release that never takes is
  abandoned after `MAX_AUTO_ATTEMPTS`.
- **A fixed tick is a delay, not a schedule.** The pass ran every 300 s and
  nothing else woke it, so an update published on the mesh sat for up to five
  minutes before a node even looked at it. An announce from a publisher pinned
  `auto` now wakes the loop (after a short settle, so one peer catching us up
  costs one pass), and the first pass runs 20 s after start. The sweep stays as
  the net under a missed wake-up.
- **A test that shortens the sweep must shorten `_RELEASE_FIRST_TICK` and
  `_RELEASE_SETTLE` too**, or it waits 20 s for the first pass and fails on the
  timeout net rather than on what it was testing. The sweep itself is no longer
  a module constant: it comes from `update_check_minutes` through
  `MeshNode._release_sweep_delay`, so a test overrides that method.
- **The environment variable that says "something will restart me" has to be in
  *every* unit.** `install.sh` wrote `NMESH_SERVICE_MANAGED=1` into the systemd
  unit, the OpenRC script and the launchd plist — and not into the runit `run`
  script it writes for Termux. `runsv` would have restarted the node perfectly
  well; the node could not tell, so it applied the update and refused to leave.
  There was a test per unit and none for that one. Android is where this hurt
  most and where it was least likely to be noticed, because the answer looked
  like "phones are awkward".
- **"A process cannot restart itself" is not true.** It cannot *exit* and come
  back, which is a different sentence, and the code had generalised the wrong
  one into a refusal. `os.execv` replaces the process image in place — same pid,
  same terminal, fresh interpreter reading the tree that was just written — and
  every descriptor Python opens is close-on-exec (PEP 446), so the listening
  sockets are gone before the new image binds them. A supervisor is still
  preferred when there is one (the whole image goes, C library state included);
  re-exec is what makes an update land on a machine with no init a package can
  reach.
- **Publishing must not spend a Kademlia lookup.** Filing a release in the
  package directory needs its descriptor on the DHT, and `dht_put` is a lookup —
  which is exactly the cost `publish_release` was written to avoid, and a test
  pins it at zero. The descriptor is kept locally when it is signed, and the
  directory sweep replicates it: work that needs the network belongs on the loop
  that already runs on the network's timing, not on a button somebody pressed.
- **A scratch script that calls `install_package` installs into the tree you are
  working in.** The integration tests all monkeypatch `updater.apply_files` for
  exactly this reason; a reproduction script written in a hurry did not, and a
  three-file test package replaced the checkout — `src/node.py` became the string
  `# code`. Everything came back from `.nmesh-previous` (the updater's rollback
  copy, which even held the uncommitted edits), and that is the point: the
  installer is *working correctly* here. It is not a test helper. Anything that
  drives an install outside the suite stubs the swap first, or runs somewhere
  the swap is allowed to land.
- **A handler that raises does not answer 500 — it answers nothing.** An
  exception unwinds through `BaseHTTPRequestHandler.handle_one_request`, which
  sends no status and closes the socket. The page that asked sees a dropped
  connection, not an error, so whatever spinner it drew stays on screen. That is
  how "the package page loads for ever" was reported, and the word "loads" is
  the whole problem: it points at the page, and the fault was a `TypeError` in
  the console two layers away. `_answering` now wraps both `do_GET` and
  `do_POST` so every route ends in *something*, and `PACKAGES.ask` returns a
  failure instead of throwing so a fetch that dies draws an error card. A
  spinner with no timeout is a bug report that cannot be read.
- **A value that is not JSON is a crash, not a wrong field.** `package_descriptor`
  answers a page, and it had grown a second job: carrying the installer's entry,
  which is raw bytes. `json.dumps` refused it, and the route died mid-response
  (above). The two readers wanted two different things — text for a body, bytes
  for code in this process — so they are two methods now (`package_descriptor`
  and `package_release`) over one resolver. When one function serves a page and
  a subsystem, the page is the one that finds out, in the worst way.
- **An index by publisher is not a directory of packages.** Records were filed
  under a *publisher key*, which reads as fine because a node signing with its
  own identity publishes under its own node id. It stops being fine the moment
  the key is detached or shared: the key names no machine, so a node's page
  found nothing, and closing that took a whole second artefact — a two-halved
  pairing, a second plane gate, its own bounds and its own tests. The record was
  saying the wrong thing. What a node actually knows is *"I hold this release
  and I serve it"*, which it can sign itself; the key that signed the release
  co-signs a proof naming that node, and the pairing, the halves and the
  "believed only when both exist" rule all disappear. When a mechanism needs a
  second mechanism to answer an obvious question, suspect the first one's
  subject, not its plumbing.
- **A publication proof has to name who is claiming it.** The proof is a
  signature by the key that signed the release. Signed over the release alone it
  is a bearer token: copy it onto your own record and your machine claims to
  have published somebody else's code. It names the node **and** the release, so
  a lifted one verifies against a node id that is not the thief's and fails.
  There is a test for each half, and neither is hypothetical — the first version
  of this signed the same input as the node's own statement.
- **A publisher key is not a machine.** The package fetch ended at
  `NodeID(publisher_id(key))` — derive a node id from the signing key and dial
  it. It reads as obviously right, because a node id *is* `sha256(dsa_public)`
  and a node signing with its own identity does publish under its own id. It is
  still wrong twice: a detached or shared publisher key names no node at all, so
  the fetch spends a routed lookup on a machine that cannot answer; and when the
  id is real, it makes one machine the last resort for the whole network, which
  is the thing a swarm exists to stop. The bytes are content-addressed and the
  hash is signed, so **who serves them is not a question the code is allowed to
  ask**. Sources are holders that said so, then the peers we have.
- **A catalogue indexed by publisher is not a way to name a release.** Installs
  resolved a publisher id through `ReleaseCatalog`, which keeps one entry per
  key — its newest. So clicking a release installed whatever that key had signed
  since, and a release the catalogue had never been gossiped (found by name in
  the directory) was "no such release" while its signed descriptor sat in the
  caller's hand. An index answers "what does this key offer now?"; it must never
  be how "install this" is spelled.
- **One list, two permissions, and only one of them on screen.** The pinned
  keys are what may replace this node's program, and "pin the key that signed
  this" was about to be offered on an **app's** page — where the operator is
  thinking about a text editor, not about who gets to hand their machine a new
  operating program. Being in the list would have been one permission for two
  very different decisions, and the weaker-looking press would have granted the
  stronger one. The entry therefore carries what it is accepted *for* (`code`),
  set by the kind of record the pin was made from and never by a box on the
  page; `pinned()` and `may_install_code()` are two methods because they are two
  questions, and the release path only ever asks the second. **Before putting an
  existing permission behind a new button, say out loud what the button grants
  where it now sits.** If that sentence is not the one the old button made, the
  permission needs splitting first.
- **Two ids of one shape, and the button handed the wrong one.** A subscription
  is named by the **package** it watches; a directory record is named by the
  **node holding** one. Both are twenty bytes, both render as forty hex
  characters, and nothing about either says which it is. So the card asked "is
  this watched?" with a *record* id and was always told no — the box never
  stayed ticked, and the two settings beside it (install without asking, how
  many keys must agree) stayed disabled with no way to reach them — while the
  watching table's **Open** carried a *subscription* id to a page that reads
  records, which answered *"package not found"* about a package this node was
  holding. Nothing failed: each call got a truthful answer to a question about
  something else. **Where two ids of one shape meet, the difference lives in the
  names** — the parameter (`record_id_hex` / `ident_hex`), a function that
  accepts either saying so in its docstring, and the id a page acts on taken
  from the row that knows it (`row.package.id`), never from the row beside it.
- **A default that cannot be met is a feature nobody can use.** A subscription's
  quorum counted *endorsed* keys only, and endorsement is a second decision
  nothing prompts an operator to make. The default of one — documented and
  labelled "install what it finds" — therefore held every unattended install
  back for ever, and the row read `0 of 1` beside a card reading `2`. It counts
  the key the release in front of the operator is **pinned** under as well,
  which is the decision they were actually asked for, and it still only ever
  withholds: `may_auto_install` decides what may run. **Read a default out loud
  against the gate it has to pass** — "one" has to be reachable by somebody who
  did only what the interface asked of them.
- **An offset copied from a neighbouring handler is a message that answers
  nobody.** `_handle_key_accept` read the offer id as `payload[:16]`, which is
  what the *grant* header puts there — the acceptance header is
  `!BQ16sHHH`, so version and timestamp come first. Every acceptance looked like
  an answer to a question nobody had asked, and the handover silently never
  completed. Two headers that carry the same field at different offsets need two
  named readers (`key_share.accept_offer_id` / `grant_offer_id`) and no literal
  slice in the handler: the parser owns its layout, or the layout gets
  re-derived by hand at each call site and one of them is wrong.

- **A pass written, tested, and called by nothing but its tests.** The
  subscription sweep, the install a subscription allows and the record that
  says which version a node runs each had their own tests, and the release loop
  called none of them — so "install them without asking" on a watched package
  had never run outside the suite. A test that calls a method directly proves
  the method; only a test that runs the *loop* proves the feature
  (`test_the_loop_runs_every_pass`). Same family as "a publish path that only
  the test suite ever called", higher up this file.
- **One failure was "never again" for the life of the process.** The pass
  remembered every release it had *tried*, success or not, and skipped it from
  then on. On a mesh that flaps, the first download often fails — a holder
  unreachable for that minute, a link rebuilt under the transfer — and the
  update then waited for somebody to restart the node by hand. A failure is a
  back-off now (60 s doubling to an hour), and only a success or the persisted
  journal's verdict ends the retries.
- **"Installed cleanly" is not "starts".** The journal catches a tree that
  never becomes the running version; nothing caught one that becomes it and
  dies — a missing dependency, a module raising at import. The service manager
  restarts it for ever and the machine is gone. The swap now runs the new
  launcher with `--help` before any restart and backs out on failure, and puts
  the tree on trial so three starts that do not last two minutes put the old
  tree back (`src/boot_guard.py`). The guard runs from `start.sh` **before**
  dependencies are installed or imports verified — after them, a broken tree
  exits through `fail` and the guard is never reached.
- **Running is not having worked.** The journal dropped its entry as soon as a
  start found the new version running. If that version then crashed, the guard
  put the old one back, the journal had nothing about it, and the same release
  was installed again: a loop with a restart in the middle. The entry now goes
  when the trial ends, and a rollback writes one even when there was none.
- **The backup has to be the last version that *proved* itself.** Every swap
  emptied `.nmesh-previous` first, so two installations before one restart left a
  never-started tree as the only way back. A tree on trial is what gets thrown
  away now.
- **The thing that repairs must not be inside what is being moved.** The guard
  lives in `src/`, and a power cut between `src/` leaving and its replacement
  arriving left a machine with neither node nor guard. The swap is announced on
  disk before it starts, and a copy of the guard stays outside `src/`.
- **An exact answer is part of a download's bound.** A slice shorter than asked
  was accepted, and each one renewed the timeout: a source answering a byte at a
  time held the update for months. A slice is the size asked for or the source is
  dropped, and the whole download has an end.
- **A veto anybody can cast is a switch anybody can press.** Any key that signed
  other bytes under the same version number blocked the unattended install, and
  keys are free. Only a key this operator pinned can dispute one now.
- **A record *says* what a package holds.** An agreement counted over source
  digests taken from directory records is an agreement over claims. The digest is
  recomputed from the bytes that arrived, just before they are installed.
- **An orderly stop is not a stop on purpose.** A version that dies on an
  exception goes through the same `Shutdown` as `systemctl stop`, and that stop
  took its start off the trial's count: a release that raised at every start was
  started for ever and never undone. Only a signal or a restart says "clean"
  (`Shutdown.asked`). The tests had only ever killed the process.
- **A unit that says "something will restart you" has to mean it.** OpenRC's
  service used `command_background=true`: start-stop-daemon starts a process and
  forgets it. The unit exported `NMESH_SERVICE_MANAGED=1`, so the node exited
  after an update to be restarted — by nothing. Every unit written now has a
  supervisor behind that variable, and a test per unit says which.

- **An orderly stop is not a stop on purpose.** A version that dies on an
  exception goes through the same `Shutdown` as `systemctl stop`, and that stop
  took its start off the trial's count: a release that raised at every start was
  started for ever and never undone. Only a signal or a restart says "clean"
  (`Shutdown.asked`). The tests had only ever killed the process.

## Running out of descriptors

A node that had run for days failed to start a command with `Too many open
files: '/dev/null'`. Nothing was wrong with the command: the process had no
descriptor left, and from that moment every place that needs one fails on its
own — a command, an accepted link, a state file — with an error that names the
victim, not the cause. The HTTP servers were one source (`src/http_server.py`
bounds them now); these were the others.

- **`faults.note` wrote a traceback every time.** The alert and the log ring
  were keyed on *where*; stderr was not. A console section that raised was
  written whole on every `node.state`, about once a second per open tab — and
  a node short of descriptors fails in many places at once, so the journal fills
  at the moment the disk is least able to take it. It is now written whole once
  per place, quiet for `QUIET_SECONDS`, then says how many it swallowed; the
  sink (the log ring) still hears every one. The table is process-wide, so
  `tests/conftest.py` empties it for every test: a test asserting that a failure
  reached stderr would otherwise depend on which test ran before it.
- **A child killed and never waited for.** After a timeout `proc.kill()` was
  the end of it; asyncio closes the pipe transports only once it has seen the
  exit, so the pipes stayed open as long as the process lived. Use
  `fleet_ssh.kill_and_reap`.
- **A descriptor made, then something raised before the `try`.** `pty.openpty()`
  followed by a call outside the guard, and a discovery socket bound before
  `create_datagram_endpoint`: either leaks on exactly the failure that is most
  likely when descriptors are short, which makes the shortage worse.
- **The limit itself.** The soft limit a service manager hands out is a number
  chosen for a shell. `fd_limit.raise_soft_limit()` raises it to the hard limit
  (capped at 65 536) at start.

## Losing data without an error

All fixed; the mechanics are in [`state-on-disk.md`](state-on-disk.md).

- **"Cannot read" taken for "nothing there".** Out of descriptors for a moment,
  an app's drawer loaded as empty and the next `put` wrote that over the
  contacts. The same `except OSError: return {}` was in the app registry, the
  permission book, the sessions, the subscriptions and `nmesh.conf`. And
  `os.path.exists` answers `False` for a directory we may not enter, which made
  a **new identity**.
- **`os.write` may write less than it was given**, on a disk that is nearly
  full, without raising. The truncated file then replaced the good one.
- **A file bounded when read and not when written** is a file that works until
  the day it is all lost: sessions over 16 MiB, a permission book over 512 KiB,
  a drawer whose key names escape to more than its ceiling.
- **Deleting on a date deletes on a clock.** A board that starts years ahead
  pruned its own membership and saved. Setting the clock right was not enough
  even with the certificate kept: the chain cached meanwhile was our self-signed
  one, "good until never".
- **An exception swallowed around a write is a write that did not happen.** The
  writer thread walked tables the loop was changing.
- **A page that saves a whole file saves what it did not know had changed.**
  Send and write the difference, under a lock that covers the read.

## A document cut to fit is a document lost

Fleet kept its trust ledger as one JSON document and stored
`blob[:200 * 1024]`. A signed proof weighs 7 KiB, so the 28th managed node — or
eighteen requests from strangers nobody had accepted — made the cut fall inside a
row. Memory stayed right, so nothing showed until the next start read invalid
JSON, trusted nobody, and the following save erased the rest.

Two rules came out of it. **Refuse at the door**: a store with a ceiling says no
to the new row, where somebody is there to hear it, and never shortens what it
already accepted. **What a stranger can make you store is bounded apart** from
what you decided to keep. The chat's history had the same shape: one budget for
everybody, the oldest half dropped when it was spent, so five long messages from
a stranger erased everybody else's (`ChatBridge._trim_locked`).

## "Off the receive loop" was still on the event loop

Fleet's file operations were spawned as a task "because a mount that has gone away
can take a long time to answer". A task is not a thread: `os.listdir` on a dead NFS
mount held every link, the console and every app with it, and a plain *status* did
the same through `statvfs`. Anything that touches a disk path an operator chose, or
a mount, goes through `fleet_host.HostWorker`. Two traps in doing so:

- **A blocked thread cannot be cancelled**, so a timeout alone leaks one per
  request. What was given up on has to keep counting against the limit.
- **A file handed to a thread must be handed over.** The upload is taken out of
  `_uploads` while a slice is written; left there, a right taken back meanwhile
  closed the descriptor under the thread, whose number the next open file reuses.

## Miscellaneous

- **A per-link ceiling that closed what the tarpit had muted.** The receive loop
  (undecodable frames) and `_charge_abuse` (lies a handler caught) both closed
  the link at `_MAX_MALFORMED`, so an authenticated peer sending 33 bad frames
  saw "the peer closed the connection" within 0.1 s — the one signal the tarpit
  exists to withhold, sent whether or not the identity had already been muted.
  Past the ceiling an authenticated link is now handed to `_tarpit`; only an
  unauthenticated one is closed. `tests/integration/test_hostile_peer.py`
  watches the flooder's own side of the socket, which is the only place this
  shows: from the victim's side a close and a tarpit both stop the traffic.
  The close was also what bounded a medium that fails without awaiting: a muted
  link's loop keeps reading, and on such a medium it spun the event loop until
  the node stopped answering. It now waits `_MUTED_READ_PAUSE` after each bad
  frame (`tests/test_charter.py`).

- `console.stop()` blocked for 0.5 s: `ThreadingHTTPServer.serve_forever()` polls
  its shutdown flag every 0.5 s by default. We pass a tight `poll_interval`
  (`webconsole.py`, `chat_web.py`).
- Docker: liboqs is **compiled** (a separate base image `Dockerfile.base`,
  published only on dependency updates; the application image builds FROM it),
  by `scripts/build_liboqs.sh` into `OQS_INSTALL_PATH=/opt/liboqs`, **before**
  anything imports the wrapper: `import oqs` with no library fetches and builds
  one itself, unchecked. The packages come from `scripts/requirements.lock`
  under `--require-hashes`; regenerate it with
  `uv pip compile requirements.txt --universal --generate-hashes --python-version 3.10 --no-header -o scripts/requirements.lock`
  — then `docker/requirements-test.lock`, whose command is in
  `docker/requirements-test.in` — from the oldest Python `start.sh` accepts, so the markers cover every
  interpreter that may read it, the audit runner's included.
  The base build needs `make` → `build-essential`, not `gcc` alone (otherwise
  CMake: "CMAKE_MAKE_PROGRAM is not set").
- liboqs is built with **only ML-KEM-768 and ML-DSA-65** (`OQS_MINIMAL_BUILD`
  in `scripts/build_liboqs.sh`). The build used to turn on LMS, XMSS and the
  hazardous stateful signing because "the wrapper fails to load without the
  stateful symbols" — true of the *API* symbols (`OQS_SIG_STFL_*`), which
  0.16.0 compiles with no scheme behind them, not of the schemes. With them on,
  the library carried two advisories in code no node calls (BUGSVULNS 115). A
  new algorithm in `src/crypto.py` needs its name added there:
  `tests/test_liboqs_lock.py` derives the list from `KEM_ALG`/`DSA_ALG`, and
  the wrapper raises `MechanismNotEnabledError` for anything not built.
- A **required status check is matched by its name**, and a job run through a
  reusable workflow reports as `<caller job> / <called job>`. Moving `ci.yml`'s
  `test` job into a reusable workflow turned the check into `test / test`:
  every check went green and the PR stayed blocked, waiting for a `test` that
  no run would ever report. The suite is a composite action instead
  (`.github/actions/suite`), so the job keeps its name;
  `tests/test_workflows_pinned.py` holds it.
- CI never hands the Docker socket to a tool, and logs in to the registry only
  after the scan (BUGSVULNS 112): the socket is root on the runner, and the
  login it would find is the one that pushes `:latest`. A scanner reads a
  `docker save` file (`trivy image --input`) or the registry by digest.
- Docker: the application image is a **fresh `python:*-slim` stage** that copies
  `/opt/liboqs` and `site-packages` out of the base — the base's compiler,
  CMake, git and headers never reach a running node. Two consequences: both
  Dockerfiles must start from the **same Python** (the copy is by path,
  `/usr/local/lib/python3.X/site-packages`; another version builds and then
  cannot import), and nothing the base put in `/app` is there any more —
  `requirements.txt` included, which the provisioning payload needs. The
  runtime stage also uninstalls pip: a node never installs anything, and pip's
  vendored urllib3 and msgpack were the only fixable HIGHs Trivy found once
  the image moved to Python 3.14.
  `tests/test_docker_image_tree.py` holds both. CI scans the built image with
  Trivy and fails on a fixable HIGH or CRITICAL.
- Docker: the application image must copy **`start.sh` and `pyproject.toml`** as
  well as `src/` and `scripts/`. Without them the fleet app fails at runtime with
  "no NMesh tree at /app" — `build_payload` requires `src` **and** `start.sh` to
  push an installable tree. Nothing breaks at build time, hence
  `tests/test_docker_image_tree.py`.
- `systemctl` being present does **not** prove systemd is running: many container
  images ship it with no init behind, and every call dies on "Failed to connect
  to bus". The real test for a running systemd is the existence of
  `/run/systemd/system` — `install.sh` requires both. The directory is read from
  `$NMESH_SYSTEMD_RUN_DIR` when set, so the test that proves "no systemd" does not
  fail on a developer's machine that has one.
- `sudo mkdir -p` on a path **inside the user's home** gives the directory to
  root. `install.sh` used to create `~/.local/share/nmesh/data` root-owned for a
  user installation, and the node — running under that account — died on its very
  first write: *"PermissionError: … /data/node.key.tmp"*. `ensure_dir` therefore
  creates the directory **without escalating** where it can, escalates only as a
  last resort, and always restores the expected owner (which also repairs an
  earlier installation).
- A system account has no usable home, yet `start.sh` looks for liboqs under
  `$HOME/_oqs`. The node started as `nmesh` therefore could not find its crypto.
  `install.sh` pins `HOME` to the installation directory — at install time **and**
  in the unit — so the library that was built is exactly the one the service
  loads.
- A service does not inherit a session environment: systemd passes neither `HOME`
  nor `USER`. Under `set -u`, `start.sh`'s bare `$HOME` killed the script before
  anything started — *"HOME: unbound variable"* — and systemd restarted it in a
  loop. `node_home()` resolves a directory that is actually writable
  (environment → passwd entry → installation directory).
  **No script launched by a service may dereference a session environment
  variable without a fallback.**
- liboqs is compiled once per machine: the result is cached under
  `/var/cache/nmesh/liboqs-<wrapper version>` and reused by any later install (a
  different prefix, a second node). Reuse is decided **functionally** — the
  wrapper loads the candidate library and ML-KEM-768 / ML-DSA-65 answer — never
  on a filename or a version number, and the check is redone at the destination
  after the copy.
- `install.sh` writes `nmesh.conf` **before** locking permissions down, not
  after. The file is created 0600 by whoever runs the installer: written after
  the `chown -R` to the node's account it stayed `root:root` and the node could
  not read it at all. Symptom: a node coming back on **all** its defaults while
  the file says otherwise (the console on 127.0.0.1, no fleet app).
  `tests/test_install_script.py` locks the order down.
- A default injected by the launcher beats the configuration file, and therefore
  cancels it. `start.sh` used to prefix `--udp 9001 --stun` on every launch:
  `udp`, `no_udp` and `stun` were settable in `nmesh.conf` and silently had no
  effect. **A default is only allowed to exist in one place** — here
  `src/config.py`. A corollary: at startup the node announces which settings from
  the file the command line overrode.
- A pty on a shell's descriptors is **not** enough: it must be made the session's
  **controlling terminal** (the `TIOCSCTTY` ioctl). Without it `/dev/tty` will not
  open, `sudo` refuses to ask for a password and job control is off — a pty with a
  prompt in it, not a terminal. `start_new_session=True` has already done the
  `setsid()` by the time `preexec_fn` runs: the session exists, it simply owns no
  terminal.
- `sudo` and `su` refuse to ask for a password with no terminal. An `ssh` without
  `-tt` gives the remote shell no tty: "sudo: a terminal is required". And with
  `-tt`, the remote prompt comes back on ssh's **stdout** and the answer must go
  into its **stdin** — not onto the local pty, which serves only OpenSSH's own
  prompts. Hence, for the escalating phase: stdin, stdout and stderr all wired to
  the pty, **tty echo off** (or the typed password comes back out in the collected
  output, which goes into the operator's log), and no piped data — with a remote
  terminal, stdin *is* the terminal.
- A password prompt cannot be told apart by its wording: `sudo` writes "password
  for", `su` a bare "password:", OpenSSH both, and all of them in the machine's
  own language. What separates them is the **moment**. The first one, before the
  far command has said anything, is the login. An escalation is announced by the
  install script (`::elevate::ask`, then `::elevate::done` once root); between the
  two its password is typed, once. A second prompt is a wrong password: answering
  burns an attempt against the target's lockout, and *not* answering waits for
  ever, so the run is stopped.
- `ssh host sh -c "set -eu; …"` does not do that. `ssh` joins the words with
  spaces and the far login shell splits them again: `sh -c set` ran alone, which
  prints the machine's whole environment into the operator's log, and the rest ran
  in the login shell without `-eu`. Quote each word (`shlex.quote`), or deliver the
  script as a file.
- `su` asks **every** time it is called, where `sudo` remembers. Escalate once,
  around the whole job. And what util-linux's `su -c` starts is a new session with
  no controlling terminal: a `sudo` in there finds no `/dev/tty` and needs `-S`.
- In batch mode OpenSSH does not ask for a key's passphrase at all, so a protected
  key without a login password never worked. An agent of the run's own does it.
- `install.sh` never fails an installation because a service manager refused the
  service: under `set -euo pipefail`, a `systemctl` exiting with an error killed
  the whole script after the tree had been copied. It is a warning now, and the
  installation stays usable by hand.

## Eight addresses, all TCP

`advertised_uris()` expands each wildcard listener over every local address,
TCP's listener first; a live host with a VPN, Tailscale and a dozen Docker and
libvirt bridges advertised 32 URIs. Every bounded list cut it by position — a
PING to eight — so what actually left the node was TCP only: no peer ever heard a
UDP address of ours from us. The console showed all 32, so
the list looked right wherever anybody looked. Bounded lists now go through
`announced_uris()` (`ip_utils.announcement_order`), which gives each medium its
turn. → When a list is cut, check what the cut keeps, not only what the full
list holds.

## A slot whose release depends on the other side finishing

Chat freed an inbound file's slot when its last chunk arrived, and nowhere else.
A sender that lost its link eight times left eight slots taken until the node
restarted, and every later file from it — five bytes included — was dropped with
neither side told. Its neighbour: the receiver counts 2000 chunks per ten
seconds and the sender did not know, so a 100 MB file on a fast link lost the
chunks past the count and never completed.

> **Whatever a peer can open has to end without it:** a deadline that only
> *progress* moves (not any packet, or repeating one holds it for free), a byte
> budget, and a word to both ends. And a limit the receiver enforces is one the
> sender has to pace itself under. Chat's answer is in
> [`Docs/Apps/chat`](../Apps/chat), *A file that does not arrive*.

## Integration tests that shared a port

Two integration failures read as load for months and were not: `test_fleet` and
`test_idle_chatter` both listened on TCP 19341, and a third test listened on
`base + 1` after reserving only `base`. Under xdist the loser of the bind times out
waiting for a session, most runs, and never serially. `tests/test_integration_ports.py` read only the
`127.0.0.1:NNNN` form and the fleet port went to `_linked_pair` as a bare
number; it now claims a bare 19xxx call argument as well. `free_port(n)`
reserves the block a test actually uses. Two unit tests
(one was `test_ipv6_autonat`) still picked a port with
`random.randint(20000, 40000)`, inside the kernel's ephemeral range, and failed
about one run in twelve with "connection refused"; they use `free_port()` now,
and the same guard file refuses a random port pick anywhere under `tests/`.

## The launcher: what is not the mesh must not stop it

- **An `OSError` from the console's bind ended the process**, mesh included, and
  a service manager then restarted it into the same error for ever: a
  `console_port` somebody else held, saved from the console with "Saved", lost a
  remote node. `ConsoleKeeper` and `_open_or_retry` (`scripts/nmesh_node.py`) open
  what may fail, raise an alert and retry behind the node. → Anything added to
  `_run` that can fail for a reason outside the node goes through one of them.
- **`WebConsole.attach` and `bind` are two things.** The control plane, the
  restart and the apps' calls are attached to the node; the socket comes and goes.
  `bind` closes the old address only after the new one is open.
- **The node retries its own listeners** (`_note_listen_failure`): the launcher
  only prints what it answers. Two retry loops on one port fight each other.
- **Python's default SIGTERM runs no `finally`.** The ordered stop existed and
  `systemctl stop` never reached it. `Shutdown` installs handlers with
  `signal.signal`, not `loop.add_signal_handler`: the latter does not exist on
  Windows and is not heard while the loop is stuck, which is when a second signal
  matters. `asyncio.run` can also hang after `main` returns, joining the default
  executor, so a watchdog thread bounds the exit itself.
- **`asyncio.wait_for` waits for the cancellation it asks for.** A step that
  swallows `CancelledError` outlives its timeout; `Shutdown._step` uses
  `asyncio.wait` and walks away.
- **`NaN` passes every range check.** `until <= now` and `until > limit` are both
  false, so a session file holding `NaN` was a session for ever; JSON parses it.

## Joining and moving: what kept a laptop out

Found together while making joins and network changes work. Each one looked like
something else from outside.

**Identity and authority**

- **A valid chain is not the presenter's chain.** Certificates are public. Verify
  the chain, then that its first certificate names whoever is speaking
  (`verify_chain_of`).
- **A good signature is not a say.** Anybody can sign "I no longer vouch for X".
  Ask what the signer had given before taking anything back (`reaches`).
- **A node-wide refusal counter is a switch anybody can throw.** Count against
  whoever presents, never against the node.
- **Spend a single-use code when the join completes**, not when it is presented:
  every broken link in between burnt an invitation. And write the membership
  down before the other end can spend it.
- **No answer is neither yes nor no.** An old node refuses in silence. Say
  *unconfirmed* instead of choosing one.

**Addresses**

- **Somebody answered is not we answered.** The first hole punch named the *other*
  node's address; both ends used to keep it as their own.
- **Global is not outside.** Every IPv6 address of a home network is global, and
  a neighbour on the same prefix dialling one proves nothing about the internet.
- **Noise is not a move.** A container bridge appearing, or STUN answering from
  another port, must not drop what was proved. A **slow name server** must not
  look like a network change either.
- **Report a local change before probing.** The probes take seconds, on a network
  that may not have a way out yet; links were left for dead meanwhile.

**asyncio and sockets**

- **Assign after success.** An attribute set before `start()` that raises leaves
  a listener the node believes it has, and nothing retries.
- **A task cancelled before its first step never runs its `finally`.** Undo
  bookkeeping in `add_done_callback`.
- **asyncio closes a datagram socket on an address it cannot encode**, for every
  link sharing it. Check before `sendto`.
- **A connected UDP socket refuses its own name**: resolve before `connect`, and
  send with no address.
- **A datagram transport closes one turn later**, and a closed one has not given
  its port back. Wait a turn before binding again.
- **Closing is not optional work.** A FIN dropped because a bounded pool was full
  leaves the far end holding the link until its timeout.
- **The first frame sets the cursor.** A receiver that assumes the sequence
  starts at zero loses a link whose first datagram was lost.
- **An exchange that never finishes needs a deadline of its own.** The medium's
  timeout is reset by any byte, so the exchange counts its own ten seconds
  (`V2_EXCHANGE_SECONDS`).
- **Copy on the loop, write in the thread.** A table that changes while a thread
  walks it raises, the guard swallows it, and the write never happened. Clear the
  dirty flag when copying, set it again when the disk refuses.
- **One thread per write is no order.** `asyncio.to_thread` twice is two writes
  racing: hold a lock across the write, and never close a descriptor under one.

**At the edges**

- Control-plane `text` stops at 200 characters: an invitation is `pasted`, a type of its own.
- `Permissions-Policy: camera=()` turns the QR scanner off in silence.
- liboqs-python pads short inputs with zeros: check exact lengths first.

## Version 2: links, sessions and documents

- **A loop that sleeps while nothing is open cannot be what opens the first thing.**
  `_sealing_loop` rests when there is no sealed link and no session. Whatever must run
  on a node with nobody around it has to count as work (`_invites_busy`): the
  operator's `entry_points` were never dialled by the one node they are for.
- **A newcomer's link is the only copy of its last word.** Dropping it as a duplicate
  before `JOINED` left the invitation open. The collapse waits for it.
- **Take the counter when the medium takes the frame**, not when the packet is
  queued: a full queue drops frames, and on a stream a gap in the counter closes the
  link.
- **Which session to send on is not decided by who dialled.** Two ends that dial at
  once agree by sending on the one last heard on, and only then.
- **A limit measured between two dates of a document limits nothing if the first may
  be in the future**: `V2_AHEAD_MAX`.
- **"No confirmation is missing" is a claim about a list.** Read what the list leaves
  out before acting on it being empty: closing version 1 cut off machines nobody had
  named.
- **A success that does not last is a failure.** A link that came up cleared the
  back-off, so a peer that shook hands and hung up was dialled twice a second for
  ever. What the chase cost is kept until the link has lasted `_LINK_LASTED`.
- **A verdict that came too early.** Judging at RESP and acting at WELCOME left the
  other end to choose how long lay between, and a ban in that time was missed. Judge
  where the link goes up (`_judged_since`). The same for version 1: who answers is
  known only from the answer, so COMMIT and bans are asked again there.
- **A quota is charged after the proof, not before.** Ten forged datagrams spent the
  exchanges of the address they were forged from.
- **Work that must happen cannot go through a pool that drops** (`_spawn_bounded`).
  One pass of `_judge_again` dropped under load left its flag up, and no ban cut a
  link again until the restart.
- **"Nothing changed since" is not "it was written".** `_keep_network` read the dirty
  flag after its write: a session that opened meanwhile made it say the disk had
  refused, and a joiner forgot the network it had just entered.
- **A node does not dial one it has a link to**, so a second link from it means the
  first is dead, however young: sixty seconds of benefit of the doubt kept a laptop
  that had just changed network out for that minute.

## Neighbourhood maintenance

- **Two dialers, one address.** Five background loops kept five lists of nodes to
  dial, and two of them opened the same address two milliseconds apart and waited
  out the same timeout twice (seen live on 0.4.66). `_dial_uri` coalesces on
  `(node, address)`; since then the loops are one, with one owner per node
  (`mesh/links.py`). **A new reason to dial in the background is a `Reason` in
  that book, never another loop.**
- The distant-bucket scan uses `routing.get_closest(target, k)` sorted by XOR: if
  the current bucket is saturated, the oldest candidate rises and is tried first
  — which may target a node that is already connected. `_connect_routing`
  therefore de-duplicates existing sessions before dialling.
- Failing identities accumulate an independent back-off; without a bound
  (`_NEIGHBOR_RETRY_TRACKED`), an enormous routing table could grow that tracking
  endlessly.
- **Above `_NEIGHBOR_FLOOR = 3` live links, a maintenance cycle does nothing**
  (no `kad_lookup`, no dial) — that is intended (see `routing.md`). A test
  expecting a dial must therefore either stay below the floor or call
  `_maintain_neighbors(force=True)`; otherwise it observes a perfectly normal
  silence and wrongly concludes a regression.
- **Promotion** (a node seen in transit, nearer than our worst slot) dials *even
  in the quiet regime*: it is a second path, on top of the bucket scan, which can
  create a shortcut in a chain-topology test. The same guard applies:
  `_stop_neighbor_maintenance()` after the join.
- Observing a candidate **never wakes** the maintenance loop. This is
  deliberate: the `src_id` of a routed packet is not authenticated, and waking on
  receipt would let anyone pick an id near ours to set our dial cadence
  (amplification). The candidate is handled on the next cycle, at most 30 s later.
- The multi-peer dial shares a common deadline: we avoid "waiting for the
  slowest" when the target is simply unreachable. A collective failure is
  distinguished from a partial one (some peers answer, others do not) so that the
  Kademlia fallback does not "double-dial" candidates that are already valid.
- **A lookup for an id we already know as a peer of the network does not put it
  in the table.** Observed in CI (~1 run in 8, long before it was understood):
  `_kademlia_lookup(z)` returns `False` in 50 ms in a relay star, while the relay
  knows `z` perfectly well. Two stacked causes, fixed together:
  1. the shortlist contained `z` (distance 0) → the `FIND_NODE` went **to `z`
     itself**, which answered with its neighbours and **never included itself**;
     the shortlist stopped progressing, the lookup stopped at the first round and
     `routing.contains(z)` stayed false. The responder now includes itself in its
     reply (`_handle_find_node`, see `routing.md`);
  2. `_kademlia_lookup` returned the verdict of a lookup **already in flight**
     for the same target (`_pending_lookups`) — started from a different
     shortlist, at a different moment. It now restarts its own with the remaining
     budget.
  The debugging moral: a lookup that fails in a few tens of milliseconds asked
  the network nothing. Look at `_pending_lookups` **before** suspecting the
  transport.
- **A chain-topology test (A-B-C-D-E, no shortcut) must disable neighbourhood
  maintenance**, not only `_punch_enabled`. As soon as the nodes each have a
  listenable TCP address, `_maintain_neighbors` connects them directly the moment
  they learn about each other through routing (that is the point: resilience
  through XOR-near links). It breaks the "no shortcut" assumption of a test
  checking pure multi-hop. `await nd._stop_neighbor_maintenance()` after the
  join. Relay topologies (NATted peers with no listener, e.g.
  `test_routed_ping.py`, `test_nat_relay_e2e.py`) do not have this problem:
  with no dialable address, maintenance cannot create a shortcut.
- **"Forget node" (web console, `console_forget_node`) is not a ban.** It removes
  the entry from `RoutingTable`, cuts any live session, and the node is not
  dialled in the background any more (`_never_dialled`) — until a link with it
  comes up. It is not refused: it may come to us, and the PONG merge
  (every authenticated sender is reinserted into the table — see above) and the
  answers of others put it back in the table. What keeps a node out for good is a
  ban from the network.
- **Maintenance is not reconnection, and used to be mistaken for it.** Above the
  floor a cycle does nothing, and the node a person was actually talking to is
  rarely one of the three XOR-nearest — so when its link died, *nothing dialled
  it back*. The address-retry loop only runs on media that declared a
  `retry_interval` (`0`, off, by default) and on-demand routing only wakes when
  an app sends again, so a conversation stayed dead until somebody typed into
  it. The fix is a reason of its own (`LOST`, see
  [`routing.md`](routing.md)): an established link lost involuntarily is chased
  from `0.5 s`, doubling, for two minutes — and then **patiently**, at
  `_RECONNECT_PATIENT_MAX = 300 s`, for as long as we want that node, because
  the two-minute version handed the work to a loop no stock node runs (see
  "A recovery phase that ends hands the work on — to nobody" above). When you
  are looking at "it takes ages to come back", look there and not at
  `_maintain_neighbors`. When you are looking at "it came back and it is
  terrible", look at `RESCUE` instead: a link that is *up* and losing a
  fifth of its probes is neither dead nor lost.
- **A link *we* cut must never enter that book.** `_reap_peer` is the teardown
  path for a dead socket **and** for a tarpitted peer whose hold expired
  (`_reap_expired_tarpits`) — so `_note_node_lost` checks `peer.tarpit_until`
  and `_malformed > _MAX_MALFORMED` before enrolling anything. Dialling back a
  peer we just cut undoes the cut and tells it what we noticed, which is
  precisely what the tarpit exists to withhold. **Revocation is the same trap
  one layer up**: `_enforce_revocation` tears down every link to the node it
  names through that same reaper, so a node whose membership was just taken
  back would have gone straight into the book. It is refused there
  (`_never_dialled`) *and* dropped from the book before the teardown starts —
  either alone leaves a hole, because the reaper runs detached and lands after
  the enforcement returns.
- **Judge a node lost only once every dead link is out of `_peers`.**
  `_reap_silent_links` can cut two links to one node in the same sweep; while
  both were still listed, each one's "is this node still reached?" test saw the
  other and answered yes, so the node was never enrolled. The sweep now removes
  them all first and judges afterwards. The same shape is why the other two
  call sites pass `exclude=peer`.

## Fleet: a bounded task table is not a queue

- **A reply that shares its slots with the work is the reply that goes.** Every
  frame fleet sent was a task among sixty-four and `_spawn` closed the
  sixty-fifth in silence: a talkative update on a slow link lost its own result
  and showed "in progress" for ever. What is owed to a peer waits in an ordered
  queue of its own (`fleet_outbox`), and the bound sits where the work *begins*.
- **Count after the refusal, and release from outside.** Slots were counted
  before the spawn that dropped the work, and given back in a `finally` inside
  it: a coroutine closed or cancelled before its first line never runs one.
  After eight, a node answered "too many file operations" until it restarted.
  The release is a done callback of the task (`_spawn(…, release)`).
- **`if caps` is not `if caps is not None`.** An empty rights list was read as
  "no choice made" and granted everything asked for — `full` when installing a
  machine. The test helper made the same conversion, so no test could say it.

## Docker: who owns a stack, and what an update must keep

The fleet app's Docker panel (`src/apps/fleet_stacks.py`, `fleet_portainer.py`;
the whole mechanism is in `Docs/Apps/fleet`, "Docker"). Each trap below was in
the code, and each looked right from reading it.

- **Portainer labels nothing of its own.** The first version recognised a
  Portainer stack by an `io.portainer.stack.name` label; Portainer CE 2.45
  writes no such label (nor any `io.portainer.*` one) on a stack's containers,
  so every Portainer stack was listed as a plain compose project and updated
  with `compose` on paths under `/data/compose/<id>` — which exist inside
  Portainer's container, not on the host. What gives a Portainer stack away is
  that directory, and the number in it is Portainer's stack id (BUGSVULNS 117).
  Before naming a label as evidence, look at a real container
  (`docker inspect … --format '{{json .Config.Labels}}'`).
- **A Portainer redeploy *replaces* the stack's environment.** `PUT
  /api/stacks/<id>` with `"Env": []` erases every variable the stack had, and
  Portainer recreates the containers without them — reproduced live:
  `GREETING=hello` came back `GREETING=`. The environment is read from
  `GET /api/stacks/<id>` and handed back unchanged. Same shape for a git stack:
  `RepositoryAuthentication: false` tells Portainer to drop the credentials it
  stored; asking for them with an empty password makes it use its own.
- **Portainer deploys asynchronously.** A create or redeploy answers at once
  with `Status: 3` (deploying) on recent versions, and refuses a second
  redeploy while one runs (`Invalid request payload`). An answer is not a
  finished deployment: `Portainer._settled` asks `GET /api/stacks/<id>` every
  `SETTLE_POLL` until the status leaves 3, and reads a failure from the last
  `DeploymentStatus` entry carrying a `Message`. Reported done at the answer,
  the page redrew in the middle of the recreation, showing compose's temporary
  `<id>_<name>` containers beside the real ones.
- **A copy of Portainer's directory is not Portainer's stack.** The directory
  can be read out of the Portainer container through the Engine's archive route,
  and `compose` run on the copy. It does not reproduce what runs: a relative
  bind (`./data`) was resolved by Portainer against `/data/compose/<id>` — a
  path it then handed the daemon as a *host* path — and an `env_file:
  stack.env` against the same directory. With `--project-directory
  /data/compose/<id>` compose cannot find the env file; without it, the bind
  moves and the service's compose hash changes (measured: `web` changed, the
  service without a relative path did not). Without a connected Portainer, a
  Portainer stack is updated through the Engine, container by container.
- **Recreating a container: what the image gave is not what the container was
  given.** A container's `Config` carries its image's environment, command,
  labels, ports and volumes merged in. Copied whole, the replacement runs the
  new image with the old one's defaults (an `APP_VERSION=1` on version 2). Each
  is compared with the old image's own `Config` and dropped when equal.
  `Cmd` is dropped only together with `Entrypoint`: `--entrypoint` clears the
  image's command, so a command next to a custom entrypoint was given.
- **…and the anonymous volumes are the container's data.** An image `VOLUME`
  with no named volume behind it gets an anonymous one, named by a 64-hex id and
  listed only under `Mounts`; compose declares its own in `HostConfig.Mounts`
  with *no* `Source`. Recreated as written, both give the replacement a fresh,
  empty volume. The name is carried over: as a bind for the first, as the
  missing `Source` for the second. And the old container is removed without
  `v=1`.
- **The old container is put aside, not removed, until the new one stays up.**
  Stop, rename aside, create, start, wait `SETTLE`; on any failure the new one
  is deleted and the old one renamed back and restarted. Removing first turns a
  bad image into an outage.
- **…and cancelling is a failure too.** Only `DockerError` triggered the way
  back; the app stopping raises `CancelledError`, which left the old container
  stopped under `…-nmesh-old-…` and nothing under its name. The way back now runs
  on anything, shielded, and at the next start for a node that was killed. Read
  what holds the name from the daemon first: a create that was cancelled may
  still have happened.
- **A node in a container can be asked to update itself.** `/etc/hostname`,
  `/etc/hosts` and `/etc/resolv.conf` in `/proc/self/mountinfo` name the container
  a process is in — only those three: on a Docker *host*, other mounts carry other
  containers' ids, and with `network_mode: host` the hostname is the machine's.
  Ask in the call that does the harm (`fleet_docker.act`), not in each caller:
  stacks were checked and the Stop button of a single container was not, nor was a
  stop asked of Portainer.
- **`docker` on the PATH is not compose.** The CLI is very often installed
  without the compose plugin; `compose_available()` answered from
  `shutil.which("docker")` and offered updates that then failed. Compose is
  asked (`docker compose version`, then `docker-compose`).
- **A pinned API version ages.** The client spoke `/v1.41/` only. An engine
  raises its minimum over the years (29.x accepts 1.40; later ones will not), so
  the version is raised once, from the daemon's own refusal ("Minimum supported
  API version is …"), rather than asked before every call.
- **The page's router handler was replaced by its own start.** `enter()` called
  `ROUTER.start(() => {})`, and `start` keeps the handler it is given — so the
  `ROUTER.onChange` set beside the panels, which loads the Docker panel when it
  is opened and refreshes the Logs one, never ran (BUGSVULNS 119). Call
  `ROUTER.start()` with no argument where the handler is set elsewhere.
- **A `bool` is an `int`.** `chat_web.voice_length(name, True)` measured a
  one-byte file because `isinstance(True, int)`; the size a peer declares is
  checked with `type(size) is int`.
- **A built-in app with no book at start.** `ContactsApp.start()` creates the
  default book (`ensure_default`); a page reading the state before the first
  write otherwise found nothing to save a contact into.
- **A coroutine handed to a loop that is not there.** `ChatBridge._run` closes
  the coroutine when the loop is `None`; left unawaited it warned at exit and
  hid the real refusal.
- **A socket timeout is not a deadline.** It starts again at every byte, so a
  byte every twenty seconds held a console connection for ever.
  `src/http_server.py` keeps a deadline beside it, and every handler gets it
  from the server rather than by remembering to.
- **Answering and closing resets the connection.** Closed with unread bytes in
  its buffer, a socket sends a reset, and the client, still writing, never sees
  the 413 it was sent. Read what is left first, for a bounded time
  (`discard_body`).
- **`SSLSocket.shutdown` from another thread** takes the TLS state away from the
  one that is reading. To cut a connection somebody else is serving, call
  `socket.socket.shutdown(connection, SHUT_RDWR)`.
- **`str(TimeoutError())` is empty**, and `type(exc).__name__` is not a sentence.
  What a person reads about a failure comes from `src/control/causes.py`.
- **Comparing a save with the file does not say what waits for a restart.** It
  answers for that save alone: reload the page and it is forgotten. The question
  is about this process, so `src/control/in_force.py` keeps what it runs with.

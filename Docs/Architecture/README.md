# NMesh — Architecture (how it actually works)

> **Read this BEFORE any change or debugging session.** These documents
> describe how the code really behaves (not an ideal target). If you change a
> behaviour described here, **update the document in the same commit**.
> Documentation that lies is worse than none.

The usage guides (how to plug an app in, how to write a transport…) stay in the
other folders of `Docs/`. Here we describe the **internal mechanics**. Four
guides sit next to security and deserve to be read alongside `security.md`:
[`Docs/AppAuth/guide`](../AppAuth/guide) (the mesh identity as authentication
for apps), [`Docs/Apps/fleet-internals`](../Apps/fleet-internals) (the app that uses it to
authorise remote execution), [`Docs/Updates/guide`](../Updates/guide) (the mesh
identity signing the node's **own code**), and
[`Docs/Pseudos/guide`](../Pseudos/guide) (the same identity signing the
**name** a node is shown under — a label that decides nothing, and is therefore
safe to accept from strangers). The public map is [`Docs/README.md`](../README.md).

## Map of the code (`src/`)

| File | Role |
|---|---|
| `node.py` | The node itself (`MeshNode`): receive loop, dispatch, handshake, routing (learned return path, route acquisition outside the receive loop), DHT, E2E, keepalive (a **due time per link**, not one interval for all), reachability, **maintaining a target neighbourhood and multi-hop recovery**, **spreading one node's traffic over two links**. Its parts that are *not* the node are pulled out into the modules below, and re-exported here so `src.node` stays the one door onto the core for everything that already imports it. |
| `mesh/messages.py` | The message vocabulary: one number per kind of packet, and the name each carries in a trace, built from this module's own constants so a type added below can never be missing above. Its own module because it is the one thing a transport, an app and a console all need to name a message, and none of them should have to import the node to do it. |
| `mesh/constants.py` | Every bound the core holds itself to: queue depths, rate-limit windows, timeouts, retry ceilings, keepalive cadences, and the direct/routable split of the type table. `AGENTS.md` is blunt that *every queue, cache, buffer and counter has a hard limit* — this is where each one is written down, beside what it protects. |
| `mesh/codecs.py` | The wire: handshake, certificate chain, addresses, `FOUND_NODE` entries (with the certificate pool that keeps a post-quantum chain from filling the packet), ping trailers, E2E handshakes, and the version-1 certificates. Every decoder here parses bytes that arrived from the network, so each bounds what it will read before it reads it — this is the module `tests/test_fuzz.py` exists for. |
| `mesh/peers.py` | A link, not a node: `_Peer` (a node may hold several links at once, which is why every counter it keeps is named for the link, and which decides the hash its `msg_id` is sent under, and the label — `L17/udp` — the log and the trace both call it by, and why its receive loop ended). |
| `mesh/sending.py` | The way out of one link: whose turn it is, what waits without a caller, and what goes first. Pure. |
| `mesh/catchup.py` | What a new link is told: each end says what it holds (HAVE) and is sent the rest. |
| `mesh/links.py`, `mesh/keeping.py` | **Getting links and keeping them.** The first is the book of the nodes a link is wanted with, and why: lost, near, on a failing link, one short of a bundle, or on a medium that asks for a retry. One owner per node, one backoff per reason, one dial at a time; pure. The second is the mixin that names what it sees, runs the one loop, and does the dialling. |
| `packet.py` | Packet format, `msg_id`, GCM AAD, (de)encrypting a packet. Building one is on the send path of everything the node emits, so it constructs the packet once rather than twice and draws its nonce in blocks — a slice of a CSPRNG draw, never a cheaper source. The `msg_id` is **per link**: SHA-256 for a peer that has not said otherwise, BLAKE2b for one that announced `msgid_b2b`, rewritten per hop like the TTL; either is accepted on receipt, and the replay window keys on the node's own BLAKE2b id (`replay_key`), never on the header. |
| `activity.py` | Who is doing what: every background loop declares a name, what it does and **what wakes it**, and counts its own passes. Nothing on the packet path. |
| `seen.py` | The replay window: a bounded, **exact** set of 64-bit ids (`Packet.replay_key`) in a flat table, generational eviction, seeded buckets. Sixteen bytes an id where boxing them cost a hundred. |
| `node_id.py` | `NodeID` = sha256(DSA public key)[:20]; Kademlia XOR distance. |
| `crypto.py` | `CryptoIdentity` (ML-DSA sign, ML-KEM), `SessionKey` (AES-256-GCM + HKDF). |
| `cert.py` / `cert_store.py` | Version-1 certificates: chains, verification, roots, expiry, revocation. Used with nodes not upgraded, for as long as the network accepts them. |
| `revocation.py` | A signed "I no longer vouch for this node", from its issuer and nobody else. Version 1; a version-2 network bans. |
| `reputation.py` | What this node thinks of the nodes it talks to: a bounded, decaying score fed by the core and by the apps, plus `RateGate`. |
| `app_guard.py` | An app's per-kind allowances per sender, and the one place a breach is reported to the node. |
| `features.py` | What two nodes agree they can say to each other: a set of names, not a version number. Silence means yes for every name older than the negotiation, and no for the ones added since (`SINCE_NEGOTIATION`) — the same sentence, "exactly what it received before", read in both directions. |
| `behaviour.py` | Named rules over counters the links already keep, swept on the keepalive timer. Compares a peer to its transport class, never to a constant; a rule that fires on everyone disarms itself. |
| `power.py` | **Energy and performance**: ten named steps, each a set of values for settings that already apply live (keepalive bounds, `mlo_always`, the update sweep). No mechanism of its own — the node does exactly what it would had an operator typed the values — and nothing stored: which step a node is on is read off its values, and a hand-tuned node is *custom*. Applied by `config.profile`. |
| `routed.py` | **Routed paths**: reaching a node *through* another node, as something measured rather than assumed — a first hop is probed end to end, a run of silence gives up on it, and giving up is remembered so the next pass does not re-open it. What `mlo.py` bundles over links, this makes available over paths (MRLO), and over a mix of the two (HMLO): losing a direct link then costs a turn of the send order rather than a reconnect. Over identities and measurements only, so none of it needs a mesh to be tested. |
| `mesh/traffic.py` | **Traffic profiles**: what an app says its traffic to one node needs — `realtime` or `bulk` — for a while. Bounded per app and in all, never evicting; the node turns it into link settings (`set_profile`) and stops striping realtime traffic. No links, no sockets. |
| `mlo.py` | **Multi-link operation**: two links to one node carrying its traffic together, and the keepalive **accord** that makes measuring them possible. Which links are close enough to bundle, what that costs in reordering, and which one is losing enough to be benched — over opaque keys, so none of it needs a mesh to be tested. |
| `publisher_key.py` | A release-signing key kept encrypted at rest under a passphrase, unlocked only to sign. Used by `scripts/nmesh_release.py`; no node reads one. |
| `accusation.py` | A signed "I saw this node misbehave". Carries no authority on purpose — the receiver weighs it. |
| `equivocation.py` | The one report that is **not** an opinion: two records signed by the same key that cannot both have been meant. Forging one needs the key it accuses, so the messenger's honesty is not in it. |
| `proto2/` (`wire`, `documents`, `registry`, `exchange`, `sealed`, `sessions`, `cpace`, `codes`, `invitations`) | **Version 2 of the protocol**, without a socket or a clock: the signed documents and who is a member, the key exchange, sealed frames, end-to-end sessions that repair themselves, and the two forms of an invitation. See [`links-and-sessions.md`](links-and-sessions.md) and [`network.md`](network.md). |
| `mesh/sealing.py`, `mesh/sessions.py`, `mesh/network.py`, `mesh/invites.py` | The same on a real node, four mixins of `MeshNode`: sealed links and the once-a-second pass; sessions, and falling back to version 1; spreading documents, designating, banning, creating a network; inviting, hosting and joining. |
| `mesh/traversal.py`, `proto2/meeting.py` | A direct link between two nodes nobody can dial. The second is pure: what they tell each other inside a session, which addresses are worth trying, the small authenticated datagrams, every bound. The first has the socket and the clock: where we are seen from, the meeting, opening the link. |
| `network_store.py` | What a node remembers of its network, in one encrypted file (`node.network`). |
| `stop_relay.py` | A destination's signed "stop relaying that node to me": what lets a node that no longer serves another move the drop to where the traffic enters, hop by hop back along the path. Speaks only for the signer's own inbox, expires, `parse` never raises. See [`security.md`](security.md#refusing-a-node-all-the-way-back-stop_relaypy). |
| `lineage.py` | Read from what earlier versions recorded: which issuers a member's chain ran through before a root signed it directly, so that revoking one of them still reaches it. Nothing adds to it any more. See [`security.md`](security.md#lineages-recorded-by-earlier-versions-lineagepy). |
| `routing.py` | Kademlia routing table (k-buckets keyed by id so a refresh is a `move_to_end` rather than a scan under dataclass equality, `last_seen`, and a `touch` that refreshes recency without the merge `add` does — most probes now carry no addresses at all), plus the two things it needed to stop chasing ghosts: addresses that answered as somebody else are **remembered**, not merely dropped, and an id that has never once answered a lookup stops being asked after, dialled, or named to others. |
| `dht.py` | Content-addressed DHT store (`key = sha256(value)[:20]`), and what it shares with the two directories because strangers fill all three: who makes room when it is full, how many records one link may bring, which ones answer a question (`SignedBook`), and asking several nodes without waiting for the mute one (`ask_all`, `Merge`). See [`routing.md`](routing.md). |
| `pkg_dir.py` | **The package directory**: one signed sentence a node says about itself — *I hold this release of an app and I serve it* — filed under the node id, under the release, and under the package name's prefixes. So "what does this machine offer?", "who can serve this release?" and "who offers something called this?" are one lookup with three keys, and **recommending is holding**: the records under a release are the machines that can hand it over. A second signature by the key that signed the release turns holding into publishing, and it names the node, so it cannot be lifted. Also the source digest that answers "do these publishers agree on the *code*?" without downloading anything. |
| `app_publishers.py` | Whose **apps** this operator chose: signing keys pinned from a record, and which of them count in a quorum. Says nothing about the node's own program. See [`routing.md`](routing.md#watching-an-app). |
| `subscriptions.py` | What this node watches for a new version — **an app**, never a publisher — and how many signing keys the operator chose (endorsed, or the pin a release sits under) must agree on the code before one installs itself. A subscription is named by the package, which is why nothing may look one up by the id of a record. Local, deliberate, never writable from the network — like the pins beside it. |
| `app_dht.py` | Per-app DHT (overlay): a namespace per `app_id`, entries public (in the clear) or private (AES-256-GCM under a key the app supplies). |
| `i18n.py` / `locales/` | **Languages**: seven catalogues (`en fr de ru zh pl sk`), a flat map of dotted keys to a string or to CLDR plural forms, read once and refused whole if malformed; `t()` with regex-filled `{params}` (never `str.format`), English as the fallback, `Accept-Language` negotiated to a bound. The `language` setting is live and read from the file; `AppHost.language`/`set_language` hand it to the apps; the console serves `/i18n.js` to every page. Imports nothing of its own. See [`Docs/I18n/guide`](../I18n/guide). |
| `pseudo.py` | The one canonical form of a pseudo (NFC, no invisible or directional characters, at most 50). Deterministic, so a receiver can re-derive it and call a mismatch a lie. Also `key_terms`: the terms a name is filed under, so a directory can answer half a name — shared with the package directory, because a name is a name. |
| `pseudo_dir.py` | Signed name claims (bound to the public key, so a claim can only name its own author) and the bounded book that holds them — indexed by node id *and* by every key the name is filed under (the whole name and each word's prefixes), so it answers "what is this called?", "who is called this?" and "who is called something starting with this?". Keeps the proof when one node signs two names for one instant. |
| `transports/` (`contract.py`, `medium.py`, `manager.py`, `registry.py`, `resolve.py`, `tcp.py`, `udp.py`, `veil.py`, `spool.py`, `bundle.py`) | **The transports**: the `BaseTransport`/`BaseServer` interfaces, the one place the core asks a medium a question (and checks the answer), a registry by URL scheme, the one file naming the schemes the node ships (`registry.py`), and the four media written to be read. The old flat paths (`transport.py`, `udp_transport.py`, …) are permanent aliases. |
| `own_addresses.py` | **Which addresses are ours**: each one with its source and, apart, the proof somebody reached it. One peer's word never announces an address, and a source can only replace its own. See [`transports.md`](transports.md#which-addresses-are-ours-own_addressespy). |
| `net_monitor.py` / `stun.py` / `ip_utils.py` | Address tracking (on a timer, on a trigger, and **urgently** when the node has evidence its own addressing moved rather than a suspicion), STUN, local IPs, **enumerating the attached networks** (interface + real mask, via `/proc/net/route`, ioctl, `ip`/`ifconfig`, then a fallback), a bounded DNS resolver outside the executor. |
| `control/` | **The control plane**: what a node can be asked to do about itself, declared once and reached over a channel. One module per area (`node`, `network`, `settings`, `trace`, `pseudo`, `apps`, `updates`, `packages`, `store`, `trust`, `members`, `invite`, `join`, `logs`, `alerts`, `jobs`, `transfer`, `web`, `core`) declares its operations, their arguments, their ceiling and how far they travel — nothing by default, which is what replaced a denylist of URL prefixes. **Everything now travels**, by one of three mechanisms: what outlasts the relay runs as a *job* (`jobs.py` — a bounded book, a ticket, a thread that is never joined), what is a *decision* rather than an operation needs the fleet's `govern` capability beside `manage`, and **files** are a named set of byte streams carried a chunk per frame (`transfer.py`) — so a download follows the node being driven instead of quietly fetching from the machine serving the page. One frame carries a request either way: `LocalChannel` answers it here, `RemoteChannel` points the same channel at a node somebody manages. See [`control-plane.md`](control-plane.md). |
| `webconsole.py` / `webassets/` | The web management console (HTTPS, stdlib). The node reports what moved (`set_change_listener`) and the console coalesces it into a `text/event-stream`, so a link appears the moment it does instead of on a timer. `POST /api/control` is the plane's one route; what stays beside it is the session, the event stream, files and the apps' own pages. The assets are a package: `ui.py` carries the design system, `channel.py` the browser's half of the plane, `console.py` the shell, one module per screen (`console_home`, `console_machines`, `console_apps`, `console_settings`, and for Advanced `console_network`, `console_trust`, `console_publishing`, `console_config`, `console_diagnostics`, `console_developer`), `network.py` the invitations and members mounted under Machines, `nodeview.py` carries the **node view** — mounted by the console's dialog, by chat, by fleet, *and* served at `/node` — and `terminal.py` carries the **terminal**: the emulator — the alternate screen, scroll regions, 24-bit colour and mouse reporting, because a program that *draws* needs a terminal rather than a log pane, and a parser that matches in place because slicing the buffer at every escape is quadratic in the size of a frame — the **canvas** it is drawn on, where a cell is placed at `col * cw` rather than laid out (a box-drawing glyph the font lacks falls back at another width, and the whole line drifts), the session driver, whose read is held by the console until the pty speaks rather than fired on a timer, and the full-screen page at `/term` that fleet's panel shares them with. See [`Docs/WebConsole/design`](../WebConsole/design). |
| `app_channel.py` | App sections: `app_id ‖ payload` framing inside the DATA payload, built-in/deployed ids (connector demultiplexing). |
| `data_connector.py` / `process_launcher.py` / `apps/` | Plugging apps into the mesh (one section per app). The connector is also **the internal API**: an app authenticated with its **own** token (`token_for`) sends control-plane frames (`CONTROL`), installs mods (`MOD_HOOK`) and answers the node's questions (`CALL`/`RETURN`), every frame checked against what it was granted. |
| `apps/mcp.py` | **The MCP app**: an MCP server (Streamable HTTP, JSON-RPC, stdlib) whose tools are generated from the control catalogue, the apps' operations and the page routes — filtered by what *it* was granted, reached through the internal API like any app. Loopback and a bearer token by default. See [`../Apps/mcp`](../Apps/mcp). |
| `apps/fleet_links.py` | The mesh map past one node's own eyes: what the machines an operator manages say they are connected to, held **while it is still true**. A freshness book rather than a history — a machine that has not confirmed in 45 seconds has no links on the map, not old ones — replacing rather than merging, bounded on every axis, and in memory only. |
| `apps/fleet_logs.py` | The logs of the machines an operator manages, kept on the operator's node: one bounded, compressed ring **per machine** (never one pool — a chatty machine must not push out a quiet one's log), a bounded number of them, and a collection policy per node with a fleet-wide default. Ordered by *our* clock, never by the time the far machine supplied. |
| `apps/chat*.py` | The built-in chat app: messages/files/stream (`chat.py`), the social layer of groups and a **mirror** of the address books (`chat_state.py`), the console UI and voice messages (`chat_web.py`). Names are mirrored from the node, never carried in a chat message. Chat keeps no contact list of its own: it asks the contacts app, within the permission it was given. |
| `apps/contacts*.py` | The built-in address books: books and contacts with hard bounds (`contacts_state.py`), sharing a book with other nodes by invitation and keeping the copies in step — owner-numbered, last-write-wins by `[counter, writer]` (`contacts.py`), the console side, vCard and the declared API (`contacts_web.py`), and how another app reaches the books through `contacts.read` / `contacts.write` (`contacts_link.py`). See [`Docs/Apps/contacts`](../Apps/contacts). |
| `app_package.py` | Content-addressed packages + a **signed release** (deployment: app_id bound to the ML-DSA author, a signed `ts` for version ordering). |
| `app_catalog.py` | App store: the network catalogue (signed releases, gossiped, anti-rollback) + a local registry of installed apps. |
| `app_storage.py` | A local per-app store (the "drawer"): key→value encrypted at rest (AES-256-GCM, a per-app key derived from the identity), isolated by `app_id`, bounded. |
| `app_auth.py` | **Application identity** (SSO): ML-DSA-signed assertions scoped to `(app, audience, purpose, ctx)`, freshness, anti-replay, mutual login. A separate signing domain — never an oracle. |
| `app_perms.py` | **What an app may do**: the permission tree (`readstate.*`, `control.*`, `modding`, and the ordinary ones every app always had), the manifest an app asks with, the book of what a person granted per app id (persisted, bounded, a broken file grants nothing), and the gate the control plane asks for an app origin. Permissions never move themselves: what grants is refused to every app. See [`../AppPermissions/guide`](../AppPermissions/guide). |
| `app_web.py` | The routes an app's page calls, **read from the bundle the browser is sent** — what lets an app that declares no operations still be driven (`web` module, MCP tools) without anybody keeping a second list. |
| `app_api.py` | **The app API surface**: an app declares its operations (`API` + `api_<name>`), and everything else — another app, the core, a page — calls them the same way. Reject by default: nothing that is not declared, every argument coerced and bounded. See [`../AppAPI/guide`](../AppAPI/guide). |
| `app_registry.py` | The registry of **built-in** apps (installed / enabled, persisted) + `AppHost`, which starts and stops them live. |
| `apps/fleet*.py` | The management/deployment app: protocol and roles (`fleet.py`), the capability ledger (`fleet_state.py` — grants, the groups an operator names, and the credentials this node holds for something else), machine facts and the update plan (`fleet_host.py`), LAN scan + SSH over a pty (`fleet_ssh.py`), provisioning bootstrap (`fleet_provision.py`), files under the `shell` right (`fleet_files.py`), **docker** (`fleet_docker.py`: the Engine API over the machine's own socket), its **stacks** (`fleet_stacks.py`: recovered from the labels compose writes — no second source of truth — each with an owner, compose or Portainer, told apart by the directory it was deployed from, and updated the way that owner would: through Portainer's API, `compose pull && up -d`, or by recreating each container on its new image through the Engine) and the **Portainer** in front of it (`fleet_portainer.py`: found from its container, connected by a pinned certificate and a write-only token), the relay to the local console (`fleet_console.py`), the console bridge (`fleet_web.py`). |
| `apps/fleet_outbox.py` / `apps/fleet_report.py` | What Fleet sends and what it believes. One ordered, bounded queue per peer: answers are never dropped, streamed output gives way and is counted. And a managed node's status, scan and docker answers reduced to typed, bounded fields before anything stores or shows them. |
| `session_store.py` | Encrypted persistence: version-1 E2E sessions + peers (`SessionStore`), and the **names this node has learned** (`PseudoStore`, its own file and cadence — the session blob is rewritten every couple of seconds and a book of 5 kB claims has no business on that path). |
| `qr.py` | A QR encoder (ISO/IEC 18004) in pure stdlib: versions 1–10, levels M/L, alphanumeric and byte modes, Reed-Solomon and mask selection. Verified against an independent encoder and a real decoder. |
| `console_feed.py` | **What the console sends a page, and how the two stay in step.** A read carries who is speaking (`proto`, `build`), what changed (named sections, by revision), and what to do when the two cannot agree. The revision is a checksum of the **section itself**, never a counter — a counter has to be bumped from every place that writes, and the one that forgets is a section that silently stops updating. `proto=1` is the flat snapshot every earlier page sent and understood and is still answered exactly as it was; `proto=2` is the sectioned one. That is what lets a page from before an update keep working against a node from after one. |
| `console_throttle.py` | **How fast a console password may be guessed, and by whom.** Failures are counted per address (an IPv6 /64 is one), the wait doubles, and a global brake makes strangers' first tries dearer without ever refusing an address that has not failed. Checks at once are bounded apart from that: being out of room is *busy*, not *locked*. |
| `console_auth.py` | The console credential: scrypt hashing + salt, atomic 0600 write, constant-time comparison, bounds on the password; the generated first password's `0600` file (`console.first-password`) and its removal. Shared by the console and by the installer's reset — one implementation. |
| `console_sessions.py` | The console sessions that **outlive the process** — what `nmeshctl login --for` asks for: a hash per session in a 0600 file, an absolute end capped at 24 h, bounded, ended by sign-out, a password change and a reset. Stdlib only, so the reset script loads it too. See [`security.md`](security.md#a-session-that-outlives-the-process-console_sessionspy). |
| `trace.py` | **Protocol trace**: a bounded ring of packet events (type, size, TTL, ids, and the link they crossed — `L17/udp`, the label the log uses too) + totals per message type. Never a payload. Off by default, bounded in memory *and* in time, stops on its own. See [`../WebConsole/guide`](../WebConsole/guide). |
| `logbook.py` | **The log**: what the node and its apps *said*, beside what `trace.py` says they sent. Kept only while somebody **holds** it — an operator, a running trace, a follower — and dropped when the last one lets go; bounded in **megabytes** (the open block included) rather than in lines, compressed a block at a time. Read by sequence number *and run*, so a console four hops away follows it exactly as a page on the machine does, across the node's restarts. Shown live in Advanced → Diagnostics. See [`logging.md`](logging.md). |
| `alerts.py` | **The notice board**: what wants a person's attention, one entry per problem with a count rather than one per occurrence. Always on — the conditions worth telling somebody about are the ones nobody knew to start a log for — bounded so the worst survives, and never a reason to act on its own. See [`alerts.md`](alerts.md). |
| `faults.py` | Where a swallowed failure goes: stderr, bounded, named, and written once per place per minute (then counted) — plus one sink, so a node keeping a log gets the failures that have no other reader at all. |
| `safe_file.py` / `state_file.py` | Writing one file whole or not at all, and never writing over one that could not be read. Every store goes through them. See [`state-on-disk.md`](state-on-disk.md). |
| `fd_limit.py` | Raises the soft limit on open files to the hard one (capped) when the node starts. |
| `config.py` | The node's configuration file (`nmesh.conf`): bounded, defensive parsing, per-setting validation, commented rendering, changes made in place under a lock ([`state-on-disk.md`](state-on-disk.md)). Precedence command line > file > default. `LIVE` names the settings a running node takes without a restart; their appliers live with the node (`control/modules/settings.py`, `LIVE_GROUPS`), and a test holds the two lists equal. See [`../Setup/guide`](../Setup/guide). |
| `boot.py` | **Versions side by side**: the step taken before each start. Unpacks, tries, switches one link, counts a trial, goes back, refuses what failed. Standard library only, and never the reason a node did not start. See [`updates.md`](updates.md). |
| `release_package.py` / `release_keys.py` | The signed package, the same from every source: its envelope, its archive, whose signature counts; and the file of accepted keys. See [`updates.md`](updates.md#the-package). |
| `update_service.py` | What a running node does about updates: looks at its sources, leaves the request, confirms or gives up a trial, installs on its own only on two accepted signatures. See [`updates.md`](updates.md#the-commands). |
| `release_transfer.py` / `mesh/releases.py` | A release from linked nodes: pieces checked as they come, several sources, resumed after a restart; and the four messages it speaks over the links. See [`updates.md`](updates.md#between-nodes). |
| `version.py` / `updater.py` | The current version and tag comparison; what GitHub offers (the published releases, or `src/version.py` at a branch when `update_branch` names one), which kind of installation this is, and who restarts the node. Installs nothing itself. |
| `boot_guard.py` | **A tree on trial, in the layout of 0.4.x**: kept to bring those nodes back ([`updates.md`](updates.md#from-the-layout-before)); nothing newer installs through it. An update's new tree is counted at every start (by `start.sh` and the launcher, before either imports the node) and put back after `MAX_TRIAL_BOOTS` starts that never stayed up `HEALTHY_AFTER`. It also undoes an installation cut half-way. Standard library only, loaded by path and copied outside `src/`, because it runs exactly when the new code cannot be trusted to import; resumable, and never the reason a node did not start. See [`../Updates/guide`](../Updates/guide#when-the-new-version-does-not-start). |

## The documents

1. **[protocol.md](protocol.md)** — packet, `msg_id`, AAD, message types, the
   dispatch validation gates, TTL, deduplication, forwarding.
2. **[security.md](security.md)** — identity, post-quantum crypto, who is trusted
   for what, reputation, and the version-1 certificates, handshake and sessions.
3. **[links-and-sessions.md](links-and-sessions.md)** — version 2 between two nodes:
   how a link proves who is at each end and seals its frames, and how end-to-end
   sessions are made, renewed and repaired.
4. **[network.md](network.md)** — version 2 of belonging: the root, designated
   nodes and members, bans, invitations, joining, and the move from version 1.
5. **[routing.md](routing.md)** — routing table, `last_seen`, on-demand
   routing, Kademlia lookup, DHT, **address propagation**.
6. **[transports.md](transports.md)** — the transport abstraction, TCP/UDP/spool,
   NAT hole punching, STUN, reachability/AutoNAT, net monitor, keepalive, the
   **keepalive accord** and **multi-link operation**.
7. **[gotchas.md](gotchas.md)** — the traps learned the hard way (asyncio 3.12,
   blocking network probes, hole-punch races, parallelising the tests).
   **Start here before debugging a hang or a flaky test.**
8. **[control-plane.md](control-plane.md)** — the management plane: one frame
   between a front end and a node, the declaration that decides what an
   operator at another console may ask for, the two mechanisms that let *all*
   of it be asked from a distance (jobs, and the `govern` capability), the
   channels, and the ledger of what has moved onto it. **Read it before adding
   a console route.**
9. **[logging.md](logging.md)** — the log engine: why nothing is kept by
   default, why the bound is in megabytes, how a subscriber catches up after a
   gap, and the two unequal halves of an app's access to it.
10. **[alerts.md](alerts.md)** — the notice board: one entry per problem, what
   an app may put on it, and why nothing on it ever acts.
11. **[`../AppPermissions/guide`](../AppPermissions/guide)** — what an app may do
   on this node: the permission tree, the manifest, who an app is (its own token),
   the internal API and modding. Read it with `control-plane.md` before touching
   the connector or the plane's gate.
12. **[behaviour-rules.md](behaviour-rules.md)** — what a node measures to
   notice one that is not playing the protocol. Partly implemented
   (`behaviour.py`), mostly still a catalogue. Chain-of-trust genealogy, signature correlation, protocol
   conformance, traffic shape, routing, gossip, the update chain — with the
   anti-rules that must never become signals, and why.
13. **[scale.md](scale.md)** — what grows with the mesh and what must not: the
   audit, point by point, of every cost a node pays more of as the mesh gets
   bigger, starting with what proves a membership.
14. **[state-on-disk.md](state-on-disk.md)** — every file a node keeps, how it
   is written and read, and what happens when the disk, the clock or the file
   itself is wrong. **Read it before adding a store.**

## The four layers (bottom to top)

```
   Apps (chat, call, data connector)          ── application payload
   ────────────────────────────────
   E2E (E2E_HANDSHAKE / encrypted DATA)       ── end-to-end secrecy, blind relays
   ────────────────────────────────
   Mesh (Kademlia routing, DHT, hole punch)   ── reach a NodeID over any medium
   ────────────────────────────────
   Link (per-hop exchange, sealed frames)     ── an authenticated peer on a transport
   ────────────────────────────────
   Transport (tcp/udp/veil/spool/…)                ── carry bytes
```

Two levels of encryption: **per-hop** (a version-2 link seals whole frames between two
neighbours; a version-1 link authenticates them and encrypts nothing) and **end to
end** (between the source and the final destination; relays see only routing
metadata).

# NMesh

**A decentralised, transport-agnostic, end-to-end encrypted mesh network —
built to work in hostile territory.**

NMesh moves data between nodes over *any medium that can carry bytes* — TCP/IP,
and equally a shared directory on a USB stick (store-and-forward). Routing is
transport-agnostic: if A talks to B over Bluetooth and B to C over Wi-Fi, A
reaches C through B. Everything is encrypted end to end with **post-quantum**
cryptography; relays never see the content.

> The guiding principles (security > solidity > flexibility > speed, minimal
> dependencies) are in [`AGENTS.md`](AGENTS.md). Progress is tracked in
> [`ROADMAP.md`](ROADMAP.md).

## Highlights

- **Post-quantum end to end** — ML-KEM-768, ML-DSA-65, AES-256-GCM.
- **Transport-agnostic** — anyone can implement a transport
  (`BaseTransport` / `BaseServer`) and register it by URL scheme.
- **Store-and-forward** — the mesh also runs over a directory or a file
  (`spool://`), for offline or very high-latency links.
- **Zero crash / self-repair** — no hostile packet brings a node down; abusive
  peers are cut off, dead links purged, links rebuilt on demand.
- **Sealed links** — between two up-to-date nodes, everything on the wire is encrypted,
  headers included; end-to-end sessions repair themselves after a restart.
- **Your network is yours** — the machine that creates it names the ones that may
  invite and ban, in signed documents every member holds. No server and no account.
- **Opt-in persistence** — members, peers and invitations survive a restart
  (encrypted at rest).
- **Two ways in, and only two** — a short code of 21 characters to read out, whose
  address another node has just checked from outside; or a long invitation to paste,
  scan or send as a file, naming every machine that may answer.
- **Multi-link operation** — a node reached over two media at once (a LAN
  address and a punched UDP path, IPv4 and IPv6) can carry one peer's traffic
  down *both*, in turn, instead of leaving one idle. Off by default and ticked
  per medium: it costs a probe every hundred milliseconds on each bundled link,
  and it runs only while somebody is using the node. A link that starts losing
  packets is benched in seconds and measures its own way back.
- **Web management console** + **data connector** for plugging apps in.
- **Application identity (SSO)** — an app uses the node's mesh identity to
  authenticate its peers: signed assertions, scoped, fresh, single-use.
- **Fleet management & deployment** — the *Fleet* app: enrol nodes with
  capabilities, group them, read their status, update them (packages *and* the
  docker stacks you chose for each), drive their docker and the Portainer in
  front of it, open a shell — a real terminal, so `btop` and `vim` draw; full
  screen in a tab, usable from a phone, with the machine's files behind the same
  right — discover the LAN and install NMesh over SSH. A machine deployed this
  way comes up trusting the operator who installed it, accepting their release
  publishers, and reachable from their console without a password nobody ever
  typed on it.
- **App permissions** — an app asks in a manifest (`readstate.logs`,
  `control.network`, `modding`…), a person grants on the Apps page, and only what
  was asked is shown. A grant is held by the app's own identity, never by whoever
  holds the shared connector token, and nothing an app can call grants anything.
- **MCP** — the *MCP* app turns the node's operations into tools an AI client can
  call, generated from the same catalogue the console's front end reads and limited
  to what it was granted. Loopback and a bearer token by default.
- **Minimal dependencies** — Python stdlib + `liboqs-python` + `cryptography`.

## Quick start

```bash
./start.sh                         # creates a venv, installs deps, runs a node + console
```

On a fresh machine the script copes on its own: it detects the distribution
(apt, dnf/yum, pacman, zypper, apk, xbps, Homebrew, FreeBSD, Termux), installs
what is missing — **including `pip`/`venv` where the distro ships them
separately (Ubuntu, Debian, Alpine, Arch)** — and builds liboqs. The full list
of cases it handles is in [`Docs/Setup/guide`](Docs/Setup/guide). It needs
Python 3.11 or newer, and takes the newest one the machine has.

On the first run the console password is **generated and printed once** — write
it down. Then open the URL it prints (the web console, over HTTPS). (A machine
installed remotely from another node's *Fleet* page prints it where nobody is
looking, which is why that route grants the deploying operator a way in that
does not need it — see [`Docs/Apps/fleet`](Docs/Apps/fleet).)

Then make a network. On the first machine: **Home → Create your network**, and keep a
copy of the key file it names. For each other machine: **Machines → Add a machine →
Invite a machine** there, **Home → Use an invitation** on the new one. From a terminal, once
`install.sh` has put `nmeshctl` in place:

```bash
nmeshctl network create Home       # once, on the first machine
nmeshctl invite                    # a code to read out (15 minutes)
nmeshctl invite --long --file laptop.nmesh   # …or a file (24 hours)
nmeshctl join laptop.nmesh         # on the new machine
```

A machine does not get in? [`FAQ.md`](FAQ.md#i-cannot-get-a-machine-into-the-network).

Useful options (every argument is passed through to the launcher):

```bash
./start.sh --connector-port 8790          # expose a connector for plugging apps in
./start.sh --spool /mnt/usb/mesh          # add a store-and-forward link (USB stick)
./start.sh --console-host 0.0.0.0         # console reachable from the LAN
./start.sh --fleet                        # enable the fleet management app (/fleet)
```

Check an installation without starting a node (useful in CI):

```bash
NMESH_SETUP_ONLY=1 ./start.sh
```

Without the script, by hand (in a venv — since PEP 668 most distributions
refuse installs into the system Python):

```bash
python3 -m venv .venv && . .venv/bin/activate      # Python 3.11 or newer
pip install --require-hashes -r scripts/requirements.lock
bash scripts/build_liboqs.sh "$HOME/_oqs"          # needs cmake and a C compiler
python scripts/nmesh_node.py --data ./data
```

## Installing for good (the recommended way)

For a machine that is meant to **host** a node, `install.sh` lays this version
down in a durable location, enables start-at-boot (systemd, OpenRC or launchd) and
then starts the node:

```bash
./install.sh                       # install, enable at boot, start
./install.sh --fleet               # …and enable the fleet management app
./install.sh --uninstall           # remove the service and the program
./install.sh --uninstall --purge   # …and the node's identity, for good
```

`--uninstall` keeps the state (identity, settings) and nothing else; running
`./install.sh` again finds that node, wherever it was.

Versions sit side by side and installing one is replacing a link, so the previous
one is always there to go back to
([`Docs/Architecture/updates.md`](Docs/Architecture/updates.md)). Running
`install.sh` again updates — **the node's state is never touched**, and no flag has
to be repeated: it reads back where this service was installed.

As root, the program **belongs to root** and the node cannot change it. The node
runs as **a system account of its own** (`nmesh`, no shell, no password) that owns
the state alone, mode 700: the identity key is unreadable by any other account on
the machine. Use `--run-as root` or `--run-as someone` to decide otherwise.

### Where the files live

| | Installation | Configuration | State (identity, certs, sessions) |
|---|---|---|---|
| root | `/opt/nmesh` | `/var/lib/nmesh/nmesh.conf` | `/var/lib/nmesh` |
| user | `~/.local/share/nmesh` | `~/.local/state/nmesh/nmesh.conf` | `~/.local/state/nmesh` |
| from a checkout (`./start.sh`) | the current directory | `./nmesh.conf` | `./data` |

The configuration file carries **every launch option**. The installer writes it
and the console edits it (**Advanced → Configuration**) — no more opening a
systemd unit to change a port. It survives updates and reinstalls.

```bash
./install.sh --prefix /srv/nmesh          # move the program; state and settings stay
NMESH_CONFIG=/etc/nmesh.conf ./start.sh   # or name the file directly
./start.sh --config /etc/nmesh.conf       # same, as an argument
```

Precedence: **command line > file > default**. A flag passed explicitly always
wins, and at startup the node announces which settings from the file a
command-line option overrode. Settings and their bounds:
[`Docs/Setup/guide`](Docs/Setup/guide).

Console password: changeable from the console (**Settings → Console password**,
the current one is required), or resettable on the machine itself with
`./install.sh --reset-password` if you have lost it.

The node can also update itself from GitHub: web console →
**Settings → Updates**. Checking is manual, installing asks for a confirmation
that names the version, and nothing is ever installed without that click.
Details: [`Docs/Setup/guide`](Docs/Setup/guide).

Better: **updates over the mesh itself**. A node signs its own code into one
package and announces it — publishing touches no network at all. Whoever pinned
that publisher's key asks for the package, from the publisher or from any node
that already kept a copy, checks every byte against the signature, and installs
it — automatically if asked. One publisher becomes a swarm, and no web host is
in the trusted set.

Finding one is a question rather than a list: type part of a name, or open a
node's details and see whether that machine publishes a version or simply says
which one it runs. The record carries its publisher's key, so pinning is one
press and a confirmation instead of a hex string copied from somewhere. A
package's page shows what it says about itself, how many publishers signed the
same code, and lets you download the archive to read it before installing it.
Same page in the console; the mechanism is in
[`Docs/Updates/guide`](Docs/Updates/guide).

Docker is still possible (`docker/`), but it is no longer the recommended route
for a dedicated machine.

## Names

A node is identified by its id — twenty bytes from its signing key, unique and
impossible to choose. Beside it sits a **pseudo**: a name you pick, change
whenever you like, and see everywhere the node appears (console, chat, fleet).
Set it in **Settings → Name of this machine**, with `--pseudo`, or in `nmesh.conf`.

A pseudo is a label, never an identity — names are not unique and decide
nothing, so the id is always shown with them. What is guaranteed is that nobody
can put a name on *your* node: a name travels as a claim signed by the identity
it names. Names are searched **whole or partially** (`ali` finds `Alice Ada`,
`jose` finds `José`), instantly, from what the node has already learned by
gossip — and *Ask the network* finds somebody this node has never met, partial
name included, because a claim is filed in the directory under its name and each
of its prefixes.

→ [`Docs/Pseudos/guide`](Docs/Pseudos/guide)

## Web console

A **responsive** management interface in four screens, plus an *Advanced* one
that stays hidden until somebody asks for it:

- **Home**: one sentence of state with the one useful thing to do next, whether
  other machines can reach this one and why, what wants attention, and the map.
- **Machines**: who this machine is connected to, a sheet for each (message,
  manage, test, forget), your network with its members and bans, and *Add a
  machine*: invite one, or use an invitation.
- **Apps**: installed apps and what each may do, and **finding one by name**.
  There is no store: a store is a list, and a list is a thing to flood. You ask
  for a name and signed records come back.
- **Settings**: one page — name, language, theme, energy, password, updates,
  restart.
- **Advanced**: network and transports, trust, publishing and keys, the
  configuration file, diagnostics, and what a developer needs.

A strip says *You are acting on …* whenever the page drives another machine.

→ [`Docs/WebConsole/guide`](Docs/WebConsole/guide)

### One channel, and it can be pointed at another machine

The console does not *have* the management logic; it is one door onto it. What a
node can be asked to do about itself is declared once, operation by operation
(`node.state`, `config.save`, `trace.set`…), each saying what it takes, how long
it may take, and **whether an operator at another console may ask for it at
all** — no by default.

A page asks for an operation; whether that reaches this machine or one you
manage is which channel carried it, not a different set of pages. So remote
management is the same console, with the same refusals and the same bounds, and
what a peer may do to a node is a list that node keeps about itself rather than
a rule about the shape of a URL.
→ [`Docs/Architecture/control-plane.md`](Docs/Architecture/control-plane.md)

### And from a terminal: `nmeshctl`

The same channel, for an operator who reached the machine over SSH. The
installer puts `nmeshctl` on the path; every operation the node declares is a
command, read from its own catalogue:

```bash
nmeshctl login --for 8h                  # stays signed in across the node's restarts
nmeshctl node state
nmeshctl --node web-01 config get        # a node this one manages
nmeshctl fleet requests                  # who asks to manage this node
nmeshctl fleet approve <id> status,manage
```
→ [`Docs/CLI/guide`](Docs/CLI/guide)

## Plugging an application in

The **data** plane: an app (same host or a container) connects to the connector
and sends/receives E2E messages over the mesh. The node becomes its network
bridge.
→ [`Docs/DataConnector/guide`](Docs/DataConnector/guide)

An app can also expose named operations that other apps, the core and the
console can call — one door, declared by the app itself, rejecting by default.
→ [`Docs/AppAPI/guide`](Docs/AppAPI/guide)

What an app may do — read the node's state, drive it, replace one of its
operations — is a permission it asks for and a person grants; the node's own
operations are an internal API it reaches through the connector.
→ [`Docs/AppPermissions/guide`](Docs/AppPermissions/guide) ·
[`Docs/Apps/mcp`](Docs/Apps/mcp)

## Transports

A transport is anything that moves bytes. Shipped:

| Scheme     | Medium                              | Use                            |
|------------|-------------------------------------|--------------------------------|
| `tcp://`   | TCP/IP                              | ordinary network links         |
| `udp://`   | UDP/IP (reliability + NAT hole punching) | direct links behind NAT   |
| `veil://` | TCP, keyed                        | no fixed bytes on the wire; silent to anyone without the key |
| `spool://` | shared directory / file             | store-and-forward, USB stick   |

Writing your own: [`Docs/Transports/guide`](Docs/Transports/guide) +
[`template.py`](Docs/Transports/template.py), which includes the spool medium as
a worked store-and-forward example.

## Deployments

### System service (recommended)

`./install.sh` — see [Installing for good](#installing-for-good-the-recommended-way)
above.

### Docker (hosting a relay node)

```bash
docker compose -f docker/docker-compose.yml up -d --build
```

Opens the mesh ports `9000` (TCP) and `9001/udp`; the console is published on
the host's loopback only (see the compose comments to expose it). State
(identity, certificates, sessions, console password) **and settings**
(`/data/nmesh.conf`) persist in the `/data` volume. The `NMESH_*` variables are
starting values: what is saved in the console holds until the variable itself is
changed. The image is published to GHCR on every tag (`ghcr.io/<owner>/nmesh`).
Coming from an older image: [`Docs/Setup/guide`](Docs/Setup/guide), *Docker*.

### Zipapp (`.pyz`)

```bash
python scripts/build_pyz.py          # produces nmesh.pyz
python nmesh.pyz --data ./data       # needs liboqs-python + cryptography installed
```

A single file carrying the NMesh code. Note: the native crypto
(`liboqs-python`, `cryptography`) must be installed in the interpreter, and
liboqs itself built — `scripts/build_liboqs.sh <prefix>` then
`OQS_INSTALL_PATH=<prefix>`. A node with no liboqs refuses to start rather than
let the wrapper fetch one unchecked. For a fully self-contained artefact, prefer
the Docker image.

## FAQ

The failures people actually hit, with the exact message and the command that
fixes them: [`FAQ.md`](FAQ.md).

## Audit

A full audit follows the execution order — every packet field from the socket
to the app, then the console and the apps — with each finding written next to
the invariant a fix must not break. The living register of what is still open,
and the index of every finding, is [`BUGSVULNS.MD`](BUGSVULNS.MD); the full
historical write-up is
[`Docs/History/audit-execution-flow.md`](Docs/History/audit-execution-flow.md).

Most of the findings recorded there are closed, with the test that holds them. The
others are open or partly open, each with the reason and what it would take.

## Tests

```bash
pytest                     # unit tests (fast, no network)
pytest tests/integration   # integration: real nodes (TCP + spool), real crypto
```

GitHub CI runs both on every push and PR. See [`TEST.md`](TEST.md).

## Security

The threat model: *the moment data leaves the node, it is in hostile
territory*. Nothing arriving from the network or from disk is presumed sound;
everything is validated, bounded, and rejected by default. Fuzzing proves that
no hostile byte crashes a parser. Details and priorities:
[`AGENTS.md`](AGENTS.md). To report a vulnerability, privately:
[`SECURITY.md`](SECURITY.md).

## Project layout

```
src/              the core: node, crypto, packets, routing, transports, console, connector
src/control/      the management plane: one declared operation per thing a node can be asked
scripts/          nmesh_node.py (launcher), nmeshctl.py (the command line), nmesh_config.py,
                  nmesh_password.py, build_pyz.py
start.sh          installs dependencies and runs a node from the current tree
install.sh        installs the tree for good + a start-at-boot service, then runs it
docker/           relay-node image and compose file
Docs/             Architecture/ (internal mechanics), usage guides, History/, Ideas/
tests/            unit tests + tests/integration (real nodes)
opencode.json     the specialised agents and their file ownership
```

## License

NMesh is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License, version 3, as published by the Free
Software Foundation. It is distributed in the hope that it will be useful, but
**without any warranty**; see [`LICENSE`](LICENSE) for the full text.

The tree ships its license wherever it goes — the updater, Fleet's
provisioning payload, the Docker image and the zipapp all carry `LICENSE`.
Its two runtime dependencies are compatible with it: `liboqs-python` and
liboqs are MIT, `cryptography` is Apache-2.0 or BSD.


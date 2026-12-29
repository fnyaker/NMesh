# The control plane (backend ↔ front end, and the same link at a distance)

Source of truth: `src/control/` (the plane, the frame, the channels, the
modules), `src/webconsole.py` (the one HTTP route onto it),
`src/webassets/channel.py` (the browser's half), `src/apps/fleet_console.py`
(the pipe to another node).

The plane carries **operations** — a question and its answer. What a page *holds*
between them, and how it stays in step with the node holding the truth, is the
other half and is `src/console_feed.py`: the protocol version and the build on
every answer, the named sections sent only when their content moved, and the
rule that an answer which is not one never replaces what a page has. The two
meet at the routes that have not moved onto the plane yet — the fleet state feed
and chat's are the two that carry a page's whole world.

> **Read this before adding an operation to the console, before changing what a
> remote operator may do, and before touching `_from_plane`.**

## What this replaced, and why it had to be replaced

The console *was* the management plane. An operator's every action was an
`if path == "/api/…"` in one 3000-line file, its arguments validated inline, its
answer written as a status code. Driving another node meant taking the whole
HTTP request — method, path, headers, body — and replaying it against that
node's own console over the mesh (`fleet_console`, still how the bytes travel).

That worked, and it had three structural faults. None of them was a bug anybody
wrote; each was a consequence of the *shape*.

1. **The remote permission was a denylist of strings.** The only thing the far
   side could check about a replayed request was the prefix of its path
   (`_CONSOLE_DENIED`: not `/api/fleet/`, not `/api/remote/`, not `/api/chat/`).
   So every route added anywhere in the console became reachable by a peer
   holding `manage` **by default** — the exact inverse of the first principle in
   `AGENTS.md`.
2. **The front end was pinned to HTTP.** A page knew paths, query strings and
   status codes, so nothing else could ever drive a node: not a command line,
   not a second front end, not a test without a socket.
3. **Nothing could answer "what can this node do?"** A page offered every button
   and found out on the press — including for operations the far node would
   refuse, or could not finish in the time the relay allows.

## The shape now

```
   a page in this browser              an operator's console, elsewhere
            │                                        │
            │  frame                                 │  the same frame
            ▼                                        ▼
   ┌──────────────────┐                    ┌────────────────────────┐
   │ LocalChannel     │                    │ RemoteChannel          │
   │ origin = local   │                    │ relay → fleet `manage` │
   └────────┬─────────┘                    └───────────┬────────────┘
            │                                          │  POST /api/control
            │                                          ▼  (replayed on that
            │                              ┌──────────────────────┐  machine's
            │                              │ that node's console  │  own console)
            │                              │ origin = remote      │
            │                              └───────────┬──────────┘
            ▼                                          ▼
   ┌───────────────────────────────────────────────────────────────┐
   │ ControlPlane — the modules, and nothing else                   │
   │   node · config · transports · trace · pseudo · jobs ·         │
   │   transfer · control                                           │
   └───────────────────────────────────────────────────────────────┘
```

One vocabulary in three places: the page, the console, the node being managed.
Which machine answers is **which channel carried the frame** — not a different
route, not a second front end, not another set of buttons.

## The frame

`src/control/frame.py`. Two documents, and no third:

```json
request   {"v": 1, "id": "7f3a", "op": "node.state", "params": {…}}
reply     {"v": 1, "id": "7f3a", "ok": true,  "result": {…}}
          {"v": 1, "id": "7f3a", "ok": false, "code": "refused",
           "error": "apps.token cannot be driven from a remote console",
           "detail": {…}}
```

* `id` is the caller's own, echoed back untouched. A page with three panels open
  matches answers to questions by it; nothing on the node ever *reads* it — an
  identifier a caller chooses must not become a key into our state.
* `code` comes from a closed set (`src/control/errors.py`): `bad_request`,
  `unauthorized`, `refused`, `not_found`, `conflict`, `unavailable`, `failed`.
  **Not a status number** — the plane is reached over more than one channel, and
  a status is one channel's word for a refusal. `webconsole._STATUS_BY_CODE`
  holds the translation to HTTP, once, at the door.
* `detail` is the refusal that has a shape as well as a sentence. The settings
  form is the case that matters: "some settings were refused" is not actionable,
  `{"rejected": ["console_port: …"]}` is. `config.save` also refuses there an
  address it just failed to open (`settings.address_problems`): it blocks, so it
  runs in the caller's thread, never on the loop.
* **A failure is translated once** (`src/control/causes.py`). Whatever an
  operation did not foresee — a port taken, a disk full, no answer in time —
  becomes a sentence with a cause and a gesture, `detail.cause` holds the stable
  word a page translates from (`port_taken`, `address_not_here`,
  `not_permitted`, `disk_full`, `too_slow`, `unexpected`…: the keys of
  `SENTENCES`), and the exception itself goes to the node's log through
  `faults.note`. Never its text, which describes this machine, and never its
  class name. A module raises its own sentences through `Context.run(…,
  mistakes=…, elsewhere=…)`; it does not spell an exception.
* **What the node says is also named** (`src/control/said.py`). The sentence
  stays English, for `nmeshctl`, for MCP and for the log; beside it goes what it
  is, `{"cause": id, "with": {name: value}}`, and a page says `cause.<id>` in
  the reader's language. A refusal carries the pair in its `detail` (added by
  `Reply.refusal` and by the HTTP door, never over a cause already given);
  `rejected_said` and `problems_said` name a list line for line, with the
  `setting` concerned. A row of an answer — an alert, a line of the feed, a
  connection turned away, an address that failed — carries `said: {field: …}`.
  A value may be such a pair itself (`why`), three deep at most. Sentences are
  recognised whole, as the answer leaves: a peer's or an app's words match
  nothing and stay as they came, and so does everything to a page that does not
  know the id. `tests/test_said.py` reads the source and fails on a sentence
  that is neither in the table nor on its short list of those left in English.
* Decoding is hostile-input first: a size cap **on the bytes** before parsing, a
  type check on every field, a bound on every string, and no recursion of our
  own — the *parser* recurses, so a frame of nothing but brackets is refused by
  an explicit, non-recursive bracket-depth scan (`frame._shallow_enough`,
  `MAX_NESTING`) before `json` ever sees it, rather than by leaning on the
  interpreter's own recursion limit — a Python 3.13 change let a 5 000-bracket
  frame that used to hit that limit parse clean instead
  (`Docs/Architecture/gotchas.md`).

### There is no event frame

Events travel as an ordinary operation — `control.changes`, "what has moved
since sequence N". A channel that carries one bounded request and its answer,
which the mesh relay is, cannot hold a stream; one mechanism that works on every
channel beats two that each work on one. The console's `text/event-stream`
(`/api/events`) is a *push optimisation* of that same information over the one
channel that can hold a socket open. A page driving another node polls
`control.changes` instead (`CHANGES` in `webassets/channel.py`) and repaints on
what actually moved — where it used to be told nothing at all and fall back to a
blind timer.

## Declaring an operation

A module groups the operations of one subject and declares them next to itself:

```python
class TraceModule:
    NAME = "trace"
    OPERATIONS = (
        operation("status", "The trace's state, totals and recent events",
                  [param("events", "flag", required=False, default=False)],
                  remote=True, timeout=_READ),
        operation("set", "Start, stop or clear the trace",
                  [param("action", "choice", choices=("start", "stop", "clear")),
                   param("seconds", "count", required=False, default=0,
                         limit=int(MAX_SECONDS))],
                  changes=True, remote=True, timeout=_READ),
    )

    def op_status(self, events): ...
    def op_set(self, action, seconds, events): ...
```

| Field | Means |
|---|---|
| `changes` | alters state — lets a page confirm first, keeps reads and writes apart at a glance. Not a permission. |
| `remote` | **may be driven from another operator's console.** Defaults to `False`. |
| `govern` | may be driven from one that also holds the fleet's `govern` capability. Not `remote` plus something — `remote` already includes every console that holds `govern`, so declaring both is a contradiction and is refused. |
| `background` | run as a **job**: `jobs.start` hands back a ticket rather than the answer. Required of anything that travels and declares more than `REMOTE_BUDGET`, refused on anything that fits it. |
| `timeout` | how long this may take. Also the ceiling the module waits with. |
| `wants_origin` | the answer depends on who is asking (`control.catalogue`, every `jobs` operation, and `trace.export` — everything to a page here, the newest that fit one capped reply to a console elsewhere). Injected; a caller cannot forge it, and declaring a parameter of that name is refused. |

Reject by default, three times over:

* an operation that is not declared **does not exist** — dispatch never looks up
  a name a caller supplied, only a name a module wrote down (`op_read` is not
  reachable as `sample.op_read`, and a method that exists but is undeclared is
  not reachable at all);
* an argument that is not declared is refused, never passed through;
* an operation is local-only unless it says otherwise.

### Parameters

`src/control/params.py`. The kinds an app already declares (`src/app_api.py` —
`node`, `text`, `flag`, `count`, `tokens`) are **reused, not restated**: the
shape of a `NodeID` is checked in one place in this project. The rest are added for
the management plane — `line` (a path or URI: longer than a label, still one
line), `document` (a bounded mapping, two levels, scalars at the leaves),
`choice` (one of a closed list the operation writes down), `hex` (bytes written
as hex, with a limit: a certificate is 14 kB of it), `secret` (a passphrase,
and the only kind that is never trimmed — a space at the end of one *is* the
passphrase), `blob` (a chunk of a file, in base64), `pasted` (text somebody
pasted, lines and all, with a limit: an invitation inside the e-mail it came in,
never repeated in a refusal because it is a secret), `nodes` (a list of machines,
each a `NodeID` or the hash of a key, with a limit on how many) and `payload`
(the arguments of *another* operation, on their way through `jobs.start`).

`payload` is deliberately not a `document`: a document is a settings file's
worth of values and caps a leaf at 512 characters, which would have quietly
refused the 8 kB signing key `releases.publish` takes. So its shape is checked
— a mapping, named keys, no more of them than a frame carries — and every value
is handed on untouched for the target operation's own `bind` to judge. One
authority per argument, and it is the operation that declared it.

A `document`'s leaves (and a `line`) may not contain a line break, and that is
not a nicety — nor is it only `\n`: the vertical tab, the form feed, `\x1c` to
`\x1e`, `\x85` and the Unicode separators U+2028 and U+2029 each end a line for
somebody. These values are written into a configuration file, one `name = value`
per line, so a break in a value makes a **second setting** rather than a longer
one — which is how a value for `spool`, editable here, wrote a `launch` line,
which deliberately is not (`gotchas.md`, "a value with a newline in it is not
one value"). The file layer refuses it too: a check in one layer is a check
somebody can route around.

Two rules that are easy to get backwards:

* **A refusal, not a repair.** A value that is not what was declared is refused
  with a sentence naming the field. Truncating a path gives you a different file
  and tells nobody. `text` is narrowed here compared with the app API: a frame is
  JSON, so a field declared as text arrived as text or the caller made a mistake
  — renaming a node to `"42"` because somebody sent the number is a repair.
* **Except a `count` with a `limit`, which is clamped** — because whatever it
  bounds already owns the ceiling. `trace.set` declares
  `limit=trace.MAX_SECONDS`: the same constant, not a second guess at it. Two
  layers with different opinions about "too much" is the bug; one layer
  deferring to the other is not.
* **A `count` that is not a quantity needs its own `limit`.** The shared
  ceiling on a count is a million (`app_api.MAX_COUNT`), right for "how many"
  and wrong for a unix time (~1.8 × 10⁹) or a sequence number a long-running
  node has walked past: `logs.query` could only filter on 1970 and a follower
  past a million lines was refused. Time filters declare `limit=2**33`,
  sequence numbers `limit=2**53`.

## Origins: what a peer may ask of this node

`Origin.LOCAL` is a page on this machine holding a session this console issued.
`Origin.REMOTE` is a peer driving us through the fleet's `manage` capability —
authenticated long before the frame arrived (mesh session, ledger entry, fresh
signature), and still **not somebody at this node**.

The console decides which, and never the caller: a request carrying
`fleet_console.REPLAY_HEADER` is a page on *their* machine, so it reaches the
plane as `REMOTE`. That marker can only ever ask for *less*, so nothing that can
set it gains anything by lying.

`control.catalogue` is filtered by origin, so a remote console draws what that
node will actually answer.

### Origins: and the third one

`Origin.GOVERN` is the same peer as `Origin.REMOTE`, holding the fleet's
`govern` capability as well as `manage`. The console decides which of the three
a request is, and never the caller: a call replayed through the relay carries
`fleet_console.REPLAY_HEADER`, and beside it `GOVERN_HEADER` **written by this
node out of its own ledger** — what arrives over the mesh is a method, a path, a
body and a token, never a header. The govern marker is only ever read together
with the replay marker, so on its own it is a header anybody holding a console
session could set and it grants nothing; both can only ever ask for *less* than
a page here already has, which is why nothing that can set them gains anything
by lying.

Reach, written once, in `plane.REACHED_BY`:

| Origin | Reaches |
|---|---|
| `LOCAL` | everything |
| `FULL` | everything — a peer holding the fleet's `full` |
| `GOVERN`, `GOVERN_APPS` | `govern=True` and `remote=True` |
| `REMOTE`, `REMOTE_APPS` | `remote=True` |
| `app:<id>` | what a person granted that app — asked of the gate, not of this table |

`FULL` is answered as `LOCAL` is and is still **at a distance**
(`at_a_distance`): what the relay cannot carry — a call longer than
`REMOTE_BUDGET`, a reply past `MAX_REPLY`, more jobs than `MAX_RUNNING_REMOTE` —
is held to the same bounds as for any console elsewhere, because those are
about the wire and not about trust. The `_APPS` pair adds nothing to the node's
own operations; it changes one thing, below — which of an app's operations
that console reaches (`carries_apps`). Each comes from a header the relay wrote
out of its own ledger (`FULL_HEADER`, `APPS_HEADER`), read only beside the
replay marker.

### Origins: and an app on this machine

`Origin.app(app_hex)` is an app attached to the data connector, driving the node
through the **internal API**: a `CONTROL` frame carrying the same request a page
sends, answered by the same plane ([`../AppPermissions/guide`](../AppPermissions/guide)).
The connector builds that origin, and only for a client that authenticated with the
app's **own** token — the shared token says "a local process" and is refused
`unauthorized`. The id is in the origin so a job, visible to exactly the origin that
started it, is one app's and no other's.

An app origin reaches nothing by distance. The plane asks its **gate**
(`set_app_gate`, an `app_perms.ControlGate` over the permission book) and the gate
answers from what a person granted: a read needs `readstate.<scope>`, a write
`control.<scope>`, `jobs.start` and `apps.call` are answered for what they carry,
and `apps.grant` / `permit` / `forget` / `token` are refused to every app whatever
it holds — permissions never move themselves. No gate means no app reaches
anything. `ControlPlane.permits(origin, op, entry, params)` is the one question for
every kind of caller, which is what `catalogue`, `check` and `jobs.start` ask.

### Mods: an operation an app stands in front of

`set_hooks` gives the plane a registry of hooks (`DataConnector.hooks`). When an
operation has one, `invoke` asks it — `before` (new arguments), `replace` (an answer
instead), `after` (a changed answer) — and an app needs `modding` to install one.
The node survives a mod rather than trusting it: the native operation is the
fallback for a hook that fails, times out or answers something that is not an
answer; arguments a `before` hook hands on are bound against the declaration again;
the app that installed a hook never sees its own calls through it; and `apps.*`,
`control.*`, `jobs.*` and `web.*` cannot be modded at all — a mod that could rewrite
the catalogue or a grant could hide itself from the page that exists to show it.

## Everything travels, and the two things that stood in the way

The goal was always "an operator can do at a distance whatever they could do at
the machine". Twenty-two operations could not, and reading them as one list was
the mistake — they were two lists with nothing in common but the symptom.

### A ceiling: what does not fit in one call is a job

The relay carries one bounded call and its answer. `REMOTE_BUDGET` (15 s) is
what fits inside `fleet_console.CALL_TIMEOUT` (20 s) and `fleet.CONSOLE_TIMEOUT`
(25 s), and installing a release takes four hundred. So the *work* stays here
and a **ticket** travels: `jobs.start` checks the call exactly as a direct one is
checked, runs it on a daemon thread, and answers with an identifier; `jobs.poll`
says what became of it. Both are small calls with room to spare.

An operation says which it is, and the two are exclusive:

* travels and declares more than `REMOTE_BUDGET` → must say `background=True`;
* declares less → must **not**, because a ticket for something that could simply
  have been answered is a second mechanism for nothing.

Both halves are refused *at declaration*, at import, not on the press
(`tests/test_control_plane.py`). A caller therefore never has to work out which
mechanism an operation uses — its ceiling already says — and a remote console
calling a job operation directly is not left to time out: it is refused with
`detail: {"background": true, "job": "releases.install"}`, which is what
`CHANNEL.call` in the browser re-asks on, so no page had to learn about jobs.

The book is bounded in every direction that an attacker could push
(`src/control/jobs.py`): how many run at once, how many of those a console at a
distance may hold, how many records are kept and for how long. A job that
outlives its own declared ceiling is abandoned and reported failed — the thread
is let go, never joined, for the reason `gotchas.md` gives about `to_thread`.

Two jobs at once is what a console at a distance gets (`MAX_RUNNING_REMOTE`), and
a slot stays taken until the job ends — whether or not the page that started it
is still open. So a page must not spend one on what it does not need (the
package card used to, see `gotchas.md`), and a refusal **names what holds the
slots and how long each has left**: "as many jobs as a console at a distance may
run" with nothing else read as a message left over from something unrelated,
standing between an operator and the update check.

**A ticket is only readable by the kind of console that could have made it.** A
job started here is invisible from the mesh, and one started by a console
holding `govern` cannot be polled by one holding only `manage` — otherwise "make
a key" would be an answer collectable by whoever can poll. The plane knows which
*kind* of console is asking and never which machine, so two operators sharing a
capability do share a view; pretending otherwise would be a promise this layer
cannot keep.

### A decision: what a node trusts is a second grant

The other list was never about time. Pinning a signing key, minting an
invitation, holding a private key — those are not "drive this console", they are
"decide what this node trusts", and `manage` covers the first. Folding them in
would have made one grant mean two things, and an operator handing somebody the
console so they could restart a service would have handed them the choice of
what program the machine is allowed to become.

So there is a capability for exactly that — `govern`, granted by a human at the
target and taken back the same way, useless without `manage` because `manage` is
what carries the call. `MeshNode.trust_publisher` still says the only way a key
enters its list is an operator acting locally, and that is still true of a
*packet*; what changed is that a console two grants deep is now one of the ways
somebody is "at" a node.

What each of them covers:

| `govern` | Why it is not `manage` |
|---|---|
| `releases.trust` `untrust` `auto` `endorse` | which signing keys this node accepts a program from |
| `releases.apply` `publish` `install` | what program it becomes, and what it signs in its own name |
| `updates.install` `rollback` `send` | what program this machine becomes |
| `updates.mode` `trust` `untrust` | whose signature decides that, and whether a person is asked |
| `packages.trust` `subscribe` `install` | the same decision, reached through a record |
| `keys.*` (bar the overview) | private keys this node holds, and the passphrases over them |
| `invite.*` | who is let into its network — a credential, not a setting |
| `members.*` (bar `status`, `list` and `falls_with`) | who belongs to that network and who decides: signed with this node's key, binding on every member |
| `trust.*` | which roots it accepts, whose memberships and grudges it drops, whose word it counts |
| `apps.permit` `grant` `forget` | what an app may do here (`grant` is `permit` under its older name) |
| some settings of `config.save` | the same decisions under a setting's name, below |

**A setting is classified like an operation.** `config.save` is one operation
over the whole file, and while it asked for `manage` alone, `release_quorum`,
`release_auto_publish` and `update_branch` were the first two rows of this table
through another door. So `MANAGED` (`src/control/modules/settings.py`) names the
settings `manage` may write; every other one — those three, `updates` (what
installs with nobody asking), `no_abuse_gossip`,
and what opens or moves the door the node is managed through (`console_host`,
`console_port`, `no_tls`, `connector_port`) — needs `govern`, and so does one
added tomorrow until somebody classifies it. What counts is what *changes*: a
form sends every field back, and leaving a value alone takes no right. A refused
save applies nothing, names the settings in `detail.rejected`, and `config.get`
answers `editable: false` for them to a console that may not write them. An app
is asked for the permission that names the decision instead: `control.updates`
for the first three and `updates`, `control.trust` for the gossip. `launch` and the other
file-only settings are nobody's to write from here, whatever they hold.

**What the settings page is told beside the values** (`config.get`):

| Field | What it says |
|---|---|
| `restart_needed` | the settings the file holds and the running node does not follow. Also in `node.state`, so it is asked of the node and a page that reloads still shows it. Emptied by a restart, or by putting the value back (`src/control/in_force.py`: the values this process runs with, compared with the file) |
| `fixed_by_launch` | the settings the command line gives. They win over the file at every start, so they are shown as they are, `editable: false`, never wait for a restart, and a save that changes one is a `conflict` with `detail.fixed_by_launch` |
| `revision` | an opaque digest of what was read, to hand back as `config.save`'s `revision` |

**Two pages, one file** (`src/control/revision.py`). A `config.save` that
carries a `revision` is refused as `conflict` when one of the settings it
*changes* has moved since: `detail.conflicts` is `[{name, value}]` with the
value now in the file, `detail.revision` the one to try again with. Nothing is
written then; settings nobody else touched go through. A digest per setting
rather than a counter: it names what moved, needs no memory, and outlives a
restart. One save at a time, from the look to the write.
Without a `revision`, a caller that names most of the form is a page from
0.4.123 or before, which sends every field back: it is refused where it would
put back a value this process has seen replaced. The limit of that: what was
replaced before the last restart is not known. A caller naming a setting or two
(`nmeshctl config save`) means it, and is taken at its word. A page sends
`revision` only when `config.get` gave one — an older node refuses an argument
it did not declare.

**`reachable`** in `node.state` is `{"ok": true|false|null, "why": code}` — can
another node open a connection to this one? Read off the same snapshot as the
details under it (`modules/node.py:reachable`, which lists the codes). `null`
is "nothing says": a listener nobody has tried is not a closed door.

**The older routes outside the plane ask for the same.** `/api/app/publish` and
`/api/store/publish` sign in the node's name; the relay reaches them by path, so
the console holds a replayed call to `govern` there itself
(`webconsole._GOVERN_ROUTES`).

`store` stays on `manage`, and the distinction is worth stating: installing a
**node release** replaces the code this process is running, while installing an
**app** writes a directory and starts something beside it. Managing a machine is
managing its apps. It is not choosing its program.

A passphrase now travels, and that is a real change rather than an oversight.
It crosses inside the mesh session (ML-KEM-768, AES-256-GCM) to a node whose
operator granted `govern` deliberately, and it is the only way "install this
release on that machine" can be a thing an operator does from where they are.
An operator who does not want that grants `manage` and not `govern`, which is
the whole reason the two are separate words.

## The channels

`src/control/channel.py`. `send(frame) -> frame`, and `call()` written once on
top of it so a Python caller and a browser take the same path through the same
validation.

* `LocalChannel(plane, origin)` — the plane in this process.
* `RefusedChannel(code, message)` — one that answers a refusal and nothing
  else, for a request whose *target* is already wrong. A node id that is not one
  used to fall through to "this node", which would have run a restart or a
  configuration on the **wrong machine**; handing back a channel rather than
  special-casing the caller keeps every path on the rule that something always
  answers, and answers a frame.
* `RemoteChannel(node_hex, relay)` — the same channel, pointed elsewhere. The
  relay is **injected, never imported**: this package knows nothing about the
  fleet app, about HTTP, or about how a frame reaches another node. Today it is
  `WebConsole._control_relay`, which hands the frame to the `manage` capability.

Neither ever raises. A relay that fails is `unavailable` ("the message did not
get there"), which is not the same as the far node refusing, and an operator has
to be able to tell them apart.

### The status describes the console you asked; the frame describes the node you asked about

`POST /api/control` answers a *local* frame with the status its code maps to,
and a *relayed* one with **200 carrying whatever the far node said**. That is
not cosmetic: every client here reads an HTTP 401 as "this console signed me
out", so a managed node dropping our session used to sign the operator out of
their own console. Now that arrives as `{"ok": false, "code": "unauthorized"}`
and the page asks for that node's password again. A refusal the far plane made is
handed on as it is, whatever status carried it, so its `detail` and `id` survive;
only a failure of the pipe itself is phrased here.

## Calling it from Python

```python
context = control.Context(node=node, config_path=path, apps=host.overview,
                          changes=book)
plane = control.build(context)                 # every built-in module
control.LocalChannel(plane).call("node.state").raise_for_refusal()
```

`Context` is deliberately narrow: the node, a bridge onto its loop, the
configuration file, the change book. **Not the console** — an operation that
could see which channel carried its request would sooner or later behave
differently depending on who asked.

`Context.call` is a *thread-side* door: it marshals onto the node's loop and
waits. Calling it **from** that loop is refused immediately with a sentence
naming the fix, because waiting there is a freeze that reads as "the console is
slow" and says nothing about where it is. `Context.ask` is the same call phrased
in the plane's vocabulary (a node that is stopping or slow is `unavailable`; a
call that ran out of time says it may still be going on), and
every module goes through it so that "the node is stopping" reads the same
whichever operation the operator happened to press.

## What is on the plane, and what is not yet

The console still serves its older routes. They are **not a second
implementation**: a migrated route is a thin adapter (`_from_plane`) that asks
the plane exactly what a frame would and unwraps the answer into the shape that
route always had — so a script, a runbook `curl` or a page nobody has rewritten
keeps working, with one implementation behind it.

| Module | Operations | Older route |
|---|---|---|
| `node` | `state` `list` `ping` `ping_node` `speedtest`~ `forget` `rootcert` `restart` `retry`~ | `/api/state`, `/api/nodes`, `/api/ping`, `/api/ping/node`, `/api/nodes/forget`, `/api/rootcert`, `/api/restart`, `/api/peers/retry` |
| `trust` | `add`\* `untrust`\* `revoke`\* `forgive`\* `accept_change`\* `witness`\* | `/api/trust`, `/api/trust/*` |
| `network` | `probe` `recheck` `balance` `mlo` `punch` `udp` `listen` `unlisten` | `/api/reachability/probe`, `/api/net/recheck`, `/api/addressing/*`, `/api/mlo`, `/api/punch`, `/api/udp`, `/api/listen`, `/api/unlisten` |
| `config` | `get` `save` `profile` | `/api/config` |
| `transports` | `options` `save` | `/api/transports` |
| `trace` | `status` `set` `export` | `/api/trace`, `/api/trace/export` |
| `logs` | `status` `set` `query` `since` `sources` | — (new) |
| `alerts` | `list` `ack` `drop` | — (new) |
| `pseudo` | `get` `search` `save` `lookup`~ | `/api/pseudo` (`?q=`, `?wide=1`) |
| `control` | `catalogue` `changes` | — |
| `jobs` | `start` `poll` `list` `forget` | — (new) |
| `apps` | `catalogue` `call` `list` `set` `grant`\* `permissions` `permit`\* `forget`\* `token`° `api` | `/api/app-api`, `/api/app-call`, `/api/apps/*` |
| `releases` | `overview` `check`~ `apply`\*~ `publish`\*~ `install`\*~ `trust`\* `untrust`\* `auto`\* `endorse`\* | `/api/releases`, `/api/releases/*`, `/api/update/check`, `/api/update/apply` |
| `updates` | `status` `check`~ `install`\* `rollback`\* `send`\* `mode`\* `keys` `trust`\* `untrust`\* | — (new) |
| `packages` | `search` `held` `entry` `lookup`~ `describe`~ `install`\*~ `trust`\* `subscribe`\* | `/api/packages`, `/api/packages/<id>`, `/api/packages/*` |
| `keys` | `overview` `create`\*~ `adopt`\*~ `offer`\*~ `accept`\*~ `refuse`\* `forget`\* | `/api/keys`, `/api/keys/*` |
| `store` | `overview` `list` `install` `update` `uninstall` | `/api/store`, `/api/store/catalog`, `/api/store/installed`, `/api/store/install|update|uninstall` |
| `transfer` | `kinds` `fetch`~ `take` `offer` `put` `commit`~ `drop` | `/api/packages/<id>/download`, `/api/app/publish`, `/api/store/publish` |
| `join` | `read` `start` `status` | — (new) |
| `invite` | `create`\*~ `list`\* `withdraw`\* `hosts`\* `set_hosts`\* | — (new) |
| `members` | `status` `list` `create`\* `adopt`\* `leave`\* `ban`\* `unban`\* `accept`\* `falls_with` `authority`\* `commit`\* `forget_commit`\* | — (new) |
| `web` | `routes` `request`° | — (new) |

`join.start` answers before anything was dialled: `{"ok": true, "running": true}`
is neither a success nor a failure, and `join.status` says how it ends
(`running`, then `ok` or `why`). A text that cannot be used is an answer too —
`{"ok": false, "why": …}`, with `why: "confirm"` when a mistake was corrected in
a short code: show `text`, and send the same again with `confirmed` once somebody
said yes. `invite.create` refuses as a `conflict` with `detail.why`. Every `why`
is a key each interface has a sentence for (`mesh/invites.py`,
`proto2/codes.py`; the terminal's are `WHY` in `scripts/nmeshctl.py`).

`\*` needs the fleet's `govern` capability as well as `manage`. `~` travels as a
**job** — `jobs.start` hands back a ticket, `jobs.poll` answers what became of
it — because it declares more than `REMOTE_BUDGET` and the relay cannot hold a
call open that long. `°` leaves this machine only for a console holding the
fleet's `full`, and there are exactly two: `apps.token` (the credential an app
connects with — the connector listens on this machine only) and `web.request`
(the routes chat's and fleet's pages call — a managed node is not a jump host
unless it granted `full`, which is the grant that says it is). **Nothing else
is local-only**, and `tests/test_control_plane.py` asserts it operation by
operation.


### What is still not on the plane

Everything the plane declares now travels. What is left outside it is a shorter
list than it used to be, and each entry is outside for a reason that is not
"nobody got to it yet":

* **Login, and the console password.** How a session begins, and that door's own
  key rather than the node's state. A managed node's password is typed once, by
  the operator, into their own console (`/api/remote/connect`); `passwordless`
  is the grant that replaces even that.
* **Bytes.** Publishing an app or a release's files, downloading a package, a
  chat file, an avatar. A control frame is capped to fit `fleet.CONSOLE_REQ_MAX`
  (24 kB) and a reply to `CONSOLE_RESP_MAX`; a 64 MB upload is not a sentence,
  and cutting it into frames would be a transport written twice. The fleet app
  already carries files to a machine you manage, and that is where it belongs.
* **Chat and fleet's own page surfaces.** Relayed by path, each behind a grant
  of its own: chat's with `apps`, fleet's with `full` — the one grant that
  makes a managed node a jump host. What those apps choose to expose *as
  operations* travels on the plane like everything else.

The path relay (`console_path_refusal`) therefore still governs the older routes
that have not moved, and shrinks as they do. The rule to hold on to: **a route
that moves onto the plane loses its prefix-based remote permission and gains a
declared one.**

## The apps are on it too, and they declare their own reach

An app already declares its operations (`src/app_api.py`); `apps.call` puts that
surface on this channel, so an app can be driven on a node somebody manages
rather than only on the one serving the page. **Two gates, and they are not the
same gate:**

* the plane's own `remote` on `apps.call` — may a remote console reach the app
  surface at all;
* the app's per-operation `remote` — which of its operations that console may
  then call. Unless that console holds the fleet's **`apps`** (or `full`)
  grant: then every operation the app declares is reachable, which is what that
  grant was asked for and given.

Both default to no. So an app added tomorrow is unreachable from a distance
until its author writes down what may travel or a human grants `apps`, and the
enforcement is in one place: the plane, which is the layer that knows who is
asking. An app never has to work that out for itself.

The question `_reachable` asks is "is this one of the consoles that carry
apps?", never "is this the plain remote one?" — the second was the gate once,
and its `else` let a console holding `govern` reach every operation chat kept
at home. `govern` decides what a node trusts and says nothing about its apps.

The built-in apps declare almost nothing. Chat declares none — somebody else's
conversations were never part of managing their machine. Fleet declares
`relation` only: a read of this node's own ledger, which is what an operator
managing it needs to see, while `enrol`, `request` and `invite` each *act*
through this node's identity towards another, and a node one operator manages
must not become a way to reach the nodes it manages.

This closed a real gap rather than only tidying one. `/api/chat/*` was refused
by the relay, but `/api/app-call` was not — so an operator managing a node could
reach chat's declared operations on it (adding a contact to *their* address
book) through a route the denylist did not name. The permission is now on the
operation, where a new route cannot slip past it.

## Apps that declare nothing: the `web` module

Chat's and fleet's pages call routes nobody declared as operations. Rather than
write each one again, `web.routes` reads them **from what the browser is sent** —
the page's script bundle, scanned for its `api(...)` calls and the method of each
(`src/app_web.py`) — and `web.request` calls one exactly as listed, replayed over
the loopback against this console under a session that lives for that one call.

`web.request` is one of the two operations that **do not leave this machine**
short of `full` (`°` in the table, with `apps.token`): a managed node is not a
jump host, and a remote console reaching chat's and fleet's page surfaces would
make it one — which is exactly what `full` was granted for. A console holding
only `apps` reaches chat's routes by path instead (`console_path_refusal`), and
never fleet's. An app reaches `web.request` only with `control.appweb`.

## The internal API, listed

`apps.api` answers every operation this node exposes — the plane's, the apps',
and the page routes — with how it is reached, the permission an app needs, any app
modding it, and the MCP tool it becomes. It is what *Advanced → Developer* shows and
the same derivation the MCP app's tools come from (`Docs/Apps/mcp`), so the two
cannot disagree.

## Two changes to what the API answers

* A refusal is one shape everywhere: `{"error": "…"}` plus whatever `detail`
  the module attached, and the status from the code. `/api/nodes/forget` used to
  answer `{"ok": false}` for a node it did not know; it now answers
  `{"error": …}` with the same 404, and a malformed id is a 400 rather than a
  404 (it is not a node identity at all, which is the caller's mistake rather
  than a node we have never heard of).
* `/api/app-call` answers **404** for an operation that does not exist — an app
  that is not running, or a name nobody declared — where it used to answer 400
  for both that and a malformed call. Naming nothing at all is still 400: an
  operator reading a 404 would go looking for a missing app rather than at what
  their client sent.
* `/api/pseudo?q=…&wide=1` maps to `pseudo.lookup`, `?q=…` alone to
  `pseudo.search`. They were one route with two costs, which meant one ceiling
  for both — the cheap question inherited the expensive one's timeout, and
  neither could be given one that fitted the relay.

## The bounds, and where they come from

| Bound | Value | Held against |
|---|---|---|
| `frame.MAX_FRAME` | 24 kB | `fleet.CONSOLE_REQ_MAX` — exactly it, because the largest real request is a certificate on its way to being trusted |
| `frame.MAX_REPLY` | 512 kB | `fleet.CONSOLE_RESP_MAX`, `fleet_console.READ_MAX` |
| `plane.REMOTE_BUDGET` | 15 s | `fleet_console.CALL_TIMEOUT` (20 s), `fleet.CONSOLE_TIMEOUT` (25 s) |
| `plane.MAX_MODULES` / `MAX_OPERATIONS` / `MAX_PARAMS` | 32 / 32 / 12 | the declaration cannot itself be an attack |
| `params.MAX_LINE` / `MAX_KEYS` / `MAX_VALUE` | 1024 / 64 / 512 | an argument cannot become a payload |
| `params.MAX_HEX` | 20000 | a certificate (about 14 kB of hex) and no more |
| `params.MAX_PASTED` | 16 kB | a pasted invitation, 8192 characters of its own, inside its e-mail |
| `params.MAX_NODES` | 256 | machines named in one call; a frame carries no more |
| `params.MAX_SECRET` | 512 | a passphrase, which is the one field never trimmed |

`tests/test_control_plane.py` asserts the first three pairs, and that **every**
remotely-reachable operation's ceiling fits the budget. A comment would have
drifted the first time somebody changed the relay.

## The browser's half

`src/webassets/channel.py`, shipped in every page bundle right after `ui.JS`.

```js
await CHANNEL.call("node.state");                    // the answer, or a throw
const {ok, error, detail, data} =
      await CHANNEL.ask("config.save", {settings});  // refusal painted in place
CHANNEL.has("node.retry");                           // draw the button, or do not
```

`{local: true}` forces one call to this node whatever is being driven — a view
mounted inside a local app needs it, because "what is my link to this person" is
*this* node's question. `CHANNEL.operations()` reads the catalogue once per
context (`CONTEXT.epoch` invalidates it), which is what lets the node view drop
the Retry button when the node being driven will not answer it.

# Installing and updating — one signed package, versions side by side

How a node gets its next version, from any source, and how it gets the last one
back. The operator's view is [`../Updates/guide`](../Updates/guide).

Five rules, and everything below follows from them:

1. **One package, whatever the source.** GitHub, the mesh and a USB stick carry
   the same bytes and the same signatures. Where it came from proves nothing.
2. **Beside, then at once.** A version is unpacked, given its environment and
   tried next to the running one. Installing is replacing one symbolic link.
3. **Running is not having worked.** A version is proven once it stayed up *and*
   got back on the mesh, if the node was on it before.
4. **A version that failed is never installed again without a person.**
5. **The account that runs the node does not own the program**, wherever the
   machine has a root to own it.

## The package

Two files. `nmesh-<version>-<platform>.nmpkg` is the **artifact**; `nmesh-<version>.json`
is the **envelope** that says which bytes are good and who says so.

```
envelope = {"manifest": "<JSON text, exactly as signed>",
            "signatures": [{"key": "<ML-DSA-65 public key, hex>", "sig": "<hex>"}, …]}
manifest = {"format": 2, "name": "nmesh", "version": "0.5.0", "ts": 1798000000,
            "notes": "…", "python": "3.10",
            "artifacts": [{"platform": "any", "size": n, "sha256": "<hex>",
                           "piece": 65536, "pieces": ["<sha256 hex>", …]}, …]}
```

- **Signed**: `b"nmesh-release-v2\0" + manifest text as UTF-8`. The text is carried
  as it was signed and never re-serialised. Unknown manifest keys are allowed (a
  later version may add one), an unknown `format` is refused. Each signature
  stands alone, so a second person signs a file the first one sent them. One key
  counts once; a signature that does not verify makes the envelope invalid. An
  envelope nobody signed can be read, and is accepted by no key. The envelope
  itself holds these two fields and nothing else.
- **Platform**: `any`, or `<system>-<machine>` such as `linux-x86_64`. A node takes
  its own platform's artifact, else `any`, else says the release has none for it.
  This is what will carry a compiled core.
- **`python`** is the oldest Python the version starts on: 3.10 while `src/compat.py`
  carries what that one lacks. A node with nothing new enough refuses the release.
- **Pieces** let a download be checked, resumed and shared out as it goes. The
  piece size is a power of two from 64 KiB up, the smallest that gives at most
  128 pieces.
- **The artifact** is a deterministic `tar.gz`: sorted paths, no times, no owners,
  mode 0755 for what is executable in the source tree and 0644 for the rest,
  regular files only. Every entry has the one ustar header the builder writes,
  compared byte for byte, so a link, a device or a tar extension is refused with
  the rest. Paths are ASCII, at most 16 deep, and never collide where case does
  not count. **Any top-level name is allowed** except the reserved
  `data`, `versions`, `envs`, `current`, `previous`, `keys.json`, `state.json`,
  `nmesh.conf` and names starting with a dot (`.gitignore`-style files are not
  shipped): the package decides what it contains, not the version that installs it.
- The tar is the same on every machine; its **compression** depends on the zlib
  that made it. Whoever rebuilds a release to check it compares the files, not
  only the digest (`nmesh_release.py sign --verify-tree`).
- `version` must equal `__version__` in the artifact's `src/version.py`.

Limits: envelope 48 KiB, 4 signatures, 16 artifacts, artifact 64 MiB packed and
256 MiB unpacked, 16384 files, notes 4000 characters. A signature with its key
takes 10.5 KiB and a list of 128 pieces 9 KiB, so the envelope's own limit is
usually the first one met.

### Making one

`scripts/nmesh_release.py`. A tag makes `release.yml` attach the artifact and
`nmesh-<version>.manifest.json`, the **unsigned** manifest: CI holds no key.
Each person then runs `sign` on their own machine, which shows what is being
signed and, given a checkout of the tag, proves the artifact holds those files
and nothing else. The first signs the manifest, the second signs the envelope the
first produced, and `nmesh-<version>.json` is uploaded. Until then the release
has no envelope and no node takes it.

| | |
|---|---|
| `keygen --out FILE --name N` | a key encrypted under a passphrase; prints its line for `release-keys.json` |
| `pack --out DIR` | artifact and unsigned manifest, from a checkout with nothing uncommitted |
| `sign FILE --key K [--verify-tree DIR] [--artifact A]` | adds one signature |
| `verify ENVELOPE [ARTIFACT…]` | who signed, and whether that counts here; exit status 0 only if an accepted key did |

### Whose signature counts

`scripts/release-keys.json` in the running version names the project's keys;
`<prefix>/keys.json` holds those the operator added. Both have the same form:
`{"keys": [{"name": "…", "key": "<hex>"}]}`. A key arriving over the network can
be shown, never added.

| | needs |
|---|---|
| a person installs | one accepted key |
| the node installs on its own (`updates = auto`) | **two different** accepted keys, a newer version, not one refused here |
| no key is accepted here at all | nothing can be verified: only a person, with an explicit "unsigned", from the project's page or a file, never from a neighbour, and never where root owns the program |

In a system install `person` is the node's word, because the console is the node's.
A node somebody took over can therefore claim it: it can have any version signed
**once** installed, and by going back first, one older than the version it ran.
It can never have anything installed that no accepted key signed.

An installation always moves to a **newer** version. Going back is a different
operation, and only ever to `previous`.

## On disk

```
<prefix>/
  start.sh, boot.py          stable entry points, see below
  versions/<version>-<12 hex of the artifact's sha256>/     whole trees, never modified
  envs/<16 hex>/{venv,oqs}   Python packages and liboqs, shared by versions that need the same
  current -> versions/…      what runs
  previous -> versions/…     the last version that was proven before it
  state.json, lock, keys.json
<data>/update/               what the node may say: request.json, package/, confirmed, stopped, gave_up
```

An environment is named by the digest of `scripts/requirements.lock` (of
`requirements.txt` in a tree without one), `scripts/liboqs.lock`, the Python minor
and the machine. The tree's own `start.sh` builds it, in place, because a
virtualenv cannot be moved. `.env` in a version directory is the link to its
environment. A version whose dependencies did not move costs
no installation; one that adds a dependency gets its own environment.

A version directory is complete once it holds `.ready`, written last. Anything in
`versions/` or `envs/` without it is a leftover, removed by the next step. Kept:
`current`, `previous`, and nothing else. `.ready` is also the first thing removed.

### Who owns what

| | program and `state.json` | data | who runs the step |
|---|---|---|---|
| **system** install (`sudo ./install.sh`) | root, read-only for the node | the node's account | root, before each start (systemd `ExecStartPre=+`; OpenRC and launchd: the wrapper `<prefix>/service`) |
| **personal** install, Termux | the same account | the same account | `start.sh`, before each start |

Same code in both. In a system install the node can only leave a request; root
reads it as hostile input (no links followed, regular files, bounded) and checks
the signatures itself against keys the node cannot write. It copies the package
under `<prefix>` first and checks the copy, and tries a version as the node's
account.

## The step: `boot.py step --prefix P --data D`

Runs before every start, standard library only, and **never prevents a start**:
whatever goes wrong is printed and the current version starts. In order, under
`<prefix>/lock`:

1. **Settle.** If a trial is open: `confirmed` naming this version closes it; a
   `gave_up` or `MAX_TRIAL_BOOTS` (3) starts already counted goes back. A `stopped`
   note takes the last start off the count.
2. **Go back**, when decided: `current` → what `previous` names, the failed
   version into `refused` with the reason, trial closed.
3. **Serve a request**, if there is one: `install` or `rollback`. The request is
   removed first, so a request that kills the step is not retried; `last` says
   "it was interrupted" until there is something better to say.
   `install` = verify, unpack, environment, try, switch, open a trial. A request
   that fails leaves a readable reason in `state.json` and changes nothing.
4. **Count** this start, if a trial is open.
5. **Repair** the environment if `cryptography` no longer loads in it: a
   distribution upgrade took its Python away, or a repair was cut. The old one is kept until the new
   one is there.
6. **Clean** leftovers.

`<prefix>/.room` is 256 KiB set aside: given back when `state.json` cannot be
written, so a full disk does not keep a version that fails, and made again after.

It exits with 0, 10 (a trial is open) or 11 (it just went back). A stage that
fails is said and does not stop the next.

`state.json` is the only record of a decision, and it is written before the
links move:

```
{"format": 1,
 "trial": null | {"id", "version", "from": "<id>", "boots": n, "needs_link": bool, "at": ts},
 "refused": [{"id", "version", "reason", "at"}],          newest 16
 "last": {"action": "install|rollback", "version", "outcome": "trial|proven|rolled_back|failed", "reason", "at"},
 "switch": null | {"current": "<id>", "previous": "<id>|null"}}
```

**The switch.** `switch` names where both links must point. It is written together
with everything the decision changes (`trial`, `refused`, `last`), then each link is
replaced by a rename, then `switch` is cleared. A step that finds `switch` set finishes it. So a power cut at any
instant leaves the old version or the new one on trial, never a half.

**Trying** a version (`preflight`): its own environment runs its own
`scripts/nmesh_node.py --help`, as the node's account when the step is root.

**During a trial** a person may install another version. `previous` stays the last
proven one, and the version abandoned goes into `refused`. Whoever goes back, on
purpose or not, has no `previous` left until the next version is proven; a first
installation has nothing to go back to and opens no trial. A package that verified
and then failed to install (its environment, the try) is refused too.

**The files between them**, in `<data>/update/`, are JSON with `"format": 1`:
`request.json` holds `action`, `version`, `person`, `unsigned`, `needs_link`;
`package/` holds `envelope.json` and `artifact.nmpkg`; `confirmed`, `stopped` and
`gave_up` name the `id` of the version that speaks, and `gave_up` a `reason`. A
note naming another version than the one on trial counts for nothing.

**The node's part.** It confirms after `HEALTHY_AFTER` (120 s) up, and, when
`needs_link` is set, once it holds an authenticated link; after `LINK_WITHIN`
(30 min) without one it gives up and restarts. `needs_link` is whether the node
had a link when the installation was asked for, by a person or not.

**Personal installs** prepare the version (verify, unpack, environment, try)
while the node still runs, and only then restart: the step finds it `.ready`. A
system install prepares at the restart, which takes seconds unless a dependency
changed.

A stop on purpose is a signal or a restart that was asked for. A start that failed
stops in the same order and says nothing: noted as a stop, a version that crashes
would be started for ever.

**With nothing to restart it** (a terminal), `start.sh` stays as the parent while
a trial is open and starts the node again when it dies, so three failures end in a
rollback there too. It sets `NMESH_WATCHED=1`: such a node exits with 85 to be
started again; without it or a service manager, a node replaces itself with
`<prefix>/start.sh`. `start.sh` is `scripts/entry.sh`; it and `boot.py` are brought to
the current version's once that version is proven, never before.

### From the layout before

A tree installed by an older version has its files directly in `<prefix>` and
`.venv`, `_oqs` beside them. The first step or `install.sh` of this version
**adopts** it: the tree is copied to `versions/<version>-legacy`, its `.venv` and
`_oqs` are linked from `envs/legacy`, `current` points at it, and `<prefix>/start.sh`
becomes the stable one. An old service unit calls `<prefix>/start.sh` and needs no
change. That first step is the root `start.sh`'s: an update made by an older version
leaves the new tree on the *old* trial (`src/boot_guard.py`), which must end first,
with the tree still where that guard can put the other one back. So
`src/boot_guard.py`, the part of `start.sh` that calls it and `clean_stop` stay for
as long as a node may arrive from 0.4.x: they are what puts such a node back. The
first start after it converts, and a node restarting itself goes through `start.sh` for it.

Keys pinned for this node's own program become `keys.json`.
`sudo ./install.sh` then turns an old system install into a root-owned one.

In a system install the old tree was the node's to write, so root runs nothing of
it: it is started and gone back to as the node's account, but a package cannot be
checked from it, and only `install.sh` leaves it. For the same reason the pinned
keys are listed there and not carried over: a person adds them again. A `.git` in
`<prefix>` means a person's checkout: the step does not adopt it, and never deletes
its files. When the last legacy version goes, the old files, `.venv` and `_oqs`
of any other prefix go with it.

## The commands

| | |
|---|---|
| `nmeshctl update` | look, show the version, its signers and notes, ask, install, wait, say how it ended |
| `nmeshctl update --file F` / `--check` / `--yes` / `--unsigned` | from a file / look only / do not ask / see above |
| `nmeshctl update --all` | every node that granted this one `manage` and `govern`, one at a time, this one last; stops at the first that does not come back proven, and names those that did not grant `govern` |
| `nmeshctl update --review [ZIP]` | install nothing: what it changes, and all of it as a zip |
| `nmeshctl rollback` | back to `previous` |

Operations, for the console and Fleet alike: `updates.status`, `updates.check`,
`updates.review {version}`, `updates.changes {at?}`,
`updates.differences {path}`, `updates.install {version, confirm, unsigned?}`, `updates.rollback {confirm}`,
`updates.mode {mode}`, `updates.keys`, `updates.trust {key, name, confirm}`,
`updates.untrust {key_id, confirm}`, and `updates.send {part, at, data, last}`, which
carries a file in slices (`envelope`, whose last slice is answered with the artifact
wanted, then `artifact`).

They are `src/update_service.py`'s, which the launcher creates. `src/node.py` knows of it
only which keys count (`update_keys`), for what neighbours announce. `install` and `rollback` answer that they have begun, and `status`
says how it goes: the work takes minutes and ends in a restart, which `run` shows by
changing. One operation at a time. A refusal carries a stable code in `detail.why`,
a failure under way in `error`.

`updates = manual|auto` is a setting, and needs `govern`. In `auto` the node looks at
its start and every `update_check_minutes`, GitHub at most hourly, and waits a random
time up to 15 minutes before installing.

A **source** has `name`, `every`, `latest() -> envelope | None` and
`artifact(release, info, dest_path, progress)`. The best signed offer wins, never the
highest number: a stranger's 99.0.0 does not hide a release that counts.

`updates.status` answers:

```
{"version", "state": "proven|trial|rolled_back|failed", "reason",
 "previous": "<version>|null", "can_rollback": bool,
 "mode": "manual|auto", "owner": "node|system", "can_restart": bool,
 "available": null | {"version", "notes", "source": "mesh|github|file",
                      "signers": [{"key_id", "name", "accepted"}], "unsigned": bool,
                      "can_install": bool, "why": "<code>", "reason": "…"},
 "refused": [{"version", "reason", "at"}], "progress": null | {"done", "total"},
 "review": null | {"version", "current", "files", "plus", "minus", "flagged"},
 "busy": "" | "check|review|download|install|restart", "error": null | {"code", "reason", "at"},
 "blocked": "" | "<code>", "blocked_reason": "…", "checked_at": ts, "run": "<hex>"}
```

Each `reason` that is one of the node's own sentences is named beside it, in `said`, for
a page in another language (`src/control/said.py`): a new sentence in
`update_service.py`, `boot.py`, `release_transfer.py` or `release_keys.py` needs its row
there and its words in the seven catalogues, or `tests/test_said.py` fails.

`blocked` is why nothing can be installed here at all: `container`, `checkout`,
`loose` (a copy nobody installed), `old_layout`, `no_data`, `data_elsewhere` (the
step reads another directory than the node writes), `by_hand` (root installs when the
service starts, and no service started this node). `available.why` is `no_key`,
`unsigned` (a person may, by saying so), `unsigned_system`, `platform`, `python`, or
`refused` (it failed here; a person may insist).

`nmeshctl keys add` run by root where root owns the prefix writes
`<prefix>/keys.json` itself (`src/release_keys.py`): what root runs is not decided
through a console.

## What `install.sh` adds in a system install

Where a wrapper starts the node it takes the step as root, then becomes the node's account: OpenRC's
`supervise-daemon` starts its command again without going through `start_pre`, and
launchd has no such hook. The step runs with root's own `HOME`, never the node's:
pip, git and cargo take settings, and code to run, from there. `install.sh` refuses
a prefix that anybody but root could replace, checks every directory above it, and
removes whatever an older layout, which the node could write, already named like
something root is about to trust.

The settings are data: `nmesh.conf` is in `<data>`, with a link at
`<prefix>/nmesh.conf`; `<prefix>/data` is a link to `<data>`.

A container is neither: an image is one version, nothing in it runs the step, and
it is updated by replacing the image. The node runs as `nmesh` there too
(`docker/entrypoint.sh`).

## Reading a version first

A person decides from what a version changes, before anything of it runs, whoever
signed it. `updates.review {version}` fetches it to `<data>/update/review/`, apart from
what is installed or served, and lays it beside the running program
(`src/release_review.py`). `updates.changes {at}` lists the files, 200 at a time, and
`updates.differences {path}` gives one file's diff, its first 128 KiB. The whole is a
zip: `transfer.fetch` kind `review`, `nmeshctl update --review FILE.zip`, or the
console. What was read is what is then installed: the same bytes, not fetched again.

```
REVIEW.md       instructions for whoever reviews it, a language model included
current/        the program that runs
proposed/       the version to judge
diff/           one file for each that changed
changes.json    {"mine", "theirs", "notes", "signers",
                 "changes": [{"path", "kind", "plus", "minus", "flags"}]}
```

Both programs are hostile until read, so:

- Characters that draw nothing or reorder a line are written `<U+202E>` in `diff/`.
- `flags` says where to look: `binary`, `compiled`, `hidden`, `long`, `sensitive` (decides
  trust, or runs early), `unaligned`, and `obeyed`: a file that coding assistants follow
  when they open a directory (`AGENTS.md`, `CLAUDE.md`, dot directories). Those are
  stored under another name in the zip, so that the reviewer's own tool does not obey
  the text it is judging.
- Nothing in the zip is executable, and nothing in it is run.
- Two texts can be made so that lining them up takes for ever. The comparison runs in
  a process of its own, stopped after two minutes, then done once more without lining
  up: every file is then shown as all removed, all added.

A review helps a person decide. It proves nothing: a hidden back door can escape a
model as it escapes a reader, and the instructions say so. Reading needs `manage`;
accepting and installing need `govern`, as before.

## Between nodes

`src/release_transfer.py`, `MeshSource`, over the links `src/mesh/releases.py` gives it.
A node keeps the envelope and artifact it runs (`<data>/update/package/`), checks them at
its start and serves both; one whose version came unsigned, or from a checkout, has
nothing to serve. A download takes slices from several linked nodes at once.
It speaks to **linked** nodes that announced the feature `release2`, one hop: what
says who sent a message is the authenticated link, never an address in a packet,
so an answer cannot be aimed at a third party. A release crosses the mesh because
each node that takes it serves it in turn. A node none of whose neighbours holds
the artifact gets it elsewhere.

### The messages

Integers are big-endian, digests are the 32 raw bytes of a SHA-256. Anything of
another length or value is refused, and counted against the link it came on.

| type | payload |
|---|---|
| 0x38 `RELEASE2_ANNOUNCE` | `holds(1) ‖ envelope digest(32) ‖ artifact digest(32) ‖ version` (ASCII, at most 64). `holds` is 1 with the digest of the artifact the sender holds, else 0 with zeros |
| 0x39 `RELEASE2_ASK` | `number(16) ‖ envelope digest(32)` |
| 0x3A `RELEASE2_SLICE` | `number(16) ‖ artifact digest(32) ‖ offset(4) ‖ length(4)`, length 1 to 48 KiB, inside the artifact |
| 0x3B `RELEASE2_ANSWER` | `number(16) ‖ status(1) ‖ data`, to either question |

`status` is 0 with the bytes asked for, 1 "busy" with how many milliseconds to
wait (4 bytes, read as 60 s when more), or 2 "not held" with nothing. The number is random,
used once, says which question is answered, and counts only from the node that was asked.

Version 1 used 0x1E to 0x20 for its releases, 0x2D to 0x2F for shared signing keys, and
the feature names `release` and `handover`. None of them is spoken any more, or ever
reused. The records of kind `core` it filed in the package directory are dropped on
arrival: a node on 0.4.x updates in its own way.

### Who has what

- An announcement is a hint. An envelope not seen yet is fetched from a node that
  announced it, must have the announced digest, and is read once by
  `release_package.parse`. Only then is it kept, and announced once to the linked
  nodes that had not said it. One node makes us fetch at most 12 new ones in 10 minutes.
- Kept: the newest 4 signed by a key accepted here, and **apart** the newest 2 by
  strangers, so that a stranger's never pushes one of ours out. A stranger's goes no
  further than the node it was told to. Of two envelopes of one release, the one more
  accepted keys signed stays. One that nobody signed is dropped.
- An announcement may be lost: it is said again after about 1 and 15 minutes, then
  never. Each new link is told what we hold and what a key accepted here signed.
- `version_shown_to` says which members may know: one that may not is told nothing, and
  its questions get "not held".
- Only what this node checked itself is held: `hold(envelope, artifact)` verifies
  the signatures and the file's digest. A file that changed since is no longer served.

### What a node publishes

`src/publication.py`. A node that puts a release out says so in a record of 5.5 kB
signed by its **identity**, so it cannot be denied. The keys that signed the release are
something else: they are in the envelope, and say who approves the program.

```
record = u8 1 ‖ net(32) ‖ pub(1952) ‖ u8 kind ‖ u32 day ‖ u8 place ‖ u16 n ‖ body(n)
         ‖ Sign(identity, "nmesh2 publication", H("nmesh2 publication" ‖ all before))
body   = u8 n ‖ version(n) ‖ release id(32) ‖ envelope digest(32)
         ‖ u8 count (1 to 4) ‖ count × KH(signer), in order              kind 1, a release
```

- A day (UTC) has places 0 to 3 for each kind. A record for another place, or a day more
  than one from now, is dropped without blame: a clock may be wrong. So nobody counts,
  and nobody argues about the count.
- To say more, a node must sign two records for one place. The two are the proof: a
  third node checks them alone, and nobody else could have made them. The same content
  signed twice is not one.
- The kind is signed and comes from a closed list; the number of places belongs to the
  version of the format. An unknown kind or version is never a fault.
- One function signs (`Desk.publish`). It writes the record to the disk before giving
  it, gives the same bytes for the same content, and signs nothing for two days when its
  notes are lost. A node restored from a copy learns its own later records back from
  whoever kept them (`Desk.adopt`).
- `Shelf` keeps what others published for 30 days, at most 1024 records. Past that, who
  takes most room loses their oldest.

### What a neighbour runs

Each end of a version-2 link tells the other which version it runs, in some 25 bytes of
the exchange: the version, and the first 16 bytes of the release's `id` when it runs a
signed release, since two publishers may use one number. It is sent once per link, only
to a member that proved who it is, and only if `version_shown_to` allows it. It is a
claim: shown to a person (the links of a node, in the console), never decided on, never passed on.

### Serving

One open file per artifact, at most 2 artifacts; only the slice asked for is read, in a
thread. A node may take 4 MiB/s and all together 8 MiB/s, one second of it at
once; past that, or with 32 answers already on their way to it, a node is told
"busy" and for how long. Past 64 it is told nothing: a refusal costs something too.

### Downloading

- Slices of 32 KiB, 1 to 16 at once from each of at most 8 sources. The window
  grows with each answer until answers start to queue (twice the best time seen), and
  shrinks on a loss, a timeout or a "busy". The wait for an answer follows the times
  measured, 0.25 to 60 s, and doubles while nothing comes.
- Nodes that said they hold the artifact come first. The others are asked too: one
  that restarted has lost what it was told, and "not held" settles it.
- A slice not answered is asked of whoever is free. A source that stopped answering is
  only given what another was asked too. With nothing new to ask for, what is slow to
  come is asked again elsewhere, from at most 3 sources at once.
- Each piece is checked as it completes, then written to `<dest>.part`. A slice of
  the wrong length, or a bad piece from one source, drops that source. A bad piece
  from several is fetched again whole **from one**: the good bytes say which of the
  others lied. Each source has 2 s for that, doubling once all were tried.
- After a restart, every piece of `<dest>.part` is hashed; those that match are kept.
  Nothing else is written down. The whole is hashed before it takes its name.
- Eight sources at most are asked at once. One that only ever says "busy" gives its
  place to the next.
- It fails after 5 minutes without one good piece, or 1 minute without a linked
  node to ask. Pieces not complete take at most 8 MiB.

Two limits. Eight linked nodes that ask and never read can take every answer this node
has under way, 60 s each: others then download from somebody else. And an envelope this
version cannot read is counted against who announced it, so another envelope format
needs another feature name.

## Apps are not updated here

An app has its own signers, its own list of whom the operator chose
(`src/app_publishers.py`, `<data>/publishers.json`) and its own watch
(`_app_watch_loop`, `src/subscriptions.py`). A key accepted for an app says nothing about
the program, and the other way round. See
[`routing.md`](routing.md#watching-an-app) and [`../AppStore/guide`](../AppStore/guide).

# FAQ — the failures people actually hit

The exact symptoms, what they mean, and the command that fixes them. Every
entry starts from the message you have in front of you.

For everything else: [`Docs/Setup/guide`](Docs/Setup/guide) (installation),
[`Docs/WebConsole/guide`](Docs/WebConsole/guide) (console),
[`Docs/Apps/fleet`](Docs/Apps/fleet) (remote management),
[`Docs/Architecture/gotchas.md`](Docs/Architecture/gotchas.md) (internal traps).

---

## Updates

### `sudo: The "no new privileges" flag is set, which prevents sudo from running as root`

**When:** you click **Update** on a managed node (the `update` capability).

**What is happening.** The systemd unit `install.sh` writes is hardened, and one
of its directives is `NoNewPrivileges=yes`. The kernel then refuses **every
setuid binary** for that process and all its children, permanently — and `sudo`
is one of them. The right to update does exist (the root wrapper, the sudoers
rule); it is simply unusable from that process. Two hardening decisions in the
same project were contradicting each other.

**The fix.** On the machine concerned:

```bash
sudo ./install.sh --allow-update        # from a checkout of your own
```

The unit is rewritten with confinement compatible with the right that was
granted, and the service restarts. Check it:

```bash
systemctl cat nmesh | grep -E 'NoNewPrivileges|ProtectSystem'
#   NoNewPrivileges=no
#   ProtectSystem=no
```

Since that fix, confinement **follows the grant**, and the grant is now the
default: a plain `./install.sh` gives the node its one root command and writes
the unit that lets it use it. `./install.sh --no-allow-update` removes the
sudoers rule *and* re-hardens the unit — the two choices can no longer be made
separately, whichever way round you want them.

So the entry above is now a symptom of an **older install**, or of one someone
deliberately locked down: re-running `./install.sh` at all is the fix.

**Why three directives and not one.** `NoNewPrivileges=yes` blocks `sudo`;
`ProtectSystem=full` mounts `/usr` read-only, so a package manager could write
nothing even if `sudo` worked; `PrivateDevices=yes` hides devices some
post-install scripts need. `PrivateTmp=yes` stays — it gets in nobody's way.

**Without restarting right now?** There is no workaround: the flag is set when
the process starts and the kernel never removes it. An update run by hand on the
machine (`sudo apt update && sudo apt dist-upgrade`) still works — that is your
shell, not the node's process.

**In a container.** The same message appears with
`--security-opt no-new-privileges` (sometimes set by default). Remove it, or
update the image rather than the container: a node running from an image updates
by pulling a newer image, and the console says so.

### "cannot self-update" on a node's card

The node answered that it cannot update itself. The exact reason is in the
refusal shown when you click Update. The three cases:

| Message | Cause | Fix |
|---|---|---|
| `no package manager this node knows how to drive` | unrecognised distribution (or a minimal image with no `apt`/`dnf`/`apk`…) | update the machine some other way; NMesh does not guess a package manager |
| `no sudo or doas on this machine, and the node is not root` | the node runs under an unprivileged account and nothing allows escalation | `sudo ./install.sh` on the machine (the grant is the default; `--allow-update` names it explicitly) |
| `NoNewPrivileges` | see the entry above | `sudo ./install.sh` |

### The node updates, then does not come back

After an update **of NMesh** (Settings → Updates) the node replaces its own
files and restarts. If it is managed by a service (`systemd`, OpenRC, launchd)
it comes back on its own and the console says so. Otherwise the old version is
kept: the post-update message gives the backup path.

---

## Installation & startup

### `PermissionError: [Errno 13] … '/…/node.key'`

The state directory belongs to root while the node runs under another account —
typically an installation done with `sudo` before the node had its own service
account. Run `./install.sh` again: it repairs ownership as it goes.

### `NMesh needs Python 3.11 or newer`

Install one beside the system's own — it does not replace it — with its venv
package, then run the script again; it takes the newest one it finds:

```bash
sudo apt install python3.11 python3.11-venv      # Ubuntu 22.04
sudo dnf install python3.12                      # RHEL, Rocky, Alma 8 and 9
```

A node **already installed** on Python 3.10 keeps starting, with a warning. Once
a newer Python is there its next start rebuilds the virtualenv on it, and keeps
the old one if that fails.

### I uninstalled: is my node gone?

Not without `--purge`. `./install.sh --uninstall` prints where the identity was
kept; run `./install.sh` again and the same node is back. Versions up to
0.4.123, uninstalled **without root**, did delete it.

### I lost the console password

On the machine:

```bash
sudo ./install.sh --reset-password      # from a checkout of your own
```

A new password is generated and printed **once**. This is deliberately the only
route: it requires access to the state directory, which is exactly the level of
privilege such a power deserves.

### I never had it — how do I reach a node I provisioned?

You do not need it. A machine deployed from *Fleet → Install on a new machine*
generates its own password on first start and prints it to a log nobody reads,
so the deploy form grants `manage` **and** `passwordless` by default: pick that
node in the console's context selector and it lets you straight in, on the
strength of the grant. Set a password of your own from
**Settings → Console password** once you are there, and untick `passwordless`
on that node if you would rather be asked for it. Deployed before this existed? Reset it on the machine as
above, or grant `passwordless` from that node's own *Fleet* page.

---

## Network & reachability

### `this node has no confirmed public address` when creating a join ticket

A ticket carries only an address and a code: the scanner has nothing else to go
on. Issuing one therefore requires a **confirmed `world` address** — an inbound
connection has actually arrived on it — not an address believed to be public. On
a node behind NAT with no port forwarding, use the full join (block exchange) or
a relay.

### Two nodes cannot see each other although the addresses look right

Open the peer's details (**Machines → the machine's name**): the **Addresses** table
says what each address did — `in-use`, `timeout`, `refused`, `untried` — with
the reason and the duration. That is nearly always enough to tell "firewall"
from "wrong address" from "never tried".

### A link has good latency but the traffic is bad

Look at **jitter** and **loss** in the same view, and the transport's own
counters below them: on UDP, *retransmits* climbing while the RTT looks fine is
the signature of a path losing packets. The expanded map (click the map on
Home) turns those links amber.

### The console says "Offline" although the machine has internet

`internet` comes from a bounded outbound probe. On a network that filters
probes it fails with the mesh entirely unaffected. **Re-check network** runs it
again; actual reachability is the business of the **Reachability** line just
above it.

---

## Console

### The context picker does not appear

It appears only if the **fleet** app is running **and** at least one node has
granted you the `manage` capability. Otherwise there is nothing to pick. See
[`Docs/Apps/fleet`](Docs/Apps/fleet).

### "no session on that node — connect to it again"

The remote session expired (an hour of inactivity), the remote node restarted,
its console password changed, or it took the `passwordless` right back. Select
it again: it will ask for the password, or let you in on the grant alone if that
right is still there. That is deliberate — the grant opens the channel, and the
password (or `passwordless`) opens the session.

### The browser refuses the console's certificate

It is self-signed, which is expected. Its SHA-256 fingerprint is printed when
the node starts: compare it, then accept it. Over loopback, `--no-tls` is a
reasonable option.

---

## Fleet & deployment

### `dependency setup failed` when deploying to a machine

Remote deployment installs nothing itself: it delivers the tree and calls its
`install.sh`. On failure the console keeps the **last lines of output from the
target machine** — the real cause is nearly always in there (a missing package,
a full disk, no compiler for liboqs).

### A deployed machine does not appear in the list

It joins after installing its dependencies, which can take several minutes on a
small machine (building liboqs). Its invitation lives far longer than a
hand-typed code, precisely for that, and a machine that cannot reach the mesh
keeps trying until it runs out (3 hours). The **Activity** tab shows where the
deployment has got to.

---

## Miscellaneous

### Where are the files?

| What | Where (system installation) |
|---|---|
| the tree | `/opt/nmesh` |
| the state (identity, sessions, certificates) | `/var/lib/nmesh`, mode 700 |
| the configuration | `<data>/nmesh.conf`, with a link in `/opt/nmesh` |
| the update wrapper | `/usr/local/lib/nmesh/nmesh-update` (root) |
| the sudoers rule | `/etc/sudoers.d/nmesh` |

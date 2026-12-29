# Agent mistakes: the rules they left

Mistakes agents have made on NMesh, turned into the rule that would have prevented
each, with the case in a few words. Read it before you start. When you make a new one,
add its rule here in the commit that repairs it, or sharpen the rule that should have
caught it.

This is about the agent's own slips. A bug of the code goes to
[`gotchas.md`](../Architecture/gotchas.md) or [`BUGSVULNS.MD`](../../BUGSVULNS.MD).

## Before writing

- **Fetch, and read what landed since your base.** A bounded HTTP server was written and
  tested against a tree thirty versions old; `main` already had a better one.
- **Check a file does not exist before creating it.** A shell redirect never asks, and an
  existing, stricter test was overwritten.
- **Read a test before replacing it.** Never from memory.
- **Stage by path, and read `git status`.** `git commit -a` pushed somebody's local
  settings.

## Fixing

- **Find every producer of the quantity, not the one the bug was seen in**, and put the
  rule in one helper. Link-local addresses were filtered out of one of two lists.
- **When a comment names a bad pattern, grep the tree for it.** `free_port` said random
  ports collide; two tests still drew them.
- **Before widening a sweep, list every holder of what it reaps.** Some unauthenticated
  links are so on purpose.
- **Before removing an exit from a loop, find what it bounded.** Kept going, a receive
  loop spun for ever on a medium that fails without waiting.
- **Before removing a side effect, find who lives on it.** The dial a lookup bought was how
  two nodes behind one relay became neighbours.
- **Try a fix on the failure and on what it must not hurt**, with the numbers actually seen.
  A longer retransmit timer cost 20 to 45 % on a lossy link.
- **When state hangs off a credential, find every writer of the credential.** Lasting
  sessions survived `install.sh --reset-password`.
- **Before naming a special node** (a root, a relay, an issuer), **ask what happens when it
  is gone for good**, and test it. Compacting certificates made the root indispensable.
- **An optional input is checked for presence, never turned into a string.** `None` became a
  capability called `"None"`.
- **Register an effect after deciding to take it.** A script added catalogue keys for
  sentences it then left alone.
- **A file that decides trust is read from the script's own tree**, never from the current
  directory.

## Tests

- **Mutate the mechanism a test is named for, one at a time, and watch it go red.** Several
  could not fail: a name only one node had, a destination that could ask the far relay
  directly, an idle timeout that did the ceiling's work.
- **Assert the property, not every field that held still.** Correct code moves the others.
- **What reads a patched premise goes inside the `with`.**
- **Do not patch a clock the event loop reads.** Age the entry instead.
- **A helper that builds a premise raises.** Seed builders that swallowed errors had three
  fuzz targets run from nothing, with no finding.
- **A double decides by a field of the thing, not by its type.**
- **After changing a signature, grep `tests/integration` too**, and run both suites.
- **Assert on what was parsed, not on the text of the file**: a comment holds the word too.
- **Check that `-k NewClass` collects exactly the tests you wrote.** A class inserted in the
  middle of another took its methods.
- **Anchor both ends of a scripted edit inside the block you mean, and check its length.**
  One slice deleted ninety tests. Commit the file first.
- **Clear `__pycache__` after a `git stash` round trip.**

## Reading a measurement

- **Say what produces the figure and what it cannot see.** Probes that are resent show no
  loss whatever the wire loses; echoes dropped by a ceiling look like a bad link.
- **A simulation reports its own lateness.** Routing "failures" at 200 nodes were a
  saturated event loop. Prefer a measure that reads no clock.
- **Measure at two settling times and state both.** Traffic "at rest" was a mesh still
  forming.
- **Vary the path before naming where time goes.** Forty milliseconds blamed on the relays
  belonged to a VPN.
- **Before predicting a limit's verdict, add up what the code counts**, not what it could
  have counted.
- **Look at the baseline first.** When everything fails on both sides, "the same failures"
  compares nothing.
- **An empty answer from something that is not running proves nothing.** `logs.status`
  before `logs.query`.
- **Ask a tool what it sees before naming its blind spot.**

## Commands and CI

- **Kill by the PID the task reported.** `pkill -f`, or a loop over `pgrep -f`, also matches
  the shell that carries the pattern, at a distance too. Put no work after it.
- **Never chain a commit or a merge after a piped run.** The status is the last command's.
  Run, read, then act, in separate steps. A merge waits until every check says `pass`.
- **Assign a command's output to a variable before using it.** `echo "X=$(cmd)"` hides that
  `cmd` failed.
- **In shell, test each path with `[ -e ]`.** `ls a b` fails when either is missing.
- **Estimate how long a command takes before bounding it.** A forty-minute build was killed
  after fifteen.
- **A container that runs over the working tree leaves root's files there.** Use `--user`,
  and `PYTHONDONTWRITEBYTECODE=1`.
- **A check's name is an interface.** Renamed, it left branch protection waiting for ever.

## Writing

- **No history in a comment.** Write the incident in `gotchas.md` or `BUGSVULNS.MD` first,
  then only the constraint is left to say. Reread every comment you added.
- **No live detail in a public repository**: no address, name, path or identifier, not even
  in a test. Use placeholders from the first draft, and grep the diff before a push.

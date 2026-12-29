"""
Set or reset the web console password for a node's state directory.

Used by ``install.sh --reset-password``, and usable on its own when a console
password has been lost — the only other way in is the state directory itself,
which is exactly the level of access this requires.

    python scripts/nmesh_password.py /var/lib/nmesh              # generate one
    python scripts/nmesh_password.py /var/lib/nmesh --stdin      # read one

The password is printed on **stdout** and nothing else is, so a caller can
capture it. With ``--stdin`` the new password is read from standard input and
never appears in the process arguments, where every user on the machine can see
it in ``ps``.

The node reads its credential at startup, so a change takes effect when it
restarts.

Run as root on a node that has an account of its own, it becomes that account
first: a file root wrote there is one the node cannot read, and the directory is
that account's to fill with links.
"""
import importlib.util
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Loaded from its file rather than as ``src.console_auth``: importing the
# package pulls in the mesh node and, with it, liboqs, which prints a banner on
# stdout — and stdout here carries the password.
_spec = importlib.util.spec_from_file_location(
    "nmesh_console_auth", os.path.join(ROOT, "src", "console_auth.py"))
console_auth = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(console_auth)
_spec = importlib.util.spec_from_file_location(
    "nmesh_console_sessions", os.path.join(ROOT, "src", "console_sessions.py"))
console_sessions = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(console_sessions)


def become_owner(state_dir: str) -> None:
    """Leave root for the account the state belongs to, if that is another."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    owner = os.stat(state_dir)
    if owner.st_uid == 0:
        return
    os.setgroups([])
    os.setgid(owner.st_gid)
    os.setuid(owner.st_uid)


def main(argv) -> int:
    args = list(argv)
    from_stdin = "--stdin" in args
    if from_stdin:
        args.remove("--stdin")
    if len(args) != 1:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print("usage: nmesh_password.py <state-dir> [--stdin]", file=sys.stderr)
        return 2
    state_dir = args[0]
    if not os.path.isdir(state_dir):
        print(f"no such state directory: {state_dir}", file=sys.stderr)
        return 1
    become_owner(state_dir)

    if from_stdin:
        password = sys.stdin.readline().rstrip("\n")
        try:
            console_auth.validate(password)
        except console_auth.CredentialError as exc:
            print(f"password refused: {exc}", file=sys.stderr)
            return 1
    else:
        password = console_auth.generate()

    path = console_auth.path_for(state_dir)
    try:
        console_auth.write(path, password)
    except OSError as exc:
        print(f"could not write {path}: {exc.strerror or 'error'}",
              file=sys.stderr)
        return 1
    # A reset is what somebody does who thinks a way in was stolen, so the
    # sessions that outlive restarts (`nmeshctl login --for`) end with the old
    # password — exactly as a change made through the console ends them.
    # A generated password left waiting to be read is no password any more.
    if not console_auth.forget_first(console_auth.first_path_for(state_dir)):
        print(f"could not remove {console_auth.first_path_for(state_dir)} — "
              f"it holds the old password, remove it by hand", file=sys.stderr)
    lasting = console_sessions.path_for(state_dir)
    try:
        os.unlink(lasting)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"could not remove {lasting}: {exc.strerror or 'error'} — "
              f"remove it by hand, or the sessions in it stay valid",
              file=sys.stderr)
        return 1
    print(password)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

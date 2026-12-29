"""
Merge launcher-style options into the node's configuration file.

Used by ``install.sh`` so that ``./install.sh --fleet --console-host 0.0.0.0``
ends up in ``nmesh.conf`` rather than baked into a service unit nobody can edit
afterwards. The console then edits the same file, which is the point: one place
holds the node's options, and it is not the unit.

Options this does not recognise are printed on stdout, one per line, so the
caller can keep passing them on the command line instead of silently dropping
them. Everything else goes to stderr, so that stdout stays parseable.

    python scripts/nmesh_config.py nmesh.conf --fleet --console-host 0.0.0.0

    python scripts/nmesh_config.py --unhandled --fleet --other

only prints what would be left over, and touches no file.

``--option=value`` is accepted too, and is the only way to say no to a yes/no
option (``--fleet=false``). The exit status is 1 when the file was not written;
every option is then on stdout, because the file holds none of them.

    python scripts/nmesh_config.py nmesh.conf --seed listen=0.0.0.0:9000 fleet=false

is for a caller that says the same thing at every start (docker/entrypoint.sh):
an option is written only when what the caller says *changes*, so it never
undoes what was saved in the console since. What it said last is kept beside
the file, in ``nmesh.conf.env``.
"""
import importlib.util
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# Loaded from its file rather than as ``src.config``: importing the package
# pulls in the mesh node and, with it, liboqs — which prints a banner on stdout.
# stdout here is a contract with install.sh (the options we could not handle),
# so nothing else may ever be written to it.
_spec = importlib.util.spec_from_file_location(
    "nmesh_config_module", os.path.join(ROOT, "src", "config.py"))
config = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(config)
_spec = importlib.util.spec_from_file_location(
    "nmesh_safe_file", os.path.join(ROOT, "src", "safe_file.py"))
safe_file = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(safe_file)


def _flag_to_name(flag: str):
    """``--console-host`` → ``console_host``, or None if we don't know it."""
    if not flag.startswith("--"):
        return None
    name = flag[2:].replace("-", "_")
    return name if name in config.SETTINGS else None


def merge(path: str, argv: list) -> tuple[dict, list, list]:
    """``(values, unhandled, problems)``.

    Only the options actually given are changed; everything already in the file
    is preserved. An option whose value does not validate is left out and
    reported rather than written — the file must never be the reason a node
    refuses to start."""
    stored, problems = config.load(path) if path else ({}, [])
    values = config.defaults()
    values.update(stored)

    unhandled: list = []
    index = 0
    while index < len(argv):
        token, attached = argv[index], None
        if token.startswith("--") and "=" in token \
                and _flag_to_name(token.partition("=")[0]) is not None:
            token, _, attached = token.partition("=")
        name = _flag_to_name(token)
        gone = token[2:].replace("-", "_")
        if token.startswith("--") and gone in config.REMOVED:
            problems.append(config.no_longer_used(gone))
            index += 1
            continue
        if name is None:
            unhandled.append(token)
            index += 1
            continue
        kind = config.SETTINGS[name][0]
        if kind is config._as_bool and attached is None:
            values[name] = True
            index += 1
            continue
        if attached is not None:
            raw = attached
            index += 1
        elif index + 1 >= len(argv):
            problems.append(f"{token} needs a value")
            index += 1
            continue
        else:
            raw = argv[index + 1]
            index += 2
        try:
            values[name] = config.validate(name, raw)
        except config.ConfigError as exc:
            # `data` and `launch` are not console-writable, but the installer is
            # entitled to set them: validate() guards the console, not this.
            if name in ("data", "launch"):
                unhandled.extend([token, raw])
            else:
                problems.append(f"{token} {raw}: {exc}")
    return values, unhandled, problems


def write(path: str, values: dict) -> None:
    """Save, unless a file is there that cannot be read: that is somebody's
    settings, not an absence of them, and saving would put defaults over it."""
    if os.path.lexists(path):
        with open(path, "rb"):
            pass
    config.save(path, values)


def seed(path: str, pairs: list) -> list:
    """Write the options whose value changed since the last call. Returns the
    problems; raises ``OSError`` when nothing could be stored."""
    stamp = path + ".env"
    raw = safe_file.read(stamp, config.MAX_BYTES)
    said = None if raw is None else raw.decode("utf-8", "replace").splitlines()
    # A first time says only what was asked for: an empty value or a `false` is
    # the absence of a wish, and must not undo a setting carried over.
    changed = [pair for pair in pairs
               if (pair not in said if said is not None
                   else pair.partition("=")[2] not in ("", "false"))]
    kept, problems = list(pairs), []
    values, _ = config.load(path)
    values = {**config.defaults(), **values}
    for pair in changed:
        name, _, value = pair.partition("=")
        key = name.replace("-", "_")
        try:
            values[key] = config.validate(key, value)
        except config.ConfigError as exc:
            problems.append(f"{name} {value}: {exc}")
            kept.remove(pair)           # said again at the next start
    if changed or not os.path.exists(path):
        write(path, values)
    if said != kept:
        safe_file.write_atomic(stamp, "\n".join(kept) + "\n")
    return problems


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: nmesh_config.py <file> [launcher options…]", file=sys.stderr)
        return 2
    path = sys.argv[1]
    if path == "--unhandled":
        for token in merge(None, sys.argv[2:])[1]:
            print(token)
        return 0
    if sys.argv[2:3] == ["--seed"]:
        try:
            problems = seed(path, sys.argv[3:])
        except (OSError, ValueError) as exc:
            print(f"config: could not write {path}: {exc}", file=sys.stderr)
            return 1
        for problem in problems:
            print(f"config: {problem}", file=sys.stderr)
        return 0
    try:
        # Held across both: a console saving in between would be undone.
        with config.locked(path):
            values, unhandled, problems = merge(path, sys.argv[2:])
            for problem in problems:
                print(f"config: {problem}", file=sys.stderr)
            write(path, values)
    except OSError as exc:
        print(f"config: could not write {path}: {exc.strerror or 'error'}",
              file=sys.stderr)
        # Not fatal: the caller keeps the options on the command line, and the
        # node starts. A missing config file is a worse day, not a broken one.
        for token in sys.argv[2:]:
            print(token)
        return 1
    for token in unhandled:
        print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())

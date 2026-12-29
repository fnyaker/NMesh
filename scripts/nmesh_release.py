#!/usr/bin/env python3
"""
Make, sign and check a release. The format: Docs/Architecture/updates.md.

    nmesh_release.py keygen --out ~/release.key --name "Ada"
    nmesh_release.py pack --out /tmp/release [--notes-file notes.txt]
    nmesh_release.py sign nmesh-1.2.3.manifest.json --key ~/release.key \\
        --artifact nmesh-1.2.3-any.nmpkg --verify-tree .
    nmesh_release.py verify nmesh-1.2.3.json nmesh-1.2.3-any.nmpkg

A second person runs the same `sign` on the envelope the first one produced.
Passphrases are typed at a prompt, never passed as an argument, where every
account on the machine can read them.
"""
from __future__ import annotations

import argparse
import datetime
import getpass
import importlib.util
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = os.path.join(ROOT, "scripts", "release-keys.json")

# By path: importing ``src`` starts the whole node's code and needs liboqs,
# which `pack` on a build machine does not have.
_spec = importlib.util.spec_from_file_location(
    "nmesh_release_package", os.path.join(ROOT, "src", "release_package.py"))
rp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rp)


class Refused(Exception):
    """Said to the person, without a traceback."""


def _publisher_key():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from src import publisher_key
    return publisher_key


def _read(path: str, limit: int) -> bytes:
    with open(path, "rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise Refused(f"{path} is too large")
    return data


def _write_new(path: str, data: bytes) -> None:
    with open(path, "xb") as handle:
        handle.write(data)
    print(f"wrote {path}")


def _key_id(key: bytes) -> str:
    return rp.hashlib.sha256(key).hexdigest()[:40]


def _git(tree: str, *args: str) -> str:
    done = subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True)
    if done.returncode:
        raise Refused(f"git: {done.stderr.strip()}")
    return done.stdout.strip()


def _is_checkout(tree: str) -> bool:
    return os.path.exists(os.path.join(tree, ".git"))


def _build(tree: str) -> bytes:
    """The artifact of ``tree``. A checkout must hold its commit and nothing
    else, or a stray file would be published with the program."""
    if _is_checkout(tree):
        stray = _git(tree, "status", "--porcelain")
        if stray:
            raise Refused(f"{tree} is not exactly its commit:\n{stray}")
    return rp.build_artifact(tree)


# -- commands -----------------------------------------------------------------

def keygen(args) -> int:
    if os.path.lexists(args.out):
        raise Refused(f"{args.out} already exists")
    passphrase = getpass.getpass("Passphrase for the new key: ")
    if len(passphrase) < 12:
        raise Refused("use at least 12 characters")
    if getpass.getpass("Again: ") != passphrase:
        raise Refused("the two passphrases differ")
    keys = _publisher_key()
    with rp._oqs().Signature(rp.DSA_ALG) as signer:
        public = signer.generate_keypair()
        keys.save(args.out, public, signer.export_secret_key(), passphrase)
    print(f"wrote {args.out} (key {_key_id(public)})", file=sys.stderr)
    print("Add this to \"keys\" in scripts/release-keys.json:", file=sys.stderr)
    print(json.dumps({"name": args.name, "key": public.hex()}, ensure_ascii=False))
    return 0


def pack(args) -> int:
    artifact = _build(args.tree)
    version = rp.version_of(artifact)
    # The commit's own time: packing one commit twice says the same thing.
    ts = (int(_git(args.tree, "log", "-1", "--format=%ct"))
          if _is_checkout(args.tree) else int(time.time()))
    notes = ""
    if args.notes_file:
        with open(args.notes_file, encoding="utf-8") as handle:
            notes = handle.read(4 * rp.MAX_NOTES).strip()
    # What this tree still starts on: src/compat.py carries what 3.10 lacks.
    python = "3.10" if os.path.exists(
        os.path.join(args.tree, "src", "compat.py")) else "3.11"
    manifest = rp.build_manifest(version, notes, {"any": artifact}, ts, python)
    os.makedirs(args.out, exist_ok=True)
    _write_new(os.path.join(args.out, f"nmesh-{version}-any.nmpkg"), artifact)
    _write_new(os.path.join(args.out, f"nmesh-{version}.manifest.json"),
               manifest.encode("utf-8"))
    return 0


def _show(release) -> None:
    when = datetime.datetime.fromtimestamp(release.ts, datetime.timezone.utc)
    print(f"NMesh {release.version}   {when:%Y-%m-%d %H:%M} UTC   "
          f"Python {release.python} or later")
    for info in release.artifacts:
        print(f"  {info.platform}: {info.size} bytes, sha256 {info.sha256}")
    print("notes:" if release.notes else "no notes")
    for line in release.notes.splitlines():
        print(f"  | {line}")


def _show_signers(release, keys: dict) -> None:
    if not release.signers:
        print("signed by nobody")
    for key in release.signers:
        name = f"{keys[key] or 'no name'} (accepted)" if key in keys else "NOT ACCEPTED"
        print(f"signed by {_key_id(key)}  {name}")


def _match(release, paths) -> dict:
    """``{platform: bytes}`` for the files given, each proven to be the one
    signed and to carry the version announced."""
    found = {}
    for path in paths:
        data = _read(path, rp.MAX_ARTIFACT)
        digest = rp.hashlib.sha256(data).hexdigest()
        info = next((i for i in release.artifacts if i.sha256 == digest), None)
        if info is None:
            raise Refused(f"{path} is not in this release")
        rp.check_artifact(info, data)
        if rp.version_of(data) != release.version:
            raise Refused(f"{path} does not carry version {release.version}")
        found[info.platform] = data
        print(f"{path}: the {info.platform} artifact")
    return found


def _verify_tree(release, tree: str, artifacts: dict) -> None:
    """Prove the ``any`` artifact is this checkout, file by file."""
    signed = next((i for i in release.artifacts if i.platform == "any"), None)
    if signed is None:
        raise Refused("this release has no artifact built from a checkout alone")
    built = _build(tree)
    if rp.hashlib.sha256(built).hexdigest() != signed.sha256:
        # Another zlib compresses the same files to other bytes: look inside.
        if "any" not in artifacts:
            raise Refused(f"{tree} does not rebuild to the signed digest. Give the "
                          "artifact with --artifact to compare its files.")
        ours = {path: rest for path, *rest in rp._entries(built)}
        theirs = {path: rest for path, *rest in rp._entries(artifacts["any"])}
        differ = sorted(path for path in ours.keys() | theirs.keys()
                        if ours.get(path) != theirs.get(path))
        if differ:
            raise Refused("the artifact is NOT this checkout. It differs in:\n  "
                          + "\n  ".join(differ[:20]))
    print(f"the any artifact is exactly {tree}")
    for info in release.artifacts:
        if info is not signed:
            print(f"NOT CHECKED: the {info.platform} artifact is not built from "
                  "the checkout alone")


def sign(args) -> int:
    raw = _read(args.file, rp.MAX_ENVELOPE)
    # A manifest nobody signed yet is shown as an envelope with no signature.
    doc = rp._json(raw.decode("utf-8"))
    if not (isinstance(doc, dict) and "signatures" in doc):
        raw = rp._envelope(raw.decode("utf-8"), [])
    release = rp.parse(raw, rp.oqs_verify)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.file)),
                                   f"nmesh-{release.version}.json")
    if os.path.lexists(out) and not (os.path.exists(out)
                                     and os.path.samefile(out, args.file)):
        raise Refused(f"{out} already exists: sign that one, or choose --out")

    _show(release)
    _show_signers(release, rp.load_keys(args.keys))
    artifacts = _match(release, args.artifact)
    if args.verify_tree:
        _verify_tree(release, args.verify_tree, artifacts)
    else:
        print("NOT CHECKED against any source: give --verify-tree a checkout")

    keys = _publisher_key()
    passphrase = getpass.getpass("Passphrase to sign exactly this: ")
    public, secret = keys.load(args.key, passphrase)
    signed = rp.sign(raw, public, lambda message: rp.oqs_sign(message, secret))
    release = rp.parse(signed, rp.oqs_verify)      # also proves the pair is one
    keys.safe_file.write_atomic(out, signed, mode=0o644)
    print(f"wrote {out}, signed by {len(release.signers)}")
    return 0


def verify(args) -> int:
    release = rp.parse(_read(args.envelope, rp.MAX_ENVELOPE), rp.oqs_verify)
    keys = rp.load_keys(args.keys)
    _show(release)
    _show_signers(release, keys)
    _match(release, args.artifact)
    accepted = len(rp.accepted_signers(release, keys))
    if not args.artifact:
        print("no artifact given: only the envelope was checked")
    if not accepted:
        print("NOT ACCEPTED: no key accepted here signed this")
        return 1
    print("accepted by a person"
          + (", and by a node on its own" if accepted > 1
             else "; a node on its own wants a second accepted key"))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Make, sign and check a release of NMesh.")
    commands = parser.add_subparsers(dest="command", required=True)

    one = commands.add_parser("keygen", help="make a release key, encrypted")
    one.add_argument("--out", required=True, help="the key file to create")
    one.add_argument("--name", required=True, help="who holds it")
    one.set_defaults(run=keygen)

    one = commands.add_parser("pack", help="artifact and unsigned manifest")
    one.add_argument("--tree", default=ROOT, help="the checkout (default: this one)")
    one.add_argument("--out", required=True, help="a directory outside the checkout")
    one.add_argument("--notes-file")
    one.set_defaults(run=pack)

    one = commands.add_parser("sign", help="add one signature")
    one.add_argument("file", help="the manifest, or an envelope already signed")
    one.add_argument("--key", required=True, help="the key file")
    one.add_argument("--artifact", action="append", default=[],
                     help="the file being vouched for (repeatable)")
    one.add_argument("--verify-tree", metavar="DIR",
                     help="a checkout the artifact must match")
    one.add_argument("--out", help="default: nmesh-<version>.json beside the input")
    one.add_argument("--keys", default=KEYS)
    one.set_defaults(run=sign)

    one = commands.add_parser("verify", help="who signed, and does it count")
    one.add_argument("envelope")
    one.add_argument("artifact", nargs="*")
    one.add_argument("--keys", default=KEYS)
    one.set_defaults(run=verify)

    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (Refused, rp.PackageError, OSError, UnicodeDecodeError) as exc:
        print(f"nmesh_release: {exc}", file=sys.stderr)
    except Exception as exc:
        # src.publisher_key is only imported by the commands that need it.
        if type(exc).__name__ != "PublisherKeyError":
            raise
        print(f"nmesh_release: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

"""The release package: what is shipped, what is refused, whose signature counts.

Docs/Architecture/updates.md, "The package"."""
import gzip
import importlib.util
import io
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tarfile
import types

import pytest

from src import release_package as rp
from src import version as project_version
from src.crypto import CryptoIdentity

ROOT = pathlib.Path(__file__).resolve().parent.parent
VERSION_PY = b'__version__ = "1.2.3"\n'


def _tree(root, files=()):
    for path, content in {"src/version.py": VERSION_PY, "start.sh": b"#!/bin/sh\n",
                          **dict(files)}.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (root / "start.sh").chmod(0o755)
    return root


def _raw(*entries, tail=bytes(1024)):
    """A package from ``(path, content)`` or ready-made ``(header, content)``."""
    out = b""
    for head, content in entries:
        if isinstance(head, str):
            head = rp._header(head, len(content), False)
        out += head + content + bytes(-len(content) % 512)
    return gzip.compress(out + tail, mtime=0)


def _names(artifact):
    return [path for path, _content, _executable in rp._entries(artifact)]


@pytest.fixture(scope="module")
def artifact(tmp_path_factory):
    return rp.build_artifact(_tree(tmp_path_factory.mktemp("tree")))


@pytest.fixture(scope="module")
def people():
    return [CryptoIdentity(), CryptoIdentity()]


def _yes(*_):
    return True


def _fake(n):
    return bytes([n]) * rp.KEY_LEN


def _sign_as(raw, n):
    return rp.sign(raw, _fake(n), lambda _message: bytes([n]) * rp.SIGNATURE_LEN)


@pytest.fixture(scope="module")
def manifest(artifact):
    return rp.build_manifest("1.2.3", "Des notes é\nligne", {"any": artifact}, 1798000000)


# -- the artifact -------------------------------------------------------------

def test_the_same_tree_is_the_same_bytes(tmp_path):
    one = _tree(tmp_path / "one", {"new/thing.bin": b"\0\1"})
    two = _tree(tmp_path / "two", {"new/thing.bin": b"\0\1"})
    os.utime(two / "start.sh", (1, 1))
    (two / "src" / "version.py").chmod(0o600)
    assert rp.build_artifact(one) == rp.build_artifact(two)


def test_what_is_shipped(tmp_path):
    root = _tree(tmp_path, {
        "brand_new/x": b"", "Docs/data/kept": b"", "src/tests/kept": b"",
        "data/node.key": b"", "versions/x": b"", "envs/x": b"", "keys.json": b"",
        "state.json": b"", "nmesh.conf": b"", "nmesh.conf.lock": b"", "tests/x": b"",
        "todo/x": b"", ".git/x": b"", ".gitignore": b"", "src/.cache/x": b"",
        "src/__pycache__/x": b"", "src/x.pyc": b"", "_oqs/x": b"", "venv/x": b"",
        "myenv/pyvenv.cfg": b"", "myenv/x": b"", "invite_1": b"", "me.key": b"",
        "nmesh.pyz": b"", "a.egg-info/x": b""})
    assert _names(rp.build_artifact(root)) == [
        "Docs/data/kept", "brand_new/x", "src/tests/kept", "src/version.py", "start.sh"]


def test_a_link_in_the_tree_is_an_error_not_an_omission(tmp_path):
    root = _tree(tmp_path)
    (root / "src" / "link").symlink_to("/etc/hostname")
    with pytest.raises(rp.PackageError, match="regular file"):
        rp.build_artifact(root)


def test_a_tree_without_a_version_is_not_packaged(tmp_path):
    (tmp_path / "x").write_text("x")
    with pytest.raises(rp.PackageError):
        rp.build_artifact(tmp_path)
    with pytest.raises(rp.PackageError):
        rp.build_artifact(tmp_path / "nowhere")


def test_this_checkout_round_trips(tmp_path):
    built = rp.build_artifact(ROOT)
    assert rp.version_of(built) == project_version.__version__
    names = _names(built)
    assert "scripts/release-keys.json" in names and "LICENSE" in names
    assert not [n for n in names if n.startswith(("tests/", "."))]
    # Any tar reads it: the format is ordinary, only stricter.
    with tarfile.open(fileobj=io.BytesIO(built)) as tar:
        assert tar.getnames() == names
        assert tar.getmember("start.sh").mode == 0o755
    old = os.umask(0o077)
    try:
        rp.unpack(built, str(tmp_path / "out"))
    finally:
        os.umask(old)
    out = tmp_path / "out"
    for name in names:
        assert (out / name).read_bytes() == (ROOT / name).read_bytes()
    assert {stat.S_IMODE(p.stat().st_mode) for p in out.rglob("*") if p.is_file()} \
        == {0o644, 0o755}
    assert {stat.S_IMODE(p.stat().st_mode) for p in [out, *out.rglob("*")]
            if p.is_dir()} == {0o755}
    assert os.access(out / "start.sh", os.X_OK)
    assert rp.build_artifact(out) == built


def _patched(at, value):
    """A header with some bytes changed and its checksum put right."""
    head = bytearray(rp._header("src/x", 0, False))
    head[at:at + len(value)] = value
    head[148:156] = b" " * 8
    head[148:156] = b"%06o\0 " % sum(head)
    return bytes(head)


HOSTILE = {
    "absolute": _raw(("/etc/x", b"")),
    "parent": _raw(("src/../../x", b"")),
    "dot": _raw(("src/./x", b"")),
    "empty part": _raw(("src//x", b"")),
    "backslash": _raw(("src\\x", b"")),
    "drive": _raw(("c:x", b"")),
    "newline": _raw(("src/a\nb", b"")),
    "trailing dot": _raw(("src/x.", b"")),
    "too deep": _raw(("a/" * 16 + "x", b"")),
    "duplicate": _raw(("src/x", b"1"), ("src/x", b"2")),
    "case": _raw(("src/x", b"1"), ("src/X", b"2")),
    "case of a directory": _raw(("src/x", b"1"), ("Src/y", b"2")),
    "file then directory": _raw(("src/x", b"1"), ("src/x/y", b"2")),
    "directory then file": _raw(("src/x/y", b"1"), ("src/x", b"2")),
    "symlink": _raw((_patched(156, b"2" + b"/etc"), b"")),
    "hard link": _raw((_patched(156, b"1" + b"src/y"), b"")),
    "device": _raw((_patched(156, b"3"), b"")),
    "directory": _raw((_patched(156, b"5"), b"")),
    "pax": _raw((_patched(156, b"x"), b"")),
    "setuid": _raw((_patched(100, b"0004755\0"), b"")),
    "writable": _raw((_patched(100, b"0000666\0"), b"")),
    "owner": _raw((_patched(108, b"0000001\0"), b"")),
    "time": _raw((_patched(136, b"00000000001\0"), b"")),
    "checksum": _raw((rp._header("src/x", 0, False).replace(b"src/x", b"src/z"), b"")),
    "hidden padding": gzip.compress(
        rp._header("src/x", 1, False) + b"a" + b"!" * 511 + bytes(1024)),
    "bytes after the end": _raw(("src/x", b""), tail=bytes(1024) + b"x"),
    "gzip after the end": _raw(("src/x", b"")) + gzip.compress(b""),
    "junk after the end": _raw(("src/x", b"")) + b"\0",
    "no end": _raw(("src/x", b""), tail=b""),
    "cut": _raw(("src/x", b"abc"))[:-9],
    "not a gzip": b"hello",
    "nothing": b"",
    "empty": _raw(),
    "says 8 GiB": _raw((_patched(124, b"77777777777\0"), b"")),
    **{f"reserved {name}": _raw((f"{name}/x", b""))
       for name in [*sorted(rp.RESERVED), "Data", ".ready", ".git"]},
}


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_artifact_writes_nothing(name, tmp_path):
    dest = tmp_path / "out"
    with pytest.raises(rp.PackageError):
        rp.unpack(HOSTILE[name], str(dest))
    assert not dest.exists()


def test_what_comes_after_a_good_entry_is_checked_before_it_is_written(tmp_path):
    with pytest.raises(rp.PackageError):
        rp.unpack(_raw(("src/version.py", VERSION_PY), ("../x", b"")),
                  str(tmp_path / "out"))
    assert not (tmp_path / "out").exists()


def test_a_bomb_is_refused_from_its_header(monkeypatch):
    monkeypatch.setattr(rp, "MAX_UNPACKED", 1000)
    assert _names(_raw(("a", bytes(1000)))) == ["a"]
    with pytest.raises(rp.PackageError, match="unpacks to more"):
        _names(_raw(("a", bytes(600)), ("b", bytes(600))))
    monkeypatch.setattr(rp, "MAX_FILES", 1)
    with pytest.raises(rp.PackageError, match="unpacks to more"):
        _names(_raw(("a", b""), ("b", b"")))


def test_a_bomb_does_not_fill_the_memory():
    stream = rp._Inflater(gzip.compress(bytes(50_000_000)))
    stream.read(512)
    assert len(stream._out) <= 65536


def test_unpack_wants_an_empty_directory(artifact, tmp_path):
    (tmp_path / "mine").write_text("x")
    with pytest.raises(rp.PackageError, match="empty"):
        rp.unpack(artifact, str(tmp_path))
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(rp.PackageError, match="empty"):
        rp.unpack(artifact, str(tmp_path / "link"))


@pytest.mark.parametrize("source, version", [
    (VERSION_PY, "1.2.3"),
    (b'"""x"""\n__version__="1.2.3-rc1"', "1.2.3-rc1"),
    (b'__version__ = "1.2.3"\n__version__ = "9.9.9"\n', None),
    (b'__version__ = "../../x"\n', None),
    (b'__version__ = "1.2"\n', None),
    (b'raise SystemExit', None),
])
def test_the_version_is_read_not_run(source, version):
    assert rp.version_of(_raw(("src/version.py", source))) == version


def test_no_version_in_what_is_not_a_package():
    assert rp.version_of(b"x") is None and rp.version_of(None) is None


# -- the envelope -------------------------------------------------------------

def test_two_people_sign_one_after_the_other(manifest, artifact, people):
    one, two = people
    first = rp.sign(manifest, one.dsa_public_key, one.sign)
    both = rp.sign(first, two.dsa_public_key, two.sign)
    release = rp.parse(both, rp.oqs_verify)
    assert release.signers == (one.dsa_public_key, two.dsa_public_key)
    assert (release.version, release.ts, release.python) == ("1.2.3", 1798000000, "3.11")
    assert release.notes == "Des notes é\nligne"
    assert release.id == rp.parse(first, rp.oqs_verify).id
    assert json.loads(both)["manifest"] == manifest
    rp.check_artifact(release.artifact_for("linux-x86_64"), artifact)
    assert rp.accepted_signers(release, {two.dsa_public_key: "two"}) == [two.dsa_public_key]
    assert rp.accepted_signers(release, {}) == []


def test_oqs_sign_is_what_oqs_verify_checks(people):
    key = people[0]
    secret = key._signer.export_secret_key()
    signature = rp.oqs_sign(b"m", secret)
    assert rp.oqs_verify(b"m", signature, key.dsa_public_key)
    assert not rp.oqs_verify(b"n", signature, key.dsa_public_key)
    assert not rp.oqs_verify(b"m", signature[:-1], key.dsa_public_key)


def test_a_changed_manifest_or_one_bad_signature_is_refused(manifest, people):
    one, two = people
    good = rp.sign(manifest, one.dsa_public_key, one.sign)
    with pytest.raises(rp.PackageError, match="does not verify"):
        rp.parse(good.replace(b"1.2.3", b"1.2.4"), rp.oqs_verify)
    mixed = rp.sign(good, two.dsa_public_key, lambda _m: bytes(rp.SIGNATURE_LEN))
    with pytest.raises(rp.PackageError, match="does not verify"):
        rp.parse(mixed, rp.oqs_verify)


def test_the_signature_is_for_this_and_nothing_else(manifest):
    said = []
    rp.sign(manifest, _fake(1), lambda m: said.append(m) or bytes(rp.SIGNATURE_LEN))
    assert said == [b"nmesh-release-v2\0" + manifest.encode()]


def test_one_key_counts_once(manifest):
    envelope = _sign_as(_sign_as(manifest, 1), 1)
    assert len(json.loads(envelope)["signatures"]) == 1
    doc = json.loads(envelope)
    doc["signatures"] *= 2
    release = rp.parse(json.dumps(doc).encode(), _yes)
    assert release.signers == (_fake(1),)
    assert len(rp.accepted_signers(release._replace(signers=(_fake(1),) * 2),
                                   {_fake(1): "x"})) == 1


def test_an_envelope_nobody_signed_is_accepted_by_nobody(manifest):
    release = rp.parse(rp._envelope(manifest, []), rp.oqs_verify)
    assert release.signers == () and rp.accepted_signers(release, {_fake(1): "x"}) == []


def test_a_verifier_that_fails_is_not_a_yes(manifest):
    envelope = _sign_as(manifest, 1)

    def broken(*_):
        raise RuntimeError("no library")
    for verify in (broken, lambda *_: None, lambda *_: "yes"):
        with pytest.raises(rp.PackageError):
            rp.parse(envelope, verify)


def test_a_full_envelope(manifest, monkeypatch):
    envelope = manifest
    for n in range(1, rp.MAX_SIGNATURES + 1):
        envelope = _sign_as(envelope, n)
    with pytest.raises(rp.PackageError, match="full"):
        _sign_as(envelope, 9)
    assert len(_sign_as(envelope, 1)) == len(envelope)
    doc = json.loads(envelope)
    doc["signatures"].append(doc["signatures"][0])
    monkeypatch.setattr(rp, "MAX_ENVELOPE", 1 << 20)
    with pytest.raises(rp.PackageError, match="too many"):
        rp.parse(json.dumps(doc).encode(), _yes)


def _with(manifest, **changes):
    doc = {**json.loads(manifest), **changes}
    return rp._envelope(json.dumps(doc), [])


def test_a_later_manifest_may_say_more(manifest):
    assert rp.parse(_with(manifest, extra={"a": 1}), _yes).version == "1.2.3"


@pytest.mark.parametrize("changes", [
    {"format": 3}, {"format": 2.0}, {"format": True}, {"format": None}, {"name": "other"},
    {"version": "1.2"}, {"version": "1.2.3/../x"}, {"version": "1.2.3\n"},
    {"version": "\u0661.2.3"}, {"version": 1}, {"version": "1.2.3-" + "a" * 60},
    {"ts": -1}, {"ts": True}, {"ts": 1.5}, {"ts": 1 << 60},
    {"python": "3"}, {"python": "3.11; rm"}, {"python": None},
    {"notes": None}, {"notes": "a" * 4001}, {"notes": "\x1b[2J"}, {"notes": "\u202e"},
    {"notes": "\ud800"},
    {"artifacts": []}, {"artifacts": {}}, {"artifacts": [1]}, {"artifacts": None},
], ids=repr)
def test_a_bad_manifest_is_refused(manifest, changes):
    with pytest.raises(rp.PackageError):
        rp.parse(_with(manifest, **changes), _yes)


@pytest.mark.parametrize("changes", [
    {"size": 0}, {"size": True}, {"size": rp.MAX_ARTIFACT + 1}, {"size": 65537},
    {"sha256": "A" * 64}, {"sha256": "a" * 63}, {"platform": "../x"}, {"platform": "Any"},
    {"piece": 32768}, {"piece": 131072}, {"piece": 65536.0}, {"pieces": []},
    {"pieces": ["a" * 64] * 2}, {"pieces": ["z" * 64]}, {"pieces": None},
], ids=repr)
def test_a_bad_artifact_entry_is_refused(manifest, changes):
    entry = {**json.loads(manifest)["artifacts"][0], **changes}
    with pytest.raises(rp.PackageError):
        rp.parse(_with(manifest, artifacts=[entry]), _yes)


def test_a_platform_is_named_once(manifest):
    entry = json.loads(manifest)["artifacts"][0]
    with pytest.raises(rp.PackageError, match="twice"):
        rp.parse(_with(manifest, artifacts=[entry, entry]), _yes)
    many = [{**entry, "platform": f"linux-{n}"} for n in range(17)]
    with pytest.raises(rp.PackageError):
        rp.parse(_with(manifest, artifacts=many), _yes)


@pytest.mark.parametrize("raw", [
    b"", b"[]", b"{}", b"\xff", b"[" * 40000, b"9" * 5000, None, "text",
    b'{"manifest": 1, "signatures": []}', b'{"manifest": "{}", "signatures": {}}',
    b'{"manifest": "{}", "signatures": [], "more": 1}',
    b'{"manifest": "{}", "manifest": "{}", "signatures": []}',
    b'{"manifest": "NaN", "signatures": []}',
    b'{"manifest": "{}", "signatures": [{"key": "ab", "sig": "cd"}]}',
    b'{"manifest": "\\ud800", "signatures": []}',
], ids=lambda raw: repr(raw)[:30])
def test_what_is_not_an_envelope(raw):
    with pytest.raises(rp.PackageError):
        rp.parse(raw, _yes)


def test_a_key_given_twice_in_a_manifest_has_no_reading(manifest):
    text = manifest.replace('"ts":', '"version":"9.9.9","ts":')
    with pytest.raises(rp.PackageError, match="twice"):
        rp.parse(rp._envelope(text, []), _yes)


def test_an_oversized_envelope_is_not_read(manifest):
    padded = _sign_as(manifest, 1)
    padded += b" " * (rp.MAX_ENVELOPE - len(padded))
    assert rp.parse(padded, _yes)
    with pytest.raises(rp.PackageError, match="size"):
        rp.parse(padded + b" ", _yes)


def test_a_manifest_cannot_announce_another_version(artifact):
    with pytest.raises(rp.PackageError, match="1.2.3"):
        rp.build_manifest("1.2.4", "", {"any": artifact}, 1)


def test_the_right_artifact_for_a_machine(artifact, manifest, monkeypatch):
    both = rp.parse(rp._envelope(rp.build_manifest(
        "1.2.3", "", {"any": artifact, "linux-x86_64": artifact}, 1), []), _yes)
    assert both.artifact_for("linux-x86_64").platform == "linux-x86_64"
    assert both.artifact_for("darwin-arm64").platform == "any"
    assert both._replace(artifacts=both.artifacts[1:]).artifact_for("darwin-arm64") is None
    monkeypatch.setattr(rp._platform, "system", lambda: "Linux")
    monkeypatch.setattr(rp._platform, "machine", lambda: "AArch64")
    assert rp.this_platform() == "linux-aarch64"
    monkeypatch.setattr(sys, "getandroidapilevel", lambda: 34, raising=False)
    assert rp.this_platform() == "android-aarch64"


@pytest.mark.parametrize("size, piece", [
    (1, 65536), (128 * 65536, 65536), (128 * 65536 + 1, 131072),
    (rp.MAX_ARTIFACT, 524288)])
def test_the_smallest_piece_that_fits(size, piece):
    assert rp._piece_size(size) == piece


def test_a_piece_is_checked_against_its_place():
    data = bytes(65536) + b"\1" * 65536 + b"end"
    info = rp.ArtifactInfo("any", len(data), rp._sha256(data), 65536, tuple(
        rp._sha256(data[at:at + 65536]) for at in range(0, len(data), 65536)))
    for index in range(3):
        rp.check_piece(info, index, data[index * 65536:][:65536])
    for index, piece in ((0, data[65536:131072]), (2, b"enD"), (2, b"en"),
                         (3, b""), (-1, b"end"), (True, data[65536:131072])):
        with pytest.raises(rp.PackageError):
            rp.check_piece(info, index, piece)
    rp.check_artifact(info, data)
    for wrong in (data[:-1], data[:-1] + b"x"):
        with pytest.raises(rp.PackageError):
            rp.check_artifact(info, wrong)


# -- keys ---------------------------------------------------------------------

def test_the_project_names_its_keys_in_a_file_that_reads():
    doc = json.loads((ROOT / "scripts" / "release-keys.json").read_text())
    assert len(rp.load_keys(str(ROOT / "scripts" / "release-keys.json"))) == len(doc["keys"])


def test_only_a_whole_key_is_loaded(tmp_path):
    path = tmp_path / "keys.json"
    good = {"name": "Ada\x1b[2J\n x", "key": _fake(1).hex()}
    path.write_text(json.dumps({"keys": [
        good, {**good, "name": "again"}, {"name": "short", "key": "ab"}, {"key": None},
        {"name": 3, "key": _fake(2).hex()}, 7, {}, {"key": _fake(3).hex() + " "}]}))
    assert rp.load_keys(str(path)) == {_fake(1): "Ada[2J x", _fake(2): ""}


@pytest.mark.parametrize("content", [
    b"", b"[]", b"{}", b'{"keys": 1}', b"\xff\xfe", b"[" * 100000, b" " * 300000,
    b'{"keys": [], "keys": []}'], ids=lambda raw: repr(raw)[:20])
def test_a_damaged_keys_file_accepts_nobody(content, tmp_path):
    (tmp_path / "k").write_bytes(content)
    assert rp.load_keys(str(tmp_path / "k")) == {}


def test_a_keys_file_that_is_not_a_file(tmp_path):
    real = tmp_path / "real"
    real.write_text(json.dumps({"keys": [{"name": "x", "key": _fake(1).hex()}]}))
    assert len(rp.load_keys(str(real))) == 1
    (tmp_path / "link").symlink_to(real)
    os.mkfifo(tmp_path / "pipe")
    for name in ("link", "pipe", "missing", "."):
        assert rp.load_keys(str(tmp_path / name)) == {}


# -- versions, and loading by path --------------------------------------------

def test_newer_is_the_projects_rule():
    seen = ["1.2.3", "v1.2.3", "1.2.4", "1.10.0", "1.2.3-rc1", "1.2.3-rc2", "1.2.3+b",
            "1.2", "1", " 1.2.3 ", "", "x", "latest", None, 3, "9" * 5000, "1.2.3.4",
            "2.0.0-a", "0.4.99", "0.4.100"]
    for a in seen:
        for b in seen:
            assert rp.newer(a, b) == project_version.is_newer(a, b), (a, b)


def test_it_loads_by_path_and_pulls_nothing_of_the_tree(manifest, people, tmp_path):
    envelope = tmp_path / "e"
    envelope.write_bytes(rp.sign(manifest, people[0].dsa_public_key, people[0].sign))
    code = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("alone", sys.argv[1])
rp = importlib.util.module_from_spec(spec); spec.loader.exec_module(rp)
assert "oqs" not in sys.modules
data = open(sys.argv[2], "rb").read()
assert rp.parse(data, rp.oqs_verify).version == "1.2.3"
assert "src" not in sys.modules
try:
    rp.parse(data.replace(b"1.2.3", b"1.2.4"), rp.oqs_verify)
except rp.PackageError:
    print("refused")
"""
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, str(ROOT / "src" / "release_package.py"),
         str(envelope)], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip().endswith("refused"), done.stderr


# -- the command --------------------------------------------------------------

@pytest.fixture
def tool(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "nmesh_release_tool", ROOT / "scripts" / "nmesh_release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.typed = "correct horse battery"
    monkeypatch.setattr(module, "getpass",
                        types.SimpleNamespace(getpass=lambda _prompt: module.typed))
    from src import publisher_key
    save = publisher_key.save
    monkeypatch.setattr(publisher_key, "save",
                        lambda *a, **k: save(*a, **{**k, "n": 2}))
    return module


def _checkout(path):
    _tree(path, {"src/a.py": b"a = 1\n"})
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    for command in (["init", "-q"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@example.org",
                     "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(path), *command], check=True, env=env)
    return path


def test_from_a_checkout_to_two_signatures(tool, tmp_path, capsys):
    tree, out = _checkout(tmp_path / "tree"), tmp_path / "out"
    keys = []
    for name in ("ada", "bob"):
        assert tool.main(["keygen", "--out", str(tmp_path / name), "--name", name]) == 0
        keys.append(json.loads(capsys.readouterr().out))
    accepted = tmp_path / "keys.json"
    accepted.write_text(json.dumps({"keys": keys[:1]}))
    assert tool.main(["pack", "--tree", str(tree), "--out", str(out)]) == 0
    package, envelope = out / "nmesh-1.2.3-any.nmpkg", out / "nmesh-1.2.3.json"

    def sign(source, key, *more):
        return tool.main(["sign", str(source), "--key", str(tmp_path / key),
                          "--keys", str(accepted), "--artifact", str(package), *more])
    unsigned = out / "nmesh-1.2.3.manifest.json"
    assert sign(unsigned, "ada", "--verify-tree", str(tree)) == 0
    said = capsys.readouterr().out
    assert "is exactly" in said and rp._sha256(package.read_bytes()) in said
    assert sign(unsigned, "bob") == 1, "the first signature would be lost"
    assert sign(envelope, "bob", "--verify-tree", str(tree)) == 0
    assert "ada (accepted)" in capsys.readouterr().out
    assert len(rp.parse(envelope.read_bytes(), rp.oqs_verify).signers) == 2

    verify = ["verify", str(envelope), str(package), "--keys"]
    assert tool.main([*verify, str(accepted)]) == 0
    assert "wants a second" in capsys.readouterr().out
    accepted.write_text(json.dumps({"keys": keys}))
    assert tool.main([*verify, str(accepted)]) == 0
    assert "by a node on its own" in capsys.readouterr().out
    assert tool.main([*verify, str(tmp_path / "none")]) == 1
    package.write_bytes(package.read_bytes() + b"x")
    assert tool.main([*verify, str(accepted)]) == 1


def test_a_wrong_passphrase_signs_nothing(tool, tmp_path):
    out = tmp_path / "out"
    assert tool.main(["keygen", "--out", str(tmp_path / "k"), "--name", "k"]) == 0
    assert tool.main(["keygen", "--out", str(tmp_path / "k"), "--name", "k"]) == 1
    assert tool.main(["pack", "--tree", str(_tree(tmp_path / "t")), "--out", str(out)]) == 0
    tool.typed = "something else"
    assert tool.main(["sign", str(out / "nmesh-1.2.3.manifest.json"),
                      "--key", str(tmp_path / "k")]) == 1
    assert not (out / "nmesh-1.2.3.json").exists()


def test_the_signer_sees_an_artifact_that_is_not_the_checkout(tool, tmp_path, capsys):
    tree = _checkout(tmp_path / "tree")
    other = _tree(tmp_path / "other", {"src/a.py": b"a = 2\n"})
    release = lambda data: rp.parse(rp._envelope(  # noqa: E731
        rp.build_manifest("1.2.3", "", {"any": data}, 1), []), _yes)
    evil = rp.build_artifact(other)
    with pytest.raises(tool.Refused, match="--artifact"):
        tool._verify_tree(release(evil), str(tree), {})
    with pytest.raises(tool.Refused, match="src/a.py"):
        tool._verify_tree(release(evil), str(tree), {"any": evil})
    # The same files, compressed by another zlib: other bytes, still that tree.
    same = gzip.compress(gzip.decompress(rp.build_artifact(tree)), 1, mtime=0)
    assert same != rp.build_artifact(tree)
    tool._verify_tree(release(same), str(tree), {"any": same})
    (tree / "stray").write_text("x")
    with pytest.raises(tool.Refused, match="stray"):
        tool._build(str(tree))


def test_no_passphrase_on_the_command_line(tool):
    assert "passphrase" not in " ".join(
        line for line in (ROOT / "scripts" / "nmesh_release.py").read_text().splitlines()
        if "add_argument" in line).lower()


def test_ci_attaches_an_unsigned_package_and_holds_no_key():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    steps = "\n".join(line for line in text.splitlines()
                      if not line.lstrip().startswith("#"))
    assert "nmesh_release.py pack" in steps
    assert "nmesh_release.py sign" not in steps and "keygen" not in steps
    assert set(re.findall(r"secrets\.(\w+)", steps)) == {"GITHUB_TOKEN"}

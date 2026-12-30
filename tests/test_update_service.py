"""The node's side of an update (`src/update_service.py`): what it takes from its
sources, what it installs with and without a person, how it proves itself."""
import asyncio
import http.server
import json
import os
import subprocess
import sys
import threading
import types
import zipfile

import pytest

from src import boot, control, release_keys, updater
from src import release_package as package
from src import update_service as us
from src.crypto import CryptoIdentity
from src.version import __version__
from tests.boot_world import ROOT, World, files, write_tree

MODULE = os.path.join(ROOT, "src", "release_package.py")
ADA, BOB, EVE = (CryptoIdentity() for _ in range(3))


class RealWorld(World):
    """`World`, with the package's own checks."""

    def _helper(self, action, **paths):
        args = types.SimpleNamespace(module=MODULE, **paths)
        try:
            return boot._check(args) if action == "check" else boot._unpack(args)
        except Exception as exc:
            return {"error": str(exc)}


def make(root, version, *signers, python="3.10", label=None):
    """``(envelope, artifact)`` of a release."""
    tree = write_tree(os.path.join(str(root), f"new-{version}"), files(version, label))
    artifact = package.build_artifact(tree)
    envelope = package._envelope(package.build_manifest(
        version, "notes", {"any": artifact}, 1, python), [])
    for signer in signers:
        envelope = package.sign(envelope, signer.dsa_public_key, signer.sign)
    return envelope, artifact


class Source:
    every = 0.0

    def __init__(self, envelope=None, artifact=b"", name="mesh", fails=None):
        self.name, self.envelope, self.bytes, self.fails = name, envelope, artifact, fails
        self.asked = 0

    async def latest(self):
        self.asked += 1
        if self.fails:
            raise self.fails
        return self.envelope

    async def artifact(self, _release, _info, dest, progress):
        with open(dest, "ab") as handle:
            handle.write(self.bytes)
        progress(len(self.bytes), len(self.bytes))


class Bench:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.delenv("NMESH_DATA", raising=False)
        monkeypatch.setattr(updater, "in_container", lambda: False)
        self.root = tmp_path
        self.world = RealWorld(tmp_path).fresh(__version__)
        os.makedirs(self.world.data, exist_ok=True)
        os.symlink(self.world.data, self.world._path("data"))
        self.settings, self.linked, self.awake = {}, False, True
        self.restarts, self.slept, self.said = 0, [], []
        self.now = 0.0

    def accept(self, *signers):
        for signer in signers:
            release_keys.add(self.world._path("keys.json"), signer.dsa_public_key, "k")

    def service(self, *sources, **changes):
        async def sleep(seconds):
            self.slept.append(seconds)
            await asyncio.sleep(0)

        def restart():
            self.restarts += 1
            return changes.get("restarts", True)
        return us.UpdateService(
            changes.get("versions", self.world), data=changes.get("data", self.world.data),
            linked=lambda: self.linked, restart=restart, sources=sources,
            settings=lambda: self.settings, awake=lambda: self.awake,
            tell=lambda *said: self.said.append(said), sleep=sleep,
            uniform=lambda low, high: high)

    def requested(self):
        return os.path.exists(os.path.join(self.world.data, "update", "request.json"))


@pytest.fixture
def bench(tmp_path, monkeypatch):
    return Bench(tmp_path, monkeypatch)


async def install(service, version, accept=False):
    service.install(version, accept)
    await service._task
    return service.error


def why(call, *args):
    with pytest.raises(us.UpdateProblem) as problem:
        call(*args)
    return problem.value.code


class TestAPersonInstalls:
    async def test_what_one_accepted_key_signed(self, bench):
        bench.accept(ADA)
        bench.linked = True
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE, ADA)))
        await service.check()
        offer = service.status()["available"]
        assert (offer["version"], offer["can_install"], offer["why"], offer["source"]) \
            == ("9.0.0", True, "", "mesh")
        assert [signer["accepted"] for signer in offer["signers"]] == [False, True]
        assert await install(service, "9.0.0") is None
        assert bench.restarts == 1 and service.status()["busy"] == "restart"
        assert bench.world.step() == boot.ON_TRIAL and bench.world.whole() == "9.0.0"
        assert bench.world.trial()["needs_link"] is True
        assert service.held() == tuple(service._path("package", name) for name in
                                       ("envelope.json", "artifact.nmpkg"))

    async def test_a_version_nobody_looked_for_yet(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        assert (await install(service, "9.0.1"))["code"] == "changed"
        assert why(service.install, "9.0.1") == "changed"
        assert await install(service, "9.0.0") is None

    async def test_this_version_alone_whoever_signed_it(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE)))
        await service.check()
        offer = service.status()["available"]
        assert (offer["why"], offer["accept"], offer["can_install"]) == ("choose", True, True)
        assert why(service.install, "9.0.0") == "choose"
        assert await install(service, offer["id"], accept=True) is None
        assert bench.world.step() == boot.ON_TRIAL and bench.world.whole() == "9.0.0"
        assert EVE.dsa_public_key not in service.accepted_keys()    # and nothing more

    async def test_or_its_key_from_now_on(self, bench):
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE)))
        await service.check()
        signer = service.status()["available"]["signers"][0]["key_id"]
        assert service.trust(signer, "Eve") == signer
        assert service.status()["available"]["why"] == ""
        assert await install(service, "9.0.0") is None
        assert bench.world.step() == boot.ON_TRIAL

    async def test_where_root_owns_the_program_root_accepts(self, bench):
        bench.world.system = True
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE)),
                                Source(*make(bench.root, "9.0.1"), name="github"))
        service.blocked = ""
        await service.check()
        rows = {row["version"]: row for row in service.list_versions()["versions"]}
        assert rows["9.0.0"]["why"] == "no_key" and not rows["9.0.0"]["can_install"]
        assert why(service.install, "9.0.0", True) == "no_key"
        with open(bench.world._path("policy.json"), "w") as handle:
            json.dump({"releases": [rows["9.0.0"]["id"]]}, handle)
        assert service._judge(service._offer("9.0.0")) == "choose"
        assert service._judge(service._offer("9.0.1")) == "no_key"
        tree = us.Offer(service.sources[1], "9.0.2", "")
        assert service._judge(tree) == "unsigned_system"

    async def test_two_people_and_one_number(self, bench):
        eve, bob = (make(bench.root / who.dsa_public_key.hex()[:4], "9.0.0", who, label=label)
                    for who, label in ((EVE, "eve"), (BOB, "bob")))
        service = bench.service(Source(*eve), Source(*bob, name="file"))
        await service.check()
        rows = service.list_versions()["versions"]
        assert len({row["id"] for row in rows}) == 2 == len(rows)
        assert why(service.install, "9.0.0", True) == "several"
        bench.accept(BOB)
        assert service._offer("9.0.0").release.signers == (BOB.dsa_public_key,)
        ours = next(row["id"] for row in rows if row["source"] == "mesh")
        assert await install(service, ours, accept=True) is None
        assert bench.world.step() == boot.ON_TRIAL
        assert "eve" in open(bench.world._path("current", "src", "mod.py")).read()

    async def test_one_release_of_two_sources(self, bench):
        bench.accept(ADA)
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        gone, there = Source(envelope, artifact), Source(envelope, artifact, name="github")

        async def nobody(*_args):
            raise us.UpdateProblem("download", "nobody has it")
        gone.artifact = nobody
        service = bench.service(gone, there)
        await service.check()
        [row] = service.list_versions()["versions"]
        assert row["sources"] == ["github", "mesh"]
        assert await install(service, "9.0.0") is None
        there.artifact = nobody
        assert (await install(bench.service(gone, there), "9.0.0"))["code"] == "download"

    async def test_a_stranger_does_not_hide_the_release_that_counts(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "99.0.0", EVE), name="file"),
                                Source(*make(bench.root, "9.0.0", ADA), name="github"))
        await service.check()
        assert service.status()["available"]["version"] == "9.0.0"

    async def test_bytes_that_were_not_signed_go_nowhere(self, bench):
        bench.accept(ADA)
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        service = bench.service(Source(envelope, artifact[:-1] + b"x"))
        assert (await install(service, "9.0.0"))["code"] == "download"
        assert not bench.requested() and bench.restarts == 0
        assert not any(name.endswith((".part", ".nmpkg"))
                       for name in os.listdir(service._path("package")))

    async def test_a_wrong_start_from_before_is_thrown_away(self, bench):
        bench.accept(ADA)
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        service = bench.service(Source(envelope, artifact))
        os.makedirs(service._path("package"))
        name = package._sha256(artifact)[:16] + ".part"
        for path in (name, "0123.part"):
            with open(service._path("package", path), "wb") as handle:
                handle.write(b"junk")
        assert await install(service, "9.0.0") is None
        assert sorted(os.listdir(service._path("package"))) == [
            "artifact.nmpkg", "envelope.json"]

    async def test_what_the_step_would_refuse_is_said_now(self, bench):
        bench.accept(ADA)
        bench.world.fails = "try"
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        error = await install(service, "9.0.0")
        assert error["code"] == "install" and "does not start here" in error["reason"]
        assert bench.restarts == 0 and service.status()["available"]["why"] == "refused"
        bench.world.fails = ""
        assert await install(service, "9.0.0") is None      # a person may insist

    async def test_one_at_a_time(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        service.install("9.0.0")
        assert why(service.install, "9.0.0") == why(service.rollback) == "busy"
        assert why(service.receive, "envelope", 0, b"x", False) == "busy"
        with pytest.raises(us.UpdateProblem, match="under way"):
            await service.check()
        await service._task

    async def test_a_look_that_ends_does_not_free_an_installation(self, bench):
        bench.accept(ADA)
        source, go_on = Source(*make(bench.root, "9.0.0", ADA)), asyncio.Event()
        latest = source.latest

        async def slow():
            await go_on.wait()
            return await latest()
        source.latest = slow
        service = bench.service(source)
        look = asyncio.ensure_future(service.check())
        await asyncio.sleep(0)
        assert service.busy == "check"
        service.install("9.0.0")
        go_on.set()
        await look
        assert service.busy and why(service.install, "9.0.0") == "busy"
        await service._task
        assert service.error is None

    async def test_nothing_to_start_it_again_is_said(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)), restarts=False)
        assert (await install(service, "9.0.0"))["code"] == "restart"
        assert bench.requested() and service.busy == ""

    async def test_a_machine_too_old_or_too_different(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA, python="3.99")))
        service._python = (3, 13)
        await service.check()
        assert why(service.install, "9.0.0") == "python"
        envelope, _ = make(bench.root, "9.0.0", ADA)
        doc = json.loads(package._open(envelope)[0])
        doc["artifacts"][0]["platform"] = "plan9-mips"
        text = json.dumps(doc)
        other = bench.service(Source(package.sign(text, ADA.dsa_public_key, ADA.sign)))
        await other.check()
        assert why(other.install, "9.0.0") == "platform"

    async def test_the_way_back(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        assert why(service.rollback) == "no_previous"
        await install(service, "9.0.0")
        bench.world.step()
        later = bench.service()
        assert later.rollback() == __version__ and bench.restarts == 2
        assert bench.world.step() == boot.WENT_BACK


class TestReadingFirst:
    """What a version changes, before anybody trusts it."""

    @pytest.fixture(autouse=True)
    def installed(self, tmp_path, monkeypatch):
        tree = write_tree(str(tmp_path / "mine"), files(__version__))
        monkeypatch.setattr(updater, "install_root", lambda: tree)

    async def read(self, service, version="9.0.0"):
        await service.check()
        service.review(version)
        assert service.status()["busy"] == "review" and why(service.review, version) == "busy"
        assert why(service.install, version) == "busy"
        await service._task
        return service.error

    async def test_whoever_signed_it_and_nothing_is_installed(self, bench):
        bench.accept(ADA)
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE)))
        assert why(service.changes) == why(service.review_file) == "not_read"
        assert why(service.differences, "src/version.py") == "not_read"
        assert await self.read(service) is None
        status = service.status()
        assert status["busy"] == "" and status["review"]["version"] == "9.0.0"
        assert status["review"]["current"] == __version__ and "changes" not in status["review"]
        page = service.changes()
        assert page["files"] == status["review"]["files"] == len(page["changes"]) > 0
        assert "src/version.py" in [row["path"] for row in page["changes"]]
        assert '+__version__ = "9.0.0"' in service.differences("src/version.py")["text"]
        assert why(service.differences, "../x") == "not_changed"
        assert zipfile.is_zipfile(service.review_file())
        # Neither asked of the step, nor served to the neighbours as ours.
        assert not bench.requested() and not bench.restarts
        assert not os.path.exists(service._path("package", "artifact.nmpkg"))
        assert why(service.install, "9.0.0") == "choose"

    async def test_what_was_read_is_what_is_installed(self, bench):
        bench.accept(ADA)
        source = Source(*make(bench.root, "9.0.0", ADA))
        service = bench.service(source)
        assert await self.read(service) is None
        source.bytes = b"something else by now"
        assert await install(service, "9.0.0") is None
        assert bench.world.step() == boot.ON_TRIAL and bench.world.whole() == "9.0.0"

    async def test_some_files_at_a_time(self, bench, monkeypatch):
        monkeypatch.setattr(us, "CHANGES_PAGE", 1)
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE, label="other")))
        await self.read(service)
        first, second = service.changes(0), service.changes(1)
        assert len(first["changes"]) == len(second["changes"]) == 1 != first["files"]
        assert first["changes"] != second["changes"] and service.changes(9999)["changes"] == []

    async def test_a_tree_nobody_signed(self, bench):
        source = Source(name="github")

        async def fetched(_offer, directory):
            return write_tree(directory, files("9.0.0"))
        source.tree = fetched
        service = bench.service()
        service._found["github"] = [us.Offer(source, "9.0.0", "")]
        assert await self.read(service) is None
        assert service.status()["review"]["version"] == "9.0.0"
        assert not os.path.exists(service._path("tree"))

    async def test_a_failure_is_said_and_frees_the_rest(self, bench):
        source = Source(*make(bench.root, "9.0.0", ADA))
        good, source.bytes = source.bytes, b"cut"
        service = bench.service(source)
        error = await self.read(service)
        assert error["code"] == "review" and error["reason"]
        assert service.status()["review"] is None and service.status()["busy"] == ""
        source.bytes = good
        assert await self.read(service) is None

    async def test_what_cannot_be_read(self, bench):
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        assert why(service.review, "9.0.0") == "nothing"
        await service.check()
        assert why(service.review, "9.0.1") == "changed"
        assert why(bench.service(data="").review, "9.0.0") == "no_data"

    async def test_a_new_start_forgets_it(self, bench):
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        await self.read(service)
        kept = service.review_file()
        assert why(bench.service().review_file) == "not_read" and not os.path.exists(kept)

    async def test_through_the_operations_zip_included(self, bench):
        service = bench.service(Source(*make(bench.root, "9.0.0", EVE)))
        helper = TestOperations()
        call = helper.channel(service)

        def transfer(op, **params):
            return asyncio.to_thread(
                control.LocalChannel(helper.plane).call, "transfer." + op, params)
        refused = await transfer("fetch", kind="review", id="-")
        assert refused.code == "conflict" and refused.detail["cause"] == "up_not_read"
        await call("check")
        assert (await call("review", version="")).code == "bad_request"
        assert (await call("review", version="9.0.0")).ok
        await service._task
        assert (await call("changes")).result["files"] > 0
        assert "9.0.0" in (await call("differences", path="src/version.py")).result["text"]
        opened = (await transfer("fetch", kind="review", id="-")).result
        piece = (await transfer("take", transfer=opened["transfer"],
                                path=opened["files"][0]["path"], seq=0)).result
        assert piece["data"][:4] == b"PK\x03\x04"


class TestLooking:
    async def test_one_source_that_fails_costs_only_itself(self, bench):
        bench.accept(ADA)
        bad = [Source(fails=OSError("down"), name="a"), Source(b"not an envelope", name="b")]
        service = bench.service(*bad, Source(*make(bench.root, "9.0.0", ADA)))
        await service.check()
        assert service.status()["available"]["version"] == "9.0.0"
        with pytest.raises(us.UpdateProblem) as problem:
            await bench.service(*bad).check()
        assert problem.value.code == "source" and "a: down" in str(problem.value)

    async def test_an_older_or_a_withdrawn_release_is_no_offer(self, bench):
        source = Source(*make(bench.root, "9.0.0", ADA))
        service = bench.service(source)
        await service.check()
        assert service.status()["available"]
        source.envelope = make(bench.root, "0.0.1", ADA)[0]
        await service.check()
        assert service.status()["available"] is None
        source.envelope = None
        await service.check()
        assert service.status()["available"] is None and service.checked_at

    @pytest.mark.parametrize("branch, answer, expected", [
        ("", {"tag_name": "v9.0.0", "body": "hi\x1b[0m", "assets": []}, ("9.0.0", "hi[0m")),
        ("main", None, ("9.0.0", "branch main")),
        ("", {"tag_name": "v0.0.1"}, None)])
    async def test_what_github_has_without_a_signature(self, monkeypatch, branch, answer,
                                                       expected):
        monkeypatch.setattr(updater, "_latest_release", lambda: answer)
        monkeypatch.setattr(updater, "_source_version", lambda _branch: "9.0.0")
        source = us.GitHubSource(lambda: branch)
        assert await source.latest() is None
        assert (source.unsigned and (source.unsigned.version, source.unsigned.notes)) \
            == expected

    async def test_a_signed_release_is_fetched_from_the_pinned_repository(self, monkeypatch):
        asked = []
        monkeypatch.setattr(updater, "_latest_release", lambda: {
            "tag_name": "v9.0.0", "assets": [
                {"name": "nmesh-9.0.0.json",
                 "browser_download_url": "http://192.0.2.1/evil"}]})
        monkeypatch.setattr(updater, "_fetch",
                            lambda url, **kwargs: asked.append((url, kwargs["max_bytes"])))
        monkeypatch.setenv("NMESH_UPDATE_REPO", "someone/fork")
        source = us.GitHubSource()
        await source.latest()
        assert source.unsigned is None and asked == [(
            "https://github.com/someone/fork/releases/download/v9.0.0/nmesh-9.0.0.json",
            package.MAX_ENVELOPE)]

    async def test_a_tree_nobody_signed_installs_like_the_rest(self, bench):
        source = us.GitHubSource()
        offer = us.Offer(source, "9.0.0", "")
        tree = write_tree(bench.root / "tree", files("9.0.0"))

        async def fetched(_offer, _directory):
            return tree
        source.tree = fetched
        service = bench.service()
        service._found["github"] = [offer]
        assert why(service.install, "9.0.0") == "unsigned"
        assert await install(service, "9.0.0", accept=True) is None
        assert bench.world.step() == boot.ON_TRIAL and bench.world.whole() == "9.0.0"


class TestOnItsOwn:
    async def test_two_keys_and_not_all_together(self, bench):
        bench.settings = {"updates": "auto"}
        bench.accept(ADA, BOB)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA, BOB)))
        await service._auto_pass()
        assert bench.slept == [us.SPREAD] and bench.restarts == 1
        assert bench.world.step() == boot.ON_TRIAL and bench.world.whole() == "9.0.0"

    @pytest.mark.parametrize("case", ["manual", "one key", "refused", "trial", "blocked"])
    async def test_not_otherwise(self, bench, case):
        bench.settings = {"updates": "manual" if case == "manual" else "auto"}
        bench.accept(ADA, BOB)
        signers = (ADA, EVE) if case == "one key" else (ADA, BOB)
        service = bench.service(Source(*make(bench.root, "9.0.0", *signers)))
        if case == "refused":
            state = bench.world._load()
            bench.world._refuse(state, "9.0.0-" + "a" * 12, "bad")
            bench.world._save(state)
        if case == "trial":
            bench.world.trial = lambda: {"needs_link": False}
        if case == "blocked":
            service.blocked = "checkout"
        await service._auto_pass()
        assert not bench.restarts and not bench.requested()
        assert not bench.slept and service.error is None    # it did not even begin

    async def test_what_changed_while_it_waited_counts(self, bench):
        bench.settings = {"updates": "auto"}
        bench.accept(ADA, BOB)
        service = bench.service(Source(*make(bench.root, "9.0.0", ADA, BOB)))

        async def change(_seconds):
            bench.settings = {"updates": "manual"}
        service._sleep = change
        await service._auto_pass()
        assert not bench.restarts

    async def test_when_it_looks(self, bench):
        source = Source()
        service = bench.service(source)
        watch = asyncio.ensure_future(service._watch())

        async def pause():
            for _ in range(20):
                await asyncio.sleep(0)
        await pause()
        assert source.asked == 0                       # manual: nobody asked
        bench.settings = {"updates": "auto", "update_when_active": True}
        bench.awake = False
        service.poke()
        await pause()
        assert source.asked == 0                       # nobody is here
        bench.awake = True
        service.poke()
        await asyncio.sleep(0.05)
        assert source.asked == 1
        bench.settings = {"updates": "auto", "update_check_minutes": 0}
        service.poke()
        await asyncio.sleep(0.05)
        assert source.asked == 1                       # never go looking
        watch.cancel()

    async def test_github_is_not_asked_at_every_look(self, bench):
        source = Source(name="github")
        source.every = 3600.0
        service = bench.service(source)
        await service._look(unasked=True)
        await service._look(unasked=True)
        assert source.asked == 1
        await service.check()
        assert source.asked == 2


class TestProvingItself:
    async def on_trial(self, bench, linked):
        bench.accept(ADA)
        bench.linked = linked
        await install(bench.service(Source(*make(bench.root, "9.0.0", ADA))), "9.0.0")
        bench.world.step()
        bench.restarts = 0
        return bench.service()

    async def test_staying_up_is_enough_without_a_link_before(self, bench):
        service = await self.on_trial(bench, linked=False)
        await service._settle()
        assert bench.slept == [boot.HEALTHY_AFTER] and bench.world.trial() is None
        assert service.status()["state"] == "proven"
        assert bench.world.step() == boot.PROVEN and bench.world.whole() == "9.0.0"

    async def test_a_node_that_was_linked_waits_for_a_link(self, bench):
        service = await self.on_trial(bench, linked=True)
        bench.linked = False

        async def sleep(seconds):
            bench.slept.append(seconds)
            bench.linked = len(bench.slept) == 4
        service._sleep = sleep
        await service._settle()
        assert bench.slept == [boot.HEALTHY_AFTER] + [us.LINK_AGAIN] * 3
        assert bench.world.trial() is None and not bench.restarts

    async def test_without_one_it_goes_back(self, bench, monkeypatch):
        service = await self.on_trial(bench, linked=True)
        bench.linked = False
        monkeypatch.setattr(boot, "LINK_WITHIN", 0.0)
        await service._settle()
        assert bench.restarts == 1 and bench.world.step() == boot.WENT_BACK
        assert "mesh" in service.status()["reason"]
        later = bench.service()
        later._say_how_it_went()
        assert "9.0.0 was taken back" in bench.said[-1][1]

    async def test_a_note_that_cannot_be_written_is_tried_again(self, bench):
        service = await self.on_trial(bench, linked=False)
        confirm, answers = bench.world.confirm, [False, False]
        bench.world.confirm = lambda: answers.pop() if answers else confirm()
        await service._settle()
        assert bench.slept == [boot.HEALTHY_AFTER, 60.0, 60.0]
        assert bench.world.trial() is None


class TestAPackageHandedOver:
    def send(self, service, part, data, size=5000):
        answer = None
        for at in range(0, len(data), size):
            answer = service.receive(part, at, data[at:at + size], at + size >= len(data))
        return answer

    async def test_envelope_then_artifact(self, bench):
        bench.accept(ADA)
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        service = bench.service()
        wants = self.send(service, "envelope", envelope)
        assert len(wants.pop("id")) == 64
        assert wants == {"version": "9.0.0", "platform": "any", "size": len(artifact),
                         "sha256": package._sha256(artifact)}
        self.send(service, "artifact", artifact)
        assert service.status()["available"]["source"] == "file"
        assert await install(service, "9.0.0") is None
        assert not os.path.exists(service._path("upload"))
        assert bench.world.step() == boot.ON_TRIAL

    async def test_nothing_out_of_place(self, bench):
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        service = bench.service()
        assert why(service.receive, "artifact", 0, b"x", True) == "upload"
        assert why(service.receive, "envelope", 5, b"x", False) == "upload"
        service.receive("envelope", 0, b"x" * package.MAX_ENVELOPE, False)
        assert why(service.receive, "envelope", package.MAX_ENVELOPE, b"x", True) == "upload"
        assert why(service.receive, "envelope", 0, b"{}", True) == "envelope"
        old = make(bench.root, "0.0.1", ADA)[0]
        assert why(self.send, service, "envelope", old) == "nothing"
        self.send(service, "envelope", envelope)
        assert why(service.receive, "artifact", 0, artifact + b"x", True) == "upload"


class TestKeys:
    def test_added_and_taken_away(self, bench):
        service = bench.service()
        name = service.trust(ADA.dsa_public_key.hex(), "Ada\n")
        assert service.keys() == [{"key_id": name, "name": "Ada", "node": ""}]
        assert package.load_keys(bench.world._path("keys.json")) == {
            ADA.dsa_public_key: "Ada"}
        assert service.untrust(name) == "Ada" and service.keys() == []
        assert why(service.untrust, name) == why(service.trust, "abcd", "x") == "keys"

    def test_root_writes_them_where_root_runs_them(self, bench):
        bench.world.system = True
        service = bench.service()
        with pytest.raises(us.UpdateProblem, match="sudo nmeshctl keys add") as problem:
            service.trust(ADA.dsa_public_key.hex(), "Ada")
        assert problem.value.code == "root" and len(str(problem.value)) < 200
        assert why(service.untrust, "ab" * 20) == "root"
        assert not os.path.exists(bench.world._path("keys.json"))

    def test_a_file_that_cannot_be_read_is_not_written_over(self, bench):
        path = bench.world._path("keys.json")
        for damaged in ("{", '{"keys": [{"name": "x", "key": "zz"}]}'):
            with open(path, "w") as handle:
                handle.write(damaged)
            assert why(bench.service().trust, ADA.dsa_public_key.hex(), "Ada") == "keys"
            assert open(path).read() == damaged


class TestKeysAskedAtEveryMessage:
    def test_read_again_when_a_file_changed_and_not_otherwise(self, bench, monkeypatch):
        service, path = bench.service(), bench.world._path("keys.json")
        reads, real = [], package.load_keys
        monkeypatch.setattr(package, "load_keys",
                            lambda file: reads.append(file) or real(file))
        shipped = set(service.known_keys())
        assert ADA.dsa_public_key not in shipped
        bench.accept(ADA)
        assert set(service.known_keys()) == shipped | {ADA.dsa_public_key}
        ada = release_keys.key_id(ADA.dsa_public_key)
        bench.accept(BOB)
        release_keys.remove(path, ada)
        assert set(service.known_keys()) == shipped | {BOB.dsa_public_key}
        read = len(reads)
        for _ in range(50):
            service.known_keys()
        assert len(reads) == read


class TestPublishing:
    @pytest.fixture(autouse=True)
    def installed(self, bench, monkeypatch):
        tree = write_tree(str(bench.root / "mine"), files(__version__))
        monkeypatch.setattr(updater, "install_root", lambda: tree)

    def node(self, bench, *sources):
        """A service, and what it asked to be served: ``(release, path, runs)``."""
        service, served = bench.service(*sources), []

        async def serve(envelope, path, runs):
            assert package._sha256(open(path, "rb").read()) == package.parse(
                envelope, package.oqs_verify).artifacts[0].sha256
            served.append((package.parse(envelope, package.oqs_verify), path, runs))
        service._serve, service._own_signer = serve, (BOB.dsa_public_key, BOB.sign)
        service._let_go = lambda release_id: served.append(release_id)
        return service, served

    async def publish(self, service, which="", notes="", sign=True):
        service.publish(which, notes, sign)
        assert why(service.publish, which, notes, sign) == "busy"
        await service._task
        assert service.busy == ""
        return service.error

    async def test_what_runs_signed_by_the_node(self, bench):
        service, served = self.node(bench)
        assert await self.publish(service, notes="mine") is None
        [(release, path, runs)] = served
        assert release.signers == (BOB.dsa_public_key,) and runs
        assert (release.version, release.notes) == (__version__, "mine")
        assert service.published() == {"id": release.id, "version": __version__}
        # Another start serves it again, and knows it for the one that runs.
        later, again = self.node(bench, Source(open(service._path(
            "published", "envelope.json"), "rb").read()))
        await later.share()
        assert [(r.id, runs) for r, _path, runs in again] == [(release.id, True)]
        await later.check()
        [row] = later.list_versions()["versions"]
        assert row["runs"] and why(later.install, row["id"], True) == "nothing"
        assert later.status()["available"] is None

    async def test_a_signature_added_to_the_one_that_runs(self, bench):
        bench.accept(ADA)
        first = bench.service(Source(*make(bench.root, "9.0.0", ADA)))
        await install(first, "9.0.0")
        bench.world.step()
        service, served = self.node(bench)
        assert await self.publish(service, notes="ignored: the text is signed") is None
        assert served[0][0].signers == (ADA.dsa_public_key, BOB.dsa_public_key)
        assert served[0][0].notes == "notes" and served[0][0].version == "9.0.0"

    async def test_a_package_somebody_signed_elsewhere(self, bench):
        service, served = self.node(bench)
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        service.receive("envelope", 0, envelope, True)
        wanted = package.parse(envelope, package.oqs_verify).id
        assert (await self.publish(service, wanted, sign=False))["code"] == "publish"
        service.receive("artifact", 0, artifact, True)
        assert await self.publish(service, wanted, sign=False) is None
        assert served[-1][0].signers == (ADA.dsa_public_key,) and served[-1][2] is False
        assert why(service.publish, "ab" * 32, "", True) == "publish_none"
        # Not what runs, and served again at the next start all the same.
        later, again = self.node(bench)
        await later.share()
        assert [runs for _release, _path, runs in again] == [False]

    async def test_nobody_signed_it(self, bench):
        service, served = self.node(bench)
        envelope, artifact = make(bench.root, "9.0.0")
        service.receive("envelope", 0, envelope, True)
        service.receive("artifact", 0, artifact, True)
        wanted = service._found["file"][0].id
        assert "nobody has signed" in (await self.publish(service, wanted, sign=False))["reason"]
        assert not served and service.published() is None

    async def test_other_bytes_than_the_signed_ones(self, bench):
        service, served = self.node(bench)
        envelope, artifact = make(bench.root, "9.0.0", ADA)
        service.receive("envelope", 0, envelope, True)
        service.receive("artifact", 0, artifact[:-1] + b"x", True)
        assert await self.publish(service, service._found["file"][0].id)
        assert not served and service.published() is None

    async def test_no_more(self, bench):
        service, served = self.node(bench)
        assert why(service.unpublish) == "publish_none"
        await self.publish(service)
        service.unpublish()
        await service._task
        assert served[1:] == [served[0][0].id] and service.published() is None


class TestWhereNothingCanBeInstalled:
    @pytest.mark.parametrize("setup, expected", [
        ([".git/x"], "checkout"), ([".venv/x"], "old_layout"), ([], "loose")])
    def test_it_says_so(self, bench, monkeypatch, setup, expected):
        root = bench.root / "elsewhere"
        write_tree(root, {name: "" for name in setup} or {"a": ""})
        monkeypatch.setattr(updater, "install_root", lambda: str(root))
        service = bench.service(versions=None)
        status = service.status()
        assert status["blocked"] == expected and status["blocked_reason"]
        assert status["version"] == __version__ and not status["can_rollback"]
        for call in (lambda: service.install("9.0.0"), service.rollback,
                     lambda: service.receive("envelope", 0, b"", True)):
            assert why(call) == expected

    def test_a_container(self, bench, monkeypatch):
        monkeypatch.setattr(updater, "install_root", lambda: str(bench.root / "none"))
        monkeypatch.setattr(updater, "in_container", lambda: True)
        assert bench.service(versions=None).blocked == "container"

    def test_requests_nobody_would_read(self, bench, monkeypatch, tmp_path):
        assert bench.service().blocked == ""
        assert bench.service(data=None).blocked == "no_data"
        assert bench.service(data=str(tmp_path)).blocked == "data_elsewhere"
        monkeypatch.setenv("NMESH_DATA", str(tmp_path))
        assert bench.service(data=str(tmp_path)).blocked == ""
        monkeypatch.delenv("NMESH_DATA")
        bench.world.system = True
        monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
        assert bench.service().blocked == "by_hand"
        monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
        assert bench.service().blocked == ""


# -- downloading ------------------------------------------------------------------

class TestDownload:
    @pytest.fixture
    def server(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            body, cut, ranges, seen = b"0123456789" * 20000, [], True, []

            def do_GET(self):
                wanted = self.headers.get("Range")
                self.seen.append(wanted)
                start = int(wanted[6:-1]) if wanted and self.ranges else 0
                if start and start >= len(self.body):
                    self.send_error(416)
                    return
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(self.body) - start))
                if start:
                    self.send_header("Content-Range",
                                     f"bytes {start}-{len(self.body) - 1}/{len(self.body)}")
                self.end_headers()
                stop = self.cut.pop(0) if self.cut else len(self.body)
                self.wfile.write(self.body[start:stop])

            def log_message(self, *_args):
                pass
        Handler.seen = []
        Handler.cut = []
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        Handler.url = f"http://127.0.0.1:{httpd.server_port}/a"
        yield Handler
        httpd.shutdown()
        httpd.server_close()

    def get(self, server, tmp_path, size=None):
        dest, seen = str(tmp_path / "part"), []
        us.download(server.url, dest, size or len(server.body),
                    lambda *step: seen.append(step), threading.Event())
        return open(dest, "rb").read(), seen

    def test_goes_on_where_it_was_cut(self, server, tmp_path):
        server.cut[:] = [70000, 150000]
        content, seen = self.get(server, tmp_path)
        assert content == server.body and seen[-1] == (len(content), len(content))
        assert server.seen == [None, "bytes=70000-", "bytes=150000-"]
        self.get(server, tmp_path)
        assert len(server.seen) == 3                    # whole: nothing asked

    def test_a_server_that_starts_over_is_followed(self, server, tmp_path):
        server.ranges = False
        (tmp_path / "part").write_bytes(b"0123")
        assert self.get(server, tmp_path)[0] == server.body

    def test_never_more_than_was_signed(self, server, tmp_path):
        assert len(self.get(server, tmp_path, size=1000)[0]) == 1000

    def test_what_is_not_there_is_said(self, server, tmp_path):
        with pytest.raises(us.UpdateProblem, match="could not be downloaded"):
            us.download(server.url, str(tmp_path / "no" / "part"), 10,
                        lambda *_step: None, threading.Event())


@pytest.mark.parametrize("document", [
    None, [], {}, {"tag_name": 3}, {"tag_name": "v1"}, {"tag_name": "../../x"},
    {"tag_name": "v1.2.3\n"}, {"tag_name": "v1.2.3/../x"}])
def test_an_answer_that_names_no_version(document):
    assert why(us.github_release, document) == "source"


# -- the control plane --------------------------------------------------------------

class TestOperations:
    def channel(self, service, path=None):
        context = control.Context(node=None, loop=asyncio.get_running_loop(),
                                  config_path=path)
        plane = control.build(context)
        if service is not None:
            context.provide(updates=service)
        self.plane = plane

        async def call(op, **params):
            return await asyncio.to_thread(
                control.LocalChannel(plane).call, "updates." + op, params)
        return call

    async def test_from_a_look_to_a_restart(self, bench):
        bench.accept(ADA)
        call = self.channel(bench.service(Source(*make(bench.root, "9.0.0", ADA))))
        assert (await call("check")).result["available"]["version"] == "9.0.0"
        for refused in (await call("install", version="9.0.0", confirm=False),
                        await call("rollback", confirm=False),
                        await call("trust", key="ab", name="x", confirm=False)):
            assert refused.code == "bad_request"
        reply = await call("install", version="9.0.1", confirm=True)
        assert reply.code == "conflict" and reply.detail == {
            "why": "changed", "cause": "up_changed"}
        assert (await call("install", version="9.0.0", confirm=True)).ok
        while not bench.restarts:
            await asyncio.sleep(0.01)
        assert (await call("status")).result["busy"] == "restart"

    async def test_each_reason_is_also_named_for_a_page(self, bench):
        service = bench.service(Source(*make(bench.root, "9.0.0", BOB)))
        call = self.channel(service)
        bench.accept(ADA)
        offer = (await call("check")).result["available"]
        assert offer["why"] == "choose"
        assert offer["said"] == {"reason": {"cause": "up_choose", "with": {}}}
        # What the service holds is not written to.
        assert "said" not in service.status()["available"]

    async def test_the_mode_is_the_setting(self, bench, tmp_path):
        path = str(tmp_path / "nmesh.conf")
        service = bench.service()
        call = self.channel(service, path)
        assert (await call("mode", mode="auto")).ok
        assert "updates = auto" in open(path).read() and service._wake.is_set()
        assert (await call("mode", mode="always")).code == "bad_request"
        assert (await self.channel(service)("mode", mode="auto")).code == "conflict"

    async def test_a_node_nothing_updates(self):
        assert (await self.channel(None)("status")).code == "unavailable"

    async def test_what_decides_the_program_needs_govern(self, bench):
        self.channel(None)
        here = {row["name"]: row["reach"] for module in self.plane.catalogue()
                if module["module"] == "updates" for row in module["operations"]}
        assert {name for name, reach in here.items() if reach == "remote"} == {
            "status", "check", "keys", "review", "changes", "differences"}
        assert set(here.values()) == {"remote", "govern"}


# -- coming back ----------------------------------------------------------------------

class TestComingBack:
    @pytest.fixture
    def layout(self, tmp_path, monkeypatch):
        for name in ("NMESH_WATCHED", "NMESH_SERVICE_MANAGED", "NMESH_VENV"):
            monkeypatch.delenv(name, raising=False)

        monkeypatch.setattr(updater, "in_container", lambda: False)

        def at(prefix, tree, *args):
            write_tree(tree, {"scripts/nmesh_node.py": "", "src/a": ""})
            write_tree(prefix, {"start.sh": ""})
            monkeypatch.setattr(updater, "install_root", lambda: str(tree))
            monkeypatch.setattr(updater, "_LAUNCH", (
                sys.executable, [str(tree / "scripts/nmesh_node.py"), *args], str(prefix)))
        return at

    def test_an_installation_comes_back_through_its_entry(self, tmp_path, layout,
                                                          monkeypatch):
        layout(tmp_path, tmp_path / "versions" / "1.2.3-0123456789ab",
               "--data", "/d", "--fleet")
        mode, launch, _ = updater.restart_plan()
        assert mode == updater.RESTART_REEXEC and launch[1:] == (
            [str(tmp_path / "start.sh"), "--fleet"], str(tmp_path))
        monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
        assert updater.restart_plan()[0] == updater.RESTART_SERVICE
        monkeypatch.setenv("NMESH_WATCHED", "1")
        assert updater.restart_plan()[0] == updater.RESTART_WATCHED

    def test_the_layout_before_too_so_that_it_is_converted(self, tmp_path, layout):
        write_tree(tmp_path, {".venv/x": ""})
        layout(tmp_path, tmp_path, "--data", "/d", "--fleet")
        assert updater.restart_plan()[1][1] == [str(tmp_path / "start.sh"), "--fleet"]

    def test_what_no_start_sh_started_is_started_as_it_was(self, tmp_path, layout):
        write_tree(tmp_path, {".venv/x": ""})
        layout(tmp_path, tmp_path, "--fleet")
        assert updater.restart_plan()[1][0] == sys.executable

    def test_under_a_watch_it_leaves_with_the_status_that_asks_for_more(self, monkeypatch):
        from src import webconsole
        left = []
        monkeypatch.setattr(webconsole.os, "_exit", left.append)
        console = types.SimpleNamespace(_RESTART_DELAY=0, _loop=None,
                                        _stop_everything=None, _abandon=None)
        webconsole.WebConsole._restart_now(console, updater.RESTART_WATCHED)
        assert left[0] == boot.RESTART_STATUS


class TestStartShConverts:
    """The root `start.sh` of a tree installed the old way."""

    @pytest.fixture
    def old(self, tmp_path):
        root = tmp_path / "app"
        content = files("0.5.0")
        with open(os.path.join(ROOT, "start.sh"), encoding="utf-8") as handle:
            # Up to where it would install packages.
            content["start.sh"] = handle.read().partition("# ── colours")[0] \
                + 'echo "WENT ON"\n'
        with open(os.path.join(ROOT, "src", "boot_guard.py"), encoding="utf-8") as handle:
            content["src/boot_guard.py"] = handle.read()
        content["scripts/nmesh_node.py"] = (
            "import sys\nprint('RAN', __file__, sys.argv[1:], flush=True)\n")
        write_tree(root, content)
        os.makedirs(root / ".venv" / "bin")
        (root / ".venv" / "bin" / "python").write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        (root / ".venv" / "bin" / "python").chmod(0o755)
        return root

    def start(self, root, **env):
        return subprocess.run(
            ["bash", str(root / "start.sh"), "--fleet"], capture_output=True, text=True,
            timeout=120, stdin=subprocess.DEVNULL,
            env={"PATH": os.environ["PATH"], "HOME": str(root.parent), **env})

    def test_once_it_is_proven(self, old):
        (old / ".nmesh-trial.json").write_text(json.dumps(
            {"version": "0.5.0", "previous": "0.4.1", "boots": 0, "at": 1}))
        assert "WENT ON" in self.start(old).stdout
        assert not (old / "versions").exists()          # on trial: the old guard's
        assert json.loads((old / ".nmesh-trial.json").read_text())["boots"] == 1
        (old / ".nmesh-trial.json").unlink()
        done = self.start(old)
        tree = old / "versions" / "0.5.0-legacy"
        assert done.returncode == 0, done.stderr
        assert f"RAN {tree}/scripts/nmesh_node.py ['--data', '{old}/data', '--fleet']" \
            in done.stdout
        assert "nmesh-entry" in (old / "start.sh").read_text()
        assert self.start(old).stdout.count("RAN") == 1

    @pytest.mark.parametrize("left_alone", [".git", "NMESH_SETUP_ONLY", "NMESH_VENV"])
    def test_but_not_what_is_no_installation(self, old, left_alone):
        env = {}
        if left_alone == ".git":
            (old / ".git").mkdir()
        else:
            env = {left_alone: str(old / ".venv")}
        assert "WENT ON" in self.start(old, **env).stdout
        assert not (old / "versions").exists()

    def test_a_failure_starts_what_was_there(self, old):
        (old / "versions").write_text("in the way")
        done = self.start(old)
        assert "nmesh-entry" not in (old / "start.sh").read_text()
        assert "WENT ON" in done.stdout

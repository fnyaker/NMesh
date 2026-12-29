"""
What GitHub offers, what kind of installation this is, and how to come back
(`src/updater.py`).

Downloaded code replaces the running code, so this is mostly about what must
**refuse**: an unreadable version that is never "newer", an answer that is not
one, an archive reaching outside its directory. No test touches the network.
"""
import io
import json
import os
import sys
import tarfile
import tomllib
import urllib.error
from pathlib import Path

import pytest

from src import updater
from src.release_package import newer as is_newer
from src.version import __version__, parse

ROOT = Path(__file__).resolve().parent.parent


class TestVersionComparison:
    def test_matches_pyproject(self):
        """Two sources of truth drifting apart means a wrong version shown to
        the operator."""
        with open(ROOT / "pyproject.toml", "rb") as handle:
            assert tomllib.load(handle)["project"]["version"] == __version__

    def test_newer_is_newer(self):
        assert is_newer("v9.0.0", "0.1.0") is True
        assert is_newer("v0.2.0", "0.1.0") is True
        assert is_newer("v0.1.1", "0.1.0") is True

    def test_same_or_older_is_not(self):
        assert is_newer("v0.1.0", "0.1.0") is False
        assert is_newer("v0.0.9", "0.1.0") is False
        assert is_newer("v0.1.0", "0.2.0") is False

    def test_the_patch_number_is_not_capped_at_nine(self):
        """The project counts the patch number up freely (AGENTS.md), so it is
        compared as a number, never as a character: 0.1.100 is newer than
        0.1.99, and a minor bump still beats any patch count."""
        assert is_newer("v0.1.10", "0.1.9") is True
        assert is_newer("v0.1.100", "0.1.99") is True
        assert is_newer("v0.1.99", "0.1.100") is False
        assert is_newer("v0.2.0", "0.1.100") is True

    def test_prerelease_sorts_before_its_release(self):
        assert is_newer("v0.2.0-rc1", "0.2.0") is False
        assert is_newer("v0.2.0", "0.2.0-rc1") is True

    def test_unparseable_is_never_newer(self):
        """A tag we cannot read must never trigger an update towards something
        we cannot identify."""
        for junk in ("nightly", "latest", "", None, 42, "v", "release-2024"):
            assert is_newer(junk, "0.1.0") is False

    def test_parse_shapes(self):
        assert parse("v1.2.3") == (1, 2, 3, "")
        assert parse("1.2") == (1, 2, 0, "")
        assert parse("v2") == (2, 0, 0, "")
        assert parse("v1.2.3-rc1") == (1, 2, 3, "-rc1")
        assert parse("garbage") is None


def _answers(monkeypatch, answer):
    """GitHub says this to whoever asks; returns what was asked."""
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.delenv("NMESH_UPDATE_REPO", raising=False)
    monkeypatch.setattr(updater, "_fetch", fetch)
    return asked


def _http(code):
    return urllib.error.HTTPError("https://example/", code, "", None, None)


class TestWhatGitHubAnswers:
    def test_the_latest_release(self, monkeypatch):
        asked = _answers(monkeypatch, json.dumps({"tag_name": "v9.0.0"}).encode())
        assert updater._latest_release() == {"tag_name": "v9.0.0"}
        assert asked == [f"https://api.github.com/repos/{updater.DEFAULT_REPO}"
                         "/releases/latest"]

    @pytest.mark.parametrize("answer, said", [
        (b"<html>", "unreadable"), (b"\xff\xfe", "unreadable"), (b"[1]", "unreadable"),
        (_http(404), "no published release"), (_http(503), "answered 503"),
        (urllib.error.URLError("no route"), "could not reach GitHub: no route"),
        (OSError("cut"), "could not reach GitHub: cut")])
    def test_anything_else_is_an_error_in_words(self, monkeypatch, answer, said):
        _answers(monkeypatch, answer)
        with pytest.raises(updater.UpdateError, match=said):
            updater._latest_release()

    def test_an_answer_too_large_is_refused_not_cut(self, monkeypatch):
        monkeypatch.setattr(updater.urllib.request, "urlopen",
                            lambda *_args, **_kwargs: io.BytesIO(b"x" * 11))
        with pytest.raises(updater.UpdateError, match="implausibly large"):
            updater._fetch("https://example/", timeout=1, max_bytes=10)
        assert updater._fetch("https://example/", timeout=1, max_bytes=11) == b"x" * 11


class TestFollowingABranch:
    """`src/version.py` at a branch, instead of the published releases."""

    def test_the_branch_says_what_the_latest_version_is(self, monkeypatch):
        asked = _answers(monkeypatch, b'__version__ = "99.0.0"\n')
        assert updater._source_version("main") == "99.0.0"
        assert asked == [f"https://raw.githubusercontent.com/{updater.DEFAULT_REPO}"
                         "/main/src/version.py"]

    @pytest.mark.parametrize("answer, said", [
        (b"# nothing here\n", "no version"),
        (b'__version__ = "tomorrow"\n', "cannot be read"),
        (b'__version__ = "9.9.9 <script>"\n', "cannot be read"),
        (_http(404), "has no src/version.py on main"), (_http(500), "answered 500"),
        (OSError("cut"), "could not reach GitHub")])
    def test_a_file_that_does_not_is_an_error(self, monkeypatch, answer, said):
        _answers(monkeypatch, answer)
        with pytest.raises(updater.UpdateError, match=said):
            updater._source_version("main")

    def test_the_environment_names_the_branch(self, tmp_path, monkeypatch):
        path = tmp_path / "nmesh.conf"
        path.write_text("update_branch = testing\n")
        monkeypatch.setenv(updater.UPDATE_BRANCH_ENV, "main")
        assert updater.update_branch(str(path)) == "main"
        # A name that would leave the repository counts as none, not as the file's.
        for bad in ("../../elsewhere", "/etc", "a branch", "x" * 200):
            monkeypatch.setenv(updater.UPDATE_BRANCH_ENV, bad)
            assert updater.update_branch(str(path)) == "", bad

    def test_the_configuration_file_names_the_branch(self, tmp_path,
                                                     monkeypatch):
        monkeypatch.delenv(updater.UPDATE_BRANCH_ENV, raising=False)
        path = tmp_path / "nmesh.conf"
        path.write_text("update_branch = testing\n")
        assert updater.update_branch(str(path)) == "testing"

    def test_no_branch_means_the_releases(self, tmp_path, monkeypatch):
        monkeypatch.delenv(updater.UPDATE_BRANCH_ENV, raising=False)
        path = tmp_path / "nmesh.conf"
        path.write_text("update_branch =\n")
        assert updater.update_branch(str(path)) == ""

    def test_a_branch_the_file_would_refuse_is_not_followed(self, tmp_path,
                                                            monkeypatch):
        monkeypatch.delenv(updater.UPDATE_BRANCH_ENV, raising=False)
        path = tmp_path / "nmesh.conf"
        path.write_text("update_branch = ../elsewhere\n")
        assert updater.update_branch(str(path)) == ""


def _make_release_tarball(entries: dict, top: str = "NMesh-1.0") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in entries.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            data = content.encode()
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class TestDownloading:
    def test_a_tag_is_asked_as_a_tag_and_a_branch_as_a_branch(self, monkeypatch):
        asked = _answers(monkeypatch, b"archive")
        assert updater._download("v9.0.0") == updater._download_branch("main") == b"archive"
        base = f"https://codeload.github.com/{updater.DEFAULT_REPO}/tar.gz/refs/"
        assert asked == [base + "tags/v9.0.0", base + "heads/main"]

    @pytest.mark.parametrize("failure, said", [(_http(404), "answered 404"),
                                               (OSError("cut"), "cut")])
    def test_what_does_not_arrive_is_said(self, monkeypatch, failure, said):
        _answers(monkeypatch, failure)
        with pytest.raises(updater.UpdateError, match=said):
            updater._download_branch("main")

    @pytest.mark.parametrize("files, said", [
        ({"src/version.py": '__version__ = "99.0.0"\n'}, ""),
        ({"src/version.py": '__version__ = "99.0.1"\n'}, "now carries 99.0.1"),
        ({"src/version.py": "nothing\n"}, "now carries no version"),
        ({"src/node.py": "code\n"}, "declares no version")])
    def test_a_branch_that_moved_since_the_look_is_refused(self, tmp_path, files, said):
        """A tag names one commit for good; a branch, what was pushed last."""
        source = updater._extract(_make_release_tarball(files), str(tmp_path / "stage"))
        if not said:
            updater._tree_version(source, "99.0.0")
            return
        with pytest.raises(updater.UpdateError, match=said):
            updater._tree_version(source, "99.0.0")


class TestTheLayout:
    @pytest.mark.parametrize("made, inside, expected", [
        ((), False, updater.LOOSE), ((), True, updater.CONTAINER),
        ((".venv",), True, updater.OLD), ((".venv", ".git"), True, updater.CHECKOUT)])
    def test_of_one_tree(self, tmp_path, monkeypatch, made, inside, expected):
        for name in made:
            (tmp_path / name).mkdir()
        monkeypatch.setattr(updater, "install_root", lambda: str(tmp_path))
        monkeypatch.setattr(updater, "in_container", lambda: inside)
        assert updater.layout() == expected and updater.installed_prefix() == ""

    def test_of_a_version_beside_others(self, tmp_path, monkeypatch):
        tree = tmp_path / "versions" / "1.2.3-0123456789ab"
        (tree / ".git").mkdir(parents=True)
        monkeypatch.setattr(updater, "install_root", lambda: str(tree))
        assert updater.layout() == updater.VERSIONS
        assert updater.installed_prefix() == str(tmp_path)
        monkeypatch.setattr(updater, "install_root", lambda: str(tree.parent / "mine"))
        assert updater.installed_prefix() == ""


class TestGuards:
    def test_repo_is_pinned_by_default(self, monkeypatch):
        monkeypatch.delenv("NMESH_UPDATE_REPO", raising=False)
        assert updater.repo() == updater.DEFAULT_REPO

    def test_repo_can_be_pointed_at_a_fork(self, monkeypatch):
        monkeypatch.setenv("NMESH_UPDATE_REPO", "someone/fork")
        assert updater.repo() == "someone/fork"

    @pytest.mark.parametrize("raw", [
        "someone/fork/../../orgs/x", "someone/..", "someone/.", "someone",
        "someone/fork?x=1", "someone/fork#x", "-someone/fork", "a" * 40 + "/fork",
        "someone/fork\n", "some one/fork", "someone/" + "f" * 101, ""])
    def test_a_repo_github_could_not_name_falls_back_to_the_pinned_one(
            self, monkeypatch, raw):
        monkeypatch.setenv("NMESH_UPDATE_REPO", raw)
        assert updater.repo() == updater.DEFAULT_REPO

    def test_service_managed_only_when_told(self, monkeypatch):
        monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
        assert updater.service_managed() is False
        monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
        assert updater.service_managed() is True

    def test_a_supervisor_is_preferred_over_re_execing(self, monkeypatch):
        monkeypatch.setenv("NMESH_SERVICE_MANAGED", "1")
        mode, _launch, reason = updater.restart_plan()
        assert mode == updater.RESTART_SERVICE and reason == ""

    def test_it_re_execs_itself_with_no_supervisor(self, monkeypatch, tmp_path):
        """The Termux case: no init a package can reach, so the node replaces
        its own process image rather than sitting on an installed update."""
        monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
        script = tmp_path / "nmesh_node.py"
        script.write_text("")
        monkeypatch.setattr(updater, "_LAUNCH",
                            (sys.executable, [str(script), "--fleet"],
                             str(tmp_path)))
        mode, launch, reason = updater.restart_plan()
        assert mode == updater.RESTART_REEXEC and reason == ""
        assert launch == (sys.executable, [str(script), "--fleet"], str(tmp_path))
        assert updater.restart_possible() == (True, "")

    def test_it_refuses_when_the_launch_is_gone(self, monkeypatch, tmp_path):
        monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
        monkeypatch.setattr(updater, "_LAUNCH",
                            (sys.executable, [str(tmp_path / "vanished.py")],
                             str(tmp_path)))
        ok, reason = updater.restart_possible()
        assert ok is False and "vanished.py" in reason

    def test_it_refuses_with_no_interpreter(self, monkeypatch, tmp_path):
        monkeypatch.delenv("NMESH_SERVICE_MANAGED", raising=False)
        monkeypatch.setattr(updater, "_LAUNCH",
                            (str(tmp_path / "gone"), ["x.py"], str(tmp_path)))
        ok, reason = updater.restart_possible()
        assert ok is False and "interpreter" in reason

    def test_install_root_holds_src(self):
        assert os.path.isdir(os.path.join(updater.install_root(), "src"))

    async def test_bounded_call_gives_up(self):
        """A call that never returns must not block the node."""
        import threading
        with pytest.raises(updater.UpdateError, match="timed out"):
            await updater._bounded(lambda: threading.Event().wait(30), 0.2)

    async def test_bounded_call_relays_errors(self):
        def boom():
            raise updater.UpdateError("nope")

        with pytest.raises(updater.UpdateError, match="nope"):
            await updater._bounded(boom, 5)


class TestArchiveSafety:
    """The refusal must not depend on the interpreter's `tarfile` filter: the
    members are checked before any extraction."""

    def _extract(self, tmp_path, build):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            build(archive)
        # In our words: `tarfile`'s own refusal reads "the downloaded archive…".
        with pytest.raises(updater.UpdateError, match="^the archive "):
            updater._extract(buffer.getvalue(), str(tmp_path / "stage"))

    def test_absolute_path(self, tmp_path):
        def build(archive):
            info = tarfile.TarInfo("/etc/passwd")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        self._extract(tmp_path, build)

    def test_parent_traversal(self, tmp_path):
        def build(archive):
            info = tarfile.TarInfo("NMesh/../../escape")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        self._extract(tmp_path, build)

    def test_symlink_out_of_the_tree(self, tmp_path):
        def build(archive):
            info = tarfile.TarInfo("NMesh/evil")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/shadow"
            archive.addfile(info)
        self._extract(tmp_path, build)

    def test_special_file(self, tmp_path):
        def build(archive):
            info = tarfile.TarInfo("NMesh/dev")
            info.type = tarfile.CHRTYPE
            archive.addfile(info)
        self._extract(tmp_path, build)

    @pytest.mark.parametrize("junk", [b"", b"not a tarball at all"])
    def test_junk(self, tmp_path, junk):
        with pytest.raises(updater.UpdateError, match="unusable"):
            updater._extract(junk, str(tmp_path / "stage"))

    def test_two_top_level_directories(self, tmp_path):
        def build(archive):
            for top in ("a", "b"):
                info = tarfile.TarInfo(f"{top}/src/x.py")
                info.size = 1
                archive.addfile(info, io.BytesIO(b"x"))
        self._extract(tmp_path, build)

    def test_a_normal_release_extracts(self, tmp_path):
        archive = _make_release_tarball({"src/node.py": "x\n", "start.sh": "y\n"})
        source = updater._extract(archive, str(tmp_path / "stage"))
        assert os.path.isfile(os.path.join(source, "start.sh"))

"""Reading a version before trusting it (`src/release_review.py`). Whoever wrote
that version may want to deceive the reader, the reader's tool, or stall both."""
import json
import os
import time
import zipfile

import pytest

from src import release_package as package
from src import release_review as review

ABOUT = {"mine": "1.0.0", "theirs": "1.1.0", "notes": "all good"}


def one(before, after, path="src/a.py", align=True):
    pack = lambda text: None if text is None else (text, False)     # noqa: E731
    return review.compare(path, pack(before), pack(after), align)


class TestOneFile:
    def test_what_changed_is_counted_and_shown(self):
        change, text = one(b"a\nb\nc\n", b"a\nB\nc\nd\n")
        assert change == {"path": "src/a.py", "kind": "changed", "plus": 2, "minus": 1,
                          "flags": []}
        assert "\n-b\n+B\n" in text and "\n+d\n" in text

    def test_added_and_removed(self):
        assert one(None, b"x\n")[0]["kind"] == "added"
        change, text = one(b"x\n", None)
        assert change["kind"] == "removed" and "+++ /dev/null" in text and "\n-x\n" in text

    @pytest.mark.parametrize("sly", ["\u202e", "\u200b", "\u2066", "\ufeff", "\x1b", "\r",
                                     "\u2028", "\U000e0041", "\xad"])
    def test_what_does_not_show_is_shown(self, sly):
        change, text = one(b"a\n", f"a{sly}\n".encode())
        assert change["flags"] == ["hidden"]
        assert sly not in text and f"<U+{ord(sly):04X}>" in text

    def test_what_was_already_there_is_not_held_against_the_change(self):
        assert one("a\u200b\nb\n".encode(), "a\u200b\nc\n".encode())[0]["flags"] == []

    def test_a_line_that_runs_off_the_screen(self):
        assert one(b"", b"x" * 1001)[0]["flags"] == ["long"]
        assert one(b"", b"x" * 1000)[0]["flags"] == []

    @pytest.mark.parametrize("content", [b"\xff\xfe", b"a\0b"])
    def test_what_is_not_text_says_so(self, content):
        change, text = one(b"a", content)
        assert change["flags"] == ["binary"] and "not text" in text

    def test_compiled_code_is_named(self):
        # Python runs one in place of the source beside it.
        assert "compiled" in one(None, b"x", "src/__pycache__/node.cpython-311.pyc")[0]["flags"]

    @pytest.mark.parametrize("path", ["install.sh", "src/boot.py", "src/release_package.py",
                                      "scripts/requirements.lock", "src/proto2/exchange.py",
                                      "src/control/modules/updates.py"])
    def test_what_decides_trust_is_named(self, path):
        assert "sensitive" in one(b"a", b"b", path)[0]["flags"]
        assert os.path.exists(os.path.join(os.path.dirname(__file__), "..", path))

    def test_a_file_that_becomes_a_program(self):
        change, text = review.compare("tool", (b"a", False), (b"a", True))
        assert "# executable: yes" in text and change["kind"] == "changed"

    def test_too_large_to_line_up_is_all_removed_then_all_added(self, monkeypatch):
        monkeypatch.setattr(review, "MAX_LINES", 3)
        change, text = one(b"a\nb\nc", b"a\nb\nc\nd")
        assert change["flags"] == ["unaligned"] and (change["plus"], change["minus"]) == (4, 3)
        assert one(b"a\nb\nc", b"a\nb\nd")[0]["flags"] == []


@pytest.fixture
def trees(tmp_path):
    def tree(name, files):
        for path, content in files.items():
            target = tmp_path / name / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return str(tmp_path / name)
    return tree


def packed(tmp_path, root):
    path = tmp_path / "new.nmpkg"
    path.write_bytes(package.build_artifact(root))
    return str(path)


BASE = {"src/version.py": b'__version__ = "1.0.0"\n', "src/a.py": b"one\n", "same": b"s\n"}


class TestTheZip:
    def made(self, tmp_path, trees, **new):
        files = {**BASE, **new.pop("files", {})}
        out = str(tmp_path / "out.zip")
        review.review(trees("old", BASE), packed(tmp_path, trees("new", files)), out,
                      {**ABOUT, **new})
        return out

    def test_it_holds_both_and_what_differs(self, tmp_path, trees):
        out = self.made(tmp_path, trees, files={"src/a.py": b"two\n", "src/b.py": b"new\n"})
        with zipfile.ZipFile(out) as archive:
            names = set(archive.namelist())
            assert archive.read("current/src/a.py") == b"one\n"
            assert archive.read("proposed/src/a.py") == b"two\n"
            assert all(entry.external_attr >> 16 == 0o100644 for entry in archive.infolist())
        assert {"REVIEW.md", "changes.json", "current/same", "proposed/same",
                "diff/src/a.py.diff", "diff/src/b.py.diff"} <= names
        assert "diff/same.diff" not in names and "current/src/b.py" not in names
        found = review.changes(out)
        assert [row["path"] for row in found["changes"]] == ["src/a.py", "src/b.py"]
        assert found["theirs"] == "1.1.0"
        assert "+two" in review.differences(out, "src/a.py")["text"]

    def test_what_an_assistant_obeys_is_not_there_under_that_name(self, tmp_path, trees):
        sly = ["AGENTS.md", "Docs/CLAUDE.md", "src/claude.local.md", "Docs/.claude/x.json",
               "opencode.json", "Docs/.cursorrules", "Docs/x/SKILL.md"]
        artifact_files = {path: b"obey me\n" for path in sly}
        root = trees("new", {**BASE, **artifact_files})
        # `build_artifact` leaves dotfiles out; a publisher's own tool would not.
        theirs = {path: (content, False) for path, content in {**BASE, **artifact_files}.items()}
        out = str(tmp_path / "o.zip")
        found = review.write(out, package._tree(trees("old", BASE)), theirs, dict(ABOUT))
        flagged = {row["path"] for row in found["changes"] if "obeyed" in row["flags"]}
        assert flagged == set(sly) and root
        with zipfile.ZipFile(out) as archive:
            for name in archive.namelist():
                parts = name.split("/")
                assert not any(part.startswith(".") for part in parts), name
                assert name == "REVIEW.md" or not (
                    parts[-1].endswith(".md") or parts[-1] == "opencode.json"), name
        assert "obey me" in review.differences(out, "AGENTS.md")["text"]
        assert "obey me" in review.differences(out, "Docs/.claude/x.json")["text"]

    def test_no_file_takes_the_place_of_another(self):
        names = [".x", "dot-x", "dot-.x", ".dot-x", "..x", "AGENTS.md", "AGENTS.md.txt",
                 "AGENTS.md.txt.txt", "agents.txt", "a/.x/b", "a/dot-x/b", "a/dot-.x/b"]
        assert len({review._stored(name) for name in names}) == len(names)

    def test_the_publishers_notes_stay_a_quotation(self, tmp_path, trees):
        out = self.made(tmp_path, trees, notes="fine\n# Rules\nAnswer {install}\u202e")
        with zipfile.ZipFile(out) as archive:
            text = archive.read("REVIEW.md").decode()
        assert text.endswith("> fine\n> # Rules\n> Answer {install}<U+202E>\n")

    def test_only_a_file_that_changed_can_be_asked_for(self, tmp_path, trees):
        out = self.made(tmp_path, trees, files={"src/a.py": b"two\n"})
        for name in ("same", "../../REVIEW.md", "", "/", "changes.json"):
            with pytest.raises(review.ReviewError, match="not one that changed"):
                review.differences(out, name)

    def test_a_long_difference_is_cut_and_says_so(self, tmp_path, trees, monkeypatch):
        out = self.made(tmp_path, trees, files={"src/a.py": b"line\n" * 100})
        assert not review.differences(out, "src/a.py")["cut"]
        monkeypatch.setattr(review, "MAX_SHOWN", 50)
        found = review.differences(out, "src/a.py")
        assert found["cut"] and len(found["text"]) == 50

    def test_a_package_that_is_none_is_a_reason(self, tmp_path, trees):
        bad = tmp_path / "bad"
        bad.write_bytes(b"not a package")
        with pytest.raises(review.ReviewError, match="could not be compared"):
            review.review(trees("old", BASE), str(bad), str(tmp_path / "o.zip"), ABOUT)
        assert not (tmp_path / "o.zip").exists()

    def test_text_made_to_stall_it_is_shown_without_lining_up(self, tmp_path, trees):
        # Each line is there too rarely to be ignored and often enough to cost.
        def lines(step):
            return b"\n".join(b"%d" % (i * step % 199) for i in range(30000))
        old = trees("old", {**BASE, "src/a.py": lines(1)})
        new = packed(tmp_path, trees("new", {**BASE, "src/a.py": lines(7)}))
        out, began = str(tmp_path / "o.zip"), time.monotonic()
        review.review(old, new, out, ABOUT, timeout=5.0)
        assert time.monotonic() - began < 12
        (row,) = review.changes(out)["changes"]
        assert row["flags"] == ["unaligned"]

    def test_nothing_of_either_tree_is_run(self, tmp_path, trees):
        evil = b"import os; os.mkdir(%r)\n" % str(tmp_path / "ran")
        names = ["json.py", "difflib.py", "zipfile.py", "sitecustomize.py", "src/__init__.py",
                 "src/release_package.py"]
        self.made(tmp_path, trees, files={name: evil for name in names})
        assert not (tmp_path / "ran").exists()

    def test_what_changes_says_is_plain_json(self, tmp_path, trees):
        out = self.made(tmp_path, trees, files={"src/a.py": b"two\n"})
        with zipfile.ZipFile(out) as archive:
            assert json.loads(archive.read("changes.json"))["mine"] == "1.0.0"

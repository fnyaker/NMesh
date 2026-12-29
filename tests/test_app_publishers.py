"""The keys an operator pinned for apps: a file that decides whose signature
counts, so it is read as an untrusted one."""
import json

import pytest

from src.app_publishers import MAX_NAME_LEN, MAX_PUBLISHERS, AppPublishers
from src.pkg_dir import PackageDirError, identity_id

A, B = b"a" * 40, b"b" * 40


def _id(key):
    return identity_id(key).hex()


class TestPinning:
    def test_what_is_pinned_is_kept_and_can_be_taken_back(self, tmp_path):
        path = str(tmp_path / "publishers.json")
        entry = AppPublishers(path).add(A, "ada", endorsed=True)
        again = AppPublishers(path)
        assert again.list() == [entry]
        assert again.pinned(A) is True and again.pinned(B) is False
        assert again.remove(_id(A)) is True and again.remove(_id(A)) is False
        assert len(AppPublishers(path)) == 0

    def test_pinning_twice_changes_the_flag_and_keeps_the_rest(self):
        pins = AppPublishers()
        first = pins.add(A, "ada", endorsed=True)
        second = pins.add(A)
        assert len(pins) == 1
        assert second == {**first, "endorsed": False}

    @pytest.mark.parametrize("key", [b"", None, "ab" * 20, 7])
    def test_what_is_not_a_key_is_refused(self, key):
        with pytest.raises(PackageDirError):
            AppPublishers().add(key)

    def test_the_list_and_the_labels_are_bounded(self):
        pins = AppPublishers(max_publishers=1)
        assert len(pins.add(A, "x" * 500)["name"]) == MAX_NAME_LEN
        with pytest.raises(PackageDirError, match="too many"):
            pins.add(B)
        assert pins.add(A, endorsed=True)["endorsed"] is True   # already there

    def test_a_reader_cannot_change_a_pin(self):
        pins = AppPublishers()
        pins.add(A)["endorsed"] = True
        pins.list()[0]["endorsed"] = True
        assert pins.endorsed_among([A]) == []


class TestEndorsement:
    def test_only_an_endorsed_key_counts_and_only_once(self):
        pins = AppPublishers()
        pins.add(A, endorsed=True)
        pins.add(B)
        assert pins.endorsed_among([A, A, B, b"c" * 40]) == [_id(A)]

    def test_it_is_set_and_taken_back_one_key_at_a_time(self, tmp_path):
        path = str(tmp_path / "publishers.json")
        pins = AppPublishers(path)
        pins.add(A)
        assert pins.set_endorsed(_id(A), True) is True
        assert pins.set_endorsed(_id(B), True) is False
        assert AppPublishers(path).endorsed_among([A, B]) == [_id(A)]


class TestAPinIsNoKeyOfTheProgram:
    """`boot.py` takes the program's keys from this file when it takes over an
    older layout: whatever does not say `"code": false` is one."""

    def test_a_pin_made_here_never_reads_as_one(self, tmp_path):
        path = tmp_path / "publishers.json"
        path.write_text(json.dumps({
            _id(A): {"key": A.hex(), "name": "ada", "code": False}}))
        pins = AppPublishers(str(path))
        pins.add(B, "bob", endorsed=True)
        pins.add(A, endorsed=True)
        assert {key: row["code"] for key, row in json.loads(path.read_text()).items()
                } == {_id(A): False, _id(B): False}

    def test_one_the_operator_did_choose_is_not_lost(self, tmp_path):
        path = tmp_path / "publishers.json"
        path.write_text(json.dumps({_id(A): {"key": A.hex(), "code": True}}))
        AppPublishers(str(path)).add(A, endorsed=True)
        assert json.loads(path.read_text())[_id(A)]["code"] is True


class TestAFileIsNotATrustedInput:
    def _load(self, tmp_path, doc):
        path = tmp_path / "publishers.json"
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        return AppPublishers(str(path))

    def test_an_older_file_is_still_read(self, tmp_path):
        """Version 1 also kept what a key could do to the node's own program."""
        pins = self._load(tmp_path, {
            _id(A): {"id": _id(A), "key": A.hex(), "name": "ada", "code": True,
                     "auto": True, "endorsed": True, "added": 5},
            _id(B): {"id": _id(B), "key": B.hex(), "name": "bob", "auto": True}})
        assert pins.list() == [
            {"id": _id(A), "key": A.hex(), "name": "ada", "endorsed": True,
             "code": True, "added": 5},
            {"id": _id(B), "key": B.hex(), "name": "bob", "endorsed": False,
             "code": True, "added": 0}]

    @pytest.mark.parametrize("doc", ["", "not json", "[1, 2]", "null", '{"a": 1}'])
    def test_a_damaged_file_pins_nobody(self, tmp_path, doc):
        assert len(self._load(tmp_path, doc)) == 0

    @pytest.mark.parametrize("key,row", [
        (_id(A), {"key": B.hex()}),                 # the id of another key
        (_id(A).upper(), {"key": A.hex()}),
        ("../../etc", {"key": A.hex()}),
        (_id(b""), {"key": ""}),
        (_id(A), {"key": "zz"}), (_id(A), {"key": 7}), (_id(A), {}), (_id(A), "x"),
    ])
    def test_a_row_that_does_not_check_out_is_dropped(self, tmp_path, key, row):
        good = {_id(B): {"key": B.hex()}}
        pins = self._load(tmp_path, {key: row, **good})
        assert [entry["id"] for entry in pins.list()] == [_id(B)]

    def test_a_flag_is_true_or_it_is_not_set(self, tmp_path):
        pins = self._load(tmp_path, {_id(A): {
            "key": A.hex(), "endorsed": "yes", "name": 7, "added": True}})
        assert pins.list() == [{"id": _id(A), "key": A.hex(), "name": "",
                                "endorsed": False, "code": True, "added": 0}]

    def test_it_is_bounded_on_the_way_in(self, tmp_path):
        keys = [bytes([index]) * 40 for index in range(MAX_PUBLISHERS + 5)]
        pins = self._load(tmp_path, {_id(key): {"key": key.hex()} for key in keys})
        assert len(pins) == MAX_PUBLISHERS

"""What a node publishes (`src/publication.py`): signed, numbered, and a proof
against whoever says too much."""
import base64
import json

import pytest

from src import publication as pb
from src.crypto import CryptoIdentity
from src.proto2.wire import PUB, SIG, H, L, Later, Refused, key_hash

ADA, EVE = CryptoIdentity(), CryptoIdentity()
NET, NOW = b"n" * 32, 20_000 * pb.DAY + 5.0


def body(version="1.2.3", release=b"r"):
    return pb.program_body(version, release * 32, b"e" * 32, [b"k" * 32])


def sign(who=ADA, *, net=NET, kind=pb.PROGRAM, day=20_000, place=0, said=None, version=1):
    signed = (bytes([version]) + pb._signed(net, who.dsa_public_key, kind, day, place,
                                            body() if said is None else said)[1:])
    return signed + who.sign_as(pb.CONTEXT, H(L + b"publication" + signed))


@pytest.fixture
def desk(tmp_path):
    return pb.Desk(str(tmp_path / "published.json"), ADA, lambda: NET)


class TestARecord:
    def test_who_said_what_and_when(self):
        record = pb.parse(raw := sign(place=3))
        assert (record.net, record.pub, record.kind, record.day, record.place, record.raw) \
            == (NET, ADA.dsa_public_key, pb.PROGRAM, 20_000, 3, raw)
        assert record.author == key_hash(ADA.dsa_public_key)
        assert pb.program(record.body) == ("1.2.3", b"r" * 32, b"e" * 32, (b"k" * 32,))
        assert len(raw) < 5600

    def test_every_byte_counts(self):
        raw = sign()
        for at in (0, 1, 33, 33 + PUB, 40 + PUB, 60 + PUB, len(raw) - SIG, len(raw) - 1):
            bad = bytearray(raw)
            bad[at] ^= 1
            with pytest.raises(Refused):
                pb.parse(bytes(bad))
        for bad in (raw + b"\0", raw[:-1], raw[:40], b""):
            with pytest.raises(Refused):
                pb.parse(bad)

    def test_a_place_that_does_not_exist(self):
        with pytest.raises(Refused, match="no such place"):
            pb.parse(sign(place=pb.PLACES))

    def test_what_a_later_version_says_is_not_a_lie(self):
        for raw in (sign(version=2), sign(kind=9)):
            with pytest.raises(Later):
                pb.parse(raw)
        with pytest.raises(Refused) as refusal:
            pb.parse(sign(kind=0))
        assert not isinstance(refusal.value, Later)

    def test_a_body_that_is_no_release(self):
        good = body()
        two = pb.program_body("1.2.3", b"r" * 32, b"e" * 32, [b"a" * 32, b"b" * 32])
        for bad in (b"", good + b"\0", good[:-1], b"\5<b>.1" + good[6:], good[:70] + b"\0",
                    two[:-64] + two[-32:] + two[-64:-32], two[:-32] + two[-64:-32]):
            with pytest.raises(Refused):
                pb.parse(sign(said=bad))
        for wrong in (("", b"r" * 32, b"e" * 32, [b"k" * 32]),
                      ("1", b"r", b"e" * 32, [b"k" * 32]),
                      ("1", b"r" * 32, b"e" * 32, [bytes([n]) * 32 for n in range(5)])):
            with pytest.raises(ValueError):
                pb.program_body(*wrong)

    def test_now_is_a_day_either_way(self):
        assert [day for day in range(19_996, 20_005)
                if pb.current(pb.parse(sign(day=day)), NOW)] == [19_999, 20_000, 20_001]


class TestTwoForOnePlace:
    def test_is_a_proof_and_nothing_else_is(self):
        one = pb.parse(sign())
        assert pb.contradict(one, pb.parse(sign(said=body("9.9.9"))))
        # ML-DSA signs with fresh randomness: the same thing said again is no lie.
        assert not pb.contradict(one, pb.parse(sign()))
        for other in (sign(place=1, said=body("2.0.0")), sign(day=20_001, said=body("2.0.0")),
                      sign(EVE, said=body("2.0.0")), sign(net=b"m" * 32, said=body("2.0.0"))):
            assert not pb.contradict(one, pb.parse(other))

    def test_is_found_whichever_comes_first(self):
        for order in ((sign(), sign(said=body("2.0.0"))),
                      (sign(said=body("2.0.0")), sign())):
            shelf = pb.Shelf(NET)
            first, second = map(pb.parse, order)
            assert shelf.offer(first, NOW) == (True, None)
            assert shelf.offer(first, NOW) == (False, None)
            assert shelf.offer(second, NOW) == (False, first)
            assert shelf.records(pb.PROGRAM) == [first]


class TestTheShelf:
    def test_only_this_network_and_these_days(self):
        shelf = pb.Shelf(NET)
        days = [day for day in range(19_968, 20_004)
                if shelf.offer(pb.parse(sign(day=day)), NOW)[0]]
        assert days == list(range(20_000 - pb.KEPT_DAYS + 1, 20_002))
        assert not shelf.offer(pb.parse(sign(net=b"m" * 32)), NOW)[0]
        assert [each.day for each in shelf.records(pb.PROGRAM)] == days[::-1]
        # Time goes by, and they leave.
        shelf.offer(pb.parse(sign(EVE, day=20_020)), NOW + 20 * pb.DAY)
        assert min(each.day for each in shelf.records(pb.PROGRAM)) == 19_991

    def test_a_flood_pushes_out_its_own(self, monkeypatch):
        monkeypatch.setattr(pb, "MAX_SHELF", 6)
        shelf = pb.Shelf(NET)
        ada = pb.parse(sign(day=19_990))
        shelf.offer(ada, NOW)
        for day in range(19_995, 20_000):
            for place in range(pb.PLACES):
                shelf.offer(pb.parse(sign(EVE, day=day, place=place)), NOW)
        assert len(shelf.records(pb.PROGRAM)) == 6 and ada in shelf.records(pb.PROGRAM)


class TestTheDesk:
    def test_four_a_day_and_the_same_thing_once(self, desk):
        first = desk.publish(pb.PROGRAM, body("1.0.0"), NOW)
        assert desk.publish(pb.PROGRAM, body("1.0.0"), NOW + 60) == first
        rest = [desk.publish(pb.PROGRAM, body(f"1.0.{n}"), NOW) for n in range(1, 4)]
        assert [pb.parse(raw).place for raw in (first, *rest)] == [0, 1, 2, 3]
        with pytest.raises(pb.Full):
            desk.publish(pb.PROGRAM, body("1.0.9"), NOW)
        assert desk.publish(pb.PROGRAM, body("1.0.0"), NOW) == first
        assert pb.parse(desk.publish(pb.PROGRAM, body("1.0.9"), NOW + pb.DAY)).place == 0

    def test_a_restart_forgets_nothing(self, desk, tmp_path):
        first = desk.publish(pb.PROGRAM, body("1.0.0"), NOW)
        again = pb.Desk(str(tmp_path / "published.json"), ADA, lambda: NET)
        assert pb.parse(again.publish(pb.PROGRAM, body("2.0.0"), NOW)).place == 1
        assert again.publish(pb.PROGRAM, body("1.0.0"), NOW) == first

    def test_nothing_leaves_before_it_is_written(self, desk, monkeypatch):
        def full_disk(*_args):
            raise OSError("no space left")
        with monkeypatch.context() as patch:
            patch.setattr(pb.safe_file, "write_atomic", full_disk)
            with pytest.raises(OSError):
                desk.publish(pb.PROGRAM, body("1.0.0"), NOW)
        # Nobody saw that signature, so its place is still free.
        assert pb.parse(desk.publish(pb.PROGRAM, body("2.0.0"), NOW)).place == 0

    @pytest.mark.parametrize("spoil", ["", "{", "[]", '{"not_before": 0}',
                                       '{"not_before": 0, "records": ["AA=="]}', None])
    def test_what_it_cannot_remember_it_does_not_sign_over(self, desk, tmp_path, spoil):
        desk.publish(pb.PROGRAM, body("1.0.0"), NOW)
        path = tmp_path / "published.json"
        if spoil is None:               # a file of another identity
            spoil = json.dumps({"not_before": 0, "records": [
                base64.b64encode(sign(EVE)).decode()]})
        path.write_text(spoil)
        again = pb.Desk(str(path), ADA, lambda: NET)
        for later in (0, 1):
            with pytest.raises(pb.Full):
                again.publish(pb.PROGRAM, body("2.0.0"), NOW + later * pb.DAY)
        again.publish(pb.PROGRAM, body("2.0.0"), NOW + 2 * pb.DAY)

    def test_a_restored_copy_learns_the_places_it_used_since(self, desk):
        raw = sign(place=0, said=body("5.0.0"))
        desk.adopt(raw, NOW)
        assert pb.parse(desk.publish(pb.PROGRAM, body("6.0.0"), NOW)).place == 1
        with pytest.raises(Refused):
            desk.adopt(sign(EVE, place=2), NOW)

    def test_without_a_disk_it_remembers_while_it_runs(self):
        desk = pb.Desk(None, ADA, lambda: NET)
        places = [pb.parse(desk.publish(pb.PROGRAM, body(f"1.0.{n}"), NOW)).place
                  for n in range(4)]
        assert places == [0, 1, 2, 3]

    def test_what_is_not_a_publication(self, desk):
        for kind, said in ((9, body()), (pb.PROGRAM, b""), (pb.PROGRAM, bytes(513))):
            with pytest.raises(ValueError):
                desk.publish(kind, said, NOW)

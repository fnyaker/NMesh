"""Placing, redeeming and remembering invitations (§8.4, §8.5 of the v2 document)."""
import dataclasses
import json
import pathlib
from types import SimpleNamespace

import pytest

from src.mesh.constants import (V2_HOSTED_INVITES, V2_HOSTED_PER_ISSUER,
                                V2_PROVISIONAL_SECONDS, V2_SHORT_PER_ISSUER)
from src.proto2 import codes, wire
from src.proto2 import invitations as inv
from src.proto2.codes import Host
from src.proto2.documents import Admit, Grant
from src.proto2.invitations import (AlreadyUsed, Form, HostBook, IssuerBook,
                                    NoInvitation, PlaceStatus, SecondSubject,
                                    Status)

VECTORS = json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json")
                     .read_text())
NOW = 1_800_000_000
ISSUER, OWN, OTHER = b"i" * 32, b"o" * 32, b"x" * 32
ANNA, BOB = b"a" * 32, b"b" * 32
NET = b"n" * 32


def an_id(n):
    return n.to_bytes(16, "big")


def a_grant(n=1, *, issued=NOW, life=900, hosts=(OWN, OTHER), issuer=ISSUER):
    return SimpleNamespace(invite_id=an_id(n), issuer=issuer, issued_at=issued,
                           expires_at=issued + life, hosts=hosts)


def a_place(n=1, form=Form.SHORT, sig=b"s"):
    return inv.Place(b"grant %d" % n + sig * wire.SIG, form, bytes((n,)) * 32)


def put(book, n=1, form=Form.SHORT, *, now=NOW, peer=ISSUER, office=True, **grant):
    return book.place(a_place(n, form), a_grant(n, **grant), peer=peer, own=OWN,
                      office=office, now=now)


def by(who):
    return {"peer": who, "issuer": who}


# -- messages ----------------------------------------------------------------

POINTS = (Host(b"\x01" * 20, ("tcp://192.0.2.1:9000", "udp://[2001:db8::1]:9001")),
          Host(b"\x02" * 20, ("ble://ab",)))
MESSAGES = [
    a_place(), a_place(form=Form.LONG),
    inv.Placed(an_id(1), PlaceStatus.OK, 6), inv.Placed(an_id(1), PlaceStatus.OK),
    inv.Placed(an_id(1), PlaceStatus.CLOCK), inv.Withdraw(an_id(1)),
    inv.Used(b"grant", b"admit"), inv.Probe(b"t" * 8, b"\x01" * 20, "tcp://192.0.2.1:9000"),
    inv.Probed(b"t" * 8, inv.ProbeResult.SOMEBODY_ELSE),
]


def test_the_layout_is_the_one_of_the_document():
    assert a_place().pack() == (b"\x01" + wire.lp(a_place().grant) + b"\x01"
                                + b"\x01" * 32)
    assert MESSAGES[2].pack() == b"\x02" + an_id(1) + b"\x00\x06"
    assert MESSAGES[5].pack() == b"\x03" + an_id(1)
    assert MESSAGES[6].pack() == b"\x04\0\0\0\x05grant\0\0\0\x05admit"
    assert MESSAGES[7].pack() == (b"\x05" + b"t" * 8 + b"\x01" * 20
                                  + b"\0\0\0\x14tcp://192.0.2.1:9000")
    assert MESSAGES[8].pack() == b"\x06" + b"t" * 8 + b"\x02"


@pytest.mark.parametrize("message", MESSAGES, ids=lambda m: type(m).__name__)
def test_a_message_comes_back_and_nothing_near_it_does(message):
    raw = message.pack()
    assert inv.read_message(raw) == message
    for bad in (raw + b"\0", b"\x07" + raw[1:], b"\0" + raw[1:], b"",
                *(raw[:n] for n in range(1, len(raw), max(1, len(raw) // 60)))):
        with pytest.raises(wire.Refused):
            inv.read_message(bad)


@pytest.mark.parametrize("raw", [
    b"\x01" + wire.lp(b"g") + b"\x03" + bytes(32),        # a form nobody defined
    b"\x01" + wire.lp(b"g" * (Grant.MOST + 1)) + b"\x01" + bytes(32),
    b"\x02" + bytes(16) + b"\x04\xff",                    # a status nobody defined
    b"\x02" + bytes(16) + b"\x00\x07",                    # a slot that cannot be
    b"\x02" + bytes(16) + b"\x01\x00",                    # refused, yet placed
    b"\x04" + wire.lp(b"g") + wire.lp(b"a" * (Admit.MOST + 1)),
    b"\x05" + bytes(28) + wire.lp(b"no address"),
    b"\x05" + bytes(28) + wire.lp(b"x://\xff"),
    b"\x05" + bytes(28) + wire.lp(b"x://" + b"a" * 252),
    b"\x06" + bytes(8) + b"\x04",
])
def test_a_value_the_document_does_not_list_is_refused(raw):
    with pytest.raises(wire.Refused):
        inv.read_message(raw)


def test_the_documents_of_the_vectors_go_all_the_way():
    """From the inviter's PLACE to the one MEMBER it will sign."""
    docs, long = VECTORS["documents"], VECTORS["long"]
    raw_grant, raw_admit = bytes.fromhex(docs["GRANT"]), bytes.fromhex(docs["ADMIT"])
    grant, admit = Grant.parse(raw_grant), Admit.parse(raw_admit)
    secret = bytes.fromhex(long["secret"])
    k_inv = codes.k_inv_for(secret, admit.host[:20])
    message = inv.read_message(inv.Place(raw_grant, Form.LONG, k_inv).pack())
    book, now = HostBook(), grant.issued_at + 60
    assert book.place(message, grant, peer=grant.issuer, own=admit.host, office=False,
                      now=now) == inv.Placed(grant.invite_id, PlaceStatus.OK)
    assert book.lookup(codes.invite_id(secret), now).k_inv.hex() == long["K_inv_host"]
    book.reserve(grant.invite_id, admit.subject, now)
    book.keep_admit(grant.invite_id, admit.subject, raw_admit, admit.admitted_at)
    held = HostBook.load(book.dump()).reserve(grant.invite_id, admit.subject, now)
    assert inv.read_bundle(inv.Bundle(held.grant, held.admit, ()).pack()).admit == raw_admit
    issued = IssuerBook(grant.net)
    issued.add(grant.invite_id, Form.LONG, codes.k_admit(secret), grant.expires_at,
               grant.hosts, "", now)
    assert issued.accept(grant.invite_id, admit.subject, admit.joiner_mac,
                         now).subject == admit.subject


def test_the_join_bundle():
    bundle = inv.Bundle(b"grant", b"admit", POINTS, b"cert", b"chain")
    raw = bundle.pack()
    assert inv.read_bundle(raw) == bundle
    closed = inv.Bundle(b"grant", b"admit", ())
    assert closed.pack() == (wire.lp(b"grant") + wire.lp(b"admit") + b"\0\0\0\x01\0"
                             + bytes(8))
    assert inv.read_bundle(closed.pack()) == closed
    points = codes.encode_hosts(POINTS)
    head = wire.lp(b"g") + wire.lp(b"a")
    for bad in (raw + b"\0", raw[:-1], head + wire.lp(points + b"\0") + bytes(8),
                head + wire.lp(b"\x11") + bytes(8), head + wire.lp(b"") + bytes(8),
                wire.lp(b"g" * (Grant.MOST + 1)) + raw[9:]):
        with pytest.raises(wire.Refused):
            inv.read_bundle(bad)


def test_too_many_entry_points_are_refused_when_written_too():
    points = tuple(Host(bytes((i,)) * 20, ("ble://ab",)) for i in range(17))
    assert inv.read_bundle(inv.Bundle(b"", b"", points[:16]).pack())
    with pytest.raises(wire.Refused):
        inv.Bundle(b"", b"", points).pack()


# -- what a host keeps -------------------------------------------------------

def test_placing_twice_gives_the_same_slot():
    book = HostBook()
    assert put(book, 1) == inv.Placed(an_id(1), PlaceStatus.OK, 0)
    assert put(book, 2).slot == 1
    again = book.place(a_place(1, sig=b"z"), a_grant(1), peer=ISSUER, own=OWN,
                       office=True, now=NOW + 700)
    assert again == inv.Placed(an_id(1), PlaceStatus.OK, 0)
    assert len(book.entries(NOW)) == 2


def test_the_same_name_for_something_else_is_refused():
    book = HostBook()
    put(book, 1, issuer=ISSUER)
    before = book.dump()
    other = dataclasses.replace(a_place(1), k_inv=b"?" * 32)
    for message, peer in ((other, ISSUER), (a_place(1, Form.LONG), ISSUER),
                          (inv.Place(a_place(2).grant, Form.SHORT, b"\1" * 32), ISSUER),
                          (a_place(1), OTHER)):
        assert book.place(message, a_grant(1, issuer=peer), peer=peer, own=OWN,
                          office=True, now=NOW).status == PlaceStatus.REFUSED
    assert book.dump() == before


@pytest.mark.parametrize("form, change, status", [
    (Form.SHORT, {"peer": OTHER}, PlaceStatus.REFUSED),
    (Form.SHORT, {"hosts": (OTHER,)}, PlaceStatus.REFUSED),
    (Form.SHORT, {"office": False}, PlaceStatus.REFUSED),
    (Form.LONG, {"office": False}, PlaceStatus.OK),
    (Form.SHORT, {"life": 3600}, PlaceStatus.OK),
    (Form.SHORT, {"life": 3601}, PlaceStatus.REFUSED),
    (Form.LONG, {"life": 30 * 86400}, PlaceStatus.OK),
    (Form.LONG, {"life": 30 * 86400 + 1}, PlaceStatus.REFUSED),
    (Form.SHORT, {"life": 0}, PlaceStatus.REFUSED),
    (Form.SHORT, {"now": NOW + 600}, PlaceStatus.OK),
    (Form.SHORT, {"now": NOW + 601}, PlaceStatus.CLOCK),
    (Form.SHORT, {"now": NOW - 600}, PlaceStatus.OK),
    (Form.SHORT, {"now": NOW - 601}, PlaceStatus.CLOCK),
    (Form.SHORT, {"now": NOW + 60, "life": 60}, PlaceStatus.CLOCK),
])
def test_when_a_placement_is_honoured(form, change, status):
    book = HostBook()
    answer = put(book, form=form, **change)
    assert answer.status == status
    assert bool(book._held) is (status == PlaceStatus.OK)
    assert (answer.slot != inv.NO_SLOT) is (status == PlaceStatus.OK
                                           and form == Form.SHORT)


def test_seven_short_codes_and_sixty_four_invitations():
    book = HostBook()
    assert [put(book, n, **by((ISSUER, OTHER)[n > 5])).slot
            for n in range(7)] == list(range(7))
    assert put(book, 7) == inv.Placed(an_id(7), PlaceStatus.FULL)
    for n in range(8, V2_HOSTED_INVITES + 1):
        assert put(book, n, Form.LONG, **by((ISSUER, OTHER)[n % 2])
                   ).status == PlaceStatus.OK
    assert len(book.entries(NOW)) == V2_HOSTED_INVITES
    assert put(book, 99, Form.LONG).status == PlaceStatus.FULL
    # A slot given back is the one given out, and what expired makes room.
    assert book.withdraw(an_id(3), ISSUER)
    assert put(book, 100).slot == 3
    assert put(book, 101, issued=NOW + 900, now=NOW + 900).slot == 0
    assert len(book.entries(NOW + 900)) == 1


def test_an_invitation_is_found_by_its_own_reference_only():
    book = HostBook()
    put(book, 1)
    put(book, 2, Form.LONG)
    assert book.lookup(b"\x00", NOW).invite_id == an_id(1)
    assert book.lookup(an_id(2), NOW).k_inv == b"\x02" * 32
    for ref in (b"\x01", b"\x07", b"\xff", b"", an_id(3),
                an_id(1)):        # a short code's id is known to its issuer only
        assert book.lookup(ref, NOW) is None
    assert book.lookup(b"\x00", NOW + 899) is not None
    assert book.lookup(b"\x00", NOW + 900) is None


def test_one_key_as_often_as_it_likes_and_no_other():
    book = HostBook()
    put(book)
    assert book.reserve(an_id(1), ANNA, NOW).admit == b""
    with pytest.raises(AlreadyUsed) as refusal:
        book.reserve(an_id(1), BOB, NOW)
    assert refusal.value.code == 4
    with pytest.raises(NoInvitation):
        book.keep_admit(an_id(1), BOB, b"for bob", NOW)
    book.keep_admit(an_id(1), ANNA, b"for anna", NOW)
    book = HostBook.load(book.dump())                       # a restart in between
    assert book.reserve(an_id(1), ANNA, NOW + 5).admit == b"for anna"
    assert not book.mark_used(an_id(1), BOB)
    assert book.mark_used(an_id(1), ANNA)
    assert not book.mark_used(an_id(1), ANNA)
    assert book.reserve(an_id(1), ANNA, NOW + 6).admit == b"for anna"
    with pytest.raises(AlreadyUsed):
        book.reserve(an_id(1), BOB, NOW + 6)


def test_an_admit_whose_date_no_longer_fits_is_signed_again():
    book = HostBook()
    put(book)
    book.reserve(an_id(1), ANNA, NOW)
    for at, kept in ((NOW - 600, True), (NOW - 601, False), (NOW + 1500, True),
                     (NOW + 1501, False)):
        book.keep_admit(an_id(1), ANNA, b"admit", at)
        assert bool(book.reserve(an_id(1), ANNA, NOW).admit) is kept


@pytest.mark.parametrize("admit", [b"", b"a" * (Admit.MOST + 1)])
def test_what_could_not_be_reloaded_is_not_kept(admit):
    book = HostBook()
    put(book)
    book.reserve(an_id(1), ANNA, NOW)
    with pytest.raises(wire.Refused):
        book.keep_admit(an_id(1), ANNA, admit, NOW)


def test_gone_is_gone():
    book = HostBook()
    put(book, 1)
    put(book, 2)
    assert not book.withdraw(an_id(1), OTHER)
    assert book.withdraw(an_id(1), ISSUER)
    assert not book.withdraw(an_id(1), ISSUER)
    for invite, now in ((an_id(1), NOW), (an_id(9), NOW), (an_id(2), NOW + 900)):
        with pytest.raises(NoInvitation) as refusal:
            book.reserve(invite, ANNA, now)
        assert refusal.value.code == 3


def test_used_at_another_host_is_used_here():
    book = HostBook()
    put(book, form=Form.LONG)
    assert book.mark_used(an_id(1), ANNA)
    with pytest.raises(AlreadyUsed):
        book.reserve(an_id(1), BOB, NOW)
    assert book.reserve(an_id(1), ANNA, NOW).admit == b""


def _full_host_book():
    book = HostBook()
    put(book, 1)
    put(book, 2, Form.LONG)
    put(book, 3)
    book.reserve(an_id(1), ANNA, NOW)
    book.keep_admit(an_id(1), ANNA, b"admit", NOW + 1)
    book.mark_used(an_id(2), BOB)
    return book


def test_a_host_book_survives_the_disk():
    book = _full_host_book()
    raw = book.dump()
    back = HostBook.load(raw)
    assert back.entries(NOW) == book.entries(NOW) and back.dump() == raw
    assert HostBook.load(HostBook().dump()).entries(NOW) == ()
    for n in range(0, len(raw), 7):
        with pytest.raises(wire.Refused):
            HostBook.load(raw[:n])
    with pytest.raises(wire.Refused):
        HostBook.load(raw + b"\0")


@pytest.mark.parametrize("change", [
    {"slot": 7}, {"slot": inv.NO_SLOT}, {"form": Form.LONG}, {"slot": 1},
    {"invite_id": an_id(3)}, {"holder": b""}, {"admit": b""}, {"holder": b"short"},
    {"used": 2}, {"form": 3}])
def test_a_host_book_that_contradicts_itself_is_refused(change):
    book = _full_host_book()
    book._held[an_id(1)] = dataclasses.replace(book._held[an_id(1)], **change)
    with pytest.raises(wire.Refused):
        HostBook.load(book.dump())


# -- what the inviter keeps --------------------------------------------------

K_ADMIT = b"k" * 32


def an_issuer_book(n=1):
    book = IssuerBook(NET)
    book.add(an_id(n), Form.LONG, K_ADMIT, NOW + 900, [OWN, OTHER], "Anna's laptop", NOW)
    return book


def mac(joiner):
    return codes.joiner_mac(K_ADMIT, NET, joiner)


def test_one_member_for_one_invitation():
    book = an_issuer_book()
    with pytest.raises(wire.Refused):       # invented by a host: costs nothing
        book.accept(an_id(1), BOB, mac(ANNA), NOW)
    assert book.entries(NOW)[0].status == Status.PLACED
    book.complete(an_id(1))                 # nobody is in yet
    assert book.entries(NOW)[0].status == Status.PLACED
    entry = book.accept(an_id(1), ANNA, mac(ANNA), NOW)
    assert (entry.status, entry.subject) == (Status.USED, ANNA)
    book.complete(an_id(1))
    book = IssuerBook.load(book.dump())
    assert book.accept(an_id(1), ANNA, mac(ANNA), NOW).status == Status.COMPLETED
    with pytest.raises(SecondSubject):
        book.accept(an_id(1), BOB, mac(BOB), NOW)
    assert not book.withdraw(an_id(1))
    with pytest.raises(NoInvitation):
        book.accept(an_id(2), ANNA, mac(ANNA), NOW)


def test_a_withdrawn_invitation_gives_no_member():
    book = an_issuer_book()
    assert book.withdraw(an_id(1)) and not book.withdraw(an_id(9))
    with pytest.raises(NoInvitation):
        book.accept(an_id(1), ANNA, mac(ANNA), NOW)
    assert book.entries(NOW)[0].status == Status.WITHDRAWN


def test_the_key_is_kept_thirty_days_after_the_end():
    book, end = an_issuer_book(), NOW + 900 + V2_PROVISIONAL_SECONDS
    assert book.accept(an_id(1), ANNA, mac(ANNA), end - 1)
    with pytest.raises(NoInvitation):
        book.accept(an_id(1), ANNA, mac(ANNA), end)
    assert book.entries(end) == ()


def test_the_inviter_remembers_a_bounded_number(monkeypatch):
    monkeypatch.setattr(inv, "ISSUED_MAX", 2)
    book = an_issuer_book()

    def add(n, now=NOW, **change):
        args = {"form": Form.SHORT, "k_admit": K_ADMIT, "expires_at": now + 900,
                "hosts": [OWN], "label": ""} | change
        return book.add(an_id(n), now=now, **args)

    for bad in ({"hosts": []}, {"hosts": [OWN, OWN]}, {"hosts": [b"x"]},
                {"k_admit": b"x"}, {"label": "é" * 65}, {"label": "\ud800"},
                {"hosts": [bytes((i,)) * 32 for i in range(17)]}):
        with pytest.raises(wire.Refused):
            add(2, **bad)
    with pytest.raises(wire.Refused):
        add(1)
    add(2)
    with pytest.raises(wire.Refused):
        add(3)
    assert len(book.entries(NOW)) == 2
    add(3, NOW + 900 + V2_PROVISIONAL_SECONDS)


def test_an_issuer_book_survives_the_disk():
    book = an_issuer_book()
    book.add(an_id(2), Form.SHORT, K_ADMIT, NOW + 5, [OWN], "é", NOW)
    book.accept(an_id(2), BOB, mac(BOB), NOW)
    raw = book.dump()
    back = IssuerBook.load(raw)
    assert back.entries(NOW) == book.entries(NOW) and back.dump() == raw
    assert back.accept(an_id(1), ANNA, mac(ANNA), NOW)      # NET came back too
    for bad in [raw + b"\0", *(raw[:n] for n in range(0, len(raw), 5))]:
        with pytest.raises(wire.Refused):
            IssuerBook.load(bad)


@pytest.mark.parametrize("change", [
    {"subject": ANNA}, {"status": Status.USED}, {"status": 5}, {"form": 0},
    {"hosts": ()}, {"hosts": (OWN, OWN)}, {"invite_id": an_id(2)}])
def test_an_issuer_book_that_contradicts_itself_is_refused(change):
    book = an_issuer_book()
    book.add(an_id(2), Form.SHORT, K_ADMIT, NOW + 5, [OWN], "", NOW)
    book._issued[an_id(1)] = dataclasses.replace(book._issued[an_id(1)], **change)
    with pytest.raises(wire.Refused):
        IssuerBook.load(book.dump())


def test_no_key_shows_in_a_repr():
    book, issued = HostBook(), an_issuer_book()
    put(book)
    assert repr(b"\x01" * 32) not in repr(book.entries(NOW)) + repr(a_place())
    assert repr(K_ADMIT) not in repr(issued.entries(NOW))


@pytest.mark.parametrize("form, most", [(Form.SHORT, V2_SHORT_PER_ISSUER),
                                        (Form.LONG, V2_HOSTED_PER_ISSUER)])
def test_one_that_invites_cannot_take_every_place(form, most):
    book = HostBook()
    for n in range(most):
        assert put(book, n, form).status == PlaceStatus.OK
    assert put(book, 98, form).status == PlaceStatus.FULL
    assert put(book, 0, form).status == PlaceStatus.OK      # the same one again
    assert put(book, 99, form, **by(OTHER)).status == PlaceStatus.OK
    assert put(book, 97, form, **by(OWN)).status == (
        PlaceStatus.FULL if form == Form.SHORT else PlaceStatus.OK)

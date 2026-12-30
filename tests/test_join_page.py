"""What the pages about the network decide, run as the browser runs it but without one:
the whole of `webassets/network.py` over stand-in elements and a node that
answers what each case needs. `test_console_network.py` drives the real pages.
"""
import json
import shutil
import subprocess

import pytest

from src.webassets import network

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is needed to run the JS")

HARNESS = r"""
const els = {}, toasts = [], went = [], asked = [], EVENT = {};
class El {
  constructor(){ Object.assign(this, {value:"", hidden:true, textContent:"", innerHTML:"",
    dataset:{}, on:{}, checked:false, disabled:false,
    classList:{toggle(){}, add(){}, remove(){}}}); }
  addEventListener(name, run){ this.on[name] = run; }
  setAttribute(){} removeAttribute(){} focus(){} scrollIntoView(){} contains(){ return false; }
}
const $ = (id) => els[id] || (els[id] = new El());
const $$ = () => [];
const document = {addEventListener(){}, activeElement:null};
const window = {};
const LANG = "en";
const esc = (text) => String(text).replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const t = (key, params) => key + (params ? JSON.stringify(params) : "");
const STRINGS = new Proxy({}, {get: (_, key) => KNOWN.includes(key) ? key : undefined});
const plural = (count, word) => count + " " + word;
const nodeLabel = (id, name) => name || String(id).slice(0, 4);
const shortId = (id) => String(id).slice(0, 4);
const setHTML = (id, html) => { $(id).innerHTML = html; };
const setMessage = (id, text, bad) => { $(id).textContent = text; $(id).bad = !!bad; };
const paintLive = (id, _shape, html) => setHTML(id, html());
const paintHome = () => {}, paintAdd = () => {};
const refusalText = (reply) => reply.error || "";
const SCREENS = {};
const paintPager = () => {};
const badge = (text) => "[" + text + "]";
const qrHTML = (svg) => svg;
const fmtDuration = (seconds) => seconds + "s";
const debounce = (run) => run;
const toast = (text) => toasts.push(text);
const tick = () => {};
const withBusy = (_, run) => run();
const confirmHere = async (what) => { asked.push(what); return AGREE; };
const isStale = () => false;
const EVENTS = {on(){}}, PALETTE = {add(){}};
const ROUTER = {section:"", sub:"", go: (...where) => went.push(where.join("/"))};
let STATE = {trust:{standing:"none"}}, AGREE = true;
const setTimeout = (done) => { queueMicrotask(done); };
const setInterval = () => 1, clearInterval = () => {};
const KNOWN = %(known)s;
const ANSWERS = %(answers)s, CALLS = [];
const CHANNEL = {ask: async (op, params) => {
  CALLS.push([op, params || {}]);
  const list = ANSWERS[op] || [{ok:false, code:"not_found", error:"not here"}];
  const next = list.length > 1 ? list.shift() : list[0];
  if(next === "gone") throw new Error("gone");
  return next;
}};
%(page)s
(async () => { %(body)s })().then((out) => console.log(JSON.stringify(
  {out, toasts, went, asked, calls:CALLS,
   els:Object.fromEntries(Object.entries(els).map(([id, el]) => [id,
     {html:el.innerHTML, text:el.textContent, bad:!!el.bad, hidden:el.hidden,
      value:el.value, disabled:el.disabled}]))})));
"""

ENGLISH = json.loads((__import__("pathlib").Path(network.__file__).parent.parent
                      / "locales" / "en.json").read_text(encoding="utf-8"))


def _run(body: str, **answers) -> dict:
    answers = {op.replace("__", "."): value for op, value in answers.items()}
    result = subprocess.run(
        [NODE, "-e", HARNESS % {"known": json.dumps(sorted(ENGLISH)),
                                "answers": json.dumps(answers),
                                "page": network.JS, "body": body}],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout)


def _ok(**data):
    return {"ok": True, "data": data}


def _no(why, code="conflict", error="in English"):
    return {"ok": False, "code": code, "error": error, "detail": {"why": why}}


def _net(**over):
    return {"adopted": True, "name": "Home", "mark": "ABCDEFGH", "membership": 1,
            "is_root": True, "may_invite": True, "banned": False, "inviters": 1,
            "legacy_allowed": False, "committed": True, "members": [], "bans": [],
            "unrecognised": [], "not_ready": [], "offers": [], **over}


def _member(letter, role="member", **over):
    return {"key": letter * 64, "node": letter * 40, "name": "", "role": role,
            "self": False, "committed": True, "expires_at": None, **over}


# ── joining ──────────────────────────────────────────────────────────────────

def test_joined_is_said_only_once_it_is_true():
    out = _run("await followJoin(false);", join__status=[
        _ok(running=True, connected=None), _ok(running=True, connected=None),
        _ok(running=False, connected=True, network="Home", mark="ABCDEFGH")])
    assert len([c for c in out["calls"] if c[0] == "join.status"]) == 3
    assert len(out["toasts"]) == 1 and "join.done" in out["toasts"][0]
    assert "ABCD EFGH" in out["els"]["join-result"]["html"]
    assert "join.compare" in out["els"]["join-result"]["html"]


def test_a_failure_says_what_to_do_and_what_was_tried():
    out = _run("await followJoin(false);", join__status=[
        _ok(running=False, connected=None, why="unreachable", detail="x",
            tried=[{"uri": "tcp://192.0.2.1:9000", "why": "unreachable"}])])
    html = out["els"]["join-result"]["html"]
    assert "join.why.unreachable" in html and "192.0.2.1:9000" in html
    assert out["toasts"] == []


def test_a_reason_nobody_has_heard_of_is_still_said():
    out = _run("await followJoin(false);", join__status=[
        _ok(running=False, connected=None, why="brand_new", detail="the node's words")])
    assert "net.refused" in out["els"]["join-result"]["html"]
    assert "the node&#39;s words" in out["els"]["join-result"]["html"].replace("\\", "")


def test_a_node_that_stops_answering_is_not_a_success():
    out = _run("await followJoin(false);", join__status=[_ok(running=True), "gone"])
    assert "join.lost" in out["els"]["join-result"]["html"] and out["toasts"] == []


def test_arriving_on_the_page_repeats_a_failure_and_nothing_else():
    done = _run("await followJoin(true);", join__status=[_ok(running=False, connected=True)])
    assert done["els"]["join-result"]["html"] == "" and done["toasts"] == []
    failed = _run("await followJoin(true);", join__status=[
        _ok(running=False, connected=None, why="used")])
    assert "join.why.used" in failed["els"]["join-result"]["html"]


@pytest.mark.parametrize("found, says, bad", [
    ({"ok": False, "why": "length", "count": -3}, 'join.missing{"count":3}', False),
    ({"ok": False, "why": "length", "count": 2}, 'join.extra{"count":2}', True),
    ({"ok": False, "why": "character", "character": "é"}, "é", True),
    # A character nobody can see is named by its number.
    ({"ok": False, "why": "character", "character": "\u202e"}, "U+202E", True),
    ({"ok": False, "why": "old"}, "join.why.old", True),
    ({"ok": True, "form": "short", "address": "192.0.2.1:9000", "lan": True},
     "join.read_short_lan", False),
    ({"ok": True, "form": "long", "expires_at": 1, "mark": "ABCDEFGH"},
     "join.read_expired", True),
])
def test_what_was_typed_is_named_while_it_is_typed(found, says, bad):
    out = _run('$("join-text").value = "x"; await readJoin();', join__read=[_ok(**found)])
    seen = out["els"]["join-read"]
    assert says in seen["text"] and seen["bad"] is bad


def test_a_corrected_code_is_compared_before_it_is_used():
    fixed = {"ok": True, "form": "short", "text": "ABCD EFGH", "corrected": [5],
             "address": "192.0.2.1:9000", "lan": False}
    asked = {**fixed, "ok": False, "why": "confirm"}
    out = _run('$("join-text").value = "ABCD EXGH"; await readJoin();'
               'await startJoin(null, false);'
               'const at = CALLS.length; await startJoin(null, true); return at;',
               join__read=[_ok(**fixed)], join__start=[_ok(**asked), _ok(ok=True)],
               join__status=[_ok(running=False, connected=True)])
    assert "ABCD E<mark>F</mark>GH" == out["els"]["join-fixed"]["html"]
    starts = [params for op, params in out["calls"] if op == "join.start"]
    assert [params["confirmed"] for params in starts] == [False, True]
    # Nothing was followed before somebody said yes.
    assert "join.status" not in [op for op, _ in out["calls"][:out["out"]]]


def test_an_old_reading_does_not_paint_over_a_newer_one():
    out = _run('$("join-text").value = "a"; const slow = readJoin();'
               '$("join-text").value = ""; await readJoin(); await slow;',
               join__read=[_ok(ok=False, why="damaged")])
    assert out["els"]["join-read"]["text"] == ""


def test_a_whole_message_pasted_is_cut_to_the_invitation():
    out = _run('return [invitationIn("x".repeat(20000) + "nmesh2:AB;").slice(0, 10),'
               ' invitationIn("a\\u0000b")];')
    assert out["out"] == ["nmesh2:AB;", "ab"]


# ── inviting ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("why, lan, longer", [
    ("no_host", True, False), ("no_witness", True, True), ("no_ipv4", True, True),
    ("host_silent", False, True), ("disk", False, False)])
def test_a_refusal_comes_with_the_way_out_that_helps(why, lan, longer):
    out = _run('await makeInvitation("short", false, $("invite-short"));',
               invite__create=[_no(why)], invite__list=[_ok(invitations=[])])
    els = out["els"]
    assert els["invite-problem-text"]["text"].startswith("invite.why." + why)
    assert els["invite-problem"]["hidden"] is False
    assert els["invite-try-lan"]["hidden"] is not lan
    assert els["invite-try-long"]["hidden"] is not longer


def test_one_click_makes_one_invitation():
    out = _run('await Promise.all([1, 2].map(() =>'
               ' makeInvitation("long", false, $("invite-long"))));',
               invite__create=[_no("no_host")], invite__list=[_ok(invitations=[])])
    assert [op for op, _ in out["calls"]].count("invite.create") == 1


def _made(**over):
    return _ok(**{"id": "01", "form": "short", "text": "ABCDEFGHJKLMNPQRSTUVW", "lan": False,
                  "network": "Home", "mark": "ABCDEFGH", "expires_at": 4102444800,
                  "hosts": [{"node": "ab" * 20, "name": "Attic", "checked": True,
                             "addresses": ["192.0.2.1:9000"]}], "qr_svg": "<svg>", **over})


def test_the_code_is_gone_from_the_page_once_it_was_used():
    out = _run('$("invite-short-for").value = "900";'
               'await makeInvitation("short", false, $("invite-short"));'
               'const seen = $("invite-code").textContent; await loadInvitations(); return seen;',
               invite__create=[_made()],
               invite__list=[_ok(invitations=[]), _ok(invitations=[{
                   "id": "01", "form": "short", "status": "used", "subject": "cd" * 20,
                   "name": "Laptop", "expires_at": 4102444800, "label": ""}])])
    assert out["out"] == "ABCD EFGH JKLM NPQR STUV W"
    assert out["els"]["invite-code"]["text"] == "" and out["els"]["invite-made"]["hidden"]
    assert "invite.joined" in out["els"]["invite-progress"]["text"]
    assert "Laptop" in out["els"]["invite-progress"]["text"]


def test_an_address_nobody_checked_is_said():
    host = {"node": "ab" * 20, "name": "", "checked": False, "addresses": ["192.0.2.1:9000"]}
    body = 'await makeInvitation("long", false, $("invite-long"));'
    for hosts, lan, says in (([host], False, "note_unchecked"),
                             ([host], True, "note_lan"),
                             ([{**host, "checked": True}], False, "")):
        out = _run(body, invite__create=[_made(form="long", hosts=hosts, lan=lan)],
                   invite__list=[_ok(invitations=[])])
        notes = out["els"]["invite-notes"]["html"]
        assert says in notes if says else notes == ""


# ── the network ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("net, trust, says", [
    (_net(), {}, None),
    ({"adopted": False, "offers": []}, {"standing": "none"}, "net.bar_none"),
    ({"adopted": False, "offers": []}, {"standing": "member"}, None),
    ({"adopted": False, "offers": []}, {"standing": "expired"}, "net.bar_v1_expired"),
    # A page that could not read it says nothing of it.
    (None, {"standing": "none"}, None),
    ({"adopted": False, "offers": [{"net": "aa"}]}, {}, "net.bar_choose"),
    (_net(banned=True), {}, "net.bar_banned"),
    (_net(membership=None), {}, "net.bar_expired"),
    (_net(membership=None, legacy_allowed=True), {}, None),
    (_net(members=[_member("a", self=True, expires_at=1)]), {}, "net.bar_expires"),
])
def test_the_bar_speaks_only_when_something_is_wrong(net, trust, says):
    out = _run(f"return netNotice({json.dumps(net)}, {json.dumps(trust)});")
    assert (out["out"] or {}).get("head", "").startswith(says or "") \
        and bool(out["out"]) is bool(says)


def test_a_machine_from_before_is_told_to_update():
    out = _run("await loadNet(); return [NET_OLD, netNotice(NET, {standing:'none'}).go,"
               " netNotice(NET, {standing:'member'})];")
    assert out["out"] == [True, "update", None]
    assert out["els"]["net-loading"]["text"] == "net.too_old"
    assert out["els"]["net-line"]["hidden"] and out["els"]["net-v1"]["hidden"] is False


@pytest.mark.parametrize("section, hidden", [("home", True), ("machines", True), ("apps", False)])
def test_the_bar_does_not_repeat_the_page_under_it(section, hidden):
    out = _run(f"ROUTER.section = '{section}'; await loadNet();",
               members__status=[_ok(adopted=False, offers=[])])
    assert out["els"]["standing-bar"]["hidden"] is hidden


@pytest.mark.parametrize("net, says", [
    (_net(), "net.see"), ({"adopted": False, "offers": [{"net": "aa"}]}, "console.home_choose"),
    ({"adopted": False, "offers": []}, "net.create")])
def test_the_way_from_the_list_to_the_network_says_what_is_there(net, says):
    els = _run("await loadNet();", members__status=[_ok(**net)])["els"]
    assert els["net-line-go"]["text"] == says


@pytest.mark.parametrize("net, says, asking", [
    (_net(counts={"members": 3}), "3 machine", False),
    (_net(unrecognised=[{"key": "c" * 64}]), "0 machine", True),
    # Whoever may not let them in is not told of them.
    (_net(may_invite=False, unrecognised=[{"key": "c" * 64}]), "0 machine", False),
    ({"adopted": False, "offers": [{"net": "aa"}]}, "net.bar_choose", False),
    ({"adopted": False, "offers": [], "other_root": "ab" * 20}, "net.elsewhere", False),
    ({"adopted": False, "offers": []}, "net.bar_none", False)])
def test_the_list_of_machines_says_which_network_this_is(net, says, asking):
    els = _run("await loadNet();", members__status=[_ok(**net)])["els"]
    assert els["net-line"]["hidden"] is False
    assert els["net-line-what"]["text"] == says
    assert els["net-line-asking"]["hidden"] is not asking


def test_a_machine_of_version_1_is_not_said_to_be_in_no_network():
    els = _run("await loadNet();", members__status=[
        _ok(adopted=False, offers=[], other_root="ab" * 20)])["els"]
    assert els["invite-none-title"]["text"] == "net.elsewhere"
    assert "net.elsewhere_text" in els["invite-none-text"]["text"]
    assert els["invite-create"]["hidden"] is True


def test_who_may_do_what_is_what_the_page_offers():
    rows = [_member("a", "root", self=True), _member("b", "inviter"), _member("c")]
    show = "await loadNet();"

    def acts(**over):
        html = _run(show, members__status=[_ok(**_net(members=rows, **over))]
                    )["els"]["net-members"]["html"]
        return {what for what in ("designate", "retire", "remove", "ban")
                if f'data-net-act="{what}"' in html}
    assert acts() == {"designate", "retire", "remove", "ban"}
    assert acts(is_root=False) == {"ban"}
    assert acts(is_root=False, may_invite=False) == set()


def test_what_falls_with_an_inviter_is_shown_before_it_is_removed():
    out = _run('await loadNet(); await NET_ACTS.remove("b".repeat(64), null);',
               members__status=[_ok(**_net(members=[_member("b", "inviter", name="Shop")]))],
               members__falls_with=[_ok(members=[_member("c", name="Till")],
                                        bans=[_member("d", name="Thief")])],
               members__authority=[_ok()])
    question = out["asked"][0]
    assert question["danger"] is True
    assert "Shop" in question["body"] and "Till" in question["body"]
    assert "Thief" in question["body"] and 'data-net-keep' in question["body"]
    ops = [op for op, _ in out["calls"]]
    assert ops.index("members.falls_with") < ops.index("members.authority")
    assert dict(out["calls"])["members.authority"] == {"remove": ["b" * 64], "keep": []}


def test_nothing_is_done_when_the_answer_is_no():
    out = _run('AGREE = false; await loadNet();'
               'for(const what of ["ban", "unban", "designate", "retire", "remove", "accept"])'
               ' await NET_ACTS[what]("b".repeat(64), null);'
               'await leaveNetwork(null, "net-msg");',
               members__status=[_ok(**_net(members=[_member("b")]))],
               members__falls_with=[_ok(members=[], bans=[])])
    assert {op for op, _ in out["calls"]} == {"members.status", "members.falls_with"}
    assert len(out["asked"]) == 7


def test_version_1_is_not_closed_on_a_machine_nobody_gave_up():
    late = _net(legacy_allowed=True, inviters=2, members=[_member("b", committed=False)],
                not_ready=["b" * 64])
    press = 'await loadNet(); await $("net-close").on.click({currentTarget:$("net-close")});'
    kept = _run(press, members__status=[_ok(**late)])
    assert "net.close_waiting" in kept["els"]["net-msg"]["text"]
    assert "members.authority" not in [op for op, _ in kept["calls"]]
    ready = _run(press, members__status=[_ok(**{**late, "not_ready": []})],
                 members__authority=[_ok()])
    assert dict(ready["calls"])["members.authority"] == {
        "legacy_allowed": False, "given_up": []}


def test_the_steps_to_version_2_leave_with_version_1():
    gone = _run("await loadNet();", members__status=[_ok(**_net())])["els"]
    assert gone["net-upgrade"]["hidden"] and gone["net-v1"]["hidden"]
    alone = _run("await loadNet();",
                 members__status=[_ok(**_net(legacy_allowed=True))])["els"]
    assert alone["net-close"]["disabled"] and alone["net-close-text"]["text"] == "net.close_alone"


HOSTILE = '<img src=x onerror=alert(1)>\u202egnp.exe\u0007'


def test_a_name_somebody_else_chose_is_only_a_name():
    net = _net(name=HOSTILE, is_root=False,
               members=[_member("a", name=HOSTILE)], bans=[_member("b", name=HOSTILE)],
               unrecognised=[{"key": "c" * 64, "node": "c" * 40, "address": HOSTILE}])
    out = _run("await loadNet(); await loadHosts(); await loadInvitations();"
               "await followJoin(false);",
               members__status=[_ok(**net)],
               invite__hosts=[_ok(hosts=[{**_member("d", name=HOSTILE),
                                          "addresses": [HOSTILE]}])],
               invite__list=[_ok(invitations=[{
                   "id": HOSTILE, "form": "long", "status": "done", "label": HOSTILE,
                   "subject": "e" * 40, "name": HOSTILE, "expires_at": 1}])],
               join__status=[_ok(running=False, connected=True, network=HOSTILE,
                                 mark=HOSTILE)])
    drawn = 0
    for name, el in out["els"].items():
        assert "<img" not in el["html"], name
        assert "\u202e" not in el["html"] + el["text"], name
        assert "\u0007" not in el["html"] + el["text"], name
        drawn += "gnp.exe" in el["html"]
    assert drawn >= 6


def test_an_offer_with_a_hostile_name_too():
    out = _run("await loadNet();", members__status=[_ok(
        adopted=False, offers=[{"net": "aa", "name": HOSTILE, "mark": "ABCDEFGH"}])])
    html = out["els"]["net-offers"]["html"]
    assert "<img" not in html and "\u202e" not in html and "ABCD EFGH" in html


# ── more machines than one answer ────────────────────────────────────────────

def test_a_long_network_is_read_by_the_page_and_searched():
    first = [_member("b")]
    out = _run("await loadNet(); const before = $('net-find-members').hidden;"
               "$('net-find-members').value = ' at '; $('net-find-members').on.input();"
               "await new Promise((done) => setImmediate(done)); await 0;"
               "return [before, $('net-find-bans').hidden, $('net-page-members').hidden];",
               members__status=[_ok(**_net(members=first, counts={"members": 300, "bans": 1}))],
               members__list=[_ok(rows=[_member("c", name="Attic")], total=1)])
    assert out["out"] == [False, True, False]
    assert ["members.list", {"of": "members", "query": "at", "offset": 0,
                             "limit": 20}] in out["calls"]
    assert "Attic" in out["els"]["net-members"]["html"]
    assert "300 machine" in out["els"]["net-count"]["text"]


def test_a_box_ticked_on_another_page_still_counts():
    net = _net(adopted=False, known=[{"node": "b" * 40, "name": "One"}],
               counts={"known": 25})
    out = _run('await loadNet();'
               '$("net-known").on.change({target:{value:"b".repeat(40), checked:true}});'
               'NET_PAGES.known.offset = 20; await showPage(NET_PAGES.known);'
               '$("net-known").on.change({target:{value:"c".repeat(40), checked:true}});'
               '$("net-name").value = "Home"; $("net-backup").checked = true;'
               'await $("net-create").on.submit({preventDefault(){}, submitter:null});',
               members__status=[_ok(**net)], members__create=[_ok()],
               members__list=[_ok(rows=[{"node": "c" * 40, "name": "Two"}], total=25)])
    assert ["members.create", {"name": "Home", "members": ["b" * 40, "c" * 40]}] \
        in out["calls"]


def test_a_retired_inviter_is_shown_and_can_be_taken_off():
    row = _member("b", role="retired", retired=True, name="Old desk")
    out = _run('await loadNet(); await NET_ACTS.drop("b".repeat(64), null);',
               members__status=[_ok(**_net(members=[row]))],
               members__falls_with=[_ok(members=[], bans=[], counts={"members": 0, "bans": 0})],
               members__authority=[_ok()])
    html = out["els"]["net-members"]["html"]
    assert "net.role_retired" in html and 'data-net-act="drop"' in html
    assert "net.drop_ask" in out["asked"][0]["body"]
    assert ["members.authority", {"drop": ["b" * 64], "keep": []}] in out["calls"]
    guest = _run("await loadNet();", members__status=[
        _ok(**_net(members=[row], is_root=False))])
    assert 'data-net-act="drop"' not in guest["els"]["net-members"]["html"]


def test_machines_of_version_1_are_let_in_by_whoever_may_invite():
    net = _net(is_root=False, legacy_allowed=True, counts={"known": 1},
               known=[{"node": "b" * 40, "name": "Attic"}])
    out = _run('await loadNet(); await NET_ACTS.accept("b".repeat(40), null);',
               members__status=[_ok(**net)], members__accept=[_ok()])
    assert out["els"]["net-old-card"]["hidden"] is False
    assert "Attic" in out["els"]["net-old"]["html"]
    assert "net.accept_old" in out["asked"][0]["body"] and "Attic" in out["asked"][0]["body"]
    assert ["members.accept", {"node": "b" * 40}] in out["calls"]
    out = _run("await loadNet();", members__status=[_ok(**{**net, "may_invite": False})])
    assert out["els"]["net-old-card"]["hidden"] is True


# ── an address given by hand ─────────────────────────────────────────────────

def test_an_address_is_sent_as_it_was_written_and_never_with_the_local_one():
    body = ('$("invite-address").value = " 203.0.113.5:9000 ";'
            'await makeInvitation("long", LAN, $("invite-long"));')
    for lan, sent in (("false", "203.0.113.5:9000"), ("true", None)):
        out = _run(body.replace("LAN", lan), invite__create=[_no("address")],
                   invite__list=[_ok(invitations=[])])
        params = next(p for op, p in out["calls"] if op == "invite.create")
        assert params.get("addresses") == sent
    assert out["els"]["invite-problem-text"]["text"].startswith("invite.why.address")
    assert "invite.address_warning" in network.INVITE_HTML
    advanced = network.INVITE_HTML.index('<details id="invite-advanced">')
    assert advanced < network.INVITE_HTML.index('id="invite-address"')


@pytest.mark.parametrize("why, says", [
    ("root_only", "net.why.root_only"), ("name", "net.why.name"),
    ("no_network", "invite.why.no_network"), ("something_new", "net.refused")])
def test_a_refusal_is_said_in_the_reader_s_language(why, says):
    out = _run("return refusal(" + json.dumps(_no(why)) + ");")
    assert out["out"].startswith(says)
    assert ("in English" in out["out"]) is (says == "net.refused")

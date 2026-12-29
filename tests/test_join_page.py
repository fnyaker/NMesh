"""
What the page says while a join is still running in the node.

It said "Joined the network" the moment a block was accepted for trying. The two
functions that report a join are run here as the browser runs them, against a
node that answers what each case needs.
"""
import json
import re
import shutil
import subprocess

import pytest

from src.webassets import APP_JS

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is needed to run the JS")

HARNESS = """
const said = [], toasts = [], field = {value: "an invitation"};
const setMessage = (id, text, bad) => said.push([text, !!bad]);
const toast = (text) => toasts.push(text);
const tick = () => {};
const $ = () => field;
const shortId = (id) => id.slice(0, 4);
const t = (key, params) => key + (params ? JSON.stringify(params) : "");
const setTimeout = (done) => { queueMicrotask(done); };
const answers = %s;
const CHANNEL = {ask: async () => {
  const next = answers.length > 1 ? answers.shift() : answers[0];
  if(next === "gone") throw new Error("gone");
  return next;
}};
%s
followJoin("tk-scan-status", %s).then(() =>
  console.log(JSON.stringify({said, toasts, field: field.value})));
"""


def _script() -> str:
    js = APP_JS if isinstance(APP_JS, str) else APP_JS.decode()
    start = js.index("const JOIN_NEXT = {")
    end = js.index("// One field, and the page works out what was pasted")
    return js[start:end]


def _follow(*answers, quiet=False) -> dict:
    result = subprocess.run(
        [NODE, "-e", HARNESS % (json.dumps(list(answers)), _script(),
                                json.dumps(quiet))],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _join(running=False, connected=None, **over):
    return {"ok": True, "data": {"running": running, "connected": connected,
                                 "current": None, "tried": [], "node": "",
                                 "reason": "", "detail": "", **over}}


def test_joined_is_said_only_once_it_is_true():
    running = _join(True, current="tcp://192.0.2.1:9000")
    out = _follow(running, running,
                  _join(connected="tcp://192.0.2.1:9000", node="ab" * 20))
    assert [text for text, _ in out["said"][:-1]] == [
        'console.join_trying{"address":"tcp://192.0.2.1:9000"}'] * 2
    assert out["said"][-1] == ['console.joined_node{"node":"abab"}', False]
    assert out["toasts"] == ["console.joined_the_network"]
    assert out["field"] == ""


def test_a_failure_says_which_and_what_was_tried():
    out = _follow(_join(
        reason="the relay in that invitation did not answer", detail="refused",
        tried=[{"uri": "tcp://192.0.2.1:9000", "error": "one"},
               {"uri": "tcp://192.0.2.2:9000", "error": "two"}]))
    (text, bad), = out["said"]
    assert bad and text.startswith("The relay in that invitation did not answer.")
    assert "console.join_next_relay" in text and "192.0.2.2:9000 — two" in text
    assert out["toasts"] == [] and out["field"] == "an invitation"


def test_a_node_that_stops_answering_is_not_a_success():
    out = _follow(_join(True), "gone")
    assert out["said"][-1] == ["console.join_result_unknown", True]
    assert out["toasts"] == []


def test_arriving_on_the_page_repeats_a_failure_and_nothing_else():
    assert _follow(_join(), quiet=True)["said"] == []
    assert _follow(_join(connected="tcp://192.0.2.1:9000"), quiet=True)["said"] == []
    assert _follow(_join(reason="x"), quiet=True)["said"][0][1] is True


BUTTON = """
let pressed = null, followed = 0, JOIN_FOLLOW = 0;
const said = [], toasts = [];
const $ = () => ({value: " eyJ2IjoxfQ==\\n", addEventListener: (_, run) => pressed = run});
const withBusy = (_, run) => run();
const setMessage = (id, text) => said.push(text);
const toast = (text) => toasts.push(text);
const tick = () => {};
const t = (key) => key;
const joinFailure = () => "failed";
const joinThroughRelay = async () => false;
const followJoin = () => { followed += 1; };
const CHANNEL = {ask: async () => ({ok: true, data: %s})};
%s
pressed({target: null}).then(() => console.log(JSON.stringify({followed, said, toasts})));
"""


@pytest.mark.parametrize("answer, followed", [
    ({"pending": True}, 1),
    ({"candidates": 2}, 1),
    ({"node": "", "through": "direct"}, 0),
])
def test_the_button_waits_for_an_outcome_it_was_not_given(answer, followed):
    start = APP_JS.index("function looksLikeTicket(text){")
    end = APP_JS.index("async function joinThroughRelay(block){")
    result = subprocess.run(
        [NODE, "-e", BUTTON % (json.dumps(answer), APP_JS[start:end])],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["followed"] == followed
    assert len(out["toasts"]) == 1 - followed


def test_nothing_offers_more_than_an_hour():
    """A relay refuses to hold an invitation for longer, and an old one refuses
    in silence."""
    from src.apps.fleet import INVITE_TTL_MAX
    from src.join_ticket import MAX_TTL
    from src.webassets import FLEET_JS, INDEX_HTML, NODE_JS

    page = INDEX_HTML if isinstance(INDEX_HTML, str) else INDEX_HTML.decode()
    offered = {
        "console": re.findall(r'value="(\d+)"', re.search(
            r'<select id="tk-ttl">.*?</select>', page, re.S).group()),
        "node": re.findall(r'value="(\d+)"', re.search(
            r'<select id="nv-ttl">.*?</select>', str(NODE_JS), re.S).group()),
        "fleet": re.findall(r'\["(\d+)"', re.search(
            r"const INVITE_WINDOWS = .*?;", str(FLEET_JS), re.S).group()),
    }
    for where, values in offered.items():
        assert values and max(map(int, values)) <= 3600, where
    assert MAX_TTL <= 3600 and INVITE_TTL_MAX <= 3600

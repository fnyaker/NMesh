"""The console's assets are Python strings: nothing compiles them.

A syntax error in the JS does not break one test, it breaks the *whole* console
at runtime — a blank page, with no message. Those checks are therefore made
here, at build time.
"""
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

from src import webassets
from src.webassets import terminal
from src.webassets import ui

NODE = shutil.which("node")

SCRIPTS = ("APP_JS", "CHAT_JS", "FLEET_JS", "NODE_JS", "TERM_JS")


@pytest.mark.skipif(NODE is None, reason="node is needed to parse the JS")
@pytest.mark.parametrize("name", SCRIPTS)
def test_the_script_parses(name):
    source = getattr(webassets, name)
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as handle:
        handle.write(source)
        handle.flush()
        result = subprocess.run([NODE, "--check", handle.name],
                                capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


# XML namespace URIs (`http://www.w3.org/...`) are identifiers, not addresses to
# load: `createElementNS` never goes to the network.
_NAMESPACE_URIS = ("http://www.w3.org/", "http://www.w3.org/1999/xhtml")


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_external_resource_is_pulled_in(name):
    """The console is offline by construction: nothing may be loaded from a
    third party — no script, no font, no image."""
    import re
    source = getattr(webassets, name)
    for match in re.finditer(r'https?://[^\s"\'`)]*', source):
        url = match.group(0)
        assert url.startswith(_NAMESPACE_URIS), url


def test_every_element_the_scripts_reach_for_exists():
    """A `$("id")` that matches nothing throws at load and takes the rest of the
    script with it."""
    import re
    pages = {"APP_JS": "INDEX_HTML", "CHAT_JS": "CHAT_HTML",
             "FLEET_JS": "FLEET_HTML", "NODE_JS": "NODE_HTML"}
    for script_name, html_name in pages.items():
        html = getattr(webassets, html_name)
        # Only the page's own part: the shared runtime keeps every access behind
        # an `if(element)`, precisely because not every page carries the whole
        # shell.
        source = getattr(webassets, script_name)[len(webassets.ui.JS):]
        # Only the literal accesses at load time: dynamically built ones target
        # elements the script creates itself.
        for match in re.finditer(r'\$\("([a-z0-9-]+)"\)\.addEventListener', source):
            element = match.group(1)
            # An id the script mints itself (injected markup) has no business
            # being in the static page.
            if f'id="{element}"' in source:
                continue
            assert f'id="{element}"' in html, f"{script_name}: {element}"


# ── the terminal emulator ───────────────────────────────────────────────────
# Written rather than taken as a dependency (a shell where you type `sudo` needs
# a terminal, not a log pane). So it is on us to prove it reads correctly what a
# real shell writes.

TERM_SUITE = pathlib.Path(__file__).with_name("term_emulator_test.js")


def _terminal_source() -> str:
    """The emulator as the pages actually ship it.

    Sliced out of the fleet bundle rather than read from its module: what is
    proved has to be the code a browser runs, and both pages mount the same
    shared block (``webassets/terminal.py``). The slice stops where the screen
    starts, because that half is what the node test drives — it must not touch
    `document`."""
    body = webassets.FLEET_JS.split("// ---- a small terminal")[1]
    return "// ---- a small terminal" + body.split("// ---- the screen")[0]


@pytest.mark.skipif(NODE is None, reason="node is needed to run the JS")
def test_the_terminal_reads_back_what_a_shell_writes(tmp_path):
    source = tmp_path / "term.js"
    source.write_text(_terminal_source(), encoding="utf-8")
    result = subprocess.run([NODE, str(TERM_SUITE), str(source)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


# The shared layer is what every page repaints through. Two of its contracts are
# invisible until they break, and when they break they break quietly — a page
# that still works, but replaces what it did not change, or wires itself twice.

def test_set_html_compares_what_the_element_would_hold():
    """`innerHTML` hands back what the browser *serialised*, not the string we
    built: `esc()` writes `&#39;` where the serialiser writes `'`. Comparing the
    two made setHTML a no-op only for markup with no apostrophe in it — which is
    almost none of the copy here — so it quietly became `innerHTML` and replaced
    live nodes twice a second."""
    source = webassets.ui.JS
    body = source.split("function setHTML(")[1].split("\nfunction ")[0]
    assert "HTML_PROBE" in body, "the candidate has to be parsed before it is compared"
    assert "element.innerHTML === wanted" in body
    assert "element.innerHTML === html" not in body


@pytest.mark.parametrize("mount,guard", [
    ("function mountShell(", "SHELL_MOUNTED"),
    ("  mount(job){", "this.mounted"),
    ("  start(onChange){", "this.started"),
])
def test_the_shared_mounts_are_idempotent(mount, guard):
    """An app calls these from the function that runs after signing in — which
    runs again when a session is lost and taken up again. Without a guard every
    listener is registered twice: the theme button toggles twice and looks dead,
    the palette moves two rows per arrow press, a subtab routes twice."""
    source = webassets.ui.JS
    body = source.split(mount)[1][:1200]
    assert guard in body, f"{mount.strip()} can be called twice; it needs a guard"


def test_no_page_paints_a_live_container_with_raw_innerhtml():
    """A repaint on the cadence goes through `setHTML` or `paintLive`, so it
    leaves alone what has not changed. Assigning `innerHTML` on a timer replaces
    the element under the reader's finger — and its buttons, and any text they
    had selected."""
    from src.webassets import console, fleet
    live = [
        (console.CONSOLE_PAGE_JS, "metrics"),        # every tick
        (console.CONSOLE_PAGE_JS, "addressing"),
        (console.CONSOLE_PAGE_JS, "builtin-apps"),
        (console.CONSOLE_PAGE_JS, "app-links"),
        (console.CONSOLE_PAGE_JS, "balance-order"),
        (console.CONSOLE_PAGE_JS, "trace-summary"),
        (console.CONSOLE_PAGE_JS, "first-run-steps"),
        (fleet.FLEET_PAGE_JS, "notif-list"),         # every poll
    ]
    for source, element in live:
        assert f'$("{element}").innerHTML =' not in source, \
            f"{element} is repainted on a timer: paint it through setHTML/paintLive"


def test_the_markup_probe_can_hold_a_table_row():
    """`setHTML` parses the candidate into a detached element and writes *that
    element's* readback into the page.

    A `<div>` cannot contain a `<tr>`, so the parser drops every `<tr>` and
    `<td>` and keeps only what was inside the cells — and since the readback is
    what gets written, every table on these pages was painted as a run of loose
    text. The releases list read "…13m agopublisher not pinned": two cells, with
    the boundary that separated them gone. A `<template>` parses its contents in
    a mode that keeps table markup, which is what it exists for. Checked against
    Chromium: for `<li>`, `<option>`, `<div>` and `<img>` the two agree exactly;
    for `<tr>` only the template is right."""
    probe = webassets.ui.JS.split(
        "const HTML_PROBE = document.createElement(")[1].split(")")[0]
    assert probe == '"template"', (
        f"the markup probe is a {probe}: every table row painted through "
        "setHTML would be flattened into text")


def test_the_probe_is_cleared_in_a_way_that_reaches_a_template():
    """A template's parsed nodes live in its `.content` fragment, which
    `textContent` does not reach — clearing it that way would leave the last row
    in the probe for ever, and the next comparison would be against it."""
    body = webassets.ui.JS.split("function setHTML(")[1].split("\n}")[0]
    assert "HTML_PROBE.textContent" not in body
    assert 'HTML_PROBE.innerHTML = ""' in body


def test_every_status_line_a_script_writes_to_exists():
    """`setMessage` on an id that matches nothing fails silently — the console
    keeps working and the operator is simply never told anything. Splitting one
    status line shared by ten unrelated actions into two is exactly the change
    that leaves a handler writing into nowhere."""
    import re
    pages = {"APP_JS": "INDEX_HTML", "CHAT_JS": "CHAT_HTML",
             "FLEET_JS": "FLEET_HTML", "NODE_JS": "NODE_HTML"}
    for script_name, html_name in pages.items():
        html = getattr(webassets, html_name)
        source = getattr(webassets, script_name)[len(webassets.ui.JS):]
        # Only whole literals: `setMessage("opt-msg-" + scheme, …)` names an
        # element built per transport, and the page has no such id to hold.
        for match in re.finditer(r'setMessage\("([a-z0-9-]+)"\s*,', source):
            element = match.group(1)
            if f'id="{element}"' in source:
                continue          # the script mints this one itself
            assert f'id="{element}"' in html, \
                f"{script_name} writes a message into {element}, which {html_name} has no room for"


def test_the_running_version_is_actually_painted():
    """It was declared in the markup and assigned by nothing, so Settings →
    Updates showed an empty badge beside the one question that page exists to
    answer."""
    assert 'id="version-pill"' in webassets.INDEX_HTML
    assert "version-pill" in webassets.CONSOLE_PAGE_JS.split(
        'id="version-pill"')[-1], "the version pill is never assigned"


def test_a_refresh_does_not_overwrite_what_an_action_just_said():
    """Every action on the updates page ends by calling `refreshReleases`. While
    that function wrote the install's *standing* into the same line the action
    reports through, pressing Install replaced "installed, restarting" with
    something unrelated before the reader got to it."""
    source = webassets.CONSOLE_PAGE_JS
    body = source.split("async function refreshReleases(")[1].split("\n}")[0]
    assert 'setMessage("release-status"' not in body, \
        "refreshReleases writes into the line actions report through"
    assert 'setMessage("update-standing"' in body


def test_the_console_does_not_re_derive_where_the_node_stands():
    """`standing` is computed once, in `trust_status`, and rendered here.

    The page used to build that sentence itself out of `self_rooted` and
    `chain_length`, and so said the same thing for a network's founder, a
    membership that had lapsed, and a node that never joined — one working state
    and two broken ones, under one label. Two expressions for one quantity is
    two chances to disagree."""
    source = webassets.CONSOLE_PAGE_JS
    assert "trust.standing" in source
    assert "self_rooted" not in source


def test_a_node_that_cannot_authenticate_says_so_on_every_page():
    """The standing bar sits outside the panels on purpose: a node that is not a
    member authenticates to nobody, and every symptom of that turns up somewhere
    else looking like a broken network."""
    html = webassets.INDEX_HTML
    bar = html.split('id="standing-bar"')[0]
    assert 'id="panel-overview"' not in bar, \
        "the standing bar is inside a panel: it would only show on that page"
    assert 'id="standing-bar"' in html


def test_the_graph_is_rebuilt_only_when_it_changes_shape():
    """`replaceChildren` on the cadence took the keyboard focus off a node with
    it: a node could be tabbed to and never pressed, because the element was
    gone before the key arrived."""
    source = webassets.CONSOLE_PAGE_JS if hasattr(webassets, "CONSOLE_PAGE_JS") \
        else webassets.APP_JS
    body = source.split("function renderGraph(")[1][:900]
    assert "graphShape(" in body and "svg.dataset.graphShape" in body
    assert "patchGraph(" in body


def test_the_terminal_never_puts_remote_output_into_markup():
    """The output comes from a remote machine. It used to be written into the
    DOM as innerHTML, which made escaping load-bearing; it is drawn on a canvas
    now, and the one place it still reaches the DOM — the off-screen text a
    screen reader is given — is written as `textContent`."""
    source = webassets.FLEET_JS.split("// ---- a small terminal")[1]
    screen = source.split("// ---- the screen")[1].split("// ---- one shell session")[0]
    assert "innerHTML" not in screen
    assert "this.mirror.textContent = " in screen
    # And the emulator half builds no markup at all.
    assert "innerHTML" not in _terminal_source()


def test_the_terminal_pane_takes_real_keystrokes():
    """A line-by-line text field would show a password in the clear; raw
    keystrokes let the remote pty decide what comes back."""
    assert 'addEventListener("keydown"' in webassets.FLEET_JS
    assert "function keyBytes" in webassets.FLEET_JS
    assert 'tabindex="0"' in webassets.FLEET_HTML


def test_the_keyboard_belongs_to_the_session_not_to_each_page():
    """Each page read keys off its own element, two different ways, and the
    fleet panel dropped every AltGr character — `|`, `~`, `#` on an AZERTY
    keyboard. Text now arrives through an editable element's `input` event,
    which is the one path every keyboard types through."""
    driver = terminal.JS.split("// ---- one shell session")[1]
    assert 'input.addEventListener("keydown"' in driver
    assert 'input.addEventListener("input"' in driver
    assert 'input.addEventListener("compositionend"' in driver
    assert "if(keyIsText(event)) return;" in driver
    # And neither page grew its own reading of keys back.
    assert '$("term").addEventListener("keydown"' not in webassets.fleet.FLEET_PAGE_JS
    assert '$("term").addEventListener("keydown"' not in terminal.PAGE_JS


def test_a_paste_cannot_close_its_own_bracket():
    """Clipboard text carrying the end-of-paste marker would end the bracket
    early, and whatever followed would run as though it were typed."""
    paste = terminal.JS.split("ShellSession.prototype.paste =")[1].split("\nShellSession")[0]
    assert r'replace(/\x1b\[20[01]~/g, "")' in paste
    assert paste.index("replace(") < paste.index("this.term.bracketed")


def test_a_click_is_not_a_selection():
    """A press and a release on the same spot left an empty selection behind,
    and a selection hides the cursor."""
    screen = terminal.JS.split("// ---- the screen")[1].split("// ---- one shell session")[0]
    end = screen.split("TermScreen.prototype.endSelect =")[1].split("\n};")[0]
    assert "return this.clearSelect();" in end
    assert "!this.select" not in screen.split("TermScreen.prototype.draw =")[1].split("\n};")[0]


def test_the_rights_panel_is_wired_to_a_real_element():
    """The "who can control this node" view is the only place a right is added:
    if its container is missing, it disappears silently."""
    assert 'id="operators"' in webassets.FLEET_HTML
    assert 'data-tab="access"' in webassets.FLEET_HTML
    assert "function paintOperators" in webassets.FLEET_JS
    for route in ("/api/fleet/caps-set", "/api/fleet/caps-request",
                  "/api/fleet/caps-drop"):
        assert route in webassets.FLEET_JS, route


def test_no_page_gates_an_action_on_the_ticked_list():
    """A managed node's `caps` is what a human ticked, and `full` alone is a
    list of one. Every page offering an action asks `allows`, which the bridge
    fills through `effective_caps`; asking `caps` hid every button of a node
    holding `full`."""
    gate = re.compile(r"\.caps \|\| \[\]\)\.(includes|indexOf)\(")
    for name in ("FLEET_JS", "NODE_JS"):
        assert not gate.search(getattr(webassets, name)), name
    assert not gate.search(terminal.JS)
    assert '(node.allows || []).includes("shell")' in webassets.FLEET_JS
    assert '(fleet.allows || []).indexOf("invite")' in webassets.NODE_JS


# ── the strict CSP, applied to the assets themselves ────────────────────────
# `default-src 'self'` without `unsafe-inline`: a `style=` attribute is ignored
# by the browser **silently**. A progress bar written that way never fills and
# nobody sees an error. CSSOM assignments (`element.style.x = …`) are not
# covered and stay allowed.

STYLE_ATTRIBUTE = re.compile(r"""style\s*=\s*["']""")


@pytest.mark.parametrize("name", ["INDEX_HTML", "CHAT_HTML", "FLEET_HTML",
                                  "NODE_HTML", "APP_JS", "CHAT_JS", "FLEET_JS",
                                  "NODE_JS", "STYLE_CSS", "CHAT_CSS",
                                  "FLEET_CSS", "NODE_CSS"])
def test_no_inline_style_attribute_anywhere(name):
    source = getattr(webassets, name)
    # The comment explaining the rule is allowed to quote it.
    lines = [line for line in source.splitlines()
             if STYLE_ATTRIBUTE.search(line) and "attribute silently" not in line]
    assert not lines, f"{name}: inline style attribute — {lines[:2]}"


def test_the_console_still_forbids_inline_anything():
    """If the CSP were relaxed, the rule above would lose its meaning."""
    from src.http_headers import SECURITY_HEADERS as _SECURITY_HEADERS
    policy = _SECURITY_HEADERS["Content-Security-Policy"]
    assert "default-src 'self'" in policy
    assert "unsafe-inline" not in policy


def test_every_page_offers_a_skip_link_and_a_focus_ring():
    """Two keyboard guarantees that are lost without anyone noticing: skipping
    the rail to reach the content, and seeing where the focus is."""
    for html in (webassets.INDEX_HTML, webassets.CHAT_HTML, webassets.FLEET_HTML):
        assert 'class="skip"' in html
        assert 'id="main"' in html
    for css in (webassets.STYLE_CSS, webassets.CHAT_CSS, webassets.FLEET_CSS,
                webassets.NODE_CSS):
        assert ":focus-visible{outline:2px solid var(--ring)" in css


def test_the_three_pages_share_one_design_system():
    """The package's contract: one source for the tokens, the components and the
    runtime. If a page stopped loading it, it would diverge silently."""
    for css in (webassets.STYLE_CSS, webassets.CHAT_CSS, webassets.FLEET_CSS,
                webassets.NODE_CSS):
        assert css.startswith(webassets.ui.CSS)
    for script in (webassets.APP_JS, webassets.CHAT_JS, webassets.FLEET_JS,
                   webassets.NODE_JS):
        assert script.startswith(webassets.ui.JS)


def test_the_two_maps_share_one_drawing_routine():
    """The small map and the expanded map are the same function at two sizes.
    Two implementations would diverge at the first change."""
    source = webassets.APP_JS
    assert "function renderGraph(" in source
    assert source.count("function renderGraph(") == 1
    assert "GRAPH_SMALL" in source and "GRAPH_BIG" in source
    assert 'id="map-dialog"' in webassets.INDEX_HTML
    assert 'class="mesh-graph"' in webassets.INDEX_HTML


def test_the_console_renders_whatever_a_transport_reports():
    """A transport's counters are displayed under their own names: the console
    knows neither "retransmits" nor "SNR", and that is the point."""
    source = webassets.APP_JS
    assert "detail.stats || {}" in source
    assert 'rows.push([name, slot("stat:" + name)])' in source


# ── narrow navigation and the menus ─────────────────────────────────────────
# Each of these tests matches a bug really met in a real browser: they are here
# so it does not come back.

PAGES = {"INDEX_HTML": "APP_JS", "CHAT_HTML": "CHAT_JS", "FLEET_HTML": "FLEET_JS",
         "NODE_HTML": "NODE_JS"}


@pytest.mark.parametrize("html_name", list(PAGES))
def test_every_menu_starts_closed(html_name):
    """A `.menu` panel with no `hidden` attribute shows at load and intercepts
    the clicks of the button meant to open it."""
    html = getattr(webassets, html_name)
    for match in re.finditer(r'<div id="([a-z-]+)" class="menu"([^>]*)>', html):
        assert "hidden" in match.group(2), match.group(1)


@pytest.mark.parametrize("html_name", list(PAGES))
def test_every_menu_button_points_at_a_panel(html_name):
    html = getattr(webassets, html_name)
    for match in re.finditer(r'data-menu="([a-z-]+)"', html):
        assert f'id="{match.group(1)}" class="menu"' in html, match.group(1)


@pytest.mark.parametrize("html_name", ["INDEX_HTML", "FLEET_HTML"])
def test_every_tab_has_a_short_name_for_the_tab_bar(html_name):
    """In the tab bar the long label is hidden and `data-label` takes its place
    through `::before`: without it, the tab is empty."""
    html = getattr(webassets, html_name)
    # The main navigation only: a section's subtabs do not go down into the
    # bottom bar.
    tabs = re.findall(r'<button role="tab"[^>]*data-tab="[^"]+".*?</button>', html, re.S)
    assert tabs
    for tab in tabs:
        assert 'data-label="' in tab, tab
        # The long label must be wrapped, or there is nothing to hide.
        assert '<span class="lbl"' in tab, tab[:90]


def test_the_topbar_does_not_capture_its_own_menus():
    """`backdrop-filter` on an element makes it the containing block for every
    `position:fixed` descendant: the notification sheet then anchored under the
    bar instead of the bottom of the screen. The blur lives on a pseudo-element."""
    block = ui.SHELL.split(".topbar{", 1)[1].split("}", 1)[0]
    assert "backdrop-filter" not in block
    assert "backdrop-filter" in ui.SHELL.split(".topbar::before{", 1)[1].split("}", 1)[0]


def test_the_overflow_button_defaults_to_hidden_before_the_query_shows_it():
    """At equal specificity the last rule wins — media query or not. The default
    must therefore be declared before the query that turns it on."""
    default = ui.SHELL.index(".more-wrap{display:none}")
    shown = ui.SHELL.index(".more-wrap{display:inline-flex}")
    assert default < shown


def test_the_tab_bar_hides_what_cannot_fit_and_the_page_ends_above_it():
    narrow = ui.SHELL.split("@media (max-width:900px){", 1)[1]
    assert ".rail .brand,.rail .rail-foot" in narrow
    assert "--tabbar-h" in narrow


# ── one node view, shared ───────────────────────────────────────────────────
# It is mounted in two places: the console's dialog and the `/node` page chat
# and fleet open. Two copies drifting apart was the other option; these tests
# are here so we do not fall back into it.

def test_one_node_view_mounted_twice_and_never_copied():
    for script in (webassets.APP_JS, webassets.NODE_JS):
        assert "const NODEVIEW = {" in script
        assert script.count("const NODEVIEW = {") == 1
    assert 'NODEVIEW.mount("node-detail"' in webassets.APP_JS
    assert 'NODEVIEW.mount("view"' in webassets.NODE_JS


def test_the_view_only_offers_what_an_app_declares():
    """A button calling an app that is not there must not be drawn: the view
    reads the catalogue before deciding what to offer.

    Through the control channel, so the answer is what the node *being driven*
    offers this caller — an app that is not running, or an operation its author
    did not let travel, is not in it (`src/control/modules/apps.py`)."""
    source = webassets.NODE_JS
    assert '"apps.catalogue"' in source and '"apps.call"' in source
    assert 'this.has("chat", "peer")' in source
    assert 'this.has("fleet", "relation")' in source


def test_the_view_hides_the_button_pointing_back_where_it_came_from():
    source = webassets.NODE_JS
    assert 'get("from")' in source
    assert 'hide.indexOf("chat")' in source and 'hide.indexOf("fleet")' in source


def test_the_addresses_are_folded_away_by_default():
    """The "which addresses" question comes after "is this link healthy?". An
    unfolded table pushed the answers below the fold."""
    source = webassets.NODE_JS
    assert 'foldHTML("Addresses"' in source
    assert "<details class=\\\"card\\\"><summary>" in source or \
           '<details class="card"><summary>' in source


def test_the_view_describes_every_link_not_the_first_one():
    """`/api/nodes?scope=active` answers one row **per link**, and a node may
    hold several. Taking the first and calling it "the link" is what made a node
    reached over tcp *and* udp look like a node reached over tcp."""
    view = _nodeview_js()
    assert "view.links = active;" in view
    assert "filter((item) => item.id === id)" in view
    # And the addresses are merged across all of them, with the live one winning.
    assert "addressRows(known, active)" in view
    assert 'row.outcome === "in-use"' in view


def test_the_links_are_drawn_before_they_are_listed():
    """One wire per link — thicker with what it carries, amber when it is losing
    probes — because a node reached two ways is a shape, and a table of rows
    never showed it as one."""
    view = _nodeview_js()
    assert "wiresHTML(view)" in view
    assert 'class="nv-wire' in view
    assert "stroke-width=" in view
    # Colour is never the only signal: an amber wire says so in words too.
    assert '"% lost"' in view
    # And the drawing is bounded — the list below still carries every link.
    assert "MAX_WIRES" in view


def test_the_primary_actions_stay_out_of_the_menu():
    """An overflow menu is where secondary actions belong and where primary ones
    go to be never found. Message, fleet and ping are buttons; copy, retry,
    invite and forget are behind the kebab."""
    view = _nodeview_js()
    row = view.split("actionsHTML(view, extras, options){")[1].split("\n  },")[0]
    menu = view.split("menuHTML(view, extras){")[1].split("\n  },")[0]
    for visible in ('data-nv-act="message"', 'data-nv-act="ping"',
                    'data-nv-act="fleet"'):
        assert visible in row, visible
        assert visible not in menu, visible
    for hidden in ('data-nv-act="forget"', 'data-nv-act="retry-all"',
                   'data-nv-act="invite"'):
        assert hidden in menu, hidden
        assert hidden not in row, hidden
    # A destructive action asks before it happens, wherever it is drawn.
    assert "confirmAction({" in view.split("async forget(")[1]


def test_the_relationship_is_read_before_the_numbers():
    """"It can drive this console" is the reason to open the card at all, and it
    used to be a row two thirds of the way down a table."""
    view = _nodeview_js()
    order = view.split("render(view, extras, options){")[1].split("\n  },")[0]
    assert order.index("relationHTML") < order.index("linksHTML")
    assert order.index("headerHTML") < order.index("relationHTML")
    # The two fleet directions are independent and are never one summary.
    body = view.split("relationHTML(view, extras, options){")[1].split("\n  },")[0]
    assert "fleet.caps" in body and "fleet.operator_caps" in body


def test_the_card_repaints_on_a_change_but_not_faster_than_its_floor():
    """One repaint is five requests. The stream's frame bounds events at ten a
    second, which would be fifty calls a second here."""
    view = _nodeview_js()
    assert 'EVENTS.on(["links", "nodes", "names"]' in view
    assert "REREAD_FLOOR" in view
    # And never while the menu is open — replacing the panel under the finger
    # that opened it is worse than being a beat late.
    assert 'MENU.open === "nv-menu"' in view
    # And a repaint writes values into the markup rather than replacing it.
    assert "paintLive(element, this.shape(" in view


def _nodeview_js() -> str:
    from src.webassets import nodeview
    return nodeview.JS


# ── the journeys from one app to another ────────────────────────────────────

def test_every_page_mounts_the_same_view_and_hides_the_way_it_came():
    """The button leading back where you came from is not drawn: from chat we do
    not offer chat, from fleet we do not offer fleet."""
    assert 'NODEVIEW.mount("peer-view"' in webassets.CHAT_JS
    assert 'hide:["chat"]' in webassets.CHAT_JS
    assert 'NODEVIEW.mount("fleet-node-view"' in webassets.FLEET_JS
    assert 'hide:["fleet"]' in webassets.FLEET_JS


def test_chat_can_show_a_node_beside_a_window_or_a_tab():
    assert 'id="peer-panel"' in webassets.CHAT_HTML
    assert 'id="set-details"' in webassets.CHAT_HTML
    for mode in ('value="panel"', 'value="window"', 'value="tab"'):
        assert mode in webassets.CHAT_HTML, mode
    # Leaving chat goes through the page, not through a frame.
    assert 'openLinked("/node?from=chat#"' in webassets.CHAT_JS


def test_the_console_keeps_its_browser_preferences_in_the_browser():
    """The theme and the open mode are not the node's settings: two machines
    connected to the same console each keep their own."""
    assert 'data-subtab="appearance"' in webassets.INDEX_HTML
    assert 'id="pref-open"' in webassets.INDEX_HTML and 'id="pref-theme"' in webassets.INDEX_HTML
    assert 'localStorage.getItem("nmesh_open_mode")' in webassets.ui.JS
    assert "/api/pref" not in webassets.APP_JS


# ── driving another node ────────────────────────────────────────────────────
# One question the console must never get wrong: which machine is this control
# pointing at. Three things make the answer reliable, and each is checked here.

def test_the_context_bar_is_written_once_and_shown_on_every_page():
    """Three pages saying "you are managing X" three times is three chances for
    one of them to say it differently."""
    assert 'id="ctx-bar"' in webassets.ui.CTX_BAR
    for html in (webassets.INDEX_HTML, webassets.CHAT_HTML, webassets.FLEET_HTML):
        assert webassets.ui.CTX_BAR.strip() in html
        # Once: a page carrying a second one of its own is the drift this
        # shared constant exists to stop.
        assert html.count('id="ctx-bar"') == 1


def test_an_app_that_cannot_be_driven_remotely_says_so():
    """A managed node refuses `/api/chat/` and `/api/fleet/` by design. The page
    still shows the bar — hiding it would be the one thing worse — and the bar
    says what it can and cannot do."""
    for html in (webassets.CHAT_HTML, webassets.FLEET_HTML):
        assert "data-ctx-local=" in html
    assert "data-ctx-local=" not in webassets.INDEX_HTML


def test_the_calls_a_managed_node_refuses_are_never_addressed_to_it():
    """The refusal list is written on both sides. Sending the header anyway
    would turn a designed refusal into a 403 every page has to explain — so
    each family the far node opens only under a grant is named here beside
    that same grant."""
    from src.apps.fleet import _NEEDS_APPS, _NEEDS_FULL
    js = webassets.ui.JS
    always_here = js.split("const ALWAYS_HERE = ", 1)[1].split(";", 1)[0]
    for prefix in _NEEDS_APPS:
        assert f'["{prefix}", "apps"]' in js, prefix
    for prefix in _NEEDS_FULL:
        # The relay's own sessions never travel from a page, even under `full`;
        # every other family travels exactly as far as the grant says.
        assert (f'["{prefix}", "full"]' in js
                or f'"{prefix}"' in always_here), prefix
    # Signing in and out are this console's own, whatever it is driving.
    assert '"/api/login"' in webassets.ui.JS and '"/api/logout"' in webassets.ui.JS


def test_a_reply_from_the_node_we_left_cannot_paint_over_the_one_we_entered():
    """The switch has to be atomic. A request records the epoch it was made in
    and its reply is dropped if that moved — otherwise a slow answer from the
    old machine lands under the new machine's name, and with auto-refresh off it
    stays there."""
    assert "class StaleContext" in webassets.ui.JS
    assert "CONTEXT.epoch !== at" in webassets.ui.JS
    # The one place that would otherwise report it as the node being down.
    assert "isStale(error)" in webassets.APP_JS


def test_everything_the_console_holds_is_dropped_on_a_switch():
    """A cache nobody cleared is a value from the previous machine wearing the
    new machine's name."""
    body = webassets.CONSOLE_PAGE_JS.split("CONTEXT.subscribe(")[1].split("});")[0]
    for held in ("STATE", "PREVIOUS", "RATES", "MAP_NAMES", "UPDATE_OFFER",
                 "TRANSPORT_FORM", "CONFIG_FIELDS", "stopTracePolling",
                 "TICKING"):
        assert held in body, held


def test_a_shared_view_drops_what_it_holds_itself():
    """Only the console page used to reset anything on a switch, so `/chat`,
    `/fleet` and `/node` kept painting the machine you had just left until the
    whole page was reloaded. Each shared view now registers its own reset, so a
    page that never heard of the context is reset correctly all the same."""
    assert "CONTEXT.subscribe(() => CHANNEL.forget())" in webassets.channel.JS
    assert "CONTEXT.subscribe(() => NODEVIEW.reset())" in webassets.nodeview.JS
    for script in (webassets.CHAT_JS, webassets.FLEET_JS, webassets.NODE_JS):
        assert "NODEVIEW.reset()" in script


def test_a_switch_restarts_the_stream_and_repaints_once_for_every_page():
    """The stream belongs to the console serving the page, and a view that only
    repaints on its own next tick is a view showing the previous machine until
    then. Both happen in `CONTEXT.set`, after everybody has dropped what they
    held — not in the one page that remembered to do it."""
    body = webassets.ui.JS.split("  set(node, label, caps){")[1].split("\n  },")[0]
    assert "EVENTS.start();" in body and "REFRESH.run();" in body
    assert "this.listeners.forEach" in body
    assert body.index("this.listeners.forEach") < body.index("REFRESH.run();")


def test_a_managed_node_that_stops_answering_hands_the_context_back():
    """A page driving a node that has gone answers nothing and looks alive —
    which is what left people reloading the console by hand. A session dropped
    over there ends the context at once; silence ends it after a few tries, and
    says so in the strip meanwhile."""
    source = webassets.channel.JS
    assert 'reply.code === "unauthorized" || reply.code === "conflict"' in source
    assert "CONTEXT.lost(" in source
    assert "MISSES: 2" in source and "CONTEXT.trouble(true" in source
    # And the strip has somewhere to say it.
    assert 'id="ctx-trouble"' in webassets.ui.CTX_BAR
    assert "lost(reason){" in webassets.ui.JS


def test_a_view_never_paints_a_stale_reply_as_a_failure():
    """A reply from the node you just left is not the node you just entered
    failing. The switch has already asked for everything again, so painting an
    error over it is the console reporting its own bookkeeping as a fault — and
    it stays on screen until the next read, which with auto-refresh off is for
    ever. Every catch that draws an error region has to ask first."""
    from src.webassets import console as console_page, nodeview as node_view
    for name, script in (("console", console_page.CONSOLE_PAGE_JS),
                         ("nodeview", node_view.JS)):
        for match in re.finditer(r"catch\s*\(([^)]*)\)\s*\{([^}]*)\}",
                                 script, re.S):
            body = match.group(2)
            if "errorHTML" in body:
                assert "isStale" in body, f"{name}: {body.strip()[:80]}"


def test_a_view_on_the_cadence_says_when_it_could_not_read():
    """A silent catch on a view that runs by itself is a table left painted
    with whatever it last held, with nothing said — the same failure as a
    missing field, arriving by another road."""
    from src.webassets import console as console_page
    for function in ("async function refreshKeys()",
                     "async function refreshReleases()"):
        body = console_page.CONSOLE_PAGE_JS.split(function)[1].split("\n}")[0]
        assert "isStale" in body and "setMessage" in body.split("catch")[-1]


def test_a_view_inside_a_local_app_asks_this_node():
    """Chat's panel and fleet's sheet ask "what is *my* link to this identity".
    Answering from the machine being managed is a different question with the
    same wording, and a confidently wrong answer."""
    assert "local:true" in webassets.CHAT_JS
    assert "local:true" in webassets.FLEET_JS
    # And the view routes every call through one place, so a mount cannot half
    # follow the context: `ask` is the only caller of the shared helpers.
    from src.webassets import nodeview
    body = nodeview.JS.replace("apiJson(path, method, body, {local:this.here})", "")
    assert "ask(path, method, body)" in nodeview.JS
    assert "apiJson(" not in body
    assert re.search(r"\bawait api\(", body) is None


# ── changes, the moment they happen ─────────────────────────────────────────

def test_the_page_listens_rather_than_asking_whether_anything_moved():
    """A console on a timer is either late or wasteful. The interval that
    remains is for the numbers that never stop moving."""
    assert "new EventSource(\"/api/events\")" in webassets.ui.JS
    assert ('EVENTS.on(["links", "nodes", "names", "reach", "packages"]'
            in webassets.APP_JS)


def test_a_burst_of_changes_is_one_repaint():
    """Ten a second reads as instant; a hundred is a page that fights the
    pointer while saying nothing new."""
    assert "FRAME: 100" in webassets.ui.JS
    frame = webassets.ui.JS.split("schedule(){")[1].split("},")[0]
    assert "if(this.timer) return" in frame
    # And one handler runs once per frame however many topics named it.
    flush = webassets.ui.JS.split("flush(){")[1].split("\n  },")[0]
    assert "called.has(fn)" in flush


def test_a_change_never_samples_the_throughput():
    """A rate is a difference over a known time. Sampling it whenever a link
    happened to come up would draw the mesh's mood, not its throughput."""
    assert "tick(false)" in webassets.APP_JS
    assert "if(sample === false) STATE._rates = RATE_NOW;" in webassets.APP_JS


def test_no_page_carries_a_refresh_control_with_nothing_behind_it():
    """Fleet's top bar had the markup and polled at a rate of its own. A control
    that does nothing is worse than no control."""
    for html_name, script_name in (("INDEX_HTML", "APP_JS"),
                                   ("FLEET_HTML", "FLEET_JS")):
        html = getattr(webassets, html_name)
        if 'id="refresh-secs"' not in html:
            continue
        assert "REFRESH.mount(" in getattr(webassets, script_name), script_name


def test_a_terminal_keeps_its_own_cadence():
    """A shell is not a status page, and the interval in the top bar can be set
    to zero. Freezing somebody's terminal with it is not a preference."""
    assert "SHELL_RETRY" in webassets.FLEET_JS
    poll = webassets.FLEET_JS.split("async function poll(){")[1].split("\n}")[0]
    assert "pollShell" not in poll


def test_the_terminal_holds_its_read_instead_of_asking_on_a_timer():
    """A timer is a floor on latency, and it is paid on every keystroke: what a
    person sees after typing is the echo coming back. The read is held open
    instead, and the loop asks again the moment it is answered."""
    source = webassets.FLEET_JS
    assert "&wait=1" in source
    read = source.split("ShellSession.prototype.read =")[1].split("\nShellSession")[0]
    assert "setInterval" not in read
    # And there is no interval anywhere in the driver: the only timer left is
    # the retry after a failed read, and the frame that coalesces repaints.
    #
    # Read from the **driver's own module**, not from a slice of the bundle.
    # The slice ran from the driver's heading to a marker that only exists in
    # the *other* bundle (`/term`), so on /fleet it swallowed the whole page
    # script below it — and any timer a page added, anywhere, failed this rule
    # as though the terminal had grown one.
    driver = terminal.JS.split("// ---- one shell session")[1]
    assert "setInterval" not in driver


def test_the_terminal_tells_the_pty_the_size_it_actually_has():
    """A pty told the wrong size is the whole "full-screen programs look broken"
    bug: the program lays its screen out once, on the answer it was given."""
    source = webassets.FLEET_JS
    fit = source.split("ShellSession.prototype.fit =")[1].split("\nShellSession")[0]
    assert "this.screen.measure()" in fit
    assert "this.term.resize(" in fit, "the emulator's own grid has to follow"
    assert "/api/fleet/resize" in fit, "and so does the pty"
    # The pane changes size without the window moving — a tab switch, a key row
    # appearing — so the element is what is watched.
    assert "ResizeObserver" in source


def test_a_page_never_replaces_what_it_holds_with_an_error():
    """The bug this is for: `apiJson` answers a 502 with a *body*, and a page
    that assigns it over what it holds has just replaced every list with
    nothing. Which reads as "there is nothing here" — a different and much worse
    claim than "I have not heard lately"."""
    source = webassets.ui.JS
    read = source.split("  async read(path, params){")[1].split("\n  },")[0]
    assert "if(!answer.ok" in read and "return null" in read
    # And the one page that did it reads through the feed now, and keeps what it
    # has when the answer is not one.
    poll = webassets.FLEET_JS.split("async function poll(){")[1].split("\n}")[0]
    assert 'FEED.read("/api/fleet/state"' in poll
    assert "if(!data){" in poll and "return;" in poll
    # And chat's, which held the same shape of world: a conversation list that
    # was right until a 502 was assigned over it.
    chat = webassets.CHAT_JS.split("async function poll(){")[1].split("\n}")[0]
    assert 'FEED.read("/api/chat/messages"' in chat
    assert "if(!j) return;" in chat


def test_the_lists_a_page_offers_are_not_emptied_by_a_read_that_failed():
    """The same bug in a smaller hat. Three reads fill a selector each — the
    keys a deploy may use, the networks we may invite into, and the machines the
    top bar switches between — and each took its list out of the body of
    whatever came back. One timed-out read then removed the way to every other
    machine, which is not a thing the page had any grounds to claim."""
    for source, path in ((webassets.FLEET_JS, "/api/fleet/keys"),
                         (webassets.APP_JS, "/api/invite/issuers"),
                         (webassets.APP_JS, "/api/remote/targets")):
        assert 'FEED.read("' + path + '")' in source
        assert '(await apiJson("' + path + '")).data' not in source


def test_a_page_notices_when_the_node_under_it_was_updated():
    """A node that updates itself replaces the assets under an open page. The
    page then asks questions the new node no longer answers, gets refusals, and
    empties — so it reloads once instead."""
    source = webassets.ui.JS
    assert 'const BUILD = "' in source and "__NMESH_BUILD__" not in source
    agrees = source.split("  agrees(data){")[1].split("\n  },")[0]
    assert "data.build === BUILD" in agrees
    # Once, and only once: a reload loop is worse than a stale page.
    assert "this.reloading" in agrees
    # The stream is the first place it shows, because it reconnects on its own
    # after the restart an update ends in.
    assert "FEED.agrees(hello)" in source


def test_a_read_asks_for_what_it_does_not_already_have():
    """A ledger of forty machines re-encoded and re-sent because one job
    finished is most of what a console costs."""
    source = webassets.ui.JS
    read = source.split("  async read(path, params){")[1].split("\n  },")[0]
    assert 'query.set("proto", "2")' in read
    assert 'query.set("have"' in read
    # A page that lost its state has to be able to ask for all of it again.
    assert "if(have.length && hold.state)" in read
    # Sections are merged into what is held, never assigned over it.
    assert "Object.assign({}, hold.state || {}, data.sections)" in read


def test_the_terminal_draws_on_a_canvas_rather_than_in_the_dom():
    """A grid of text in the DOM depends on every glyph having the same advance.
    `btop` draws with box-drawing and braille characters many monospace fonts do
    not carry; the browser falls back per glyph, the advance changes mid-line,
    and every column after it drifts. Drawing each cell at a computed x is what
    removes the question — and it is also what stops a repaint being a few
    thousand DOM nodes."""
    source = webassets.FLEET_JS
    screen = source.split("// ---- the screen")[1].split("// ---- one shell session")[0]
    assert 'createElement("canvas")' in screen
    assert "column * cw" in screen, "a cell is placed, not laid out"
    # `fillText`'s own maxWidth condenses a glyph that came from a wider
    # fallback into the cell it belongs to.
    assert "fillText(glyph, column * cw, baseline, cw * Math.max(1, cell.w))" in screen
    # And a font of its own: the console's code stack has no box drawing in it.
    assert "--term-font:" in webassets.ui.CSS


def test_a_repaint_costs_the_lines_that_moved():
    """The whole screen for a cursor that moved one column is what made a
    redraw stutter."""
    source = webassets.FLEET_JS
    screen = source.split("// ---- the screen")[1].split("// ---- one shell session")[0]
    assert "term.dirty" in screen and "term.allDirty" in screen
    assert "this.drawRow(" in screen
    # Coalesced on the browser's own clock, so a picture is painted once and in
    # step with the display on top of it.
    assert "requestAnimationFrame" in source


def test_the_parser_never_slices_the_buffer():
    """It used to take `data.slice(i)` at every escape to run a regex against,
    which on a frame full of escapes is quadratic in the size of the frame."""
    source = _terminal_source()
    write = source.split("Term.prototype.write =")[1].split("\nTerm.prototype.escape")[0]
    assert ".slice(" not in write
    # Sticky, so a match happens at the escape's own offset.
    assert "const T_CSI = /" in source and "/y;" in source


def test_the_terminal_reports_the_mouse_only_when_asked():
    """A click that does nothing in `btop` reads as a broken terminal. Inventing
    one when no program asked would be worse: a drag would stop selecting."""
    source = webassets.FLEET_JS
    assert "mouseReport" in source
    mouse = source.split("ShellSession.prototype.mouse =")[1].split("\nShellSession")[0]
    assert "if(!term || !term.mouse" in mouse
    assert 'addEventListener("mousedown"' in source
    assert 'addEventListener("wheel"' in source


def test_the_terminal_has_an_alternate_screen():
    """Without it a full-screen program eats the scrollback it was drawn over,
    and leaving it gives back a screen that never existed."""
    source = _terminal_source()
    assert "Term.prototype.useAlt" in source
    assert "1049" in source
    assert "Term.prototype.scrollUp" in source and "this.top" in source


def test_every_view_that_shows_a_moving_number_is_on_the_cadence():
    """The cadence used to be one job, so a view was on it only if somebody
    remembered to call it from inside that job. The node card was not, and its
    latency, jitter and loss stood still for as long as it was open."""
    ui_js = webassets.ui.JS
    assert "jobs: []" in ui_js
    assert "on(job){" in ui_js
    # And the card registers itself, wherever it happens to be mounted.
    assert "REFRESH.on(() => NODEVIEW.refresh());" in _nodeview_js()


def test_every_page_arms_the_cadence():
    """A page that never arms it is a page where nothing moves. `/node` was
    exactly that: it drew once and stood still."""
    for script in (webassets.APP_JS, webassets.FLEET_JS, webassets.CHAT_JS,
                   webassets.NODE_JS):
        assert "REFRESH.mount(" in script


def test_the_cadence_does_not_re_ask_what_does_not_move():
    """"In your contacts" and "you hold status on it" do not change between two
    ticks. Asking every two seconds would double what an open card costs for
    nothing; a structural change re-reads both."""
    view = _nodeview_js()
    assert "async facts(id, selfId, seed, keep){" in view
    assert "deep ? null : (open.view || {}).known" in view
    assert "EVENTS.on([\"links\", \"nodes\", \"names\"], () => NODEVIEW.refresh(true));" in view


def test_a_card_nobody_is_looking_at_asks_for_nothing():
    """A closed dialog keeps its contents in the page, so being connected is not
    the same as being read."""
    view = _nodeview_js()
    assert "getClientRects().length" in view
    assert "if(!this.showing()) return;" in view


def test_the_interval_being_off_is_not_reported_as_live():
    """Streaming with the interval at zero is only half live: links still
    arrive, every number stands still. A green dot there would be the console
    lying by omission."""
    assert ".refresh.streaming.paused .live{background:var(--warn)}" in webassets.ui.CSS
    # And the sentence goes with it, because a colour says nothing to a reader
    # who cannot see it.
    assert "stand still." in webassets.ui.JS


def test_a_refresh_writes_values_into_the_markup_it_already_drew():
    """A view that rewrites its markup every second is a view nobody can use:
    every `<details>` springs shut and the row under a finger is a different
    element by the time the tap lands. `setHTML` only helps when *nothing*
    changed, and on a live view something always has."""
    ui_js = webassets.ui.JS
    assert "function paintLive(" in ui_js and "function patchValues(" in ui_js
    # The shape decides whether anything is rebuilt at all.
    assert 'node.dataset.shape !== shape' in ui_js
    # Values are written as text, never as markup — the same guarantee `esc()`
    # gave, on data that can come from another node's console.
    assert "slot.textContent = shown" in ui_js


def test_the_node_card_and_the_peers_table_both_use_it():
    """The two places a reader opens something and watches it shut."""
    view = _nodeview_js()
    assert "shape(view, extras, options){" in view
    assert "values(view, extras){" in view
    assert "paintLive(element, this.shape(" in view
    table = webassets.APP_JS
    assert "function rowValues(" in table and "function groupValues(" in table
    assert "paintLive(body, shape," in table
    # A row is keyed by the link it stands for, so the same link keeps the same
    # element across a repaint.
    assert "function rowKey(node, inner){" in table


def test_a_link_flapping_does_not_fold_the_row_shut():
    """*Gone* is the only thing that may deselect. A second link dropping for
    one tick used to fold the row, and it stayed folded."""
    source = webassets.APP_JS
    assert "if(!groups.some((entry) => entry.id === id)) unfolded.delete(id)" in source
    assert "group.links.length < 2) unfolded.delete" not in source


def test_driving_another_node_keeps_the_cadence():
    """The relay carries one bounded request and its answer, never a connection
    held open — so the page must not sit waiting on a stream."""
    start = webassets.ui.JS.split("start(){")[1].split("\n  },")[0]
    assert "CONTEXT.remote" in start
    # And the control says which of the two it is on, rather than showing a dot
    # that only ever means "on".
    assert "EVENTS.live" in webassets.ui.JS
    assert 'id="refresh-live"' in webassets.INDEX_HTML


# ── layout that cannot overflow ─────────────────────────────────────────────
# Both of these were real: a long message made the chat page scroll sideways on
# a phone, and every bubble in the log was crushed to 20px so the conversation
# could not be read at all.

def _tracks(value: str):
    """Split a `grid-template-columns` value into its tracks. Tracks are
    separated by spaces; commas only ever appear inside a function."""
    out, current, depth = [], "", 0
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == " " and depth == 0:
            if current:
                out.append(current)
            current = ""
        else:
            current += ch
    if current:
        out.append(current)
    return out


@pytest.mark.parametrize("name", ["STYLE_CSS", "CHAT_CSS", "FLEET_CSS", "NODE_CSS"])
def test_no_grid_track_takes_its_minimum_from_its_content(name):
    """A bare `1fr` track is sized `minmax(auto,1fr)`, and that `auto` minimum is
    the content's *min-content* width. One pasted URL in such a track is one very
    long word, and the whole page grows wider than the screen — which is exactly
    how a long chat message made a phone scroll sideways.

    `minmax(0,1fr)` says the track may shrink to nothing, so the content wraps or
    scrolls inside it instead of pushing the page."""
    css = getattr(webassets, name)
    for match in re.finditer(r"grid-template-columns:([^;}]+)", css):
        for track in _tracks(match.group(1).strip()):
            assert not re.fullmatch(r"[\d.]*fr", track), (name, match.group(1))


def test_the_chat_log_cannot_squash_its_messages():
    """The log is a flex column. Flex children shrink by default, so once the
    messages were taller than the pane the browser shrank every one of them
    instead of scrolling: bubbles crushed to a fraction of their height,
    overlapping each other, and nothing readable. `flex:none` is the whole fix
    and it must stay."""
    assert ".ch-log>*{flex:none}" in webassets.CHAT_CSS


def test_the_chat_shell_clips_instead_of_scrolling_sideways():
    """The backstop behind the two rules above: if a future change reintroduces
    an overflow, the page clips it. A visible bug beats an unusable one."""
    assert re.search(r"\.ch\{[^}]*overflow:hidden", webassets.CHAT_CSS)


def test_arbitrary_text_in_chat_wraps_rather_than_widening():
    """A 300-character word and a pasted URL are the same thing to a layout
    engine: one unbreakable token. Everything that receives message text says how
    to break it.

    `break-word` and not `anywhere`: both break the token, but `anywhere` also
    counts those breaks in the box's intrinsic width, which collapses a
    shrink-to-fit bubble towards a single character."""
    for rule in (".ch-bubble{", ".ch-txt{"):
        block = webassets.CHAT_CSS.split(rule, 1)[1].split("}", 1)[0]
        assert "overflow-wrap:break-word" in block, rule
    # …and the flex children holding it may actually become that narrow.
    assert "min-width:0" in webassets.CHAT_CSS.split(".ch-bubble{", 1)[1].split("}", 1)[0]


def test_the_message_width_cap_hangs_off_something_definite():
    """A percentage `max-width` needs a containing block with a width to be a
    percentage *of*. Capping the bubble instead of the row put the percentage
    against a row that was itself shrink-to-fit — circular, and the browser
    resolves it by undersizing: a three-line message wrapped inside a bubble
    with room to spare. The cap sits on the row, which is a flex item of the log
    and therefore has a definite width."""
    row = webassets.CHAT_CSS.split(".ch-m{", 1)[1].split("}", 1)[0]
    bubble = webassets.CHAT_CSS.split(".ch-bubble{", 1)[1].split("}", 1)[0]
    assert "max-width:var(--page-bubble-max)" in row
    assert "max-width" not in bubble


def test_the_chat_page_does_not_redefine_the_design_system():
    """`.msg` is a form message in :mod:`.ui`; chat used the same name for a
    message bubble, so one page quietly changed a shared component for itself.
    Everything of chat's own is prefixed, and the prefix is what keeps that from
    happening again."""
    own = webassets.CHAT_PAGE_CSS
    for selector in re.finditer(r"(?m)^\.([a-z][a-z0-9-]*)", own):
        name = selector.group(1)
        assert name.startswith("ch-") or name == "ch", name


# ── icons, not emoji ────────────────────────────────────────────────────────

def _emoji_in(text: str) -> set:
    """Pictographs and dingbats. Not arrows or box drawing: those are typography
    the pages legitimately use (``→`` in a sentence, ``·`` between fields)."""
    return {ch for ch in text
            if 0x1F000 <= ord(ch) <= 0x1FAFF or 0x2600 <= ord(ch) <= 0x27BF
            or 0x1F1E6 <= ord(ch) <= 0x1F1FF or ord(ch) in (0xFE0F, 0x2B50)}


@pytest.mark.parametrize("name", ["INDEX_HTML", "CHAT_HTML", "FLEET_HTML", "NODE_HTML",
                                  "STYLE_CSS", "CHAT_CSS", "FLEET_CSS", "NODE_CSS",
                                  "APP_JS", "FLEET_JS", "NODE_JS"])
def test_no_emoji_in_the_interface(name):
    """An emoji is a different picture on every platform, nothing at all to a
    screen reader, and it makes a product look cheap. Icons are SVG, from the one
    set in `ui.py`, painted with `currentColor`."""
    assert _emoji_in(getattr(webassets, name)) == set(), name


def test_chat_keeps_emoji_only_where_they_are_the_content():
    """The one exception: what a person picks. The reaction palette and the
    character the emoji button types are the user's, not the interface's."""
    lines = [line for line in webassets.CHAT_JS.splitlines() if _emoji_in(line)]
    assert lines, "the reaction palette should still be emoji"
    for line in lines:
        assert "REACTS" in line or 'box.value += ' in line, line


def test_every_icon_the_pages_ask_for_exists():
    """`icon("nope")` renders nothing at all — a button that silently loses its
    only content."""
    names = set(re.findall(r'icon\("([A-Za-z]+)"', webassets.APP_JS + webassets.CHAT_JS +
                           webassets.FLEET_JS + webassets.NODE_JS))
    declared = set(re.findall(r"^\s{2}([A-Za-z]+):\s*'<", webassets.ui.JS, re.M))
    assert names, "no icon is used at all — did the set get bypassed?"
    assert names <= declared, names - declared


def test_every_count_on_screen_uses_the_field_that_names_it():
    """A label and its value are one claim, and the claim has to be true. The
    console printed "Connected to N nodes" from the *link* count for months
    because one field served four labels."""
    js = webassets.APP_JS
    # The ambiguous field is gone from the page as well as from the node.
    assert "authenticated_peers" not in js
    # Nodes where it says nodes…
    assert '"Connected to " + plural(nodes, "node")' in js
    assert '$("nav-peers").textContent = nodes' in js
    assert '["Connected nodes", state.node_count' in js
    # …links where it says links.
    assert 'plural(links, "link") + " up"' in js
    assert '["Active links", state.link_count' in js


def test_a_list_painted_on_a_timer_is_not_rebuilt_for_nothing():
    """Replacing a row under the pointer loses the click in progress, and resets
    the scroll under the reader. Lists repainted on the poll write only what
    actually changed — either by writing the whole list through ``setHTML``, or,
    where the rows are long-lived, by keying them and rewriting one row."""
    assert "function setHTML(" in webassets.ui.JS
    for source, holder in ((webassets.FLEET_JS, '"nodes"'),
                           (webassets.FLEET_JS, '"operators"'),
                           (webassets.FLEET_JS, '"inbox"')):
        assert "setHTML(" + holder in source, holder
    # Chat keys both of its lists, because both are repainted every 1.2s and one
    # of them is a conversation somebody is reading.
    for marker in ("setHTML(el, rowHTML(it))",     # the conversation list
                   "setHTML(el, html)",            # one message
                   "if(next !== el) host.insertBefore(el, next)"):
        assert marker in webassets.CHAT_JS, marker


# ── auto-refresh, and what a refresh is not allowed to do ────────────────────

def test_the_refresh_interval_is_a_number_here_and_a_list_there():
    """A number field is the right control on a keyboard and the wrong one on a
    phone (a 12 px target, a keyboard covering the page)."""
    for html in (webassets.INDEX_HTML, webassets.FLEET_HTML):
        assert 'id="refresh-secs"' in html and 'type="number"' in html
        assert 'max="30"' in html
        assert 'id="refresh-pick"' in html
        assert re.search(r'value="0"[^>]*>Off', html)
        # Off is not a dead end: one press still reads the node.
        assert 'id="refresh-now"' in html
    narrow = webassets.ui.CSS.split("@media (max-width:720px){", 1)[1]
    assert ".refresh select{display:block}" in narrow


def test_the_interval_is_clamped_and_remembered_in_the_browser():
    source = webassets.ui.JS
    assert 'localStorage.getItem("nmesh_refresh")' in source
    assert "Math.min(this.MAX, Math.max(0, seconds))" in source
    assert "/api/refresh" not in webassets.APP_JS      # not a setting of the node


def test_a_refresh_repaints_values_without_rebuilding_what_is_open():
    """The contract: a refresh updates values. Lists repainted on the poll go
    through `setHTML`, which writes only when the content changed."""
    source = webassets.APP_JS
    for holder in ('"network-summary"', '"map-links"'):
        assert "setHTML(" + holder in source, holder
    assert "setHTML(body," in source          # the peer tables


def test_only_a_vanished_thing_may_be_deselected():
    source = webassets.APP_JS
    assert "if(MAP_PICK && !direct.some(" in source
    # *Gone*, not "momentarily down to one link": a flapping second link used
    # to fold the row shut under the reader, and it stayed shut.
    assert "if(!groups.some((entry) => entry.id === id)) unfolded.delete(id)" in source


# ── active links, grouped by node ───────────────────────────────────────────

def test_active_links_are_one_row_per_node_openable_onto_its_links():
    source = webassets.APP_JS
    assert "function groupByNode(" in source
    assert "const LINKS_OPEN = {active: new Set(), known: new Set()}" in source
    # The yardstick shown is the best link, and the jitter is *its own*.
    assert "group.best == null || rtt < group.best.rtt_ms" in source
    assert "data-fold=" in source


# ── the map and its list ────────────────────────────────────────────────────

def test_the_map_and_its_list_share_one_selection():
    source = webassets.APP_JS
    assert "MAP_PICK = MAP_PICK === id ? null : id" in source
    assert "function revealPick(" in source
    assert "data-link-details=" in source


def test_a_captured_pointer_does_not_swallow_the_click_on_a_node():
    """Capturing the pointer (so a drag survives leaving the element) also
    retargets the `click` onto the capturing element: without remembering the
    target at pointerdown, clicking a node no longer reached the node."""
    source = webassets.APP_JS
    assert "let MAP_DOWN_ON = null" in source
    assert "MAP_DOWN_ON = (event.target.closest" in source
    assert "const node = MAP_DOWN_ON ||" in source


def test_a_node_on_the_map_has_a_target_a_finger_can_hit():
    source = webassets.APP_JS
    assert 'class:"hit"' in source
    assert "Math.max(size.r * 2.2, 18)" in source
    assert "circle.hit{fill:transparent" in webassets.STYLE_CSS


# ── releases published by nodes ─────────────────────────────────────────────
# The page must not re-derive who may install what: the node hands each row its
# own state and the verb to POST.

def test_a_package_card_renders_what_the_node_decided():
    source = webassets.APP_JS
    assert "cardHTML(row, options)" in source
    # No version comparison in JavaScript — that rule lives in Python.
    assert "is_newer" not in source and "compareVersions" not in source


def test_an_unpinned_publisher_gets_a_pin_button_not_an_install_one():
    """For node software the pin *is* the button: nothing signed by an unpinned
    key may replace this program, so an Install offered first would be an
    Install that refuses."""
    actions = webassets.APP_JS.split("actionsHTML(row, opts){", 1)[1].split(
        "\n  },", 1)[0]
    assert 'core && !row.trusted' in actions
    assert 'data-pkg-act="trust"' in actions and 'data-pkg-act="install"' in actions
    assert actions.index('data-pkg-act="trust"') < actions.index(
        'data-pkg-act="install"')


def test_an_app_offers_the_pin_beside_install_rather_than_instead_of_it():
    """Installing an app by hand asks for no pin — a person pressed it. The pin
    is for the other half: a version landing on its own."""
    actions = webassets.APP_JS.split("actionsHTML(row, opts){", 1)[1].split(
        "\n  },", 1)[0]
    assert '!core && row.published && !row.trusted' in actions
    # …and it is a secondary button: no `primary` on the app branch.
    app_branch = actions.split('!core && row.published && !row.trusted', 1)[1]
    assert "primary" not in app_branch.split(");", 1)[0]


def test_the_pin_dialog_says_what_the_key_is_accepted_for():
    """The same act on two kinds of record does not mean the same thing, and the
    dialog that asked for one of them over both was asking for the machine on an
    app's page. The automatic-install tick goes with the code half only."""
    body = webassets.APP_JS.split("async trust(row, element){", 1)[1].split(
        "\n  },", 1)[0]
    assert "Accepted for" in body
    assert "replaces this node’s" in body and "not accepted for this node’s" in body
    assert 'id="pkg-pin-auto"' in body
    assert body.index('id="pkg-pin-auto"') > body.index("Accepted for")


def test_the_key_list_says_what_each_key_is_accepted_for():
    html, source = webassets.INDEX_HTML, webassets.APP_JS
    assert re.search(r"<th[^>]*>Accepted for</th>", html)
    row = source.split("function publisherRowHTML(entry){", 1)[1].split(
        "\n}", 1)[0]
    assert "entry.code" in row
    # No tickable box where there is nothing for it to allow.
    assert row.index("entry.code") < row.index("data-auto")
    assert "does not apply" in row


def test_installing_a_package_asks_first():
    """Replacing the node's own code is not a button you press by accident."""
    source = webassets.APP_JS
    block = source.split("async install(row, element)", 1)[1]
    assert "confirmAction(" in block
    assert '"packages.install"' in source and "confirm:true" in source


def test_a_key_is_pinned_from_the_record_that_carries_it():
    """The list of publishers with a paste-a-hex-key form is gone: a key
    arrives inside the record whose signature it made, and pinning it is a
    confirmation of that record."""
    html, source = webassets.INDEX_HTML, webassets.APP_JS
    assert 'id="pin-key"' not in html and 'id="pin-add"' not in html
    assert '"packages.trust"' in source
    # Trusting and auto-installing stay two decisions, not one.
    assert 'id="pkg-pin-auto"' in source and '"releases.auto"' in source


def test_a_package_can_be_read_before_it_is_run():
    """Download comes before install on the card, because reading before
    running is the whole argument for offering the bytes at all."""
    source = webassets.APP_JS
    actions = source.split("actionsHTML(row, opts){", 1)[1].split("\n  },", 1)[0]
    assert (actions.index('data-pkg-act="download"')
            < actions.index('data-pkg-act="install"'))
    # And it is a button on the channel, never a link: a browser navigation
    # cannot carry the header that says which node this page is driving, so an
    # `<a href download>` here always fetched from the machine serving the page.
    assert "href=" not in actions


def _package_view_js():
    """The shared package card, on its own: three pages carry it, and
    `nodeview` next to it declares a `mount` of the same shape."""
    return webassets.APP_JS.split("const PACKAGES = {", 1)[1].split(
        "\nfunction mountPackageSearch", 1)[0]


def test_the_card_is_wired_to_its_element_once():
    """`mount` runs again on every hashchange, and a second pair of listeners
    means one press acting twice — a second install confirmation, a second
    subscribe. Same guard as the node view, for the same reason."""
    body = _package_view_js().split("async mount(container, id, options){", 1)[1]
    assert "pkgWired" in body.split("\n  },", 1)[0]


def test_a_repaint_draws_the_card_the_mount_asked_for():
    """`repaint` took options of its own and every caller had none to give, so
    one press on /package grew the button that opens /package — and the box the
    press had just ticked survived only because the markup happened to differ."""
    view = _package_view_js()
    body = view.split("async repaint(element", 1)[1].split("\n  },", 1)[0]
    assert "this.opts" in body and "options" not in body
    assert "this.opts = options || {}" in view


def test_the_card_says_how_far_the_code_it_watches_agrees():
    """The number that decides an unattended install belongs beside the box that
    turns one on — and under its own words. One label over two quantities is how
    a card reading "2" sat above a row reading "0 of 1"."""
    view = _package_view_js()
    assert '["Publishers of this code"' in view
    assert "Agreeing keys" not in view
    assert 'row.agreeing + " of " + row.needed' in view


def test_the_watching_table_opens_the_record_not_the_subscription():
    """Both ids are forty hex characters and nothing about either says which it
    is. The row carried the subscription id, so Open answered "package not
    found" about a package this very node holds — while Stop, which removes a
    subscription, is exactly where that id belongs."""
    row = webassets.APP_JS.split("function watchRowHTML(row){", 1)[1].split(
        "\nfunction ", 1)[0]
    assert """data-watch-open="' + esc(pkg.id)""" in row
    assert """data-watch-open="' + esc(row.id)""" not in row
    assert """data-watch-drop="' + esc(row.id)""" in row


def test_the_node_offers_its_own_publisher_key_to_copy():
    assert 'id="publish-key"' in webassets.INDEX_HTML
    assert 'data.publisher_key' in webassets.APP_JS


def test_no_release_action_can_end_mid_sentence():
    """A status left on "Reading, hashing and signing…" is indistinguishable
    from a node that died. Every one of these ends in a message, including when
    the call itself fails — a restart cuts the connection mid-answer, so this is
    a path that really happens."""
    source = webassets.APP_JS
    # An operation where it has moved onto the control plane, a route where it
    # has not — the rule is about the *status line*, not about the door.
    for name in ('"releases.publish"', '"packages.install"',
                 '"packages.trust"'):
        call = source.index(name)
        window = source[call - 400:call + 700]
        assert "catch(" in window or "setMessage(" in window, name


# ── what belongs to a transport lives in that transport ─────────────────────

def test_transport_facts_left_the_node_card():
    assert 'id="relay-state"' not in webassets.INDEX_HTML
    source = webassets.APP_JS
    assert "const SCHEME_FACTS = {" in source
    assert '"Public IP"' in source and '"Public UDP"' in source
    # The node's card keeps only what is true of the node.
    summary = source.split('const summary = [', 1)[1].split("];", 1)[0]
    assert '"Internet"' in summary and '"Pending seeks"' in summary
    assert "public_ip" not in summary and "stun_addr" not in summary


def test_a_transport_opens_on_its_status_then_its_settings():
    source = webassets.APP_JS
    assert 'data-view="status"' in source and 'data-view="settings"' in source
    assert ('data-view-panel="status"' in source
            and 'data-view-panel="settings"' in source)
    # The chosen view survives a redraw, like the fold.
    assert "views[scheme] || \"status\"" in source


# ── the control channel's loops ─────────────────────────────────────────────
CHANNEL_SUITE = pathlib.Path(__file__).with_name("channel_test.js")


@pytest.mark.skipif(NODE is None, reason="node is needed to run the JS")
def test_the_channel_keeps_one_poll_and_survives_a_restart(tmp_path):
    """Driving another node: a poll that outlived its `stop()` ran twice, then
    three times, against a node that counts every frame; a node restarting was
    answered "nothing moved"; and a link being rebuilt threw the operator off a
    node that was back seconds later. Run on the code the pages ship."""
    source = tmp_path / "channel.js"
    source.write_text(webassets.channel.JS, encoding="utf-8")
    result = subprocess.run([NODE, str(CHANNEL_SUITE), str(source)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


EVENTS_SUITE = pathlib.Path(__file__).with_name("events_test.js")


@pytest.mark.skipif(NODE is None, reason="node is needed to run the JS")
def test_the_change_stream_repaints_after_a_gap_and_reopens_after_a_refusal(tmp_path):
    """What moved while the stream was down was told to nobody, so coming back
    repaints everything; and a stream the browser gave up on (a 503, a 401) is
    opened again instead of leaving the page on its timer for good."""
    events = webassets.ui.JS.split("const EVENTS = {")[1]
    events = "const EVENTS = {" + events.split("// ---- the statistics cadence")[0]
    source = tmp_path / "events.js"
    source.write_text(events, encoding="utf-8")
    result = subprocess.run([NODE, str(EVENTS_SUITE), str(source)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


# ── the node's own log, live ────────────────────────────────────────────────

def _nlog_source() -> str:
    return webassets.APP_JS.split("const NLOG = {")[1].split("\n};\n")[0]


def test_the_console_has_a_live_view_of_the_nodes_own_log():
    """The ring had a control plane and no page: the only log anybody could
    look at in the product was the copy a fleet console collected from
    somebody else."""
    html = webassets.console.INDEX_HTML
    body = webassets.console.CONSOLE_PAGE_JS
    assert 'if(section === "settings" && sub === "logs") NLOG.enter();' in body
    assert "NLOG.forget()" in body          # a switch of node starts again
    for control in ("nlog-start", "nlog-stop", "nlog-resize", "nlog-clear",
                    "nlog-follow", "nlog-older", "nlog-view"):
        assert f'id="{control}"' in html, control


def test_the_live_view_follows_with_the_nodes_own_cursor():
    source = _nlog_source()
    # The end first, then everything after it, by the number and run the node
    # gave back — never a re-derived one, never "since zero" again.
    assert '"logs.query"' in source and '"logs.since"' in source
    assert "this.seq = data.head" in source
    assert "seq: this.seq, run: this.run" in source
    assert "data.restarted" in source and "data.lost" in source


def test_a_log_line_is_never_markup():
    """What an app writes to the log is the app's text, and a log view is the
    last place a script should run."""
    row = _nlog_source().split("  row(line){")[1].split("\n  },")[0]
    assert "innerHTML" not in row
    assert "textContent" in row


def test_the_trace_is_downloaded_from_the_node_on_screen():
    """A navigation cannot carry the header that names the node being driven,
    so the button downloaded this machine's trace under another one's page."""
    body = webassets.console.CONSOLE_PAGE_JS
    assert 'window.location = "/api/trace/export"' not in body
    assert 'CHANNEL.call("trace.export")' in body


# ── app permissions and the internal API ────────────────────────────────────

def test_permissions_are_drawn_from_what_the_node_says():
    """The switches are rendered from `apps.permissions` — what each app asked
    for, in the node's own words — never from a list kept in the page."""
    source = webassets.CONSOLE_PAGE_JS
    load = source.split("async function loadPermissions(){")[1].split("\n}")[0]
    assert 'CHANNEL.call("apps.permissions")' in load
    paint = source.split("function paintPermDialog(){")[1].split("\n}")[0]
    assert "view.permissions" in paint and "row.why" in paint
    # A dangerous permission asks before the switch moves.
    change = source.split('$("perm-body").addEventListener("change"')[1].split("\n});")[0]
    assert 'row.level === "dangerous"' in change and "confirmAction" in change
    assert 'CHANNEL.ask("apps.permit"' in change


def test_the_mcp_token_is_shown_only_when_asked_for():
    """The token is the MCP server's whole authority: it is fetched on a press
    and written as text, never painted with the rest of the card."""
    source = webassets.CONSOLE_PAGE_JS
    load = source.split("async function loadMcp(){")[1].split("\n}")[0]
    assert '"token"' not in load
    show = source.split('$("mcp-show").addEventListener(')[1].split("\n}));")[0]
    assert 'mcpCall("token")' in show
    assert '$("mcp-config").textContent' in show
    assert 'id="mcp-config" class="mono small" hidden' in webassets.INDEX_HTML


def test_the_internal_api_is_the_nodes_own_list():
    source = webassets.CONSOLE_PAGE_JS
    assert 'CHANNEL.call("apps.api")' in source
    for element in ('id="api-rows"', 'id="api-search"', 'data-subtab="api"',
                    'id="perm-dialog"', 'id="attached-apps"'):
        assert element in webassets.INDEX_HTML, element


# ── opening a package from a console driving another node ──────────────────

def test_opening_a_package_reads_the_record_and_starts_no_job():
    """The card drew nothing from the descriptor it fetched, and fetching it
    made opening a package a *job* on a node driven from elsewhere — up to a
    minute of the two such a console may run at once, spent before anything was
    drawn, with the update check beside it refused for want of a slot."""
    view = _package_view_js()
    assert '"packages.describe"' not in view
    read = view.split("async read(id){", 1)[1].split("\n  },", 1)[0]
    assert '"packages.entry"' in read


def test_a_card_that_cannot_be_read_says_why():
    """"Package not found" was the only thing a failure could say, whatever had
    gone wrong."""
    mount = _package_view_js().split("async mount(container, id, options){", 1)[1]
    mount = mount.split("\n  },", 1)[0]
    assert "const {row, error} = await this.read(id)" in mount
    assert "error ||" in mount


def test_switching_nodes_clears_what_was_said_about_the_last_ones_update():
    """The offer was dropped on a switch and its words were not: the last
    machine's "is available" stood under this one's name, with an Install
    button that — its offer gone — did nothing."""
    reset = webassets.APP_JS.split("CONTEXT.subscribe(() => {\n  STATE = null", 1)[1]
    reset = reset.split("\n});", 1)[0]
    for line in ('setMessage("update-status", "")',
                 '$("update-apply").hidden = true',
                 '$("update-notes").hidden = true'):
        assert line in reset, line


def test_installed_restart_to_run_it_is_said_only_while_true():
    body = webassets.APP_JS.split("async function refreshReleases(){", 1)[1]
    body = body.split("\n}", 1)[0]
    assert "last.version !== data.current" in body


def test_chat_media_follow_the_node_being_driven():
    """An <img src> carries no header, so it always asked the console serving
    the page — the wrong machine once chat follows another node. Every media
    URL goes through `MEDIA.attr`, which fetches through `api()` there."""
    import re
    source = webassets.CHAT_PAGE_JS
    assert not re.search(r'(src|href)="/api/chat/', source)
    assert source.count("MEDIA.attr(") >= 4
    assert "const MEDIA = {" in webassets.ui.JS
    assert "CONTEXT.subscribe(() => MEDIA.forget());" in webassets.ui.JS


def test_a_page_follows_the_node_exactly_as_far_as_it_granted():
    js = webassets.ui.JS
    rule = js.split("const local = (path) =>", 1)[1].split(";", 1)[0]
    assert "CONTEXT.caps.includes(grant)" in rule
    assert "caps: []," in js.split("const CONTEXT = {", 1)[1][:600]


def test_the_topology_legend_waits_for_a_link_to_explain():
    """Under a graph with one dot on it, six lines on what lines mean is a
    wall of text; the first-run painter hides it until a node is linked."""
    from src.webassets import console
    assert 'id="map-legend-text"' in console.INDEX_HTML
    painter = console.CONSOLE_PAGE_JS.split("function paintFirstRun(state){", 1)[1]
    painter = painter.split("\n}\n", 1)[0]
    assert 'legend.hidden = !card.hidden' in painter


def test_every_tab_has_a_name_even_when_its_label_is_hidden():
    """On a phone the label under an icon is hidden, and a button with no text
    has no name for a screen reader."""
    from src.webassets import console
    tabs = re.findall(r'<button role="tab"[^>]*data-label=[^>]*>', console.INDEX_HTML)
    assert len(tabs) >= 4
    for tab in tabs:
        label = re.search(r'data-label="([^"]+)"', tab).group(1)
        assert f'aria-label="{label}"' in tab

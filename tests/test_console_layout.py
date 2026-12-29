"""
The console holds still, says what it measured, and shows a person what they
came for.

Four complaints, each one a rule here rather than a fix that could quietly come
undone:

* the permission list could not be scrolled — a flex child of a scrolling body
  shrank instead, and its own `overflow:hidden` clipped the rest;
* numbers moved the page: a rate in a card header grew a digit, wrapped, and
  the card grew a line;
* the throughput graph had lines and no figures on them;
* the speed test measured and then showed nothing — the answer was read with
  the wrong shape and every result became "the speed test failed".

And the simple/expert split: one attribute, set before the first paint, that
decides what is shown and never what the node does.
"""
import re
import pathlib

import pytest

from src import webassets
from tests.tools.js import needs_node, run_node

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestADialogScrolls:
    def test_a_sheet_body_scrolls_rather_than_squeezing_its_children(self):
        css = webassets.ui.CSS
        assert ".sheet-body>*{flex:none}" in css
        block = css.split(".sheet-body{", 1)[1].split("}", 1)[0]
        assert "overflow-y:auto" in block

    def test_the_permission_list_lives_in_one(self):
        html = webassets.console.INDEX_HTML
        dialog = html.split('<dialog id="perm-dialog"', 1)[1].split("</dialog>", 1)[0]
        body = dialog.split('class="sheet-body', 1)[1]
        assert 'id="perm-body"' in body


class TestNumbersDoNotMoveThePage:
    def test_a_stat_value_cannot_wrap_or_widen_its_tile(self):
        block = webassets.ui.CSS.split(".stat .v{", 1)[1].split("}", 1)[0]
        assert "white-space:nowrap" in block
        assert "tabular-nums" in block

    def test_the_live_rates_are_not_in_a_card_header(self):
        """A header badge that grew a digit wrapped the head a line taller."""
        html = webassets.console.INDEX_HTML
        assert 'id="rate-now"' not in html
        legend = html.split('class="chart-legend', 1)[1].split("</div>", 1)[0]
        for name in ("rate-in", "rate-out", "chart-peak"):
            assert f'id="{name}"' in legend
        rule = webassets.STYLE_CSS.split(".chart-legend b{", 1)[1].split("}", 1)[0]
        assert "min-width" in rule

    def test_the_feed_comes_after_the_drawings(self):
        """A card that appears and disappears with what just happened must not
        push the graph up and down."""
        html = webassets.console.INDEX_HTML
        screen = html.split('data-sub="diagnostics"', 1)[1]
        assert screen.index('id="chart"') < screen.index('id="feed-card"')


GRAPH_SUITE = r"""
const src = require('fs').readFileSync(process.argv[2], 'utf8');
eval(src + "\n;globalThis.niceScale = niceScale; globalThis.tickLabel = tickLabel;");
let fails = 0;
function check(name, ok, detail){
  if(!ok){ fails++; console.log("FAIL", name, JSON.stringify(detail)); }
}
for(const peak of [0, 1, 700, 1024, 1500, 9999, 1.37 * 1048576, 4 * 1048576,
                   123456789, 5e12, NaN, -5, null]){
  const scale = niceScale(peak);
  const labels = scale.ticks.map((value) => tickLabel(value, scale));
  check("starts at zero " + peak, scale.ticks[0] === 0, scale.ticks);
  check("covers the peak " + peak, scale.top >= (Number(peak) || 0), scale);
  check("a handful of lines " + peak, scale.ticks.length >= 2 && scale.ticks.length <= 6, labels);
  check("never more than twice the room needed " + peak,
        scale.top <= Math.max(1024, Number(peak) || 0) * 2.5, scale);
  check("one unit on every label " + peak,
        labels.slice(1).every((text) => text.endsWith(" " + scale.unit)), labels);
  check("short labels " + peak, labels.every((text) => text.length <= 10), labels);
  check("evenly spaced " + peak, scale.ticks.every((value, index) =>
    Math.abs(value - index * scale.ticks[1]) < 1e-6 * scale.top), scale.ticks);
}
const steady = niceScale(1.30 * 1048576), moved = niceScale(1.40 * 1048576);
check("a small change keeps the scale", steady.top === moved.top, [steady, moved]);
process.exit(fails ? 1 : 0);
"""


@needs_node
def test_the_throughput_axis_is_round_numbers_in_one_unit(tmp_path):
    body = webassets.console.CONSOLE_PAGE_JS
    source = body.split("const RATE_UNITS", 1)[1].split("function drawChart(){", 1)[0]
    (tmp_path / "scale.js").write_text("const RATE_UNITS" + source, encoding="utf-8")
    (tmp_path / "suite.js").write_text(GRAPH_SUITE, encoding="utf-8")
    run_node(tmp_path / "suite.js", tmp_path / "scale.js")


def test_the_chart_labels_its_lines():
    body = webassets.console.CONSOLE_PAGE_JS
    chart = body.split("function drawChart(){", 1)[1].split("\n}\n", 1)[0]
    assert "fillText(labels[index]" in chart
    assert 't("console.now")' in chart


class TestTheSpeedTestShowsWhatItMeasured:
    def test_the_answer_is_read_in_the_shape_it_comes_in(self):
        """`CHANNEL.call` hands back the data itself; destructuring `{ok, data}`
        out of it made every result `undefined`, and the throw that followed
        was painted as "the speed test failed"."""
        js = webassets.nodeview.JS
        method = js.split("  async speedtest(element, button, id){", 1)[1].split("\n  },\n", 1)[0]
        assert 'CHANNEL.ask(\n          "node.speedtest"' in method
        assert "await this.op(\"node.speedtest\"" not in method

    def test_the_results_are_a_block_that_survives_a_repaint(self):
        js = webassets.nodeview.JS
        render = js.split("  render(view, extras, options){", 1)[1].split("\n  },\n", 1)[0]
        assert "this.speedHTML(view.id)" in render
        tiles = js.split("  speedHTML(id){", 1)[1].split("\n  },\n", 1)[0]
        for label in ("speed_each_way", "latency_at_rest", "latency_under_load", "lost"):
            assert f't("node.{label}")' in tiles
        # The whole block of numbers is expert mode's, this one included.
        assert render.index("only-expert") < render.index("this.speedHTML")

    def test_a_context_switch_drops_the_last_measurement(self):
        js = webassets.nodeview.JS
        reset = js.split("  reset(){", 1)[1].split("\n  },\n", 1)[0]
        assert "this.speed = {}" in reset


class TestExpertMode:
    def test_one_attribute_decides_and_it_is_set_before_the_first_paint(self):
        css = webassets.ui.CSS
        assert ':root:not([data-expert="1"]) .only-expert{display:none!important}' in css
        assert ':root[data-expert="1"] .only-simple{display:none!important}' in css
        assert 'nmesh_expert' in webassets.ui.THEME_JS
        assert 'dataset.expert="1"' in webassets.ui.THEME_JS

    def test_every_switch_is_wired_by_the_shell(self):
        js = webassets.ui.JS
        assert "const EXPERT = {" in js
        mount = js.split("function mountShell(){", 1)[1]
        assert "[data-expert-toggle]" in mount and "EXPERT.set(" in mount
        html = webassets.console.INDEX_HTML
        # In the rail, behind the ⋯ on a phone, and with the other preferences.
        assert html.count("data-expert-toggle") >= 3

    def test_the_simple_view_hides_the_numbers_the_bar_is_made_of(self):
        """They are under Advanced, a tab the simple view does not list, and the
        bar's own card shows them only to an expert."""
        html = webassets.console.INDEX_HTML
        advanced = html.split('data-panel="advanced"', 1)[1].split("</section>", 1)[0]
        for title in ("Multi-link operation", "Transports", "Configuration file"):
            assert re.search(r"<h2[^>]*>%s</h2>" % title, advanced), title
            assert len(re.findall(r"<h2[^>]*>%s</h2>" % title, html)) == 1, title
        assert re.search(r'class="[^"]*expert-tab[^"]*"[^>]*data-tab="advanced"', html)
        power = html.split('id="power-card"', 1)[1].split("</article>", 1)[0]
        assert 'id="power-values" class="kv only-expert"' in power


class TestTheEnergyBar:
    def test_ten_steps_and_nothing_that_cannot_be_used(self):
        """The bar stood beside a second one, greyed out and marked "soon"."""
        html = webassets.console.INDEX_HTML
        power = html.split('id="power-card"', 1)[1].split("</article>", 1)[0]
        assert 'id="power-step" type="range" min="1" max="10" step="1"' in power
        assert "disabled" not in power and power.count('type="range"') == 1

    def test_the_bar_applies_through_the_plane_and_rereads_the_node(self):
        js = webassets.console.CONSOLE_PAGE_JS
        handler = js.split('$("power-step").addEventListener("change"', 1)[1].split("\n});\n", 1)[0]
        assert '"config.profile", {step}' in handler
        assert "await loadChoices()" in handler

    def test_the_card_is_not_offered_by_a_node_that_cannot_do_it(self):
        js = webassets.console.CONSOLE_PAGE_JS
        paint = js.split("function paintPower(data){", 1)[1].split("\n}\n", 1)[0]
        assert 'CHANNEL.has("config.profile")' in paint

    def test_the_form_is_split_on_what_applies_now(self):
        js = webassets.console.CONSOLE_PAGE_JS
        paint = js.split("function paintConfig(data){", 1)[1].split("\n}\n", 1)[0]
        assert '$(setting.live ? "config-fields" : "config-fields-restart")' in paint
        html = webassets.console.INDEX_HTML
        assert 'id="config-fields-restart"' in html
        assert "nothing here changes a running node" not in html

"""
Advanced, Network: whether this node can be reached, what it says of itself,
the media it listens on, and how it uses several links to one machine.
"""

HTML = """        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.reachability">Reachability</h2>
            <div class="sub" data-i18n="console.whether_other_nodes_can_open_a_link">Whether other machines can open a link to this one</div></div></div>
          <div class="card-body">
            <div id="network-summary" class="stats"></div>
            <div class="btn-row">
              <button id="reach-probe" data-i18n="console.confirm_reachability">Confirm reachability</button>
              <button id="net-recheck" data-i18n="console.re_check_network">Re-check network</button>
            </div>
            <label class="check card-like"><input type="checkbox" role="switch" id="dyn-toggle">
              <span><b data-i18n="console.move_to_a_better_address">Move to a better address</b><br><span class="muted small" data-i18n="console.move_to_a_better_address_what">Moves a live link to another address of the same machine when that one does better: a local address instead of a public one, for example.</span></span></label>
            <label class="field" for="balance"><span data-i18n="console.choosing_between_a_node_s_addresses">Choosing between a machine's addresses</span>
              <span class="hint" data-i18n="console.balance_what">A machine can often be reached in several ways. This decides which is tried first: the fastest one measured, or the medium you prefer.</span>
              <input id="balance" type="range" min="0" max="100" step="5" value="50"
                     aria-describedby="balance-order"></label>
            <div class="scale"><span data-i18n="console.fastest_measured">Fastest measured</span><b id="balance-value"></b>
              <span data-i18n="console.preferred_medium">Preferred medium</span></div>
            <p id="balance-order" class="hint"></p>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.addressing">Addressing</h2>
            <div class="sub" data-i18n="console.what_this_node_tells_other_nodes">What this machine tells the others about itself</div></div></div>
          <div class="card-body"><dl id="addressing" class="kv"></dl></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.transports">Transports</h2>
            <div class="sub" data-i18n="console.one_block_per_medium_what_is_bound">One block per medium: its addresses, the links it carries, its settings</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.settings_apply_to_the_running_node">Settings apply at once unless one says otherwise, then go to the configuration file so they survive a restart. A value the transport refuses never reaches the file.</p>
            <div id="transport-blocks" class="stack"></div>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.multi_link_operation">Multi-link operation</h2>
            <div class="sub" data-i18n="console.two_links_to_one_node_carrying_its">Two links to one machine, carrying its traffic together</div></div></div>
          <div class="card-body">
            <div id="mlo-summary" class="stats"></div>
            <p class="muted small" data-i18n="console.mlo_what">When two links lead to the same machine, packets go down both in turn. Each link is then tested every hundred milliseconds, so this runs only while the machine is in use unless it is always on. A link that loses too much is set aside until it recovers.</p>
            <p class="muted small" data-i18n="console.packets_spread_over_two_links_arrive">Packets spread over two links arrive out of order by roughly twice the measured skew. Apps have to expect that, with or without this: on a mesh network, a reply was never obliged to arrive after the one before it.</p>
            <label class="check card-like"><input type="checkbox" role="switch" id="mlo-always">
              <span><b data-i18n="console.mlo_always">Always on</b><br><span class="muted small" data-i18n="console.mlo_always_what">Off, two links work together only while this machine is in use.</span></span></label>
            <div class="form-grid">
              <label class="field" for="mlo-skew"><span data-i18n="console.skew_two_links_may_differ_by">Delay allowed between two links (ms)</span>
                <span class="hint" data-i18n="console.further_apart_than_this_and_they_are">Further apart than this and they are not combined: sharing packets between a fast link and a slow one makes half of them late.</span>
                <input id="mlo-skew" type="number" min="1" max="10000" step="1"></label>
              <label class="field" for="mlo-drop"><span data-i18n="console.drop_share_that_benches_a_link">Loss that sets a link aside</span>
                <span class="hint" data-i18n="console.percent_of_its_last_50_probes_it">Percent of its last 50 tests. It rejoins at half this, so a link at the limit does not flap in and out on one test.</span>
                <input id="mlo-drop" type="number" min="1" max="100" step="1"></label>
            </div>
            <hr>
            <p class="muted small" data-i18n="console.probe_ranges_what">How often other machines may ask this one to test a link. Two machines use the fastest pace both accept, and nothing a machine sends can go below these numbers.</p>
            <div class="form-grid">
              <label class="field" for="ka-fast-min"><span data-i18n="console.fastest_ever">Shortest test interval while busy (ms)</span>
                <span class="hint" data-i18n="console.the_fastest_this_node_will_be_probed">This machine is never tested more often than this, links combined or not.</span>
                <input id="ka-fast-min" type="number" min="50" max="600000" step="10"></label>
              <label class="field" for="ka-fast-max"><span data-i18n="console.slowest_still_fast">Longest test interval while busy (ms)</span>
                <span class="hint" data-i18n="console.beyond_this_striping_is_not_worth_it">Beyond this, combining links is not worth it to this machine.</span>
                <input id="ka-fast-max" type="number" min="50" max="600000" step="10"></label>
              <label class="field" for="ka-slow-min"><span data-i18n="console.fastest_when_idle">Shortest test interval at rest (ms)</span>
                <span class="hint" data-i18n="console.with_nothing_happening_no_more_often">At rest, no more often than this.</span>
                <input id="ka-slow-min" type="number" min="50" max="600000" step="1000"></label>
              <label class="field" for="ka-slow-max"><span data-i18n="console.slowest_when_idle">Longest test interval at rest (ms)</span>
                <span class="hint" data-i18n="console.past_this_the_link_stops_being">Past this the link stops being believable. Kept under the medium’s own timeout whatever is agreed.</span>
                <input id="ka-slow-max" type="number" min="50" max="600000" step="1000"></label>
            </div>
            <div class="table-wrap"><table>
              <thead><tr><th data-i18n="node.node">Machine</th><th data-i18n="console.link">Link</th><th class="num" data-i18n="console.round_trip">Round trip</th>
                <th class="num" data-i18n="console.loss">Loss</th><th data-i18n="node.state">State</th><th class="num" data-i18n="console.reordering">Reordering</th></tr></thead>
              <tbody id="mlo-list"></tbody></table></div>
            <p id="mlo-status" class="msg"></p>
          </div>
        </article>
"""

JS = r"""
// ---- network ---------------------------------------------------------------
function paintNetwork(state){
  const network = state.network || {};
  // What is said here is about the *node*: can it see out at all, and how many
  // seeks are in flight. A public IP is a fact about IP, and it lives in the
  // transport that dials with it.
  const verdict = reachVerdict(state);
  paintStats("network-summary", [
    ["internet", t("console.internet"), network.internet == null ? t("console.checking")
      : t(network.internet ? "state.online" : "state.offline")],
    ["reach", t("console.reachable_from_outside"), !verdict || verdict.ok == null
      ? t("common.unknown") : t(verdict.ok ? "console.yes" : "console.no")],
    ["seeks", t("console.pending_seeks"), state.pending_seeks || 0],
  ]);
  // Aggregated from the live links rather than reported per scheme: the peers
  // are where the bytes and the latency actually are.
  const byScheme = {};
  for(const peer of (state.peers || [])){
    const link = peer.link || {};
    const scheme = link.scheme || peer.transport || "?";
    const row = byScheme[scheme] || (byScheme[scheme] = {bytes:0, rtt:[], links:0});
    row.links++;
    row.bytes += ((link.counters || {}).bytes_in || 0) + ((link.counters || {}).bytes_out || 0);
    const rtt = (link.quality || {}).rtt_ms;
    if(rtt != null) row.rtt.push(rtt);
  }
  TRANSPORT_LIVE = byScheme;
  paintSwitch($("dyn-toggle"), state.dynamic_address);
  paintBalance(state);
  paintMLO(state);
  const none = t("common.none");
  paintFacts("addressing", [
    ["advertised", t("console.addresses_given_out"), (state.advertised || []).join("\n") || none],
    ["local", t("console.addresses_on_this_machine"), (state.local_ips || []).join(", ") || none],
    ["schemes", t("console.transports"), (state.transports || []).join(", ") || none],
  ], "mono pre");
  paintTransportLive(state);
}
// The slider says how the two halves of a score are weighed; the line under it
// is the answer, computed by the node and not re-derived here — one rule, one
// implementation.
function paintBalance(state){
  const slider = $("balance");
  // Never yank the handle out from under a finger mid-drag.
  if(document.activeElement !== slider && !BALANCE_HELD)
    slider.value = state.transport_balance == null ? 50 : state.transport_balance;
  showBalance(Number(slider.value));
  const order = state.transport_preference || [];
  setHTML("balance-order", order.length
    ? esc(t("console.tried_in_this_order")) + " " + order.map((entry) =>
        '<span class="chip">' + esc(entry.scheme) +
        ' <span class="muted">' + (entry.priority > 0 ? "+" : "") +
        esc(entry.priority) + "</span></span>").join(" ")
    : "");
}
// Every number here comes off `state.mlo`, which the node built from the same
// places the decisions were made. A page that works out a bundle's skew for
// itself is a page that can disagree with the bundle.
function msRange(value){
  if(value == null) return "—";
  return value >= 1000 ? (value / 1000) + " s" : value + " ms";
}
// Why nothing is bundled — which is the question this table raises whenever it
// is empty, and used to answer with a restatement of itself. A bundle is two
// links to one node and a node holds one until MLO opens the other, so what
// the operator wants to know is whether that is in hand.
function mloWaiting(mlo){
  const line = (text) => '<span class="muted">' + esc(text) + "</span>";
  if(!mlo.active) return line(t("console.mlo_asleep_what"));
  const waiting = mlo.waiting || [];
  if(!waiting.length) return line(t("console.no_node_is_reached_over_two_mlo"));
  return line(t("console.one_link_short_of_a_bundle")) + "<ul>" + waiting.map((row) =>
    "<li>" + esc(nodeLabel(row.node, row.pseudo)) + " " + line(row.address
      ? t("console.via", {via: row.address}) : t("console.no_other_address_on_an_mlo_ready")) +
    "</li>").join("") + "</ul>";
}
function paintMLO(state){
  const mlo = state.mlo || {}, bounds = mlo.bounds_ms || {};
  const bundles = mlo.bundles || [];
  paintStats("mlo-summary", [
    ["carrying", t("console.bundles_carrying"), bundles.filter((row) => row.active).length],
    ["state", t("node.state"), t(!mlo.active ? "console.asleep"
      : mlo.always ? "console.on_always" : "console.on_in_use")],
    ["woken", t("console.woken_by"), [...new Set((mlo.awake_sources || []).map((source) =>
      wordsOr("awake." + keyPart(source), source)))].join(", ") || t("common.none")],
    ["idle", t("console.probe_when_idle"), msRange(bounds.slow_min) + "–" + msRange(bounds.slow_max)],
    ["busy", t("console.probe_when_bundled"), msRange(bounds.fast_min) + "–" + msRange(bounds.fast_max)],
  ]);
  paintSwitch($("mlo-always"), mlo.always);
  // Never yank a number out from under somebody typing it.
  for(const [id, value] of [["mlo-skew", mlo.skew_ms], ["mlo-drop", mlo.drop_percent],
                            ["ka-fast-min", bounds.fast_min], ["ka-fast-max", bounds.fast_max],
                            ["ka-slow-min", bounds.slow_min], ["ka-slow-max", bounds.slow_max]])
    if(document.activeElement !== $(id) && value != null) $(id).value = value;
  const rows = [];
  for(const bundle of bundles)
    (bundle.members || []).forEach((member, index) => {
      rows.push("<tr><td>" + (index ? "" : esc(nodeLabel(bundle.node, bundle.pseudo))) + "</td>" +
        "<td>" + esc(member.remote || member.scheme || "?") + "</td>" +
        '<td class="num">' + (member.mean_ms == null ? "—" : esc(member.mean_ms) + " ms") + "</td>" +
        '<td class="num">' + (member.loss == null ? "—" : esc(Math.round(member.loss * 100)) + "%") + "</td>" +
        "<td>" + esc(t(member.carrying ? "console.link_carrying" : "console.link_benched")) +
          ' <span class="muted">' + esc(t("console.probed_every", {interval: msRange(member.probe_ms)})) +
          "</span></td>" +
        '<td class="num">' + (index ? "" : esc(bundle.reorder_ms) + " ms") + "</td></tr>");
    });
  setHTML("mlo-list", rows.join("") || spanRow(6, mloWaiting(mlo)));
}
$("mlo-always").addEventListener("change", (event) =>
  askSwitch(event.target, "network.mlo", {always: event.target.checked},
            t("console.multi_link_operation_updated")));
for(const [id, field] of [["mlo-skew", "skew_ms"], ["mlo-drop", "drop_percent"],
                          ["ka-fast-min", "keepalive_fast_min"],
                          ["ka-fast-max", "keepalive_fast_max"],
                          ["ka-slow-min", "keepalive_slow_min"],
                          ["ka-slow-max", "keepalive_slow_max"]])
  $(id).addEventListener("change", async (event) => {
    const data = await runQuietly("network.mlo", {[field]: Number(event.target.value)},
                                  "mlo-status", t("console.could_not_save_that"));
    if(data){
      setMessage("mlo-status", "");
      toast(t("console.multi_link_operation_updated"), "ok");
      warnUnsaved(data);
    }
    tick();
  });
function showBalance(value){
  $("balance-value").textContent = value === 0 ? t("console.speed_only")
    : value === 100 ? t("console.priority_only")
    : t("console.balance_shares", {priority: value, speed: 100 - value});
}
// Held from the first move to the answer — or to letting go without a change,
// which sends no `change` and used to hold the handle for ever.
let BALANCE_HELD = false;
$("balance").addEventListener("input", (event) => {
  BALANCE_HELD = true;
  showBalance(Number(event.target.value));
});
["pointerup", "pointercancel", "keyup", "blur"].forEach((name) =>
  $("balance").addEventListener(name, () => setTimeout(() => { BALANCE_HELD = false; }, 0)));
$("balance").addEventListener("change", async (event) => {
  await run("network.balance", {value: Number(event.target.value)},
            t("console.address_preference_updated"), t("console.could_not_save_the_balance"));
  BALANCE_HELD = false;
});
$("net-recheck").addEventListener("click", (event) => withBusy(event.target, () =>
  run("network.recheck", {}, t("console.checking_the_network"))));
$("dyn-toggle").addEventListener("change", (event) =>
  askSwitch(event.target, "network.dynamic", {enabled: event.target.checked},
            t("console.setting_updated")));
$("reach-probe").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{
    const data = await CHANNEL.call("network.probe");
    toast(data.sent ? t("console.asked_machines_to_reach_us", {count: data.sent})
                    : t("console.nobody_can_try_to_reach_us"), data.sent ? "" : "warn");
  }catch(error){
    if(!isStale(error)) toast(t("console.probe_failed"), "danger",
                              isRefused(error) ? error.message : "");
  }
}));
// The port the punching listener of a medium is bound to, or null when it is
// not up. A node answers `hole_punch` for every medium that *can* punch, up or
// not; only the port in it says that something is bound.
function punchPort(state, scheme){
  const info = ((state && state.transport_details) || [])
    .find((item) => item.scheme === scheme);
  const port = info && info.hole_punch ? info.hole_punch.udp_port : null;
  return port == null ? null : port;
}
// What removing a listener asks of the node, and whether it is the last one of
// its medium. The punching listener is not one of the transport manager's: the
// node answers "does not listen on that" to `unlisten`, and stops it by name.
function listenerRemoval(state, uri){
  const scheme = uri.split("://")[0];
  const port = punchPort(state, scheme);
  const others = ((state && state.listening) || []).filter((other) =>
    other !== uri && other.split("://")[0] === scheme);
  return {scheme, last: !others.length,
    ...(port !== null && uri.endsWith(":" + port)
      ? {op:"network.udp", params:{action:"stop"}}
      : {op:"network.unlisten", params:{uri}})};
}
$("transport-blocks").addEventListener("change", async (event) => {
  const box = event.target;
  const block = box.closest("[data-scheme]");
  if(!block || !STATE) return;
  if(box.matches("[data-udp-toggle]")){
    const port = parseInt(block.querySelector("[data-udp-port]").value, 10);
    if(box.checked && !(port > 0 && port < 65536)){
      box.checked = false; toast(t("console.enter_a_valid_udp_port"), "warn"); return;
    }
    await askSwitch(box, "network.udp", box.checked ? {action:"start", port} : {action:"stop"},
                    t(box.checked ? "console.udp_started" : "console.udp_stopped"));
    return;
  }
  const flag = SOCKET_FLAGS[box.dataset.flag];
  if(flag) askSwitch(box, flag.op, {enabled: box.checked}, t("console.setting_updated"));
});
$("transport-blocks").addEventListener("click", async (event) => {
  const block = event.target.closest("[data-scheme]");
  if(!block) return;
  const scheme = block.dataset.scheme;

  const remove = event.target.closest("[data-remove-listener]");
  if(remove){
    const uri = remove.dataset.removeListener, at = CONTEXT.epoch;
    const {op, params, last} = listenerRemoval(STATE, uri);
    if(last && !(await confirmHere({title: t("console.last_listener_title", {scheme}),
        lines: [t("console.last_listener_body", {uri, scheme})],
        confirmLabel: t("common.remove")}))) return;
    // The question was about the node on screen when it was asked.
    if(CONTEXT.epoch !== at) return;
    await withBusy(remove, () => run(op, params, t("console.listener_removed"),
                                     t("console.listener_not_removed")));
    return;
  }
  if(event.target.closest("[data-listen-add]")){
    const input = block.querySelector("[data-listen-uri]");
    const uri = input.value.trim();
    if(!uri){ toast(t("console.enter_a_listener_uri"), "warn"); return; }
    await withBusy(event.target, async () => {
      if(await run("network.listen", {uri}, t("console.listener_added"),
                   t("console.listener_not_added"))) input.value = "";
    });
    return;
  }
  const view = event.target.closest("[data-view]");
  if(view){
    const wanted = view.dataset.view;
    $$("[data-view]", block).forEach((button) =>
      button.setAttribute("aria-selected", button.dataset.view === wanted ? "true" : "false"));
    $$("[data-view-panel]", block).forEach((panel) => {
      panel.hidden = panel.dataset.viewPanel !== wanted;
    });
    return;
  }
  if(event.target.closest("[data-apply]")) await applyTransport(scheme, event.target);
});

// ---- transport settings ----------------------------------------------------
// Every field is rendered from what the transport declared: name, kind, bounds,
// choices, help. The console has no idea what a "reorder buffer" is, and that is
// the point — a medium added tomorrow gets this form for free.
let TRANSPORT_FORM = [], TRANSPORT_LIVE = {};

function fieldId(scheme, name){ return "opt-" + scheme + "-" + String(name).replace(/_/g, "-"); }

function optionHTML(scheme, field){
  const id = esc(fieldId(scheme, field.name));
  const words = (family, otherwise) => wordsOr(family + "." + scheme + "." + field.name,
    wordsOr(family + "." + field.name, otherwise));
  const about = words("transport_help", field.help);
  const label = esc(words("transport", field.label)) + (field.unit ? ' <span class="muted">(' +
    esc(field.unit) + ")</span>" : "") +
    (field.restart ? " " + badge(t("console.after_a_restart"), "warn") : "");
  const help = '<span class="hint">' + esc(about) + "</span>";
  if(field.kind === "bool")
    return '<label class="check card-like"><input type="checkbox" id="' + id + '"' +
      (field.value ? " checked" : "") + "><span><b>" + label + "</b><br>" +
      esc(about) + "</span></label>";
  if(field.kind === "multi")
    return '<div class="field"><span>' + label + "</span>" +
      '<div class="chips" id="' + id + '">' + (field.choices || []).map((choice) =>
        '<label class="check"><input type="checkbox" value="' + esc(choice.value) + '"' +
        ((field.value || []).includes(choice.value) ? " checked" : "") + "><span>" +
        esc(choice.label || choice.value) + "</span></label>").join("") + "</div>" +
      help + "</div>";
  if(field.kind === "choice")
    return '<label class="field"><span>' + label + '</span><select id="' + id + '">' +
      (field.choices || []).map((choice) =>
        '<option value="' + esc(choice.value) + '"' +
        (choice.value === field.value ? " selected" : "") + ">" +
        esc(choice.label || choice.value) + "</option>").join("") + "</select>" +
      help + "</label>";
  const type = (field.kind === "int" || field.kind === "float") ? "number" : "text";
  const step = field.kind === "float" ? ' step="any"' : "";
  return '<label class="field"><span>' + label + '</span><input id="' + id +
    '" type="' + type + '"' + step +
    (field.min == null ? "" : ' min="' + esc(field.min) + '"') +
    (field.max == null ? "" : ' max="' + esc(field.max) + '"') +
    (field.placeholder ? ' placeholder="' + esc(words("transport_example", field.placeholder)) + '"' : "") +
    ' value="' + esc(field.value == null ? "" : field.value) + '">' + help + "</label>";
}

function readOption(scheme, field){
  const element = $(fieldId(scheme, field.name));
  if(!element) return null;
  if(field.kind === "bool") return element.checked;
  if(field.kind === "multi")
    return $$("input:checked", element).map((input) => input.value);
  if(field.kind === "int") return parseInt(element.value, 10);
  if(field.kind === "float") return parseFloat(element.value);
  return element.value;
}

// One block per medium: everything about tcp is in the tcp block, everything
// about udp is in the udp block, and a medium nobody has written yet gets the
// same shape for free. Only *addressing* stays apart: what this node advertises
// is a fact about the node, not about one medium.

// Per-scheme extras the core cannot derive: controls that exist because of what
// that medium is. Anything a transport can declare belongs in its OPTIONS
// instead — this table is for the few things that are a node-level action on
// one medium rather than a value.
const SOCKET_FLAGS = {
  punch: {op:"network.punch", field:"punch_enabled",
          label:"console.flag_punch", what:"console.flag_punch_what"},
  keepalive: {op:"network.punch_keepalive", field:"punch_keepalive",
              label:"console.flag_keepalive", what:"console.flag_keepalive_what"},
  lan: {op:"network.discovery", field:"lan_discovery",
        label:"console.flag_lan", what:"console.flag_lan_what"},
};
const switchRow = (attr, label, what) =>
  '<label class="check card-like"><input type="checkbox" role="switch" ' + attr + "><span><b>" +
  esc(t(label)) + '</b><br><span class="muted small">' + esc(t(what)) + "</span></span></label>";
const SCHEME_EXTRAS = {
  udp: () =>
    '<label class="field narrow"><span>' + esc(t("console.udp_port")) + "</span>" +
    '<input type="number" min="1" max="65535" value="9001" data-udp-port></label>' +
    switchRow("data-udp-toggle", "console.udp_on", "console.udp_on_what") +
    Object.entries(SOCKET_FLAGS).map(([name, flag]) =>
      switchRow('data-flag="' + name + '"', flag.label, flag.what)).join(""),
};

// Opening a transport answers "how is this medium doing" before it answers
// "what can I change about it". Both in one scroll made the second question
// bury the first, and the first is the one people open the block for.
function transportBlockHTML(scheme, options, open, view){
  const extras = SCHEME_EXTRAS[scheme];
  const settings = view === "settings";
  const tab = (name, key, on) => '<button role="tab" data-view="' + name + '" aria-selected="' +
    on + '">' + esc(t(key)) + "</button>";
  return '<details class="card" data-scheme="' + esc(scheme) + '"' + (open ? " open" : "") +
    "><summary>" + esc(scheme) +
    '<span class="grow"></span><span class="row" data-summary></span></summary>' +
    '<div class="card-body">' +
    '<div class="segmented" role="tablist" aria-label="' + esc(scheme) + '">' +
    tab("status", "node.state", !settings) + tab("settings", "console.settings", settings) + "</div>" +

    '<div data-view-panel="status" class="stack"' + (settings ? " hidden" : "") + ">" +
    '<div class="stats" data-stats></div>' +
    '<dl class="kv" data-facts></dl>' +
    "<h3>" + esc(t("console.listening_on")) + "</h3>" +
    '<div class="chips" data-listeners></div>' +
    '<div class="toolbar"><label class="field grow"><span class="sr-only">' +
    esc(t("console.listener_uri")) + "</span>" +
    '<input class="mono" data-listen-uri spellcheck="false" placeholder="' +
    esc(scheme) + '://0.0.0.0:9002"></label>' +
    "<button data-listen-add>" + esc(t("console.add_an_address")) + "</button></div>" +
    (extras ? extras() : "") + "</div>" +

    '<div data-view-panel="settings"' + (settings ? "" : " hidden") + ">" +
    (options.length
      ? '<div class="form-grid">' +
        options.map((field) => optionHTML(scheme, field)).join("") +
        '</div><div class="btn-row"><button class="primary" data-apply>' + esc(t("console.apply")) +
        '</button><span class="msg" id="opt-msg-' + esc(scheme) + '"></span></div>'
      : '<p class="hint">' + esc(t("console.this_medium_declares_no_setting")) + "</p>") +
    "</div></div></details>";
}

// Facts that belong to one medium and to no other. The public IP is what a peer
// dials over TCP; the STUN address is what it dials over UDP; neither is a
// property of the node, which is where they used to be shown.
const SCHEME_FACTS = {
  tcp: (state) => [[t("console.public_address"), (state.network || {}).public_ip]],
  udp: (state) => [[t("console.public_address"), (state.network || {}).stun_addr]],
};

// Rebuilt only when the set of transports or their declared settings changes:
// a redraw on every tick would wipe the field someone is typing in.
async function loadTransportOptions(){
  const holder = $("transport-blocks");
  const declared = {};
  let persisted = true;
  try{
    const data = await CHANNEL.call("transports.options");
    TRANSPORT_FORM = data.transports || [];
    persisted = data.persisted !== false;
    TRANSPORT_FORM.forEach((entry) => { declared[entry.scheme] = entry.options; });
  }catch(error){
    if(isStale(error)) return;
    holder.innerHTML = errorHTML(t("console.transports_unavailable"), t("console.the_node_did_not_answer"));
    return;
  }
  // Read now, not before asking: a block opened while the node was answering
  // would have been folded again under the person's hand.
  const open = new Set($$("#transport-blocks details[open]")
    .map((element) => element.dataset.scheme));
  const views = {};
  $$("#transport-blocks [data-scheme]").forEach((block) => {
    const chosen = block.querySelector('[data-view][aria-selected="true"]');
    if(chosen) views[block.dataset.scheme] = chosen.dataset.view;
  });
  const schemes = [...new Set([
    ...((STATE && STATE.transport_details) || []).map((item) => item.scheme),
    ...Object.keys(declared),
  ])].sort();
  holder.innerHTML = (persisted || !schemes.length ? ""
      : '<div class="notice warn"><span>' + esc(t("console.no_file_so_forgotten")) + "</span></div>") +
    (schemes.length
      ? schemes.map((scheme) =>
          transportBlockHTML(scheme, declared[scheme] || [], open.has(scheme),
                             views[scheme] || "status")).join("")
      : emptyHTML(t("console.no_transport"), t("console.no_transport_what")));
  if(STATE) paintTransportLive(STATE);
}

// The volatile half, safe to run on every tick: counters, listeners and the
// state of the toggles. Never touches a settings input.
function paintTransportLive(state){
  const details = state.transport_details || [];
  const listening = state.listening || [];
  $$("#transport-blocks [data-scheme]").forEach((block) => {
    const scheme = block.dataset.scheme;
    const info = details.find((item) => item.scheme === scheme) || {};
    const live = TRANSPORT_LIVE[scheme] || {bytes:0, rtt:[], links:0};
    const rtt = live.rtt.length
      ? Math.round(live.rtt.reduce((a, b) => a + b, 0) / live.rtt.length * 10) / 10 : null;
    const mine = listening.filter((uri) => uri.split("://")[0] === scheme);
    const bound = punchPort(state, scheme);
    const links = info.links || 0;
    setHTML(block.querySelector("[data-summary]"),
      badge(plural(links, "link"), links ? "accent" : "") + " " +
      badge(plural(mine.length, "listener")) +
      (bound !== null && state.punch_enabled ? " " + badge(t("console.flag_punch"), "ok") : ""));
    setHTML(block.querySelector("[data-stats]"), [
      [t("console.links"), links],
      [t("console.round_trip"), rtt == null ? "—" : rtt + " ms"],
      [t("console.carried"), fmtBytes(live.bytes)],
      [t("console.ports"), (info.ports || []).length ? info.ports.join(", ") : "—"],
    ].map(([key, value]) => '<div class="stat sm"><span class="v">' + esc(value) +
      '</span><span class="k">' + esc(key) + "</span></div>").join(""));
    const facts = SCHEME_FACTS[scheme];
    setHTML(block.querySelector("[data-facts]"), facts
      ? facts(state).map(([key, value]) => "<dt>" + esc(key) + "</dt><dd>" +
          esc(value || t("common.unknown")) + "</dd>").join("") : "");
    // These chips carry a button each: rebuilt on the cadence, "remove this
    // listener" was a button that could be replaced between the press and the
    // click.
    setHTML(block.querySelector("[data-listeners]"), mine.length ? mine.map((uri) =>
      '<span class="chip">' + esc(uri) + '<button class="icon sm" data-remove-listener="' +
      esc(uri) + '" aria-label="' + esc(t("console.stop_listening_on", {uri})) + '">' + icon("close") +
    "</button></span>").join("")
      : '<span class="small muted">' + esc(t("console.nothing_bound", {scheme})) + "</span>");
    // Keyed on what the node *declared*, not on the name of a medium. The
    // snapshot already carries `hole_punch` for whatever scheme can punch
    // (`node._transport_details`), so a page testing `scheme !== "udp"` was
    // deciding for itself something the node had already answered. The medium
    // describes itself; the page interprets nothing (`AGENTS.md` §3).
    // …and only in a block that carries the controls. Every block runs this,
    // and the tcp one has no port field: reading through it threw, and the
    // throw ended the loop before the blocks after it were painted.
    const port = block.querySelector("[data-udp-port]");
    if(!info.hole_punch || !port) return;
    const on = bound !== null;
    paintSwitch(block.querySelector("[data-udp-toggle]"), on);
    port.disabled = on;
    // The port that is bound while there is one; a field to fill in otherwise,
    // and then it is the operator's.
    if(on) port.value = bound;
    $$("[data-flag]", block).forEach((box) =>
      paintSwitch(box, state[(SOCKET_FLAGS[box.dataset.flag] || {}).field]));
  });
}

async function applyTransport(scheme, button){
  const entry = TRANSPORT_FORM.find((item) => item.scheme === scheme);
  if(!entry) return;
  const values = {};
  for(const field of entry.options){
    const value = readOption(scheme, field);
    if(value !== null && value === value) values[field.name] = value;
  }
  const line = "opt-msg-" + scheme;
  await withBusy(button, async () => {
    try{
      const {ok, error, data} = await CHANNEL.ask("transports.save", {scheme, values});
      const refused = Object.entries(data.rejected || {});
      if(!ok || refused.length){
        // Deliberately no redraw: what was typed stays on screen next to the
        // reason it was refused, which is the only way to fix it.
        setMessage(line, refused.map(([name, why]) => nameAndValue(
            wordsOr("transport." + scheme + "." + name, wordsOr("transport." + name, name)),
            causeText((data.rejected_said || {})[name]) || why)).join(" · ") ||
          error || t("console.the_node_refused"), true);
        return;
      }
      await loadTransportOptions();
      setMessage(line, data.persisted ? t("console.applied_and_saved")
        : (saidIn(data, "note") || t("console.applied_not_saved")), !data.persisted);
    }catch(error){
      if(!isStale(error)) setMessage(line, t("console.the_node_did_not_answer"), true);
    }
  });
}
SCREENS["advanced/network"] = {
  paint: paintNetwork, enter: loadTransportOptions,
  forget(){ TRANSPORT_FORM = []; TRANSPORT_LIVE = {}; $("transport-blocks").innerHTML = ""; BALANCE_HELD = false; },
};
"""

"""
Home: how this machine is doing, in one sentence, with the one thing to do
about it. Then whether others can reach it, what wants attention, and who it is
connected to.
"""

HTML = """      <div class="page-head">
        <div class="grow stack">
          <h1 class="headline"><i id="home-dot" class="dot"></i><span id="home-state" role="status" data-i18n="console.connecting">Connecting…</span></h1>
          <p id="home-lede" class="lede"></p>
          <div class="btn-row"><button id="home-go" class="primary" hidden></button></div>
        </div>
      </div>

      <article id="alerts-card" class="card" hidden>
        <div class="card-head"><div class="grow"><h2><span data-i18n="console.wants_attention">Wants attention</span>
          <span id="alerts-count" class="badge"></span></h2>
          <div class="sub" data-i18n="console.what_this_node_noticed_about_itself">What this machine noticed about itself and about those it talks to. One line per problem, with how often it happened</div></div>
          <button id="alerts-clear" class="sm" data-i18n="console.clear_all">Clear all</button></div>
        <div class="card-body tight"><div id="alerts-list" class="stack"></div></div>
      </article>

      <article id="reach-card" class="card" hidden>
        <div class="card-head"><div class="grow"><h2 data-i18n="console.can_others_reach_this_machine">Can other machines reach this one?</h2></div></div>
        <div class="card-body"><p class="answer"><b id="reach-answer"></b>
          <span id="reach-why" class="muted"></span></p></div>
      </article>

      <div class="split">
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.connected_machines">Connected machines</h2></div>
            <a class="btn sm" href="#machines" data-i18n="console.see_all">See all</a></div>
          <div class="card-body tight"><div id="home-machines"></div></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.topology">Map</h2>
            <div class="sub" data-i18n="console.map_sub">Click for the whole map</div></div>
            <span id="map-count" class="badge"></span>
            <button id="map-open" class="sm" data-i18n="console.expand">Enlarge</button></div>
          <div class="card-body">
            <svg id="graph" class="mesh-graph" viewBox="0 0 420 250" role="img" aria-label="Map of the connected machines" data-i18n-attr="aria-label:console.map_of_connected_machines"></svg>
          </div>
        </article>
      </div>
"""

JS = r"""
// ---- home ------------------------------------------------------------------
// One sentence and one button. Worst first: a machine that is stopped, or that
// its network no longer accepts, has no other news worth reading. `act` names
// what the button does (HOME_ACTS).
function homeState(state){
  const standing = (state.trust || {}).standing, count = state.node_count || 0;
  const problem = (what) => t("console.home_problem", {what});
  if(state.running === false)
    return {tone:"danger", text: problem(t("console.home_stopped")), lede:"",
            act: state.can_restart ? "restart" : ""};
  if(standing === "expired")
    return {tone:"danger", text: problem(t("console.home_membership_ended")),
            lede: t("console.membership_ended_what"), act:"join"};
  if(standing === "none")
    return {tone:"", text: t("console.home_no_network"),
            lede: t("console.home_no_network_what"), act:"add"};
  if(!count && (state.network || {}).internet === false)
    return {tone:"danger", text: problem(t("console.home_offline")),
            lede: t("console.home_offline_what"), act:"recheck"};
  if(!count)
    return {tone:"warn", text: t("console.home_alone"),
            lede: t("console.home_alone_what"), act:"add"};
  return {tone:"ok", text: t("console.connected_to_machines", {count}), lede:"", act:"add"};
}
const HOME_ACTS = {
  add: ["console.add_a_machine", () => ROUTER.go("machines", "add")],
  join: ["console.use_an_invitation", () => ROUTER.go("machines", "add/use")],
  recheck: ["console.check_again", () => run("network.recheck", {}, t("console.checking_the_network"))],
  restart: ["console.restart", () => restartNode()],
};
let HOME_ACT = "";
function paintHome(state){
  const said = homeState(state);
  $("home-dot").className = "dot " + said.tone;
  // Written only when it changed: a status line is read out every time it is.
  if($("home-state").textContent !== said.text) $("home-state").textContent = said.text;
  $("home-lede").textContent = said.lede;
  HOME_ACT = said.act;
  $("home-go").hidden = !said.act;
  if(said.act) $("home-go").textContent = t(HOME_ACTS[said.act][0]);
  paintReachable(state);
  paintHomeMachines(state);
  paintAlerts(state);
  drawGraph(state);
}
$("home-go").addEventListener("click", (event) => {
  const act = HOME_ACTS[HOME_ACT];
  if(act) withBusy(event.target, async () => { await act[1](); });
});

// Whether another machine can open a connection to this one, in the node's own
// verdict. `why` is a word it answers, translated here; one this page does not
// know leaves the verdict standing alone. A node too old to say anything only
// ever shows the case it was sure of.
const REACH_WHY = {
  internet: "console.reach_why_internet",
  local: "console.reach_why_local",
  listen_failed: "console.reach_why_listen_failed",
  not_listening: "console.reach_why_not_listening",
  this_machine_only: "console.reach_why_this_machine_only",
  no_network: "console.reach_why_no_network",
  unproven: "console.reach_why_unproven",
  untested: "console.reach_why_untested",
};
function reachVerdict(state){
  const said = state.reachable;
  if(!said || typeof said !== "object")
    return state.relay_capable ? {ok:true, why:""} : null;
  return {ok: said.ok === true ? true : said.ok === false ? false : null,
          why: Object.prototype.hasOwnProperty.call(REACH_WHY, said.why)
            ? t(REACH_WHY[said.why]) : ""};
}
function paintReachable(state){
  const verdict = reachVerdict(state);
  $("reach-card").hidden = !verdict || state.running === false;
  if(!verdict) return;
  $("reach-answer").textContent = t(verdict.ok === true ? "console.reach_yes"
    : verdict.ok === false ? "console.reach_no" : "console.reach_unknown");
  $("reach-why").textContent = verdict.why;
}

const HOME_ROWS = 8;
function paintHomeMachines(state){
  const topology = state.topology || {};
  const rows = (topology.direct || []).map((node) => [node, true])
    .concat((topology.routed || []).map((node) => [node, false]));
  setHTML("home-machines", rows.length ? rows.slice(0, HOME_ROWS).map(([node, direct]) =>
    '<button class="machine-row" data-node-id="' + esc(node.id) + '"><i class="dot ' +
    (direct ? "ok" : "info") + '"></i><span class="name">' + esc(nodeLabel(node.id, node.pseudo)) +
    '</span><span class="muted small">' +
    esc(t(direct ? "console.connected_directly" : "console.through_another_machine")) +
    "</span></button>").join("") +
    (rows.length > HOME_ROWS ? '<p class="muted small">' +
      esc(t("console.and_more_machines", {count: rows.length - HOME_ROWS})) + "</p>" : "")
    : emptyHTML(t("console.no_machine_connected"), t("console.they_show_here")));
}
$("home-machines").addEventListener("click", (event) => {
  const row = event.target.closest("[data-node-id]");
  if(row) openNode(row.dataset.nodeId);
});

// ---- what wants attention -------------------------------------------------
// The board, not the log: these are always collected, because a node cannot
// know in advance which problem somebody will wish they had been told about.
// One row per problem with a count, never one per occurrence — three hundred
// refused handshakes are one sentence an operator can act on, and a page that
// scrolled them would be a page an attacker writes.
function paintAlerts(state){
  const board = state.alerts || {};
  const rows = board.alerts || [];
  $("alerts-card").hidden = rows.length === 0;
  $("alerts-count").textContent = board.unread
    ? t("console.alerts_unread", {count: board.unread}) : String(rows.length || "");
  if(!rows.length) return;
  setHTML("alerts-list", rows.map((alert) =>
    '<div class="toolbar' + (alert.acknowledged ? " muted" : "") + '">' +
    badge(t(alert.level === "error" ? "console.alert_error" : "console.alert_warning"),
          alert.level === "error" ? "danger" : "warn") +
    '<span class="grow"><b>' + esc(saidIn(alert, "summary") || alert.key) + "</b>" +
    (alert.detail ? ' <span class="muted small">' + esc(saidIn(alert, "detail")) +
      "</span>" : "") + "</span>" +
    (alert.count > 1 ? '<span class="muted small">' +
      esc(t("console.alert_times", {count: alert.count})) + "</span>" : "") +
    '<span class="muted small only-expert">' + esc(alert.source || "") + "</span>" +
    '<span class="muted small">' + esc(fmtAgo(Date.now() / 1000 - alert.at)) +
    "</span>" +
    (alert.acknowledged ? "" : '<button data-alert-ack="' + esc(alert.key) +
      '">' + esc(t("console.alert_seen")) + "</button>") +
    '<button data-alert-drop="' + esc(alert.key) + '">' + esc(t("ui.dismiss")) + "</button>" +
    "</div>").join(""));
}
async function askAlerts(op, key){
  try{
    const {ok, error} = await CHANNEL.ask(op, {key});
    if(!ok) toast(error || t("console.control_action_failed"), "danger");
  }catch(error){
    if(isStale(error)) return;
    toast(t("console.control_action_failed"), "danger");
  }
  await tick(false);
}
$("alerts-list").addEventListener("click", (event) => {
  const seen = event.target.closest("[data-alert-ack]");
  const gone = event.target.closest("[data-alert-drop]");
  if(!seen && !gone) return;
  const button = seen || gone;
  withBusy(button, () => askAlerts(seen ? "alerts.ack" : "alerts.drop",
                                   button.dataset.alertAck || button.dataset.alertDrop));
});
$("alerts-clear").addEventListener("click", (event) =>
  withBusy(event.target, () => askAlerts("alerts.drop", "")));
SCREENS["home"] = {paint: paintHome,
                   enter(){ if(STATE) drawGraph(STATE); }};
"""

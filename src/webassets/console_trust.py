"""
Advanced, Trust: what this node holds against others and whom it turned away,
what its network's root sets for everybody, and the membership of version 1 for
as long as there is one, with the two ways that trust is taken back.
"""

from .network import SETTINGS_HTML

HTML = """        <article class="card" id="abuse-card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.kept_out">Machines at fault</h2>
            <div class="sub" data-i18n="console.kept_out_sub">What this machine holds against others, and why</div></div></div>
          <div class="card-body">
            <p id="abuse-what" class="muted small"></p>
            <p id="abuse-none" class="muted small" data-i18n="console.kept_out_none">Nothing is held against any machine.</p>
            <div class="table-wrap" id="abuse-table" hidden><table class="rows">
            <thead><tr><th data-i18n="node.node">Machine</th><th data-i18n="console.standing">Standing</th><th class="num" data-i18n="console.faults">Faults</th>
              <th data-i18n="console.why">Why</th><th data-i18n="console.last">Last</th><th></th></tr></thead>
            <tbody id="abuse-list"></tbody></table></div>
          </div>
        </article>
        <article class="card" id="refusals-card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.refused_handshakes">Refused connections</h2>
            <div class="sub" data-i18n="console.links_that_reached_this_node_and">Connections that reached this machine and were turned away, and why</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.a_node_drops_anything_it_cannot">A machine drops anything it cannot verify, which is the point — but a network that will not connect looks the same from outside as one nobody is calling. These are the checks that failed, newest first. Nothing here is an error on its own: a stranger trying a closed door lands here too.</p>
            <div class="table-wrap"><table class="rows">
            <thead><tr><th data-i18n="console.reason">Reason</th><th data-i18n="console.from">From</th><th class="num" data-i18n="console.times">Times</th><th data-i18n="console.last">Last</th></tr></thead>
            <tbody id="refusals-list"></tbody></table></div>
          </div>
        </article>
""" + SETTINGS_HTML + """        <details id="net-v1" class="card" data-part="version1" hidden><summary data-i18n="net.v1">Version 1 membership</summary>
          <div class="card-body stack">
            <dl id="trust" class="kv"></dl>
            <h3 data-i18n="console.anchors_this_node_trusts">Anchors this machine trusts</h3>
            <p class="muted small" data-i18n="net.v1_anchors">Machines of version 1 are accepted when their certificate leads to one of these.</p>
            <div id="roots-list" class="stack"></div>
            <p id="roots-status" class="msg" role="status"></p>
            <h3 data-i18n="console.take_back_a_membership">Take back a membership</h3>
            <p class="muted small" data-i18n="net.v1_revoke">Only for a machine this one let in with version 1.</p>
            <div class="toolbar">
              <label class="field grow"><span data-i18n="fleet.node_id">Machine id</span>
                <input id="revoke-node" class="mono" spellcheck="false" autocomplete="off"></label>
              <label class="field"><span data-i18n="console.reason">Reason</span>
                <select id="revoke-reason">
                  <option value="1" data-i18n="console.key_compromised">Key compromised</option>
                  <option value="3" data-i18n="console.left_the_network">Left the network</option>
                  <option value="2" data-i18n="console.superseded">Superseded</option>
                  <option value="0" data-i18n="console.unspecified">Unspecified</option>
                </select></label>
              <button id="revoke-btn" class="danger" data-i18n="console.revoke">Revoke</button></div>
            <p id="manage-status" class="msg" role="status"></p>
          </div>
        </details>
"""

JS = r"""
// ---- trust -----------------------------------------------------------------
// The refused first, as `abuse.nodes` comes. One count per machine, and one
// sentence for why.
function paintAbuse(state){
  const abuse = state.abuse || {}, rows = abuse.nodes || [];
  $("abuse-what").textContent = abuse.limit ? t("console.kept_out_what", {limit: abuse.limit}) : "";
  $("abuse-table").hidden = rows.length === 0;
  $("abuse-none").hidden = rows.length > 0;
  if(!rows.length) return;
  const cell = (key) => '<span data-v="' + esc(key) + '"></span>';
  const values = {};
  rows.forEach((row) => {
    values[row.node + ":standing"] = row.refused
      ? t("console.refused_for", {duration: fmtDuration(row.seconds_left)}) : t("console.watched");
    values[row.node + ":faults"] = row.faults + " / " + row.limit;
    values[row.node + ":reason"] = saidIn(row, "reason") || "—";
    values[row.node + ":at"] = row.at ? fmtAgo(Date.now() / 1000 - row.at) : "—";
  });
  paintLive("abuse-list", rows.map((row) => row.node).join("|"),
    () => rows.map((row) =>
      '<tr><td class="mono">' + esc(shortId(row.node)) +
      "</td><td>" + cell(row.node + ":standing") +
      '</td><td class="num">' + cell(row.node + ":faults") +
      "</td><td>" + cell(row.node + ":reason") +
      "</td><td>" + cell(row.node + ":at") +
      '</td><td><button data-forgive="' + esc(row.node) + '">' + esc(t("console.forgive")) +
      "</button></td></tr>").join(""),
    values);
}
$("abuse-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-forgive]");
  if(button) withBusy(button, () => run("trust.forgive",
    {node: button.dataset.forgive}, t("console.forgiven"),
    t("console.nothing_held_against_that_node")));
});
// The version 1 membership, while there is one: `standing` is the node's own
// word for where it stands (`trust_status`). Where it stands in version 2 is
// `members.status`, painted by `network.py`, which also shows this block or not.
const STANDING_WORDS = {
  member: "console.standing_member", root: "console.standing_root",
  expired: "console.standing_expired", none: "console.standing_none",
};
function paintTrust(state){
  const trust = state.trust || {};
  let standing = STANDING_WORDS[trust.standing] ? t(STANDING_WORDS[trust.standing]) : t("common.unknown");
  if(trust.standing === "member")
    standing = trust.expires_at
      ? t("console.member_time_left", {duration: fmtDuration(trust.seconds_left)})
      : t("console.member_no_end");
  paintFacts("trust", [
    ["standing", t("console.standing"), standing],
    ["renewal", t("console.renewal"), t(trust.standing !== "member" ? "console.nothing_to_renew"
      : !trust.expires_at ? "console.renewal_not_needed"
      : trust.renewing ? "console.renewal_under_way" : "console.renewal_not_due")],
    ["issuer", t("console.issued_by"), trust.issuer ? shortId(trust.issuer) : "—"],
    ["anchor", t("console.anchored_on"), trust.anchor ? shortId(trust.anchor) : "—"],
    ["chain", t("console.chain_length"), trust.chain_length || 0],
    ["roots", t("console.trusted_anchors"), trust.roots || 0],
    ["revoked", t("console.revocations_held"), trust.revoked || 0],
  ]);
  paintRoots(state);
}
// Refusals are a table of *reasons*, so the row key is the reason: a count that
// climbs must climb in place rather than redraw the list under a reader.
function paintRefusals(state){
  const rows = state.handshake_refusals || [];
  $("refusals-card").hidden = rows.length === 0;
  if(!rows.length) return;
  const cell = (key) => '<span data-v="' + esc(key) + '"></span>';
  const values = {};
  rows.forEach((row) => {
    values[row.reason + ":peer"] = row.peer ? shortId(row.peer) : "—";
    values[row.reason + ":count"] = row.count;
    values[row.reason + ":at"] = row.at ? fmtAgo(Date.now() / 1000 - row.at) : "—";
  });
  paintLive("refusals-list", rows.map((row) => row.reason).join("|"),
    () => rows.map((row) =>
      "<tr><td>" + esc(saidIn(row, "reason")) +
      '</td><td class="mono">' + cell(row.reason + ":peer") +
      '</td><td class="num">' + cell(row.reason + ":count") +
      "</td><td>" + cell(row.reason + ":at") + "</td></tr>").join(""),
    values);
}
$("revoke-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const node = $("revoke-node").value.trim().toLowerCase();
  if(!node){ setMessage("manage-status", t("console.a_node_id_is_required"), true); return; }
  if(!await confirmHere({title: t("console.revoke_q", {node: shortId(node)}),
      lines: [t("console.revoke_what"), node], confirmLabel: t("console.revoke")})) return;
  if(!await runQuietly("trust.revoke", {node, reason:Number($("revoke-reason").value)},
                       "manage-status", t("console.nothing_to_revoke"))) return;
  setMessage("manage-status", t("console.membership_revoked"));
  $("revoke-node").value = "";
}));
// Anchors are rendered from the state snapshot, so the list follows a root
// adopted by a join without the page having to be told twice.
function paintRoots(state){
  const roots = (state.trust || {}).root_ids || [];
  setHTML("roots-list", roots.length ? roots.map((id) =>
    '<div class="toolbar"><code class="mono grow">' + esc(shortId(id)) +
    '</code><button class="danger" data-untrust="' + esc(id) + '">' +
    esc(t("console.stop_trusting")) + "</button></div>").join("")
    : '<p class="muted small">' + esc(t("console.none_yet_this_node_trusts_only")) + "</p>");
}
$("roots-list").addEventListener("click", (event) => {
  const target = event.target.closest("[data-untrust]");
  if(target) withBusy(target, async () => {
    const node = target.dataset.untrust;
    if(!await confirmHere({title: t("console.stop_trusting_q", {node: shortId(node)}),
        lines: [t("console.stop_trusting_what"), node],
        confirmLabel: t("console.stop_trusting")})) return;
    if(!await runQuietly("trust.untrust", {node}, "roots-status", t("console.not_an_anchor"))) return;
    setMessage("roots-status", t("console.anchor_dropped"));
    tick();
  });
});
SCREENS["advanced/trust"] = {
  enter: loadNet,
  paint(state){ paintTrust(state); paintAbuse(state); paintRefusals(state); },
};
"""

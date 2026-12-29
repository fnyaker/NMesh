"""
Advanced, Trust: this node's own membership, the nodes it stopped serving or
turned away, and the two ways trust is taken back.
"""

HTML = """        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.membership">Membership</h2>
            <div class="sub" data-i18n="console.the_certificate_chain_this_node">The certificate chain this machine shows to prove it belongs</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.a_membership_is_issued_for_a_year">A membership is issued for a year and renewed automatically a month before it runs out, by the machine that admitted this one. It is the one trust problem that can be seen coming: once it has run out nobody accepts this machine any more, and the only way back in is a new invitation.</p>
            <dl id="trust" class="kv"></dl>
          </div>
        </article>
        <article class="card" id="abuse-card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.nodes_under_suspicion">Machines under suspicion</h2>
            <div class="sub" data-i18n="console.what_the_applications_and_the_core">What the apps and the core have reported</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.being_in_the_network_is_not_being">Being in the network is not being trusted. Each app sets its own idea of too much — only chat knows what too many messages is — and reports the sender; this machine decides what the reports add up to. A machine past the first threshold stops being served, silently: it is told nothing, so it learns as late as possible. Complaints fade on their own, so a machine that misbehaved once and then behaved comes back without anyone doing anything.</p>
            <p id="abuse-none" class="muted small" data-i18n="console.nobody_under_suspicion">No machine is under suspicion.</p>
            <div class="table-wrap" id="abuse-table" hidden><table class="rows">
            <thead><tr><th data-i18n="node.node">Machine</th><th data-i18n="console.standing">Standing</th><th class="num" data-i18n="console.score">Score</th>
              <th class="num" data-i18n="console.accusers">Accusers</th><th data-i18n="console.why">Why</th><th></th></tr></thead>
            <tbody id="abuse-list"></tbody></table></div>
            <div id="notice-block" hidden>
              <h3 data-i18n="console.noticed_not_judged">Noticed, not judged</h3>
              <p class="muted small" data-i18n="console.things_this_node_saw_and_will_not">What this machine noticed and leaves to you, because the usual explanation is you: a machine whose traffic suddenly looks like another one (you updated it), or a member that admitted far more machines at once than ever (you added some). It cannot tell this from a stolen key or a made-up crowd. Nothing is held against anyone here: saying it was you makes what they do now the new normal.</p>
              <div id="notice-list" class="stack"></div>
            </div>
            <dl id="behaviour" class="kv"></dl>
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
        <article class="card" data-part="anchors">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.anchors_this_node_trusts">Anchors this machine trusts</h2>
            <div class="sub" data-i18n="console.anchors_what">Every membership that leads back to one of these is accepted here</div></div></div>
          <div class="card-body"><div id="roots-list" class="stack"></div>
            <p id="roots-status" class="msg"></p></div>
        </article>
        <article class="card" data-part="revoke">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.take_back_a_membership">Take back a membership</h2>
            <div class="sub" data-i18n="console.take_back_what">Only for a machine this one admitted. The whole network is told, and its links here end.</div></div></div>
          <div class="card-body">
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
            <p id="manage-status" class="msg"></p>
          </div>
        </article>
"""

JS = r"""
// ---- trust -----------------------------------------------------------------
// Worst first. The card is always there: it is also where a rule that noticed
// something, or that stopped listening to itself, says so — and both happen on
// a node with nobody under suspicion.
const ABUSE_WORDS = {ok: "console.watched", suspect: "console.not_served", hostile: "console.is_refused"};
function paintAbuse(state){
  const rows = ((state.abuse || {}).nodes) || [];
  paintBehaviour(state);
  $("abuse-table").hidden = rows.length === 0;
  $("abuse-none").hidden = rows.length > 0;
  if(!rows.length) return;
  const cell = (key) => '<span data-v="' + esc(key) + '"></span>';
  const values = {};
  rows.forEach((row) => {
    values[row.node + ":standing"] = ABUSE_WORDS[row.standing] ? t(ABUSE_WORDS[row.standing]) : row.standing;
    values[row.node + ":score"] = row.score;
    // Both numbers, because they are two different claims: how many nodes said
    // it, and how many independent voices that came to. When a crowd turns out
    // to be one line of descent, showing only the first would be a number the
    // score does not agree with.
    values[row.node + ":accusers"] = row.voices < row.accusers
      ? t("console.accusers_independent", {accusers: row.accusers, voices: row.voices}) : row.accusers;
    values[row.node + ":reason"] = saidIn(row, "reason") || "—";
  });
  paintLive("abuse-list", rows.map((row) => row.node).join("|"),
    () => rows.map((row) =>
      '<tr><td class="mono">' + esc(shortId(row.node)) +
      "</td><td>" + cell(row.node + ":standing") +
      '</td><td class="num">' + cell(row.node + ":score") +
      '</td><td class="num">' + cell(row.node + ":accusers") +
      "</td><td>" + cell(row.node + ":reason") +
      '</td><td><button data-forgive="' + esc(row.node) + '">' + esc(t("console.forgive")) +
      "</button></td></tr>").join(""),
    values);
}
// One line per rule: what it noticed last sweep, and whether it was told to
// stop talking. A rule that fires on most peers is measuring this node — its
// clock, its uplink — so it disarms itself, and saying so is the point: a
// detector that goes quiet without explaining looks exactly like one with
// nothing to report.
function paintBehaviour(state){
  const behaviour = state.behaviour || {};
  paintNotices(behaviour.notices || []);
  const rows = (behaviour.rules || []).map((rule) => [rule.id,
    rule.disarmed ? t("console.rule_disarmed")
      : rule.fired ? t("console.rule_fired", {count: rule.fired, summary: saidIn(rule, "summary")})
                   : t("console.rule_quiet", {summary: saidIn(rule, "summary")})]);
  paintFacts("behaviour", rows.map(([id, text]) => [id, id, text]));
}
// A notice is a question for the operator, not a verdict — so the row offers
// the only answer this node cannot work out for itself. Each row carries what
// the rule actually saw: two families land here now, and one heading cannot
// say what both of them mean.
function paintNotices(notices){
  $("notice-block").hidden = notices.length === 0;
  setHTML("notice-list", notices.map((notice) =>
    '<div class="toolbar"><code class="mono">' + esc(shortId(notice.node)) +
    '</code><span class="muted small grow">' + esc(saidIn(notice, "summary")) +
    '</span><span class="muted small">' + esc(fmtAgo(Date.now() / 1000 - notice.at)) +
    '</span><button data-accepted="' + esc(notice.node) + '">' + esc(t("console.that_was_me")) +
    "</button></div>").join(""));
}
$("notice-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-accepted]");
  if(button) withBusy(button, () => run("trust.accept_change",
    {node: button.dataset.accepted}, t("console.noted_as_normal")));
});
$("abuse-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-forgive]");
  if(button) withBusy(button, () => run("trust.forgive",
    {node: button.dataset.forgive}, t("console.forgiven"),
    t("console.nothing_held_against_that_node")));
});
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
  paint(state){ paintTrust(state); paintAbuse(state); paintRefusals(state); },
};
"""

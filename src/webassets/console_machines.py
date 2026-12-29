"""
Machines: who this one is connected to, who it knows of, and how to add one.
A machine's own sheet is the shared view (`nodeview.py`), in a dialog.
"""

HTML = """      <div data-sub="list" class="stack">
        <div class="page-head">
          <div class="grow"><h1 data-i18n="console.machines">Machines</h1>
            <p class="lede" data-i18n="console.machines_lede">The machines this one is connected to. Open one to write to it, manage it, test it or forget it.</p></div>
          <button id="ping-btn" class="only-expert" data-i18n="console.test_all">Test all</button>
          <a class="btn primary" href="#machines/add" data-i18n="console.add_a_machine">Add a machine</a>
        </div>
        <article id="net-line" class="card" hidden>
          <div class="card-head"><div class="grow"><h2><span id="net-line-name"></span> <span id="net-line-mark" class="net-mark mono muted"></span></h2>
            <div class="sub"><span id="net-line-what"></span> <b id="net-line-asking" hidden></b></div></div>
            <a id="net-line-go" class="btn sm" href="#machines/network" data-i18n="net.see">See this network</a></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2><span data-i18n="console.connected_machines">Connected machines</span> <span id="active-count" class="badge"></span></h2></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_machines">Search machines…</span>
              <input id="active-search" type="search" spellcheck="false" placeholder="Search machines…" data-i18n-attr="placeholder:console.search_machines"></label>
          </div>
          <div class="card-body tight"><div class="table-wrap"><table id="active-table">
            <thead><tr><th data-i18n="console.machine">Machine</th><th data-i18n="node.state">State</th><th class="only-expert" data-i18n="console.transport">Transport</th><th class="num only-expert" data-i18n="console.rtt">Answer time</th><th class="seen" data-i18n="console.seen">Last seen</th><th class="tight"></th></tr></thead>
            <tbody id="active-list"></tbody></table></div>
            <div id="active-pager" class="pager"></div></div>
        </article>
        <details class="card" id="known-card"><summary><span data-i18n="console.known_machines">Other machines this one knows</span> <span id="known-count" class="badge"></span></summary>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.known_machines_what">Machines it has heard of. They can be reached when needed, without being connected now.</p>
            <div class="toolbar">
              <label class="search grow"><span class="sr-only" data-i18n="console.search_machines">Search machines…</span>
                <input id="known-search" type="search" spellcheck="false" placeholder="Search machines…" data-i18n-attr="placeholder:console.search_machines"></label>
              <label class="field"><span class="sr-only" data-i18n="console.rows_per_page">Rows per page</span>
                <select id="known-limit" aria-label="Rows per page" data-i18n-attr="aria-label:console.rows_per_page">
                  <option value="10" data-i18n="console.10_rows">10 rows</option>
                  <option value="20" selected data-i18n="console.20_rows">20 rows</option>
                  <option value="50" data-i18n="console.50_rows">50 rows</option>
                  <option value="100" data-i18n="console.100_rows">100 rows</option>
                </select></label></div>
            <div class="table-wrap"><table>
              <thead><tr><th data-i18n="console.machine">Machine</th><th data-i18n="node.state">State</th><th class="only-expert" data-i18n="console.transport">Transport</th><th class="num only-expert" data-i18n="console.rtt">Answer time</th><th class="seen" data-i18n="console.seen">Last seen</th><th class="tight"></th></tr></thead>
              <tbody id="known-list"></tbody></table></div>
            <div id="known-pager" class="pager"></div></div>
        </details>
        <details class="card"><summary data-i18n="console.find_a_machine_by_name">Find a machine by name</summary>
          <div class="card-body stack">
            <div class="toolbar">
              <label class="field grow"><span data-i18n="fleet.name">Name</span>
                <input id="pseudo-search" type="search" autocomplete="off" spellcheck="false"></label>
              <button id="pseudo-wide" data-i18n="console.ask_the_network" title="Also search the network for this exact name" data-i18n-attr="title:console.also_ask_the_network_for_this_exact">Search the network</button></div>
            <div class="table-wrap"><table class="rows">
              <thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="fleet.node_id">Machine id</th><th></th></tr></thead>
              <tbody id="pseudo-results"></tbody></table></div>
            <p id="pseudo-search-status" class="msg"></p>
          </div>
        </details>
      </div>
"""

# What stands over the two halves of `network.py`: which of them is wanted.
ADD_HTML = """        <div class="page-head">
          <div class="grow"><h1 data-i18n="console.add_a_machine">Add a machine</h1>
            <p class="lede" data-i18n="console.add_lede">Two machines join with an invitation: one makes it, the other uses it.</p></div>
          <a class="btn" href="#machines" data-i18n="console.back_to_machines">Back to machines</a>
        </div>
        <div id="add-too-old" class="notice warn" hidden><div class="stack"><p data-i18n="net.too_old">This machine runs a version of NMesh from before the new invitations. Update it first.</p>
          <div class="btn-row"><button data-go="update" data-i18n="console.updates">Updates</button></div></div></div>
        <div id="add-choices" class="choices">
          <button class="choice" data-add="invite" aria-pressed="false"><b data-i18n="console.choice_invite">Invite a machine</b>
            <span data-i18n="console.choice_invite_what">Make an invitation here and give it to the other machine.</span></button>
          <button class="choice" data-add="use" aria-pressed="false"><b data-i18n="console.choice_use">I have an invitation</b>
            <span data-i18n="console.choice_use_what">Paste or scan the one the other machine made.</span></button>
        </div>
"""

JS = r"""
// ---- machines --------------------------------------------------------------
async function refreshPeers(){
  await Promise.all([paintNodes("active"),
                     $("known-card").open ? paintNodes("known") : null]);
}
// One node may hold several links at once — a LAN address and a punched UDP
// path, say. Listing them flat makes a node with five links look like five
// nodes, and hides the only number that matters at a glance: the best one it
// has. So the table is one row per *node*, opening onto its links.
// Per table, not shared: a node with three links in "active" may have one entry
// in "known", and pruning the shared set against the wrong table folded the row
// back on the next refresh.
const LINKS_OPEN = {active: new Set(), known: new Set()};

function groupByNode(items){
  const order = [], byNode = new Map();
  for(const item of items){
    let group = byNode.get(item.id);
    if(!group){
      group = {id:item.id, pseudo:item.pseudo || "", links:[], best:null, node:item};
      byNode.set(item.id, group);
      order.push(group);
    }
    group.links.push(item);
    const rtt = item.rtt_ms;
    // The best link is the yardstick, and its jitter is the one worth showing:
    // the jitter of a link nobody is using answers no question.
    if(rtt != null && (group.best == null || rtt < group.best.rtt_ms)) group.best = item;
  }
  return order;
}

// A row's *shape* is what it is a row of; its numbers are written in afterwards
// (see `rowValues` and `paintLive`). One row per link, keyed by the link, so a
// table repainted every second keeps the row under the reader's finger.
function rowKey(node, inner){
  return (inner ? "l:" : "n:") + node.id +
         (inner ? "|" + ((node.link || {}).scheme || node.transport || "?") +
                  "|" + ((node.link || {}).remote || "") : "");
}

function linkRowHTML(node, kind, inner){
  const transport = node.transport ||
    String((node.addresses || [])[0] || "").split(":", 1)[0] || "—";
  const key = rowKey(node, inner);
  return '<tr class="link-row"' + (inner ? ' data-inner' : ' data-clickable') +
    ' data-node-id="' + esc(node.id) + '">' +
    "<td>" + (inner ? '<span class="link-in"></span>' : "") +
      esc(inner ? t("console.link_over", {transport}) : nodeLabel(node.id, node.pseudo)) + "</td>" +
    '<td><span class="badge" data-base="badge" data-v="' + esc(key + ":state") +
      '"></span> <span data-v="' + esc(key + ":loss") + '"></span></td>' +
    '<td class="only-expert">' + esc(transport) +
      ((node.link && node.link.remote)
        ? '<div class="tiny muted mono truncate">' + esc(node.link.remote) + "</div>" : "") +
    "</td>" +
    '<td class="num only-expert"><span data-v="' + esc(key + ":rtt") + '"></span>' +
      '<div class="tiny muted" data-v="' + esc(key + ":jitter") + '"></div></td>' +
    '<td class="seen" data-v="' + esc(key + ":seen") + '"></td>' +
    '<td class="tight">' + (inner ? "" :
      '<button class="sm" data-node-id="' + esc(node.id) + '">' + esc(t("console.open")) + "</button>") +
    "</td></tr>";
}

// The numbers of one row, whether it stands for a node or for one of its links.
function rowValues(node, inner, out){
  const key = rowKey(node, inner);
  const quality = (node.link || {}).quality || {};
  const loss = quality.loss == null ? null : Math.round(quality.loss * 100);
  // "never answers" is not a worse "heard of" — it is a different fact, and the
  // one that explains a row that never changes: this id has never once answered
  // a lookup of ours, so we have stopped asking after it and stopped naming it
  // to others. It says nothing about the node; anyone who can reach it still does.
  out[key + ":state"] = node.silent
    ? {text: t("console.never_answers"), tone: "warn"}
    : {text: t(node.connected ? "state.connected"
         : node.has_key ? "console.not_connected" : "console.heard_of"),
       tone: node.connected ? "ok" : ""};
  out[key + ":loss"] = {html: loss ? badge(t("console.loss_share", {share: loss}), "warn") : ""};
  out[key + ":rtt"] = node.rtt_ms == null ? "—" : node.rtt_ms + " ms";
  out[key + ":jitter"] = quality.jitter_ms ? "±" + quality.jitter_ms + " ms" : "";
  out[key + ":seen"] = node.seen_ago == null ? t("console.now") : fmtAgo(node.seen_ago);
  return out;
}

function groupRowHTML(group, unfolded){
  const open = unfolded.has(group.id);
  const schemes = [...new Set(group.links.map((link) => link.transport ||
    ((link.link || {}).scheme) || "?"))];
  const key = "g:" + group.id, name = nodeLabel(group.id, group.pseudo);
  return '<tr class="link-row group" data-clickable data-node-id="' + esc(group.id) +
    '"><td><span class="cell-row">' +
    '<button class="icon sm fold" data-fold="' + esc(group.id) + '" aria-expanded="' +
    (open ? "true" : "false") + '" aria-label="' +
    esc(t(open ? "console.hide_the_links_to" : "console.show_the_links_to", {name})) + '">' +
    '<svg class="ic turn" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9.5 12 15.5l6-6"/></svg>' +
    "</button>" + esc(name) + "</span></td>" +
    "<td>" + badge(t("state.connected"), "ok") + " " + badge(plural(group.links.length, "link")) +
      ' <span class="only-expert" data-v="' + esc(key + ":mlo") + '"></span></td>' +
    '<td class="only-expert">' + esc(schemes.join(", ")) + "</td>" +
    '<td class="num only-expert"><span data-v="' + esc(key + ":rtt") + '"></span>' +
      '<div class="tiny muted" data-v="' + esc(key + ":jitter") + '"></div></td>' +
    '<td class="seen" data-v="' + esc(key + ":seen") + '"></td>' +
    '<td class="tight"><button class="sm" data-node-id="' + esc(group.id) +
    '">' + esc(t("console.open")) + "</button></td></tr>";
}

function groupValues(group, out){
  const key = "g:" + group.id;
  const best = group.best || group.links[0];
  const quality = (best.link || {}).quality || {};
  out[key + ":rtt"] = best.rtt_ms == null ? "—" : best.rtt_ms + " ms";
  out[key + ":jitter"] = quality.jitter_ms ? "±" + quality.jitter_ms + " ms" : "";
  out[key + ":seen"] = best.seen_ago == null ? t("console.now") : fmtAgo(best.seen_ago);
  // What MLO makes of these links, as the node decided it: the topology carries
  // it per node, so it is read from there rather than guessed from the count.
  const drawn = (((STATE || {}).topology || {}).direct || []).find(
    (node) => node.id === group.id);
  const mlo = ((drawn || {}).state || {}).mlo;
  out[key + ":mlo"] = {html: mlo && mlo !== "parallel"
    ? badge(mloShort((drawn || {}).state), {active: "ok", degraded: "warn"}[mlo] || "") : ""};
  return out;
}

async function paintNodes(kind){
  const body = $(kind + "-list");
  if(!body.childElementCount) body.innerHTML = spanRow(6, skeletonHTML(3));
  try{
    const items = await fetchPage(kind);
    $(kind + "-count").textContent = PAGES[kind].total;
    const groups = groupByNode(items);
    // A node that is *gone* has nothing to unfold. A node that momentarily
    // shows one link has not gone anywhere — a flapping second link used to
    // fold the row shut under the reader, and it stayed shut.
    const unfolded = LINKS_OPEN[kind];
    [...unfolded].forEach((id) => {
      if(!groups.some((entry) => entry.id === id)) unfolded.delete(id);
    });
    if(!groups.length){
      setHTML(body, spanRow(6, PAGES[kind].query
        ? emptyHTML(t("console.no_machine_matches"), t("console.try_a_shorter_search"))
        : kind === "active"
          ? emptyHTML(t("console.no_machine_connected"), t("console.they_show_here"))
          : emptyHTML(t("console.no_machine_known"), t("console.they_show_once_heard_of"))));
      body.dataset.shape = "";
    }else{
      // Which rows exist decides the markup; their numbers are written into it.
      // Rebuilding the table every second replaced the row under the reader's
      // finger and shut every row they had unfolded.
      const shape = JSON.stringify(groups.map((group) => [
        group.id, group.pseudo, group.links.length > 1 && unfolded.has(group.id),
        group.links.map((link) => rowKey(link, group.links.length > 1))]));
      const values = {};
      groups.forEach((group) => {
        if(group.links.length > 1){
          groupValues(group, values);
          if(unfolded.has(group.id))
            group.links.forEach((link) => rowValues(link, true, values));
        }else rowValues(group.links[0], false, values);
      });
      paintLive(body, shape, () => groups.map((group) =>
        group.links.length > 1
          ? groupRowHTML(group, unfolded) + (unfolded.has(group.id)
              ? group.links.map((link) => linkRowHTML(link, kind, true)).join("") : "")
          : linkRowHTML(group.links[0], kind, false)).join(""), values);
    }
    paintPager(PAGES[kind], kind + "-pager", () => paintNodes(kind));
  }catch(error){
    // A reply from the node we just left is not this node failing: the switch
    // has already asked for everything again, and painting an error over it
    // would be the console reporting its own bookkeeping as a fault.
    if(isStale(error)) return;
    setHTML(body, spanRow(6, errorHTML(t("console.machine_list_unavailable"),
                                       t("console.the_node_did_not_answer"))));
    body.dataset.shape = "";
  }
}
["active-list", "known-list"].forEach((id) => $(id).addEventListener("click", (event) => {
  const fold = event.target.closest("[data-fold]");
  if(fold){
    const kind = id.split("-")[0], node = fold.dataset.fold;
    if(LINKS_OPEN[kind].has(node)) LINKS_OPEN[kind].delete(node);
    else LINKS_OPEN[kind].add(node);
    paintNodes(kind);
    return;
  }
  const row = event.target.closest("[data-node-id]");
  if(row) openNode(row.dataset.nodeId);
}));
["active", "known"].forEach((kind) =>
  $(kind + "-search").addEventListener("input", debounce(() => {
    PAGES[kind].query = $(kind + "-search").value.trim();
    PAGES[kind].offset = 0; paintNodes(kind);
  })));
$("known-limit").addEventListener("change", () => {
  PAGES.known.limit = Math.max(1, Math.min(100, parseInt($("known-limit").value, 10) || 20));
  PAGES.known.offset = 0;
  paintNodes("known");
});
// A list nobody opened is not asked for.
$("known-card").addEventListener("toggle", () => {
  if($("known-card").open) paintNodes("known");
});

async function pingEverybody(){
  try{
    const data = await CHANNEL.call("node.ping");
    toast(t("console.asked_machines_to_answer", {count: data.sent || 0}));
    setTimeout(tick, 800);
  }catch(error){
    if(!isStale(error)) toast(t("console.ping_failed"), "danger",
                              isRefused(error) ? error.message : "");
  }
}
$("ping-btn").addEventListener("click", (event) => withBusy(event.target, pingEverybody));

function pseudoRowHTML(hit){
  return "<tr><td><strong>" + esc(hit.pseudo) + "</strong></td>" +
    '<td class="mono" title="' + esc(hit.id) + '">' + esc(shortId(hit.id)) + "</td>" +
    '<td class="tight"><button class="sm" data-node-id="' + esc(hit.id) +
    '">' + esc(t("console.open")) + "</button></td></tr>";
}

async function searchPseudo(wide){
  const query = $("pseudo-search").value.trim();
  if(!query){
    setHTML("pseudo-results", "");
    setMessage("pseudo-search-status", "");
    return;
  }
  try{
    const data = await CHANNEL.call(wide ? "pseudo.lookup" : "pseudo.search",
                                    {query});
    if($("pseudo-search").value.trim() !== query) return;     // asked again since
    setHTML("pseudo-results", (data.results || []).map(pseudoRowHTML).join(""));
    setMessage("pseudo-search-status", (data.results || []).length ? ""
      : t(wide ? "console.nobody_answers_to_that_name" : "console.nothing_here_by_that_name"));
  }catch(error){
    if(isStale(error)) return;
    // What was found before is not an answer to this question.
    setHTML("pseudo-results", "");
    setMessage("pseudo-search-status",
               isRefused(error) ? error.message : t("console.the_node_did_not_answer"), true);
  }
}

$("pseudo-search").addEventListener("input", debounce(() => searchPseudo(false), 200));
$("pseudo-wide").addEventListener("click", (event) =>
  withBusy(event.target, () => searchPseudo(true)));
$("pseudo-results").addEventListener("click", (event) => {
  const button = event.target.closest("[data-node-id]");
  if(button) openNode(button.dataset.nodeId);
});
SCREENS["machines/list"] = {
  enter: refreshPeers, live: refreshPeers,
  forget(){ setHTML("pseudo-results", ""); $("active-count").textContent = ""; $("known-count").textContent = ""; },
};

// ---- adding one ------------------------------------------------------------
// Two questions a person can answer, over the half that answers each
// (`network.py`). The choice is in the address, so Back undoes it.
const addHalf = () => ["invite", "use"].includes(ROUTER.part) ? ROUTER.part : "";
function paintAdd(){
  const wanted = NET_OLD ? "" : addHalf();
  $("add-too-old").hidden = !NET_OLD; $("add-choices").hidden = NET_OLD;
  ["invite", "use"].forEach((half) => { $("add-" + half).hidden = half !== wanted; });
  $$("[data-add]").forEach((button) =>
    button.setAttribute("aria-pressed", String(button.dataset.add === wanted)));
  // Offered only where the browser can: a button that answers "not here" is a
  // button nobody needed.
  if(typeof BarcodeDetector === "undefined") $("join-scan").hidden = true;
}
$$("[data-add]").forEach((button) => button.addEventListener("click", () => {
  ROUTER.go("machines", "add/" + button.dataset.add);
  $("add-" + button.dataset.add).scrollIntoView({block: "nearest"});
}));
SCREENS["machines/add"] = {
  enter(){ paintAdd(); enterAdd(addHalf()); },
  leave(){ stopScan(); },
};
"""

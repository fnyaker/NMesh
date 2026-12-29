"""
Advanced, Developer: what a program can ask this node, the MCP server that
offers it to an assistant, and files moved by their content id.
"""

HTML = """        <article class="card" id="mcp-card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.mcp_server">MCP server</h2>
            <div class="sub" data-i18n="console.mcp_what">Lets an AI assistant use this machine, within what the MCP app is allowed to do</div></div>
            <span id="mcp-state" class="badge"></span></div>
          <div class="card-body stack">
            <p id="mcp-off" class="muted small" data-i18n="console.the_mcp_app_is_off">The MCP app is off. Turn it on under Apps, then choose what it may do.</p>
            <div id="mcp-on" class="stack" hidden>
              <dl class="kv">
                <dt data-i18n="console.endpoint">Address</dt><dd><code id="mcp-url" class="inline"></code></dd>
                <dt data-i18n="console.listening_on">Listening on</dt><dd id="mcp-where"></dd>
                <dt data-i18n="console.tools_right_now">Tools right now</dt><dd id="mcp-tools"></dd>
              </dl>
              <p id="mcp-error" class="msg error"></p>
              <p id="mcp-exposed" class="notice warn" hidden data-i18n="console.it_listens_beyond_this_machine">It listens beyond this machine. Anybody who can reach that address and holds the token can do whatever the MCP app was granted.</p>
              <div class="btn-row">
                <button id="mcp-show" data-i18n="console.show_the_client_configuration">Show the client configuration</button>
                <button id="mcp-rotate" class="danger" data-i18n="console.new_token">New token</button>
              </div>
              <pre id="mcp-config" class="mono small" data-forget="hide" hidden></pre>
              <details><summary data-i18n="console.listen_elsewhere">Listen elsewhere</summary>
                <form id="mcp-form" class="form-grid">
                  <label class="field"><span data-i18n="fleet.address">Address</span>
                    <input id="mcp-host" class="mono" autocomplete="off" spellcheck="false"></label>
                  <label class="field"><span data-i18n="console.port">Port</span>
                    <input id="mcp-port" class="mono" inputmode="numeric" autocomplete="off"></label>
                  <div class="btn-row"><button type="submit" class="primary" data-i18n="console.apply">Apply</button></div>
                </form>
                <p class="muted small" data-i18n="console.mcp_address_help">127.0.0.1 keeps it on this machine. With any other address, whoever reaches it with the token can use this machine.</p>
              </details>
            </div>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2><span data-i18n="console.endpoints">Operations</span> <span id="api-count" class="badge"></span></h2>
            <div class="sub" data-i18n="console.endpoints_what">Everything a program can ask this machine, and the permission it needs</div></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_endpoints">Search operations</span>
              <input id="api-search" type="search" placeholder="Search operations…" data-i18n-attr="placeholder:console.search_endpoints_2"></label></div>
          <div class="card-body stack">
            <div class="segmented" role="group" aria-label="Which operations" data-i18n-attr="aria-label:console.which_endpoints">
              <button type="button" data-api-kind="all" aria-selected="true" data-i18n="console.all">All</button>
              <button type="button" data-api-kind="node" aria-selected="false" data-i18n="node.node">Machine</button>
              <button type="button" data-api-kind="app" aria-selected="false" data-i18n="console.apps">Apps</button>
              <button type="button" data-api-kind="web" aria-selected="false" data-i18n="console.app_pages">App pages</button>
            </div>
            <p id="api-how" class="muted small"></p>
            <div class="table-wrap long-list" tabindex="0" role="region" aria-label="Operations" data-i18n-attr="aria-label:console.endpoints"><table>
              <thead><tr><th data-i18n="console.endpoint">Address</th><th data-i18n="console.what_it_does">What it does</th><th data-i18n="console.an_app_needs">An app needs</th><th data-i18n="console.mcp_tool">MCP tool</th></tr></thead>
              <tbody id="api-rows"></tbody></table></div>
          </div>
        </article>
        <article class="card" data-part="transfer">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.content_addressed_transfer">Content-addressed transfer</h2>
            <div class="sub" data-i18n="console.raw_dht_package_exchange_not_the">Raw DHT package exchange — not the signed app store</div></div></div>
          <div class="card-body">
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span><input id="app-name"></label>
              <label class="field"><span data-i18n="console.version">Version</span><input id="app-version" value="1.0.0"></label>
            </div>
            <label class="field"><span data-i18n="term.files">Files</span><input id="app-files" type="file" multiple></label>
            <div class="btn-row"><button id="publish-btn" data-i18n="console.publish_content">Publish content</button></div>
            <code id="app-id-out" class="mono" data-forget></code>
            <hr>
            <div class="toolbar">
              <label class="field grow"><span class="sr-only" data-i18n="console.content_id">Content id</span>
                <input id="fetch-id" class="mono" spellcheck="false" placeholder="40-character content id" data-i18n-attr="placeholder:console.40_character_content_id"></label>
              <button id="fetch-btn" data-i18n="console.fetch">Fetch</button></div>
            <div id="app-files-out" class="chips" data-forget></div>
            <p id="app-status" class="msg"></p>
          </div>
        </article>
"""

JS = r"""
// ---- the internal API --------------------------------------------------------
// Every operation the node exposes, listed by the node (`apps.api`) — the same
// derivation the MCP app's tools come from, so the page and the tools cannot
// disagree about what exists.
const API = {rows: [], kind: "all"};
const API_KIND_WORDS = {node: "node.node", app: "console.app", web: "console.app_pages"};

async function loadApi(){
  $("api-how").textContent = "";
  if(!CHANNEL.has("apps.api")) API.rows = [];
  else try{
    const data = await CHANNEL.call("apps.api");
    API.rows = data.endpoints || [];
    const conn = data.connector || {};
    $("api-how").textContent = conn.available
      ? t("console.api_how", {address: conn.host + ":" + conn.port, http: conn.http})
      : t("console.api_no_connector");
  }catch(error){
    if(isStale(error)) return;
    API.rows = [];
    $("api-how").textContent = t("console.the_node_did_not_answer");
  }
  paintApi();
  await loadMcp();
}
function paintApi(){
  const query = ($("api-search").value || "").trim().toLowerCase();
  const rows = API.rows.filter((row) => (API.kind === "all" || row.kind === API.kind) &&
    (!query || (row.op + " " + row.summary + " " + (row.permission || "")).toLowerCase().includes(query)));
  $("api-count").textContent = API.rows.length;
  const code = (text) => '<code class="inline">' + esc(text) + "</code>";
  setHTML("api-rows", rows.length ? rows.map((row) => {
    const flags = [badge(API_KIND_WORDS[row.kind] ? t(API_KIND_WORDS[row.kind]) : row.kind)];
    if(row.changes) flags.push(badge(t("console.changes_something"), "warn"));
    if(row.background) flags.push(badge(t("console.runs_in_background")));
    if(row.reach === "local") flags.push(badge(t("console.this_machine_only")));
    if(row.modded_by) flags.push(badge(t("console.modded_by", {app: row.modded_by}), "danger"));
    const need = row.permission === null ? badge(t("console.no_app")) :
      row.permission === "" ? '<span class="muted small">' + esc(t("console.any_app")) + "</span>"
                            : code(row.permission);
    return "<tr><td>" + code(row.op) + '<div class="tiny">' +
      flags.join(" ") + "</div></td><td>" + esc(row.summary) + "</td><td>" + need +
      "</td><td>" + (row.tool ? code(row.tool) : "") + "</td></tr>";
  }).join("") : spanRow(4, emptyHTML(t("console.nothing_matches"), t("console.try_another_word"))));
}
$("api-search").addEventListener("input", debounce(paintApi, 120));
$$("[data-api-kind]").forEach((button) => button.addEventListener("click", () => {
  API.kind = button.dataset.apiKind;
  $$("[data-api-kind]").forEach((entry) =>
    entry.setAttribute("aria-selected", entry === button ? "true" : "false"));
  paintApi();
}));

const mcpCall = (op, args) => CHANNEL.ask("apps.call", {app:"mcp", op, args:args || {}});
async function loadMcp(){
  const running = ((STATE && STATE.apps) || []).some((app) => app.id === "mcp" && app.running);
  $("mcp-off").hidden = running;
  $("mcp-on").hidden = !running;
  $("mcp-state").textContent = t(running ? "console.running" : "console.off");
  $("mcp-state").className = "badge" + (running ? " ok" : "");
  if(!running) return;
  let answer;
  try{ answer = await mcpCall("status"); }catch(_){ return; }
  if(!answer.ok){ setMessage("mcp-error", answer.error, true); return; }
  const status = answer.data.result || {};
  $("mcp-url").textContent = status.url || "";
  $("mcp-where").textContent = t(status.loopback ? "console.mcp_here_only" : "console.mcp_beyond",
                                 {address: (status.host || "") + ":" + (status.port || "")});
  $("mcp-tools").textContent = status.tools
    ? t("console.mcp_tools_last", {count: status.tools}) : t("console.mcp_tools_asked");
  $("mcp-exposed").hidden = !!status.loopback;
  setMessage("mcp-error", status.error || "", !!status.error);
  if(document.activeElement !== $("mcp-host")) $("mcp-host").value = status.host || "";
  if(document.activeElement !== $("mcp-port")) $("mcp-port").value = status.port || "";
}
// The client configuration is shown, never painted on its own: it carries the
// token, which is the server's whole authority.
$("mcp-show").addEventListener("click", (event) => withBusy(event.target, async () => {
  const {ok, error, data} = await mcpCall("token");
  if(!ok){ toast(error || t("console.the_node_refused"), "danger"); return; }
  const answer = data.result || {};
  $("mcp-config").textContent = JSON.stringify({mcpServers:{nmesh:{type:"http",
    url:answer.url, headers:{Authorization:"Bearer " + answer.token}}}}, null, 2) +
    "\n\n" + t("console.mcp_stdio", {script: "scripts/nmesh_mcp_stdio.py"}) +
    "\nNMESH_MCP_URL=" + answer.url + "\nNMESH_MCP_TOKEN=" + answer.token;
  $("mcp-config").hidden = false;
}));
$("mcp-rotate").addEventListener("click", async () => {
  if(!await confirmHere({title: t("console.replace_mcp_token_q"),
    lines: [t("console.replace_mcp_token_what")], confirmLabel: t("console.replace")})) return;
  const {ok, error} = await mcpCall("rotate");
  toast(ok ? t("console.new_token_made") : (error || t("console.the_node_refused")), ok ? "ok" : "danger");
  if(ok){ $("mcp-config").textContent = ""; $("mcp-config").hidden = true; }
});
$("mcp-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const host = $("mcp-host").value.trim(), port = parseInt($("mcp-port").value, 10);
  if(!["127.0.0.1", "::1", "localhost"].includes(host) &&
     !await confirmHere({title: t("console.listen_on_q", {address: host}),
       lines: [t("console.listen_on_what")], confirmLabel: t("console.listen_there")})) return;
  const {ok, error} = await mcpCall("configure", {host, port});
  toast(ok ? t("console.mcp_moved") : (error || t("console.the_node_refused")), ok ? "ok" : "danger");
  await loadMcp();
});
// ---- raw content transfer --------------------------------------------------
$("publish-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const name = $("app-name").value.trim();
  const version = $("app-version").value.trim() || "1.0.0";
  const input = $("app-files");
  if(!name || !input.files.length){
    setMessage("app-status", t("console.a_name_and_files_are_required"), true); return;
  }
  setMessage("app-status", t("console.reading_files"));
  try{
    const files = await selectedFiles(input);
    const done = await CHANNEL.upload("app", {name, version}, files,
      (sent, all) => setMessage("app-status", all
        ? t("console.sending_share", {share: Math.round(sent * 100 / all)}) : t("console.publishing")));
    $("app-id-out").textContent = done.app_id || "";
    setMessage("app-status", t("console.content_published"));
  }catch(error){
    if(isStale(error)) return;
    setMessage("app-status",
               isRefused(error) ? error.message : t("console.publish_failed"), true);
  }
}));
$("fetch-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const app_id = $("fetch-id").value.trim();
  if(!app_id){ setMessage("app-status", t("console.enter_a_content_id"), true); return; }
  setMessage("app-status", t("console.fetching_content"));
  try{
    const {ok, status, data} = await apiJson("/api/app/fetch", "POST", {app_id});
    if(!ok){
      setMessage("app-status", status === 404 ? t("console.content_not_found")
        : (data.error || t("console.fetch_failed")), true);
      return;
    }
    $("app-files-out").innerHTML = Object.entries(data.files || {}).map(([path, b64]) =>
      '<a class="chip" download="' + esc(path) + '" href="data:application/octet-stream;base64,' +
      esc(b64) + '">' + esc(path) + "</a>").join("");
    setMessage("app-status", t("console.fetched", {name: data.name, version: data.version}));
  }catch(error){
    if(!isStale(error)) setMessage("app-status", t("console.fetch_failed"), true);
  }
}));
SCREENS["advanced/developer"] = {enter: loadApi, live: loadMcp};
"""

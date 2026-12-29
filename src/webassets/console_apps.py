"""
Apps: what is installed on this machine and what each may do, then finding
another. Finding one is a question asked of the mesh — there is no catalogue to
list.
"""

HTML = """      <div class="page-head">
        <div class="grow"><h1 data-i18n="console.apps">Apps</h1>
          <p class="lede" data-i18n="console.apps_lede">What runs on this machine, and what each app may do.</p></div>
        <a class="btn" href="#apps/find" data-i18n="console.find_an_app">Find an app</a>
      </div>
      <div data-part="installed" class="stack">
        <div id="builtin-apps" class="cards"></div>
        <article class="card" id="attached-card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.connected_apps">Connected apps</h2>
            <div class="sub" data-i18n="console.connected_apps_what">Apps from outside this program that asked for permissions</div></div></div>
          <div class="card-body tight"><div id="attached-apps"></div></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2><span data-i18n="console.downloaded_apps">Downloaded apps</span> <span id="installed-count" class="badge"></span></h2>
            <div class="sub" data-i18n="console.downloaded_apps_what">Found on the network and installed on this machine</div></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_installed_apps">Search installed apps</span>
              <input id="installed-search" type="search" placeholder="Search installed…" data-i18n-attr="placeholder:console.search_installed"></label></div>
          <div class="card-body tight"><div class="table-wrap"><table>
            <thead><tr><th data-i18n="console.app">App</th><th data-i18n="console.version">Version</th><th class="only-expert" data-i18n="console.id">Id</th><th class="tight"></th></tr></thead>
            <tbody id="installed-list"></tbody></table></div>
            <div id="installed-pager" class="pager"></div></div>
        </article>
      </div>
      <article class="card" data-part="find">
        <div class="card-head"><div class="grow"><h2 data-i18n="console.find_an_app">Find an app</h2>
          <div class="sub" data-i18n="console.find_an_app_what">Type a name: the machines of the network answer. Check who signed an app before installing it.</div></div></div>
        <div class="card-body stack">
          <div class="toolbar">
            <label class="field grow"><span data-i18n="console.app_name">App name</span>
              <input id="app-search" type="search" autocomplete="off" spellcheck="false"></label>
            <button id="app-wide" data-i18n="console.ask_the_network" title="Search the whole network, not just what this machine already has" data-i18n-attr="title:console.ask_the_network_not_just_what_this">Search the network</button></div>
          <div id="app-results"></div>
        </div>
      </article>
"""

JS = r"""
// ---- apps ------------------------------------------------------------------
// An address a node gives for one of its apps is a path on this site and
// nothing else. It is the node on screen that answers, and it is not
// necessarily ours: "//elsewhere" or a script would leave from a link that
// says Chat.
const appPath = (path) =>
  /^\/[a-z0-9][a-z0-9_\/-]*$/i.test(String(path || "")) ? String(path) : "";
function paintAppLinks(state){
  const links = (state.apps || []).filter((app) =>
    app.running !== false && app.installed && appPath(app.path))
    .map((app) => '<a href="' + esc(appPath(app.path)) + '">' + esc(wordsOr("app_name." + app.id, app.name)) + "</a>").join("");
  setHTML("app-links", links);
  setHTML("more-apps", links ? '<div class="sep"></div>' + links : "");
}
function paintApps(state){
  const apps = state.apps || [];
  // `setHTML`, not `innerHTML`: this runs on the cadence, and a tile rewritten
  // when nothing about the app changed takes its own buttons with it — the one
  // being pressed included.
  setHTML("builtin-apps", apps.length ? apps.map(appTile).join("")
    : emptyHTML(t("console.no_built_in_app"), t("console.this_build_has_none")));
}
const APP_ACTIONS = {
  install: {label:"console.install", done:"console.app_installed", failed:"console.app_not_installed"},
  enable: {label:"console.turn_on", done:"console.app_turned_on", failed:"console.app_not_turned_on"},
  disable: {label:"console.turn_off", done:"console.app_turned_off", failed:"console.app_not_turned_off"},
  uninstall: {label:"console.uninstall", done:"console.app_uninstalled", failed:"console.app_not_uninstalled"},
  update: {label:"console.update", done:"console.app_updated", failed:"console.app_not_updated"},
};
function appTile(app){
  const known = typeof app.enabled === "boolean", path = appPath(app.path);
  const state = !app.installed ? ["console.not_installed", ""]
    : app.running ? ["console.running", "ok"]
    : [app.enabled ? "console.starting" : "console.stopped", "warn"];
  const act = (action, tone) => '<button class="' + tone + '" data-builtin-id="' + esc(app.id) +
    '" data-builtin-action="' + action + '">' + esc(t(APP_ACTIONS[action].label)) + "</button>";
  const buttons = [];
  if(app.running !== false && app.installed && path)
    buttons.push('<a class="btn primary" href="' + esc(path) + '">' + esc(t("console.open")) + "</a>");
  if(app.app_id && (app.permissions || []).length) buttons.push(
    '<button data-perm-open="' + esc(app.app_id) + '">' + esc(t("console.permissions")) + "</button>");
  if(known) buttons.push(!app.installed ? act("install", "primary")
    : app.enabled ? act("disable", "") : act("enable", "primary"));
  if(known && app.installed) buttons.push(act("uninstall", "danger"));
  return '<article class="app-tile"><div class="top">' +
    '<span class="app-ic" aria-hidden="true">' + esc(String(app.name || "A").slice(0, 2).toUpperCase()) +
    "</span><h3>" + esc(wordsOr("app_name." + app.id, app.name)) + "</h3>" + badge(t(state[0]), state[1]) + "</div>" +
    "<p>" + esc(wordsOr("app_text." + app.id, app.description)) + "</p>" +
    permSummaryHTML(app) +
    '<div class="btn-row">' + buttons.join("") + "</div></article>";
}
// What an app asked to be allowed, in one line on its tile. The switches are in
// a dialog of their own: an app that asks for nothing beyond its own section
// shows no panel of switches it never needed — only what it asked is drawn.
function permSummaryHTML(app){
  const rows = Array.isArray(app.permissions) ? app.permissions : [];
  if(!app.installed || !rows.length) return "";
  const held = rows.filter((row) => row.granted).length;
  const waiting = rows.filter((row) => !row.granted && row.level !== "normal").length;
  return '<p class="perm-sum">' +
    esc(t("console.allowed_of_asked", {count: held, total: rows.length})) +
    (waiting ? " " + badge(t("console.not_allowed_count", {count: waiting})) : "") + "</p>";
}

// ---- permissions -----------------------------------------------------------
// Rendered from what the node says each app asked for (`apps.permissions`),
// never from a list held here: a permission this page has never heard of still
// appears, with the node's own words for it.
const PERM = {apps: [], open: ""};
const LEVEL_WORDS = {normal: ["console.level_ordinary", ""],
                     sensitive: ["console.level_sensitive", "warn"],
                     dangerous: ["console.level_dangerous", "danger"]};

async function loadPermissions(){
  if(!CHANNEL.has("apps.permissions")){ PERM.apps = []; paintAttached(); return; }
  try{
    const data = await CHANNEL.call("apps.permissions");
    PERM.apps = data.apps || [];
  }catch(error){
    if(isStale(error)) return;
    PERM.apps = [];
  }
  paintAttached();
  if(PERM.open) paintPermDialog();
}
function paintAttached(){
  const others = PERM.apps.filter((app) => app.source !== "builtin");
  $("attached-card").hidden = !others.length;
  setHTML("attached-apps", others.length ? '<div class="table-wrap"><table><thead><tr>' +
    ["console.app", "console.id", "node.state", "console.permissions"].map((key) =>
      "<th>" + esc(t(key)) + "</th>").join("") + '<th class="tight"></th></tr></thead><tbody>' +
    others.map((app) => {
      const live = app.attached || {};
      const state = live.clients
        ? (live.identified ? badge(t("console.connected_as_itself"), "ok")
                           : badge(t("console.shared_token_only"), "warn"))
        : badge(t(app.source === "installed" ? "console.is_installed" : "console.not_connected"));
      const asked = app.permissions || [];
      return "<tr><td><strong>" + esc(app.title || app.name || t("console.unnamed")) + "</strong>" +
        (app.version ? ' <span class="muted tiny">' + esc(app.version) + "</span>" : "") +
        (live.hooks && live.hooks.length ? '<div class="tiny">' +
          badge(t("console.changes_operations", {count: live.hooks.length}), "danger") + "</div>" : "") +
        "</td><td><code class=\"inline\">" + esc(app.app_id) + "</code></td><td>" + state +
        "</td><td>" + esc(t("console.allowed_of_asked",
          {count: asked.filter((row) => row.granted).length, total: asked.length})) + "</td>" +
        '<td><button class="sm" data-perm-open="' + esc(app.app_id) + '">' +
        esc(t("console.permissions")) + "</button></td></tr>";
    }).join("") + "</tbody></table></div>" : "");
}
function permView(appId){
  const fromPerm = PERM.apps.find((app) => app.app_id === appId);
  if(fromPerm) return fromPerm;
  const builtin = ((STATE && STATE.apps) || []).find((app) => app.app_id === appId);
  return builtin ? {app_id: appId, title: builtin.name, name: builtin.id, source: "builtin",
                    permissions: builtin.permissions || []} : null;
}
function openPermissions(appId){
  PERM.open = appId;
  setMessage("perm-msg", "");
  paintPermDialog();
  const dialog = $("perm-dialog");
  if(!dialog.open) dialog.showModal();
  loadPermissions();
}
function paintPermDialog(){
  const view = permView(PERM.open);
  if(!view){ $("perm-dialog").close(); return; }
  $("perm-title").textContent = t("console.permissions_2", {name: appTitle(view) || t("console.app")});
  $("perm-intro").textContent = (appAbout(view) ? appAbout(view) + " " : "") + t("console.perm_intro");
  const rows = view.permissions || [];
  setHTML("perm-body", rows.length ? rows.map((row) => {
    const words = LEVEL_WORDS[row.level];
    return '<label class="perm-row' + (row.parent ? " child" : "") + '">' +
      '<input type="checkbox" role="switch" data-perm="' + esc(row.name) + '"' +
      (row.granted ? " checked" : "") + ">" +
      '<span class="what"><span class="name">' + esc(permTitle(row)) + " " +
      badge(words ? t(words[0]) : row.level, words ? words[1] : "") +
      ' <code class="inline only-expert">' + esc(row.name) + "</code></span>" +
      (row.why ? '<span class="why">' + esc(t("console.why_it_asks", {why: permWhy(view, row)})) + "</span>" : "") +
      '<span class="desc">' + esc(permText(row)) + "</span></span></label>";
  }).join("") : emptyHTML(t("console.nothing_asked"), t("console.nothing_beyond_running")));
  const builtin = view.source === "builtin";
  $("perm-token").hidden = builtin || !CHANNEL.has("apps.token");
  $("perm-forget").hidden = builtin || !CHANNEL.has("apps.forget");
}
// The words of a permission are the catalogue's, whoever asks for it; those of
// an app are too when the app is one of ours. Anybody else's name, purpose and
// reasons are its own — an app that calls itself `chat` does not get to speak
// with the voice of the one that ships here.
const permTitle = (row, otherwise) => wordsOr("perm." + row.name, row.title || otherwise);
const permText = (row) => wordsOr("perm_text." + row.name, row.description);
const ours = (view) => view.source === "builtin";
const appTitle = (view) => ours(view) ? wordsOr("app_name." + view.name, view.title || view.name)
  : view.title || view.name || "";
const appAbout = (view) => ours(view) ? wordsOr("app_text." + view.name, view.description)
  : view.description || "";
const permWhy = (view, row) => ours(view)
  ? wordsOr("app_why." + view.name + "." + row.name, wordsOr("app_why." + row.name, row.why)) : row.why;
// The token is what the app proves itself with: on screen because it was asked
// for, copied where the browser allows it, and gone with the dialog.
function showPermToken(token){
  $("perm-secret").hidden = !token;
  $("perm-secret-text").textContent = token || "";
}
$("perm-body").addEventListener("change", async (event) => {
  const box = event.target.closest("[data-perm]");
  if(!box) return;
  const app = PERM.open, permission = box.dataset.perm, granted = box.checked;
  const view = permView(app) || {};
  const row = (view.permissions || []).find((entry) => entry.name === permission) || {};
  if(granted && row.level === "dangerous"){
    const agreed = await confirmHere({
      title: t("console.give_permission_to", {app: appTitle(view), permission: permTitle(row, permission)}),
      lines: [permText(row), t("console.give_dangerous_what")],
      confirmLabel: t("console.allow_it")});
    if(!agreed){ box.checked = false; return; }
  }
  box.disabled = true;
  try{
    const {ok, error, data} = await CHANNEL.ask("apps.permit", {app, permission, granted});
    if(ok){
      const index = PERM.apps.findIndex((entry) => entry.app_id === app);
      if(index >= 0 && data.app) PERM.apps[index] = Object.assign({}, PERM.apps[index], data.app);
      toast(t(granted ? "console.now_allowed" : "console.no_longer_allowed",
              {permission: permTitle(row, permission)}));
      tick();
    }else{
      box.checked = !granted;
      setMessage("perm-msg", error || t("console.the_node_refused"), true);
    }
  }catch(error){
    if(isStale(error)) return;
    box.checked = !granted; setMessage("perm-msg", t("console.the_node_did_not_answer"), true);
  }finally{ box.disabled = false; if(PERM.open) paintPermDialog(); paintAttached(); }
});
$("perm-token").addEventListener("click", async (event) => withBusy(event.target, async () => {
  const app = PERM.open;
  const data = await runQuietly("apps.token", {app}, "perm-msg", t("console.the_node_refused"));
  if(!data || PERM.open !== app) return;
  setMessage("perm-msg", t("console.this_app_connects_to_with_the_token", {host: data.host, port: data.port}));
  showPermToken(data.token);
}));
$("perm-secret-copy").addEventListener("click", () => copyText($("perm-secret-text").textContent));
$("perm-forget").addEventListener("click", async () => {
  const app = PERM.open, view = permView(app) || {};
  if(!await confirmHere({title: t("console.forget_app_q", {app: view.title || view.name || app}),
    lines: [t("console.forget_app_what")], confirmLabel: t("console.forget")})) return;
  if(!await runQuietly("apps.forget", {app}, "perm-msg", t("console.the_node_refused"))) return;
  $("perm-dialog").close();
  loadPermissions();
});
$("perm-close").addEventListener("click", () => $("perm-dialog").close());
$("perm-done").addEventListener("click", () => $("perm-dialog").close());
$("perm-dialog").addEventListener("close", () => { PERM.open = ""; showPermToken(""); });
document.body.addEventListener("click", (event) => {
  const button = event.target.closest("[data-perm-open]");
  if(button) openPermissions(button.dataset.permOpen);
});
$("builtin-apps").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-builtin-action]");
  if(!button) return;
  const action = button.dataset.builtinAction, id = button.dataset.builtinId;
  const words = APP_ACTIONS[action];
  const known = ((STATE && STATE.apps) || []).find((app) => app.id === id);
  const app = (known && known.name) || id;
  if(action === "uninstall" && !await confirmHere({
      title: t("console.uninstall_q", {app}), lines: [t("console.uninstall_what")],
      confirmLabel: t("console.uninstall")})) return;
  await withBusy(button, async () => {
    try{
      const {ok, error, data} = await CHANNEL.ask("apps.set", {app:id, action});
      if(ok){
        toast(t(words.done, {app}));
        // The answer carries the list: asking a second question could come
        // back disagreeing with the first.
        if(data.apps && STATE) STATE.apps = data.apps;
      }else toast(t(words.failed, {app}), "danger", error || "");
    }catch(error){ if(!isStale(error)) toast(t(words.failed, {app}), "danger"); }
    finally{ if(STATE){ paintApps(STATE); paintAppLinks(STATE); } }
  });
});
async function refreshApps(){
  // Only the installed set is a list here. Finding one is a question asked of
  // the directory, and a question has no page to repaint.
  await Promise.all([loadPermissions(), paintInstalled()]);
}
async function paintInstalled(){
  const body = $("installed-list");
  if(!body.childElementCount) body.innerHTML = spanRow(4, skeletonHTML(3));
  try{
    const items = await fetchPage("installed");
    $("installed-count").textContent = PAGES.installed.total;
    setHTML(body, items.length ? items.map((app) =>
      "<tr><td><b>" + esc(app.name) + "</b></td><td>" + esc(app.version) + "</td>" +
      '<td class="mono only-expert" title="' + esc(app.app_id) + '">' + esc(shortId(app.app_id)) + "</td>" +
      '<td class="tight"><button class="danger sm" data-app-id="' + esc(app.app_id) +
      '" data-app-name="' + esc(app.name) + '">' + esc(t("common.delete")) + "</button></td></tr>").join("")
      : spanRow(4, PAGES.installed.query
        ? emptyHTML(t("console.no_app_matches"), t("console.try_a_shorter_search"))
        : emptyHTML(t("console.no_downloaded_app"), t("console.find_one_below"))));
    paintPager(PAGES.installed, "installed-pager", paintInstalled);
  }catch(error){
    if(isStale(error)) return;
    setHTML(body, spanRow(4, errorHTML(t("console.app_list_unavailable"),
                                       t("console.the_node_did_not_answer"))));
  }
}
$("installed-search").addEventListener("input", debounce(() => {
  PAGES.installed.query = $("installed-search").value.trim();
  PAGES.installed.offset = 0; paintInstalled();
}));
mountPackageSearch({input:"app-search", results:"app-results", wide:"app-wide"});
$("installed-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-app-id]");
  if(!button) return;
  const app = button.dataset.appName || shortId(button.dataset.appId);
  if(!await confirmHere({title: t("console.delete_app_q", {app}),
    lines: [t("console.nothing_on_the_mesh_changes_it_can")], confirmLabel: t("common.delete")})) return;
  await withBusy(button, async () => {
    try{
      const {ok, error} = await CHANNEL.ask("store.uninstall", {app: button.dataset.appId});
      if(ok) toast(t("console.app_uninstalled", {app}));
      else toast(t("console.app_not_uninstalled", {app}), "danger", error || "");
    }catch(error){ if(!isStale(error)) toast(t("console.app_not_uninstalled", {app}), "danger"); }
    finally{ await refreshApps(); }
  });
});
SCREENS["apps"] = {
  paint: paintApps, enter: refreshApps, live: refreshApps,
  // A token belongs to the machine that gave it.
  forget(){ PERM.apps = []; PERM.open = ""; showPermToken(""); paintAttached(); setHTML("app-results", ""); },
};
"""

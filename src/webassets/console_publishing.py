"""
Advanced, Keys and publishing: whose signature may replace this node's program,
whose apps it takes and follows, and publishing an app of its own.
"""

HTML = """        <article class="card" id="program-keys" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.program_keys">Who may sign NMesh</h2>
            <div class="sub" data-i18n="console.program_keys_what">The keys whose signature this machine accepts on a new version of NMesh</div></div></div>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.program_keys_weight">Whoever holds one of these keys can offer a version that replaces the program of this machine, and you decide. Two of them together can do it without asking, if automatic updates are on.</p>
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.fingerprint">Fingerprint</th><th data-i18n="console.where_it_came_from">Where it came from</th><th></th></tr></thead>
                <tbody id="program-key-rows"></tbody></table>
            </div>
            <p id="program-key-empty" class="empty" hidden data-i18n="console.program_keys_none">No key is accepted, so nothing can be checked: a new version is only installed if you ask for it.</p>
            <p id="program-key-root" class="muted small" hidden><span data-i18n="console.program_keys_root">On this machine only the administrator changes these keys. Run there:</span> <code class="inline" translate="no">sudo nmeshctl keys add</code></p>
            <div id="program-key-add" class="stack" hidden>
              <div class="form-grid">
                <label class="field"><span data-i18n="fleet.name">Name</span>
                  <input id="program-key-name" maxlength="64" autocomplete="off" spellcheck="false"></label>
                <label class="field"><span data-i18n="console.public_key">Public key</span>
                  <input id="program-key-text" class="mono" autocomplete="off" spellcheck="false">
                  <span class="hint" data-i18n="console.program_key_hint">Paste the key, or the whole line its owner gave you. Get it from them directly.</span></label>
              </div>
              <div class="btn-row"><button id="program-key-go" data-i18n="console.program_key_accept">Accept this key</button></div>
            </div>
            <p id="program-key-status" class="msg" role="status"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_you_are_watching">What you follow</h2>
            <div class="sub" data-i18n="console.packages_this_node_checks_on_and">The apps this machine checks on, and what it may install alone</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="console.app">App</th><th data-i18n="console.signed_by">Signed by</th>
                <th data-i18n="console.automatic">Automatic</th><th></th></tr></thead>
                <tbody id="watch-rows"></tbody></table>
            </div>
            <p id="watch-empty" class="empty" hidden data-i18n="console.nothing_watched">Nothing is followed. Open an app and turn on “Follow new versions”.</p>
            <p class="small"><a href="#apps/find" data-i18n="console.find_an_app">Find an app</a> · <a href="#advanced/config" data-i18n="console.how_often_it_looks">How often this machine looks</a></p>
            <p id="watch-status" class="msg" role="status"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.signing_keys_you_accept">Signing keys you accept</h2>
            <div class="sub" data-i18n="console.app_keys_what">The people whose apps this machine may install on its own</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.counts_for_agreement">Counts when several must sign</th><th></th></tr></thead>
                <tbody id="publisher-rows"></tbody></table>
            </div>
            <p id="publisher-empty" class="empty" hidden data-i18n="console.no_key_pinned_this_node_installs">No key accepted — this machine installs no app on its own. Find an app and trust the key that signed it.</p>
            <p class="muted small" data-i18n="console.accepted_for_what">A key accepted here counts for the apps it signs. It can never replace this program.</p>
            <p id="publisher-status" class="msg" role="status"></p>
          </div>
        </article>

        <details class="card" data-part="release"><summary data-i18n="console.publish_an_app">Publish an app</summary>
          <div class="card-body">
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span><input id="store-name"></label>
              <label class="field"><span data-i18n="console.version">Version</span><input id="store-version" value="1.0.0"></label>
            </div>
            <label class="field"><span data-i18n="console.what_it_is">What it is</span>
              <textarea id="store-notes" rows="3" placeholder="a few lines — this is all anybody sees before they fetch it" data-i18n-attr="placeholder:console.a_few_lines_this_is_all_anybody_sees"></textarea></label>
            <label class="field"><span data-i18n="term.files">Files</span><input id="store-files" type="file" multiple></label>
            <div class="btn-row"><button id="store-publish-btn" class="primary" data-i18n="console.publish">Publish</button></div>
            <p id="store-status" class="msg"></p>
          </div>
        </details>
"""

JS = r"""
// ---- the apps followed, and whose keys are accepted --------------------------
const faint = (key) => '<span class="muted small">' + esc(t(key)) + "</span>";
function watchRowHTML(row){
  const pkg = row.package || {};
  return '<tr><td><strong>' + esc(row.name) + "</strong>" +
    (pkg.version ? '<div class="tiny muted">' + esc(pkg.version) + "</div>" : "") +
    // Three states, not two: no record held here yet, a record from a node that
    // only serves the bytes, or the key a publication proved. "Nobody yet"
    // covered all three and was false for the middle one — somebody signed that
    // release, the copy we hold simply does not say who.
    '</td><td>' + (pkg.signer_id
      ? "<code>" + esc(shortId(pkg.signer_id)) + "</code>"
      : faint(pkg.id ? "console.signer_not_stated" : "console.nothing_held_yet")) + "</td>" +
    "<td>" + (row.auto ? badge(t("console.yes"), "ok") : faint("console.no")) + "</td>" +
    // Open takes the **record** id, Stop the **subscription** id, and both are
    // forty hex characters with nothing about them saying which. Opening
    // `row.id` asked /package for a subscription and got "package not found"
    // about a package this node holds. With no record held there is nothing to
    // open yet, so the button is not drawn.
    '<td class="tight">' + (pkg.id
      ? '<button class="sm" data-watch-open="' + esc(pkg.id) + '">' + esc(t("console.open")) + "</button> "
      : "") +
    '<button class="sm danger" data-watch-drop="' + esc(row.id) + '" data-name="' + esc(row.name) +
    '">' + esc(t("console.stop_watching")) + "</button></td></tr>";
}
const keyName = (entry) => entry.name || shortId(entry.id);
function publisherRowHTML(entry){
  return '<tr><td>' + (entry.name ? esc(entry.name) : faint("console.unnamed")) +
    "</td><td><code>" + esc(shortId(entry.id)) + "</code></td>" +
    '<td><input type="checkbox" role="switch" data-endorse="' + esc(entry.id) + '" aria-label="' +
    esc(t("console.counts_for_agreement")) + '"' + (entry.endorsed ? " checked" : "") +
    (CHANNEL.has("packages.endorse") ? "" : " disabled") + ">" +
    '</td><td><button class="sm danger" data-unpin="' + esc(entry.id) + '" data-name="' +
    esc(keyName(entry)) + '">' + esc(t("console.unpin")) + "</button></td></tr>";
}
// ---- who may replace this node's program -------------------------------------
// The keys that come with it, and those added here (`updates.keys`). A machine
// from before `updates` has no such list, and shows no such card.
function programKeyHTML(row){
  const name = row.name || shortId(row.key_id);
  return "<tr><td>" + esc(name) + '</td><td><code class="key-text">' + esc(row.key_id) +
    "</code></td><td>" + faint(row.from === "release" ? "console.program_key_shipped"
                                                      : "console.program_key_added") +
    '</td><td class="tight">' + (row.from === "release" || PROGRAM_KEYS.byRoot ? ""
      : '<button class="sm danger" data-program-key="' + esc(row.key_id) + '" data-name="' +
        esc(name) + '">' + esc(t("console.unpin")) + "</button>") + "</td></tr>";
}
const PROGRAM_KEYS = {byRoot: false};
async function refreshProgramKeys(){
  const at = CONTEXT.epoch;
  await CHANNEL.operations();
  if(at !== CONTEXT.epoch) return;
  $("program-keys").hidden = !CHANNEL.has("updates.keys");
  if($("program-keys").hidden) return;
  try{
    const [held, status] = await Promise.all([CHANNEL.call("updates.keys"),
                                              CHANNEL.call("updates.status")]);
    const keys = held.keys || [];
    PROGRAM_KEYS.byRoot = status.owner === "system";
    setHTML("program-key-rows", keys.map(programKeyHTML).join(""));
    $("program-key-empty").hidden = keys.length > 0;
    $("program-key-root").hidden = !PROGRAM_KEYS.byRoot;
    $("program-key-add").hidden = PROGRAM_KEYS.byRoot;
  }catch(error){
    if(!isStale(error)) setMessage("program-key-status", isRefused(error) ? error.message
      : t("console.the_node_did_not_answer"), true);
  }
}
$("program-key-go").addEventListener("click", (event) => withBusy(event.target, async () => {
  let key = $("program-key-text").value.trim(), name = $("program-key-name").value.trim();
  // The line `keygen` printed carries both.
  if(key.startsWith("{")) try{
    const line = JSON.parse(key.replace(/,$/, ""));
    key = String(line.key || ""); name = name || String(line.name || "");
  }catch(_){}
  if(!key || !name){ setMessage("program-key-status", t("console.program_key_needs"), true); return; }
  if(!await confirmHere({title: t("console.program_key_accept_q", {name}),
      lines: [t("console.program_key_accept_what")],
      confirmLabel: t("console.program_key_accept")})) return;
  const done = await runQuietly("updates.trust", {key, name, confirm:true},
                                "program-key-status", t("console.could_not_accept"));
  if(!done) return;
  setMessage("program-key-status", t("console.program_key_accepted", {key: done.key_id}));
  $("program-key-text").value = ""; $("program-key-name").value = "";
  await refreshProgramKeys();
}));
$("program-key-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-program-key]");
  if(!button) return;
  if(!await confirmHere({title: t("console.program_key_remove_q", {name: button.dataset.name}),
      lines: [t("console.program_key_remove_what")], confirmLabel: t("console.unpin")})) return;
  await withBusy(button, async () => {
    if(await runQuietly("updates.untrust", {key_id:button.dataset.programKey, confirm:true},
                        "program-key-status", t("console.could_not_unpin")))
      setMessage("program-key-status", t("console.unpinned"));
    await refreshProgramKeys();
  });
});

// A machine from before 0.5.0 answers both in one overview, and forgets a key
// under another name.
const oldPackages = () => !CHANNEL.has("packages.publishers");
let FOLLOWED_FAILED = false;
async function refreshFollowed(){
  const at = CONTEXT.epoch;
  await CHANNEL.operations();
  if(at !== CONTEXT.epoch) return;
  try{
    const [followed, accepted] = oldPackages()
      ? await CHANNEL.call("releases.overview").then((data) => [data, data])
      : await Promise.all([CHANNEL.call("packages.subscriptions"),
                           CHANNEL.call("packages.publishers")]);
    // The program of an older machine is a version, not an app.
    const watching = (followed.subscriptions || []).filter((row) => row.kind !== "core");
    const publishers = accepted.publishers || [];
    setHTML("watch-rows", watching.map(watchRowHTML).join(""));
    $("watch-empty").hidden = watching.length > 0;
    setHTML("publisher-rows", publishers.map(publisherRowHTML).join(""));
    $("publisher-empty").hidden = publishers.length > 0;
    // Only what this said itself: what an action just answered stays.
    if(FOLLOWED_FAILED){ FOLLOWED_FAILED = false; setMessage("watch-status", ""); }
  }catch(error){
    // Said: both tables would keep whatever they last held, for ever.
    if(isStale(error)) return;
    FOLLOWED_FAILED = true;
    setMessage("watch-status", isRefused(error) ? error.message
      : t("console.the_node_did_not_answer"), true);
  }
}

$("watch-rows").addEventListener("click", async (event) => {
  const open = event.target.closest("[data-watch-open]");
  if(open){ openLinked("/package#" + open.dataset.watchOpen, "nmesh-package"); return; }
  const drop = event.target.closest("[data-watch-drop]");
  if(!drop) return;
  if(!await confirmHere({title: t("console.stop_watching_q", {name: drop.dataset.name}),
      lines: [t("console.stop_watching_what")], confirmLabel: t("console.stop_watching")})) return;
  await withBusy(drop, async () => {
    if(await runQuietly("packages.subscribe", {record:drop.dataset.watchDrop, on:false},
                        "watch-status", t("console.could_not_stop_watching")))
      setMessage("watch-status", "");
    await refreshFollowed();
  });
});
$("publisher-rows").addEventListener("click", async (event) => {
  const unpin = event.target.closest("[data-unpin]");
  if(!unpin) return;
  if(!await confirmHere({title: t("console.unpin_q", {name: unpin.dataset.name}),
      lines: [t("console.unpin_what")], confirmLabel: t("console.unpin")})) return;
  await withBusy(unpin, async () => {
    if(await runQuietly(oldPackages() ? "releases.untrust" : "packages.untrust",
                        {publisher:unpin.dataset.unpin},
                        "publisher-status", t("console.could_not_unpin")))
      setMessage("publisher-status", t("console.unpinned"));
    await refreshFollowed();
  });
});
$("publisher-rows").addEventListener("change", (event) => {
  const box = event.target.closest("[data-endorse]");
  if(box) askSwitch(box, "packages.endorse", {publisher:box.dataset.endorse, endorsed:box.checked},
                    t("console.setting_updated"));
});
$("store-publish-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const name = $("store-name").value.trim();
  const version = $("store-version").value.trim() || "1.0.0";
  const input = $("store-files");
  if(!name || !input.files.length){
    setMessage("store-status", t("console.a_name_and_at_least_one_file_are"), true); return;
  }
  setMessage("store-status", t("console.reading_files"));
  try{
    const files = await selectedFiles(input);
    await CHANNEL.upload("release", {name, version, notes:$("store-notes").value},
                         files, (sent, all) => setMessage("store-status", all
      ? t("console.sending_share", {share: Math.round(sent * 100 / all)}) : t("console.signing")));
    setMessage("store-status", t("console.published_and_filed_under_its_name"));
    input.value = "";
    toast(t("console.published", {name, version}));
  }catch(error){
    if(isStale(error)) return;
    setMessage("store-status",
               isRefused(error) ? error.message : t("console.publish_failed"), true);
  }
}));
async function refreshPublishing(){ await Promise.all([refreshProgramKeys(), refreshFollowed()]); }
SCREENS["advanced/publishing"] = {
  enter: refreshPublishing, live: refreshPublishing,
  forget(){
    ["watch-rows", "publisher-rows", "program-key-rows"].forEach((id) => setHTML(id, ""));
    $("program-keys").hidden = true;
  },
};
"""

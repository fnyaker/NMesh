"""
Advanced, Publishing: whose signature may replace this node's program, packages
that come from the mesh, and signing things of its own.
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
          <div class="card-head"><div class="grow"><h2 data-i18n="console.updates_from_the_mesh">Packages from the network</h2>
            <div class="sub" data-i18n="console.updates_from_the_mesh_what">Another machine can hand out an app, without any website. Ask for it by name and check who signed it.</div></div>
            <button id="pkg-wide" data-i18n="console.ask_the_network" title="Search the whole network, not just what this machine already has" data-i18n-attr="title:console.ask_the_network_not_just_what_this">Search the network</button></div>
          <div class="card-body stack">
            <p id="update-standing" class="msg"></p>
            <label class="field"><span data-i18n="console.package_name">Package name</span>
              <input id="pkg-search" type="search" autocomplete="off" spellcheck="false"
                     placeholder="nmesh" translate="no"></label>
            <div id="pkg-results"></div>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_you_are_watching">What you follow</h2>
            <div class="sub" data-i18n="console.packages_this_node_checks_on_and">Packages this machine checks on, and what it may install alone</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="pkg.package">Package</th><th data-i18n="console.signed_by">Signed by</th>
                <th data-i18n="console.automatic">Automatic</th><th></th></tr></thead>
                <tbody id="watch-rows"></tbody></table>
            </div>
            <p id="watch-empty" class="empty" hidden data-i18n="console.nothing_watched">Nothing is followed. Open a package and turn on “Follow new versions”.</p>
            <p id="watch-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.when_this_node_looks">When this machine looks for updates</h2>
            <div class="sub" data-i18n="console.how_often_it_goes_checking_and">How often it goes checking, and whether it bothers when idle</div></div></div>
          <div class="card-body">
            <dl class="kv"><dt data-i18n="console.sweep">Checks</dt><dd id="update-cadence">—</dd>
              <dt data-i18n="console.while_nobody_is_here">While nobody is here</dt><dd id="update-idle">—</dd>
              <dt data-i18n="console.says_which_version_it_runs">Says which version it runs</dt><dd id="update-recommend">—</dd></dl>
            <p class="muted small" data-i18n="console.when_this_node_looks_what">An announced version is always noticed. This is about going to look for one unprompted, which costs energy.</p>
            <p><a href="#advanced/config" data-i18n="console.change_in_the_configuration">Change this in the configuration</a></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.signing_keys_you_accept">Signing keys you accept</h2>
            <div class="sub" data-i18n="console.each_key_and_what_its_signature_is">Each key, and what its signature is accepted for</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.accepted_for">Accepted for</th><th></th></tr></thead>
                <tbody id="publisher-rows"></tbody></table>
            </div>
            <p id="publisher-empty" class="empty" hidden data-i18n="console.no_key_pinned_this_node_installs">No key accepted — this machine installs nothing from the network on its own. Find a package above and trust the key that signed it.</p>
            <p class="muted small" data-i18n="console.accepted_for_what">A key taken from an app is accepted for that app only. It can never replace this program.</p>
            <p id="publisher-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.publisher_keys_held_here">Publisher keys held here</h2>
            <div class="sub" data-i18n="console.keys_this_node_can_sign_a_release">Keys this machine can sign a release with</div></div></div>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.publisher_key_what">A publisher key signs what this machine publishes. It is kept under a passphrase and unlocked only while signing.</p>
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.where_it_came_from">Where it came from</th>
                <th></th></tr></thead>
                <tbody id="key-rows"></tbody></table>
            </div>
            <p id="key-empty" class="empty" hidden data-i18n="console.no_publisher_key_here_this_node">No publisher key here — this machine signs releases with its own identity.</p>
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span>
                <input id="key-label" autocomplete="off" placeholder="what this key is for" data-i18n-attr="placeholder:console.what_this_key_is_for"></label>
              <label class="field"><span data-i18n="console.passphrase">Passphrase</span>
                <input id="key-pass" type="password" autocomplete="new-password">
                <span class="hint" data-i18n="console.it_never_leaves_this_machine_lose_it">NMesh cannot recover it: lose it and the key is gone. That is also what makes a copied file useless.</span></label>
            </div>
            <div class="btn-row"><button id="key-create" class="primary" data-i18n="console.make_a_key">Make a key</button></div>
            <details><summary class="small" data-i18n="console.already_have_a_key_file">Already have a key file?</summary>
              <div class="stack">
                <p class="muted small" data-i18n="console.a_key_made_before_this_node_had">Import a key file made elsewhere, or by an older version, to sign with it. Fill in its path and the passphrase above.</p>
                <label class="field"><span data-i18n="console.path_on_this_machine">Path on this machine</span>
                  <input id="key-path" class="mono" autocomplete="off" spellcheck="false"
                         placeholder="/path/to/publisher.key" translate="no"></label>
                <div class="btn-row"><button id="key-import" data-i18n="console.take_it_in">Take it in</button></div>
              </div>
            </details>
            <p id="key-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.publish_this_node_s_code">Publish this machine's program</h2>
            <div class="sub" data-i18n="console.sign_what_is_installed_here_and">Sign what is installed here and offer it to the network</div></div></div>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.publish_code_what">The program installed here is signed and announced. It is sent only when somebody who accepts the key asks for it.</p>
            <label class="field"><span data-i18n="console.release_notes">Release notes</span>
              <textarea id="publish-notes" rows="3" placeholder="what changed" data-i18n-attr="placeholder:console.what_changed"></textarea></label>
            <div class="form-grid">
              <label class="field"><span data-i18n="console.sign_with">Sign with</span>
                <select id="publish-signer"></select>
                <span class="hint" data-i18n="console.a_publisher_key_is_the_safer_choice">A publisher key is the safer choice: it is unlocked for this one signature. The machine's identity key is already unlocked and always will be.</span></label>
              <label class="field" id="publish-pass-field" hidden><span data-i18n="console.its_passphrase">Its passphrase</span>
                <input id="publish-pass" type="password" autocomplete="off"></label>
            </div>
            <dl class="kv"><dt data-i18n="console.this_node_s_identity_key">This machine's identity key</dt>
              <dd><code id="publish-key" class="inline key-text"></code></dd></dl>
            <div class="btn-row"><button id="publish-go" data-i18n="console.publish">Publish</button></div>
            <p id="publish-status" class="msg"></p>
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
// ---- packages from the mesh ------------------------------------------------
// Nothing is listed here. The search field asks the directory a name; what
// comes back is drawn by PACKAGES (webassets/packages.py), which is also what
// the node view and /package mount — one description of a package, not three
// that drift.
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
const keyName = (entry) => entry.name || entry.label || shortId(entry.id);
function publisherRowHTML(entry){
  return '<tr><td>' + (entry.name ? esc(entry.name) : faint("console.unnamed")) +
    "</td><td><code>" + esc(shortId(entry.id)) + "</code></td>" +
    // What this key is accepted for, which the record it was pinned from
    // decided. A row with no such answer would be a list of keys whose
    // strongest permission is the one nothing on screen mentions.
    "<td>" + (entry.code
      ? badge(t("console.this_node_s_code"), "warn")
      : faint("console.apps_signed_by_it")) +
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

// ---- publisher keys --------------------------------------------------------
let KEYS = {keys:[]};

function keyRowHTML(row){
  return "<tr><td>" + (row.label ? esc(row.label) : faint("console.unnamed")) +
    '</td><td><code>' + esc(shortId(row.id)) + "</code></td><td>" +
    (row.received_from
      ? esc(t("console.handed_over_by", {node: shortId(row.received_from)}))
      : faint("console.made_here")) +
    '</td><td class="tight"><button class="sm danger" data-key-forget="' +
    esc(row.id) + '" data-name="' + esc(keyName(row)) + '">' + esc(t("console.forget")) + "</button></td></tr>";
}

let KEYS_FAILED = false;
async function refreshKeys(){
  try{
    const data = await CHANNEL.call("keys.overview");
    KEYS = {keys:data.keys || []};
    setHTML("key-rows", KEYS.keys.map(keyRowHTML).join(""));
    $("key-empty").hidden = KEYS.keys.length > 0;
    paintKeyPicker();
    if(KEYS_FAILED){ KEYS_FAILED = false; setMessage("key-status", ""); }
  }catch(error){
    if(isStale(error)) return;
    KEYS_FAILED = true;
    setMessage("key-status", t("console.could_not_read_the_keys_held_here"), true);
  }
}

// Rebuilt only when the set of keys changed, so a refresh does not throw away
// what somebody had selected.
function paintKeyPicker(){
  const wanted = '<option value="">' + esc(t("console.this_node_s_identity")) + "</option>" +
    KEYS.keys.map((row) => '<option value="' + esc(row.id) + '">' + esc(keyName(row)) +
      "</option>").join("");
  const select = $("publish-signer");
  if(select.dataset.built !== wanted){
    const held = select.value;
    select.innerHTML = wanted;
    select.dataset.built = wanted;
    if([...select.options].some((option) => option.value === held)) select.value = held;
  }
  $("publish-pass-field").hidden = !select.value;
}

$("publish-signer").addEventListener("change", () => {
  $("publish-pass-field").hidden = !$("publish-signer").value;
});

$("key-create").addEventListener("click", (event) => withBusy(event.target, async () => {
  const passphrase = $("key-pass").value;
  if(!passphrase){ setMessage("key-status", t("console.choose_a_passphrase_first"), true); return; }
  if(!await confirmHere({danger: false, title: t("console.make_a_key_q"),
      lines: [t("console.make_a_key_what")], confirmLabel: t("console.make_a_key")})) return;
  const data = await runQuietly("keys.create", {passphrase, label:$("key-label").value},
                                "key-status", t("console.could_not_make_a_key"));
  if(!data) return;
  setMessage("key-status", t("console.key_made", {key: shortId((data.key || {}).id)}));
  $("key-pass").value = ""; $("key-label").value = "";
  await refreshKeys();
}));

$("key-import").addEventListener("click", (event) => withBusy(event.target, async () => {
  const path = $("key-path").value.trim(), passphrase = $("key-pass").value;
  if(!path){ setMessage("key-status", t("console.give_the_path_to_the_key_file"), true); return; }
  if(!passphrase){ setMessage("key-status", t("console.type_its_passphrase_in_the_field"), true); return; }
  const data = await runQuietly("keys.adopt", {path, passphrase, label:$("key-label").value},
                                "key-status", t("console.could_not_read_that_key"));
  if(!data) return;
  setMessage("key-status", t("console.key_taken_in", {key: shortId((data.key || {}).id)}));
  $("key-pass").value = ""; $("key-label").value = ""; $("key-path").value = "";
  await refreshKeys();
}));

$("key-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-key-forget]");
  if(!button) return;
  if(!await confirmHere({title: t("console.forget_key_q", {key: button.dataset.name}),
      lines: [t("console.forget_key_what")], confirmLabel: t("console.forget")})) return;
  await withBusy(button, async () => {
    if(await runQuietly("keys.forget", {key:button.dataset.keyForget, confirm:true},
                        "key-status", t("console.could_not_forget_it")))
      setMessage("key-status", t("console.key_forgotten"));
    await refreshKeys();
  });
});

async function refreshReleases(){
  try{
    const data = await CHANNEL.call("releases.overview");
    // Every field defaulted: one missing key used to throw inside this try,
    // and the catch below is silent — so a single absent field left both tables
    // painted with whatever they last held, for ever, with nothing said.
    const watching = data.subscriptions || [], publishers = data.publishers || [];
    setHTML("watch-rows", watching.map(watchRowHTML).join(""));
    $("watch-empty").hidden = watching.length > 0;
    setHTML("publisher-rows", publishers.map(publisherRowHTML).join(""));
    $("publisher-empty").hidden = publishers.length > 0;
    $("publish-key").textContent = data.publisher_key || "";
    // Read the sentence out loud against the value: "every 5 minutes" is a
    // cadence, "never" is the setting turned off, and they are not the same
    // number with a different label.
    $("update-cadence").textContent = data.check_minutes
      ? t("console.every_minutes", {count: data.check_minutes}) : t("console.never_looks");
    $("update-idle").textContent =
      t(data.when_active ? "console.does_not_look" : "console.looks_anyway");
    $("update-recommend").textContent = t(data.recommending ? "console.yes" : "console.no");
    // Standing, not feedback, and that is why it has its own line. These two
    // are conditions of the install and stay true until something changes
    // them; written into a status line they wiped out whatever the operator had
    // just been told, because every action on this page ends by calling this
    // function.
    // "Installed — restart to run it" only while it is still true: the node
    // running that very version has restarted onto it, and saying otherwise
    // left a sentence on the page about an install that was over.
    const log = data.log || [], last = log[log.length - 1];
    // Where `updates` replaces the program, Settings says all of this.
    const old = !CHANNEL.has("updates.status");
    const blocked = old && !data.updatable && !!data.reason;
    const pending = old && last && last.outcome === "installed"
      && last.version !== data.current;
    setMessage("update-standing",
      blocked ? t("console.cannot_update_itself", {why: saidIn(data, "reason")})
      : pending ? t("console.installed_restart_it", {version: last.version}) : "", blocked);
  }catch(error){
    // Silent used to mean "both tables keep whatever they last held, for
    // ever, with nothing said" — which is the same failure as the missing
    // field this function already defends against, arriving by another road.
    if(isStale(error)) return;
    setMessage("update-standing",
               t("console.could_not_read_what_this_node_can"), true);
  }
}
mountPackageSearch({input:"pkg-search", results:"pkg-results", wide:"pkg-wide"});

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
    await refreshReleases();
  });
});
$("publisher-rows").addEventListener("click", async (event) => {
  const unpin = event.target.closest("[data-unpin]");
  if(!unpin) return;
  if(!await confirmHere({title: t("console.unpin_q", {name: unpin.dataset.name}),
      lines: [t("console.unpin_what")], confirmLabel: t("console.unpin")})) return;
  await withBusy(unpin, async () => {
    if(await runQuietly("releases.untrust", {publisher:unpin.dataset.unpin},
                        "publisher-status", t("console.could_not_unpin")))
      setMessage("publisher-status", t("console.unpinned"));
    await refreshReleases();
  });
});
$("publish-go").addEventListener("click", (event) => withBusy(event.target, async () => {
  if(!await confirmHere({danger: false, title: t("console.publish_code_q"),
      lines: [t("console.publish_code_confirm")], confirmLabel: t("console.publish")})) return;
  // A tree is ~120 chunks onto the DHT: on a busy mesh this is not instant.
  // Whatever happens it must end in a message — a status left mid-sentence is
  // indistinguishable from a node that died.
  setMessage("publish-status", t("console.reading_hashing_and_signing_this_can"));
  const data = await runQuietly("releases.publish",
    {notes:$("publish-notes").value, key_id:$("publish-signer").value,
     passphrase:$("publish-pass").value},
    "publish-status", t("console.publishing_did_not_finish_the_node"));
  if(!data) return;
  setMessage("publish-status", t("console.published_code", {version: data.version,
    files: plural(data.files, "file"), size: fmtBytes(data.package_bytes)}));
  $("publish-pass").value = "";
  await refreshReleases();
}));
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
async function refreshPublishing(){ await Promise.all([refreshProgramKeys(), refreshReleases(), refreshKeys()]); }
SCREENS["advanced/publishing"] = {
  enter: refreshPublishing, live: refreshPublishing,
  forget(){
    KEYS = {keys:[]};
    ["key-rows", "watch-rows", "publisher-rows", "program-key-rows", "pkg-results"].forEach((id) => setHTML(id, ""));
    $("program-keys").hidden = true;
    $("publish-key").textContent = "";
    paintKeyPicker();
  },
};
"""

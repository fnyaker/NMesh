"""
Advanced, Publishing: updates that come from the mesh instead of the project's
site, whose signature this node accepts, and signing things of its own.
"""

HTML = """        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.updates_from_the_mesh">Updates from the network</h2>
            <div class="sub" data-i18n="console.updates_from_the_mesh_what">Another machine can hand out a new version, without any website. Ask for it by name and check who signed it.</div></div>
            <button id="pkg-wide" data-i18n="console.ask_the_network" title="Ask the network, not just what this node already holds" data-i18n-attr="title:console.ask_the_network_not_just_what_this">Ask the network</button></div>
          <div class="card-body stack">
            <p id="update-standing" class="msg"></p>
            <label class="field"><span data-i18n="console.package_name">Package name</span>
              <input id="pkg-search" type="search" autocomplete="off" spellcheck="false"
                     placeholder="nmesh" translate="no"></label>
            <div id="pkg-results"></div>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_you_are_watching">What you are watching</h2>
            <div class="sub" data-i18n="console.packages_this_node_checks_on_and">Packages this node checks on, and what it may install alone</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="pkg.package">Package</th><th data-i18n="console.signed_by">Signed by</th><th data-i18n="console.agreeing">Agreeing</th>
                <th data-i18n="console.automatic">Automatic</th><th></th></tr></thead>
                <tbody id="watch-rows"></tbody></table>
            </div>
            <p id="watch-empty" class="empty" hidden data-i18n="console.nothing_watched">Nothing is being watched. Open a package and turn on Watch for new versions.</p>
            <p class="muted small" data-i18n="console.agreeing_what">Agreeing counts the keys you chose that signed the very same code. An automatic install waits until as many agree as you asked for.</p>
            <p id="watch-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.when_this_node_looks">When this node looks</h2>
            <div class="sub" data-i18n="console.how_often_it_goes_checking_and">How often it goes checking, and whether it bothers when idle</div></div></div>
          <div class="card-body">
            <dl class="kv"><dt data-i18n="console.sweep">Sweep</dt><dd id="update-cadence">—</dd>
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
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.accepted_for">Accepted for</th>
                <th data-i18n="console.install_automatically">Install automatically</th>
                <th data-i18n="console.counts_towards_a_quorum">Counts towards a quorum</th><th></th></tr></thead>
                <tbody id="publisher-rows"></tbody></table>
            </div>
            <p id="publisher-empty" class="empty" hidden data-i18n="console.no_key_pinned_this_node_installs">No key pinned — this node installs nothing from the mesh on its own. Find a package above and pin the key that signed it.</p>
            <p class="muted small" data-i18n="console.accepted_for_what">A key taken from an app is accepted for that app only. It can never replace this program.</p>
            <p class="muted small" data-i18n="console.automatic_what">Install automatically lets whoever holds that key replace this program at any time. Choose it only for a key you trust fully.</p>
            <p class="muted small" data-i18n="console.quorum_what">Counts towards a quorum is weaker: the key only has a say when several of them signed the same release. The setting release_quorum says how many must agree; 0 turns this off.</p>
            <p id="publisher-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.publisher_keys_held_here">Publisher keys held here</h2>
            <div class="sub" data-i18n="console.keys_this_node_can_sign_a_release">Keys this node can sign a release with</div></div></div>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.publisher_key_what">A publisher key signs what this machine publishes. It is kept under a passphrase and unlocked only while signing.</p>
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.where_it_came_from">Where it came from</th>
                <th></th></tr></thead>
                <tbody id="key-rows"></tbody></table>
            </div>
            <p id="key-empty" class="empty" hidden data-i18n="console.no_publisher_key_here_this_node">No publisher key here — this node signs releases with its own identity.</p>
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span>
                <input id="key-label" autocomplete="off" placeholder="what this key is for" data-i18n-attr="placeholder:console.what_this_key_is_for"></label>
              <label class="field"><span data-i18n="console.passphrase">Passphrase</span>
                <input id="key-pass" type="password" autocomplete="new-password">
                <span class="hint" data-i18n="console.it_never_leaves_this_machine_lose_it">It never leaves this machine. Lose it and the key is gone — there is no recovery, which is what makes a copied file useless.</span></label>
            </div>
            <div class="btn-row"><button id="key-create" class="primary" data-i18n="console.make_a_key">Make a key</button></div>
            <details><summary class="small" data-i18n="console.already_have_a_key_file">Already have a key file?</summary>
              <div class="stack">
                <p class="muted small" data-i18n="console.a_key_made_before_this_node_had">A key made before this node had somewhere to keep them is a file nothing can name — and naming it by id is what lets a release be signed with it, or offered to somebody. Give the path and the passphrase above.</p>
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
          <div class="card-head"><div class="grow"><h2 data-i18n="console.sharing_a_key">Sharing a key</h2>
            <div class="sub" data-i18n="console.handing_one_to_somebody_else_and">Handing one to somebody else, and taking one they offer</div></div></div>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.sharing_what">Whoever holds this key can publish under it, and that cannot be undone. Share it only with a team that publishes one thing together.</p>
            <p class="muted small" data-i18n="console.the_secret_is_sealed_to_a_key_the">The secret is sealed to a key the other side generates when they accept, so it cannot travel before somebody agrees to receive it, and only they can open it. They choose their own passphrase — never yours.</p>

            <div id="key-offers-in" class="stack"></div>

            <div class="form-grid">
              <label class="field"><span data-i18n="console.key_to_share">Key to share</span>
                <select id="share-key"></select></label>
              <label class="field"><span data-i18n="fleet.node_id">Node id</span>
                <input id="share-node" autocomplete="off" spellcheck="false" class="mono" placeholder="who receives it" data-i18n-attr="placeholder:console.who_receives_it"></label>
              <label class="field"><span data-i18n="console.its_passphrase">Its passphrase</span>
                <input id="share-pass" type="password" autocomplete="off">
                <span class="hint" data-i18n="console.yours_to_unlock_the_key_here_it_is">Yours, to unlock the key here. It is not sent.</span></label>
            </div>
            <div class="btn-row"><button id="share-go" class="primary" data-i18n="console.offer_this_key">Offer this key</button></div>
            <p id="share-status" class="msg"></p>
            <div id="key-offers-out" class="stack"></div>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.publish_this_node_s_code">Publish this node's code</h2>
            <div class="sub" data-i18n="console.sign_what_is_installed_here_and">Sign what is installed here and offer it to the mesh</div></div></div>
          <div class="card-body stack">
            <p class="muted small" data-i18n="console.publish_code_what">The program installed here is signed and announced. It is sent only when somebody who accepts the key asks for it.</p>
            <label class="field"><span data-i18n="console.release_notes">Release notes</span>
              <textarea id="publish-notes" rows="3" placeholder="what changed" data-i18n-attr="placeholder:console.what_changed"></textarea></label>
            <div class="form-grid">
              <label class="field"><span data-i18n="console.sign_with">Sign with</span>
                <select id="publish-signer"></select>
                <span class="hint" data-i18n="console.a_publisher_key_is_the_safer_choice">A publisher key is the safer choice: it is unlocked for this one signature. The node identity is already unlocked and always will be.</span></label>
              <label class="field" id="publish-pass-field" hidden><span data-i18n="console.its_passphrase">Its passphrase</span>
                <input id="publish-pass" type="password" autocomplete="off"></label>
            </div>
            <dl class="kv"><dt data-i18n="console.this_node_s_identity_key">This node's identity key</dt>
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
  const enough = row.agreeing >= row.quorum;
  return '<tr><td><strong>' + esc(row.name) + "</strong>" +
    (pkg.version ? '<div class="tiny muted">' + esc(pkg.version) + "</div>" : "") +
    // Three states, not two: no record held here yet, a record from a node that
    // only serves the bytes, or the key a publication proved. "Nobody yet"
    // covered all three and was false for the middle one — somebody signed that
    // release, the copy we hold simply does not say who.
    '</td><td>' + (pkg.signer_id
      ? "<code>" + esc(shortId(pkg.signer_id)) + "</code>"
      : faint(pkg.id ? "console.signer_not_stated" : "console.nothing_held_yet")) + "</td>" +
    // The label and the number are one claim: "2 of 3" is how many keys this
    // operator chose — endorsed, or the pin this release sits under — have
    // signed the same code, out of how many they asked to agree. A subscription
    // watches a package, so there is no one publisher to name in the row, only
    // whoever has signed the version it currently sees.
    "<td>" + esc(t("console.agreeing_of", {agreeing: row.agreeing, quorum: row.quorum})) +
    (enough ? "" : " " + badge(t("console.held_back"), "warn")) + "</td>" +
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
  const box = (attr, on, label) => '<label class="check"><input type="checkbox" role="switch" ' +
    attr + '="' + esc(entry.id) + '"' + (on ? " checked" : "") +
    '><span class="sr-only">' + esc(t(label)) + "</span></label>";
  return '<tr><td>' + (entry.name ? esc(entry.name) : faint("console.unnamed")) +
    "</td><td><code>" + esc(shortId(entry.id)) + "</code></td>" +
    // What this key is accepted for, which the record it was pinned from
    // decided. A row with no such answer would be a list of keys whose
    // strongest permission is the one nothing on screen mentions.
    "<td>" + (entry.code
      ? badge(t("console.this_node_s_code"), "warn")
      : faint("console.apps_signed_by_it")) + "</td><td>" +
    // No box where there is nothing for it to allow: a scheduled restart is a
    // statement about node software, and a key that may not carry any has no
    // automatic install to turn on. A ticked box the node would refuse is
    // worse than no box.
    (entry.code ? box("data-auto", entry.auto, "console.install_automatically")
                : faint("console.does_not_apply")) +
    "</td><td>" + box("data-endorse", entry.endorsed, "console.counts_towards_a_quorum") +
    '</td><td><button class="sm danger" data-unpin="' + esc(entry.id) + '" data-name="' +
    esc(keyName(entry)) + '">' + esc(t("console.unpin")) + "</button></td></tr>";
}
// ---- publisher keys, and handing one over ----------------------------------
// A private signing key is the one secret this product copies on purpose, so
// every step is a separate press and the node decides all of them. This file
// renders what it is told and asks before anything moves.
let KEYS = {keys:[], incoming:[], outgoing:[]};

function keyRowHTML(row){
  return "<tr><td>" + (row.label ? esc(row.label) : faint("console.unnamed")) +
    '</td><td><code>' + esc(shortId(row.id)) + "</code></td><td>" +
    (row.received_from
      ? esc(t("console.handed_over_by", {node: shortId(row.received_from)}))
      : faint("console.made_here")) +
    '</td><td class="tight"><button class="sm danger" data-key-forget="' +
    esc(row.id) + '" data-name="' + esc(keyName(row)) + '">' + esc(t("console.forget")) + "</button></td></tr>";
}

// An offer is a decision, so it is drawn as one thing to read and two answers —
// never as a row in a table somebody scrolls past.
function offerInHTML(row){
  const fact = (key, value) => "<dt>" + esc(t(key)) + "</dt><dd>" + value + "</dd>";
  const code = (text) => '<code class="inline">' + esc(text) + "</code>";
  return '<article class="card"><div class="card-body stack">' +
    "<p><strong>" + esc(t("console.a_node_offers_a_key")) + "</strong></p>" +
    '<dl class="kv">' + fact("console.key", code(row.key_id)) +
    fact("console.offered_by", code(row.from)) +
    (row.label ? fact("console.they_call_it", esc(row.label)) : "") +
    fact("console.expires_in", esc(fmtDuration(row.expires_in))) + "</dl>" +
    '<p class="muted small">' + esc(t("console.accepting_a_key_what")) + "</p>" +
    '<label class="field"><span>' + esc(t("console.a_passphrase_to_keep_it_under")) + "</span>" +
    '<input type="password" data-key-pass="' + esc(row.offer_id) + '" autocomplete="new-password">' +
    '<span class="hint">' + esc(t("console.yours_chosen_here_never_theirs")) + "</span></label>" +
    '<div class="btn-row"><button class="primary" data-key-accept="' + esc(row.offer_id) +
    '">' + esc(t("console.accept_the_key")) + '</button><button class="danger" data-key-refuse="' +
    esc(row.offer_id) + '">' + esc(t("console.refuse")) + "</button></div></div></article>";
}

function offerOutHTML(row){
  return '<p class="msg">' + esc(t("console.key_offered_waiting", {key: shortId(row.key_id),
    node: shortId(row.to), duration: fmtDuration(row.expires_in)})) + "</p>";
}

let KEYS_FAILED = false;
async function refreshKeys(){
  try{
    const data = await CHANNEL.call("keys.overview");
    KEYS = {keys:data.keys || [], incoming:data.incoming || [],
            outgoing:data.outgoing || []};
    setHTML("key-rows", KEYS.keys.map(keyRowHTML).join(""));
    $("key-empty").hidden = KEYS.keys.length > 0;
    // Which offers there are, not how long they have left: a passphrase being
    // typed under one would go with the redraw.
    const shape = JSON.stringify(KEYS.incoming.map((row) => row.offer_id));
    if($("key-offers-in").dataset.shape !== shape){
      $("key-offers-in").dataset.shape = shape;
      $("key-offers-in").innerHTML = KEYS.incoming.map(offerInHTML).join("");
    }
    setHTML("key-offers-out", KEYS.outgoing.map(offerOutHTML).join(""));
    paintKeyPickers();
    if(KEYS_FAILED){ KEYS_FAILED = false; setMessage("key-status", ""); }
  }catch(error){
    if(isStale(error)) return;
    KEYS_FAILED = true;
    setMessage("key-status", t("console.could_not_read_the_keys_held_here"), true);
  }
}

// Two pickers over one list. Rebuilt only when the set of keys changed, so a
// refresh does not throw away what somebody had selected.
function paintKeyPickers(){
  const options = KEYS.keys.map((row) =>
    '<option value="' + esc(row.id) + '">' + esc(keyName(row)) + "</option>").join("");
  const nobody = (key) => '<option value="">' + esc(t(key)) + "</option>";
  [["share-key", options || nobody("console.no_publisher_key_on_this_node")],
   ["publish-signer", nobody("console.this_node_s_identity") + options]].forEach(([id, wanted]) => {
    const select = $(id);
    if(select.dataset.built === wanted) return;
    const held = select.value;
    select.innerHTML = wanted;
    select.dataset.built = wanted;
    if([...select.options].some((option) => option.value === held)) select.value = held;
  });
  $("publish-pass-field").hidden = !$("publish-signer").value;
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

$("share-go").addEventListener("click", (event) => withBusy(event.target, async () => {
  const key = $("share-key").value, node = $("share-node").value.trim();
  const passphrase = $("share-pass").value;
  if(!key){ setMessage("share-status", t("console.there_is_no_key_to_share"), true); return; }
  if(!node){ setMessage("share-status", t("console.name_the_node_that_receives_it"), true); return; }
  if(!passphrase){ setMessage("share-status", t("console.type_the_key_s_passphrase"), true); return; }
  const label = $("share-key").selectedOptions[0].textContent;
  if(!await confirmHere({title: t("console.hand_key_q", {key: label, node: shortId(node)}),
      lines: [t("console.hand_key_what"), t("console.hand_key_how"), node],
      confirmLabel: t("console.offer_this_key")})) return;
  if(await runQuietly("keys.offer", {node, key, passphrase, label, confirm:true},
                      "share-status", t("console.could_not_offer_that_key"))){
    setMessage("share-status", t("console.key_offered"));
    $("share-pass").value = "";
  }
  await refreshKeys();
}));

$("key-offers-in").addEventListener("click", async (event) => {
  const refuse = event.target.closest("[data-key-refuse]");
  if(refuse){
    await withBusy(refuse, async () => {
      if(await runQuietly("keys.refuse", {offer:refuse.dataset.keyRefuse}, "share-status",
                          t("console.the_node_did_not_answer")))
        setMessage("share-status", t("console.offer_refused"));
      await refreshKeys();
    });
    return;
  }
  const accept = event.target.closest("[data-key-accept]");
  if(!accept) return;
  const field = accept.closest("article").querySelector("[data-key-pass]");
  const passphrase = field.value;
  if(!passphrase){ setMessage("share-status", t("console.choose_a_passphrase_to_keep_it_under"), true); return; }
  if(!await confirmHere({title: t("console.accept_key_q"),
      lines: [t("console.accept_key_what")], confirmLabel: t("console.accept_the_key")})) return;
  await withBusy(accept, async () => {
    const done = await runQuietly("keys.accept",
      {offer:accept.dataset.keyAccept, passphrase, confirm:true},
      "share-status", t("console.could_not_accept"));
    if(done) setMessage("share-status", t("console.key_accepted"));
    field.value = "";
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
    const blocked = !data.updatable && !!data.reason;
    const pending = last && last.outcome === "installed"
      && last.version !== data.current;
    setMessage("update-standing",
      blocked ? t("console.cannot_update_itself", {why: data.reason})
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
$("publisher-rows").addEventListener("change", async (event) => {
  const box = event.target;
  if(box.matches("[data-auto]"))
    askSwitch(box, "releases.auto", {publisher:box.dataset.auto, auto:box.checked},
      t(box.checked ? "console.auto_installs_on" : "console.auto_installs_off"));
  else if(box.matches("[data-endorse]"))
    askSwitch(box, "releases.endorse", {publisher:box.dataset.endorse, endorsed:box.checked},
      t(box.checked ? "console.endorsed" : "console.no_longer_endorsed"));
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
async function refreshPublishing(){ await Promise.all([refreshReleases(), refreshKeys()]); }
SCREENS["advanced/publishing"] = {
  enter: refreshPublishing, live: refreshPublishing,
  forget(){
    KEYS = {keys:[], incoming:[], outgoing:[]};
    ["key-rows", "watch-rows", "publisher-rows", "key-offers-out", "pkg-results"].forEach((id) => setHTML(id, ""));
    $("key-offers-in").innerHTML = ""; delete $("key-offers-in").dataset.shape;
    $("publish-key").textContent = "";
    paintKeyPickers();
  },
};
"""

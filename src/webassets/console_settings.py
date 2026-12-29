"""
Settings: one page of plain choices — the name, the language, how this browser
shows things, energy, the password, updates and restarting. The file they are
kept in, whole, is under Advanced, Configuration.
"""

HTML = """      <div class="page-head">
        <div class="grow"><h1 data-i18n="console.settings">Settings</h1>
          <p class="lede" data-i18n="console.settings_lede">The few choices that matter. Every other one is under Advanced, in expert mode.</p></div>
      </div>
      <div class="cards-1">
        <article class="card" data-part="name">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.name_of_this_machine">Name of this machine</h2>
            <div class="sub" data-i18n="console.name_what">What the other machines show for it. Two machines may have the same name.</div></div></div>
          <div class="card-body">
            <label class="field"><span data-i18n="fleet.name">Name</span>
              <input id="pseudo-input" type="text" maxlength="50" autocomplete="off" spellcheck="false"></label>
            <label class="field only-expert"><span data-i18n="fleet.node_id">Machine id</span>
              <input id="pseudo-id" type="text" class="mono" readonly></label>
            <div class="btn-row"><button id="pseudo-save" class="primary" data-i18n="console.save_name">Save name</button>
              <button id="pseudo-clear" data-i18n="console.remove_the_name">Remove the name</button></div>
            <p id="pseudo-status" class="msg" role="status"></p>
          </div>
        </article>

        <article class="card" data-part="language" id="language-card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="language.label">Language</h2>
            <div class="sub" data-i18n="language.help">Language of the console and of the apps. Automatic follows the browser.</div></div></div>
          <div class="card-body">
            <select id="set-language" aria-label="Language" data-i18n-attr="aria-label:language.label"></select>
            <p id="language-status" class="msg" role="status"></p>
          </div>
        </article>

        <article class="card" data-part="look" data-browser>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.this_browser">This browser</h2>
            <div class="sub" data-i18n="console.this_browser_what">Kept in this browser and sent nowhere</div></div></div>
          <div class="card-body">
            <div class="form-grid">
              <label class="field" for="pref-theme"><span data-i18n="console.theme">Theme</span>
                <select id="pref-theme">
                  <option value="system" data-i18n="console.follow_the_system">Follow the system</option>
                  <option value="light" data-i18n="console.light">Light</option>
                  <option value="dark" data-i18n="console.dark">Dark</option>
                </select></label>
              <label class="field" for="pref-open"><span data-i18n="console.opening_another_app">Opening another app</span>
                <select id="pref-open">
                  <option value="auto" data-i18n="console.decide_by_screen_size">Decide by screen size</option>
                  <option value="window" data-i18n="console.in_a_separate_window">In a separate window</option>
                  <option value="tab" data-i18n="console.in_a_new_tab">In a new tab</option>
                </select></label>
            </div>
            <label class="check card-like"><input type="checkbox" role="switch" data-expert-toggle>
              <span><b data-i18n="console.expert_mode">Expert mode</b><br><span class="muted small" data-i18n="console.expert_mode_what">Shows every number and every setting. This machine behaves the same either way.</span></span></label>
          </div>
        </article>

        <article class="card" id="power-card" data-part="energy" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.energy_and_performance">Energy and performance</h2>
            <div class="sub" data-i18n="console.how_much_this_node_may_spend_to_stay">How much energy this machine may use to stay quick</div></div>
            <span id="power-pill" class="badge"></span></div>
          <div class="card-body">
            <label class="field" for="power-step"><span class="sr-only" data-i18n="console.energy_and_performance">Energy and performance</span>
              <input id="power-step" type="range" min="1" max="10" step="1" value="6"
                     aria-describedby="power-text"></label>
            <div class="scale"><span data-i18n="console.saves_energy">Saves energy</span><b id="power-name"></b>
              <span data-i18n="console.performance">Performance</span></div>
            <p id="power-text" class="power-text"></p>
            <p id="power-custom" class="notice" hidden data-i18n="console.these_settings_were_tuned_by_hand">These settings were tuned by hand and match no step. Moving the bar replaces them with the step you choose.</p>
            <dl id="power-values" class="kv only-expert"></dl>
            <p id="power-status" class="msg" role="status"></p>
          </div>
        </article>

        <article class="card" data-part="password">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.console_password">Console password</h2>
            <div class="sub" data-i18n="console.password_what">It opens everything on this machine. Changing it signs out every other session.</div></div></div>
          <div class="card-body">
            <div class="form-grid">
              <label class="field"><span data-i18n="console.current_password">Current password</span>
                <input id="pw-current" type="password" autocomplete="current-password"></label>
              <label class="field"><span data-i18n="console.new_password">New password</span>
                <input id="pw-new" type="password" autocomplete="new-password"></label>
              <label class="field"><span data-i18n="console.repeat_new_password">Repeat new password</span>
                <input id="pw-repeat" type="password" autocomplete="new-password"></label>
            </div>
            <div class="btn-row"><button id="pw-save" class="primary" data-i18n="console.change_password">Change password</button></div>
            <p class="muted small" data-i18n="console.password_lost">Lost it? Run this on the machine itself:</p>
            <p><code class="inline" translate="no">./install.sh --reset-password</code></p>
            <p id="pw-status" class="msg" role="status"></p>
          </div>
        </article>

        <article class="card" data-part="update">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.updates">Updates</h2>
            <div class="sub" data-i18n="console.update_what">From the project's own releases. Nothing is installed without your agreement.</div></div>
            <span id="version-pill" class="badge num"></span></div>
          <div class="card-body">
            <div class="btn-row">
              <button id="update-check" data-i18n="console.check_for_updates">Check for updates</button>
              <button id="update-apply" class="primary" hidden></button>
              <a class="btn only-expert" href="#advanced/publishing" data-i18n="console.other_ways_to_update">Updates from the network</a>
            </div>
            <p id="update-status" class="msg" role="status"></p>
            <pre id="update-notes" class="block" data-forget="hide" hidden></pre>
          </div>
        </article>

        <article class="card" data-part="restart">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.restart">Restart</h2>
            <div class="sub" data-i18n="console.restart_what">For when something no longer responds, or after a change that asks for it</div></div></div>
          <div class="card-body">
            <div class="btn-row"><button id="restart-btn" data-i18n="console.restart_this_machine">Restart NMesh</button></div>
            <p id="restart-why" class="muted small" hidden></p>
          </div>
        </article>
      </div>
"""

JS = r"""
// ---- updates ---------------------------------------------------------------
let UPDATE_OFFER = null;                  // the exact version on screen
let UPDATE_BRANCH = "";                   // the branch it came from, if any
async function checkForUpdates(event){
  await withBusy(event.target, async () => {
    const notes = $("update-notes"), apply = $("update-apply");
    const say = (text, bad) => setMessage("update-status", text, bad);
    say(t("console.looking_for_an_update"));
    apply.hidden = true; notes.hidden = true; UPDATE_OFFER = null;
    try{
      const {ok, error, data} = await CHANNEL.ask("releases.check");
      // Two different failures, and the page has to say which: GitHub not
      // answering comes back *as the answer* (with the version that is
      // running), while a refusal is this node saying it will not look.
      if(!ok || data.error){ say(error || saidIn(data, "error") || t("console.could_not_check_for_updates"), true); return; }
      // Which of the two answered is worth saying every time: "up to date"
      // means something different against a branch than against a release.
      UPDATE_BRANCH = data.source === "branch" ? (data.branch || "") : "";
      const say2 = (key, params) => say(t(key, params) +
        (UPDATE_BRANCH ? " " + t("console.follows_the_branch", {branch: UPDATE_BRANCH}) : ""));
      if(!data.available){ say2("console.up_to_date", {current: data.current}); return; }
      if(!data.can_apply){
        say2("console.available_not_installable", {latest: data.latest, why: saidIn(data, "blocked")}); return;
      }
      UPDATE_OFFER = data.latest;
      say2("console.available", {latest: data.latest, current: data.current});
      if(data.notes){ notes.textContent = data.notes; notes.hidden = false; }
      apply.textContent = t("console.install_2", {latest: data.latest});
      apply.hidden = false;
    }catch(error){
      if(!isStale(error)) say(t("console.could_not_check_for_updates"), true);
    }
  });
}
async function applyUpdate(event){
  const version = UPDATE_OFFER;
  if(!version) return;
  // The version is named in the confirmation *and* in the request: the node
  // refuses to install anything other than what was on screen.
  const agreed = await confirmHere({danger: false,
    title: t("console.install_q", {version}),
    lines: [t("console.install_what"),
            UPDATE_BRANCH && t("console.install_branch_what", {branch: UPDATE_BRANCH, version})],
    confirmLabel: t("console.install_2", {latest: version})});
  if(!agreed) return;
  await withBusy(event.target, async () => {
    setMessage("update-status", t("console.downloading_and_installing", {update_offer: version}));
    const gone = STATE && {uptime: STATE.uptime, version: STATE.version};
    try{
      const {ok, error, data} = await CHANNEL.ask(
        "releases.apply", {version, confirm:true});
      if(!ok){ setMessage("update-status", error || t("console.update_failed"), true); return; }
      $("update-apply").hidden = true;
      UPDATE_OFFER = null;
      // What it says is what the node reported doing, not what we hope: a node
      // nothing would bring back does not restart itself, and says so.
      if(data.restarting){
        setMessage("update-status", t("console.installed_restarting", {version: data.applied}));
        waitForReturn(gone);
      }else setMessage("update-status", t("console.installed_restart_it", {version: data.applied}));
    }catch(error){
      if(!isStale(error)) setMessage("update-status", t("console.update_failed"), true);
    }
  });
}
$("update-check").addEventListener("click", checkForUpdates);
$("update-apply").addEventListener("click", applyUpdate);
// ---- the node's own name ---------------------------------------------------
async function refreshPseudo(){
  try{
    const data = await CHANNEL.call("pseudo.get");
    // Never overwrite a name being typed: this also runs on every visit.
    if(document.activeElement !== $("pseudo-input")) $("pseudo-input").value = data.pseudo || "";
    $("pseudo-id").value = data.id || "";
    $("pseudo-input").maxLength = data.max || 50;
  }catch(error){
    if(!isStale(error)) setMessage("pseudo-status", t("console.the_node_did_not_answer"), true);
  }
}
async function savePseudo(wanted){
  const data = await runQuietly("pseudo.save", {pseudo:wanted}, "pseudo-status",
                                t("console.the_node_refused_that_name"));
  if(!data) return;
  $("pseudo-input").value = data.pseudo || "";
  // The node keeps the name on its own — it signed a claim and its name store
  // holds it. The configuration file only matters when there is one: a file
  // still naming the old node wins at the next start, and that is the one
  // failure worth warning about.
  setMessage("pseudo-status", (data.pseudo ? t("console.now_called", {name: data.pseudo})
      : t("console.the_name_is_gone")) +
    (data.error ? " " + t("console.name_not_in_the_file", {why: saidIn(data, "error")}) : ""), !!data.error);
  tick();
}
$("pseudo-save").addEventListener("click", (event) =>
  withBusy(event.target, () => savePseudo($("pseudo-input").value)));
$("pseudo-clear").addEventListener("click", async (event) => {
  if(await confirmHere({danger: false, title: t("console.remove_the_name_q"),
      lines: [t("console.remove_the_name_what")], confirmLabel: t("console.remove_the_name")}))
    await withBusy(event.target, () => savePseudo(""));
});
$("pseudo-input").addEventListener("keydown", (event) => {
  if(event.key === "Enter") $("pseudo-save").click();
});
// ---- what the file holds, for the choices on this page -----------------------
let SETTINGS_REVISION = "";
async function loadChoices(){
  let data = null;
  try{ data = await CHANNEL.call("config.get"); }
  catch(error){ if(isStale(error)) return; }
  SETTINGS_REVISION = (data && typeof data.revision === "string" && data.revision) || "";
  paintPower(data);
  const language = ((data && data.settings) || []).find((row) => row.name === "language");
  $("language-card").hidden = !language;
  if(!language) return;
  const select = $("set-language");
  fillChoices(select, language);
  select.disabled = !language.editable || !!language.fixed_by_launch;
  select.dataset.held = select.value;
}
$("set-language").addEventListener("change", async (event) => {
  const select = event.target, at = CONTEXT.epoch;
  setMessage("language-status", t("console.saving"));
  try{
    const {ok, error, moved} = await saveSettings({language: select.value}, SETTINGS_REVISION);
    if(!ok){
      await loadChoices();
      setMessage("language-status", moved ? t("console.changed_elsewhere",
        {names: t("language.label")}) : error || t("console.save_failed"), true);
      return;
    }
    // The page was built in the old language; another machine's language is
    // that machine's pages, not this one.
    if(!CONTEXT.node && CONTEXT.epoch === at){ location.reload(); return; }
    setMessage("language-status", t("common.saved"));
    loadChoices();
  }catch(error){
    if(isStale(error)) return;
    select.value = select.dataset.held || "";
    setMessage("language-status", t("console.save_failed"), true);
  }
});
// ---- energy and performance --------------------------------------------------
// One bar, ten steps, each a set of live settings the node defines
// (`src/power.py`). Which step the node is on is read off its values, never
// stored beside them: a node tuned by hand is "custom", and the bar says so
// rather than sitting on a step that no longer describes it.
const POWER = {profiles:[], step:null, available:false};
const POWER_NAMES = {
  keepalive_fast_min_ms:"console.power_fast_min", keepalive_fast_max_ms:"console.power_fast_max",
  keepalive_slow_min_ms:"console.power_slow_min", keepalive_slow_max_ms:"console.power_slow_max",
  mlo_always:"console.power_mlo", dynamic_address:"console.move_to_a_better_address",
  update_check_minutes:"console.power_updates", update_when_active:"console.power_updates_active",
};
function powerValue(name, value){
  if(typeof value === "boolean") return t(value ? "console.yes" : "console.no");
  if(name.endsWith("_ms")) return value >= 1000 ? fmtUnit(value / 1000, "second", "short") : fmtUnit(value, "millisecond", "short");
  if(name === "update_check_minutes") return value >= 60 ? fmtUnit(value / 60, "hour", "short") : fmtUnit(value, "minute", "short");
  return String(value);
}
// A step is its number; its name is in the catalogue, and the node's own for a
// step this page has never heard of.
const powerName = (row) => wordsOr("power_name." + row.step, row.name);
function powerProfile(step){
  return POWER.profiles.find((row) => row.step === step) || null;
}
// What the bar shows for a step, before or after it is chosen. Dragging
// previews; letting go applies.
function paintPowerStep(step){
  const row = powerProfile(step);
  const input = $("power-step");
  input.value = String(step);
  input.setAttribute("aria-valuetext", row ? t("console.step_of_ten", {step, name: powerName(row)}) : String(step));
  $("power-name").textContent = row ? step + " · " + powerName(row) : "";
  $("power-text").textContent = row ? wordsOr("power_text." + row.step, row.text) : "";
  setHTML("power-values", row ? Object.entries(row.values || {}).map(([name, value]) =>
    "<dt>" + esc(Object.prototype.hasOwnProperty.call(POWER_NAMES, name)
      ? t(POWER_NAMES[name]) : settingName(name)) + '</dt><dd class="num">' +
    esc(powerValue(name, value)) + "</dd>").join("") : "");
}
function paintPower(data){
  POWER.available = CHANNEL.has("config.profile") && !!(data && (data.profiles || []).length);
  $("power-card").hidden = !POWER.available;
  if(!POWER.available) return;
  POWER.profiles = data.profiles || [];
  POWER.step = data.available ? (data.profile == null ? null : data.profile) : null;
  const custom = data.available && POWER.step == null;
  $("power-custom").hidden = !custom;
  const pill = $("power-pill"), row = powerProfile(POWER.step);
  pill.textContent = row ? powerName(row) : t(custom ? "console.custom" : "console.not_stored");
  pill.className = "badge" + (custom ? " warn" : (row ? " accent" : ""));
  paintPowerStep(POWER.step || 6);
  if(!data.available)
    setMessage("power-status", t("console.this_node_has_no_configuration_file"));
}
$("power-step").addEventListener("input", (event) =>
  paintPowerStep(parseInt(event.target.value, 10)));
$("power-step").addEventListener("change", async (event) => {
  const step = parseInt(event.target.value, 10);
  if(step === POWER.step) return;
  const input = event.target;
  input.disabled = true;
  setMessage("power-status", t("console.applying"));
  const data = await runQuietly("config.profile", {step}, "power-status",
                                t("console.that_step_could_not_be_applied"));
  input.disabled = false;
  if(!data){ paintPowerStep(POWER.step || 6); return; }
  const row = powerProfile(step), problems = data.problems || [];
  await loadChoices();
  setMessage("power-status", problems.length
    ? t("console.applied_except", {problems: saidLines(data, "problems").join(" · ")})
    : t("console.step_in_force", {name: row ? powerName(row) : String(step)}) +
      (data.saved === false ? " " + t("console.no_file_so_forgotten") : ""), problems.length > 0);
});
// ---- console password ------------------------------------------------------
$("pw-save").addEventListener("click", (event) => withBusy(event.target, async () => {
  const current = $("pw-current").value, fresh = $("pw-new").value, repeat = $("pw-repeat").value;
  if(!current || !fresh){
    setMessage("pw-status", t("console.both_the_current_and_the_new"), true); return;
  }
  // Checked here as a courtesy; the node checks everything again for real.
  if(fresh !== repeat){ setMessage("pw-status", t("console.the_two_new_passwords_do_not_match"), true); return; }
  setMessage("pw-status", t("console.changing"));
  try{
    const {ok, status, data} = await apiJson("/api/password", "POST", {current, new:fresh});
    if(!ok){
      // The same throttle as the sign-in, so the same sentence.
      setMessage("pw-status", status === 429 || status === 503
        ? loginRefusal(status, data) : data.error || t("console.could_not_change_the_password"), true);
      return;
    }
    setMessage("pw-status", t("console.password_changed") +
      (data.sessions_revoked ? " " + t("console.other_sessions_signed_out", {count: data.sessions_revoked}) : ""));
    // Never leave a password sitting in a form field.
    $("pw-current").value = ""; $("pw-new").value = ""; $("pw-repeat").value = "";
  }catch(error){
    if(!isStale(error)) setMessage("pw-status", t("console.could_not_change_the_password"), true);
  }
}));
// Per-browser preferences. They are read where they are used (THEME, OPEN), so
// there is nothing to apply here beyond storing the choice.
function paintPrefs(){
  $("pref-theme").value = THEME.stored() || "system";
  $("pref-open").value = OPEN.read();
}
$("pref-theme").addEventListener("change", (event) => THEME.choose(event.target.value));
$("pref-open").addEventListener("change", (event) => {
  OPEN.set(event.target.value);
  toast(t(event.target.value === "tab" ? "console.links_open_in_a_new_tab"
    : event.target.value === "window" ? "console.links_open_in_a_separate_window"
    : "console.links_open_to_suit_the_screen"));
});
// ---- restarting the node ---------------------------------------------------
// A node comes back either because a supervisor starts it again or because it
// re-execs itself. The node answers whether either is available, and when
// neither is, the page says why rather than hiding the button — an operator
// looking for "restart" deserves to find out it is not available.
//
// The bar is the node's own answer (`restart_needed`): the settings its file
// holds and the running node does not follow yet. It stays until they do,
// whichever page changed them.
function paintRestart(state){
  const able = !!state.can_restart;
  const names = Array.isArray(state.restart_needed) ? state.restart_needed : [];
  $("restart-bar").hidden = !names.length || !$("return-bar").hidden;
  $("restart-what").textContent = names.length
    ? t("console.waiting_for_a_restart", {names: names.map(settingName).join(", ")}) : "";
  $("restart-go").hidden = !able;
  $("restart-btn").disabled = !able;
  $("restart-why").hidden = able;
  $("restart-why").textContent = able ? "" : t("console.nothing_would_start_it_again") +
    (state.restart_blocked ? " " + saidIn(state, "restart_blocked") : "");
}
// It went away on purpose, so the page waits for it instead of asking a person
// to guess when to reload.
function waitForReturn(gone){
  $("return-what").textContent = t("console.waiting_for_return", {name: actingOn()});
  $("return-bar").hidden = false; $("restart-bar").hidden = true;
  RETURNING.wait(gone, (back) => {
    if(!back){
      $("return-what").textContent = t("console.did_not_come_back", {name: actingOn()});
      return;
    }
    $("return-bar").hidden = true;
    toast(t("console.is_back", {name: actingOn()}), "ok");
    onRoute(); tick();
  });
}
async function restartNode(){
  const name = actingOn();
  const agreed = await confirmHere({title: t("console.restart_q", {name}),
    lines: [t("console.restart_what_happens")], confirmLabel: t("console.restart")});
  if(!agreed) return;
  const gone = STATE && {uptime: STATE.uptime};
  let reply;
  try{ reply = await CHANNEL.ask("node.restart", {confirm:true}); }
  catch(error){
    if(!isStale(error)) toast(t("console.not_restarting"), "danger", t("console.the_node_did_not_answer"));
    return;
  }
  if(!reply.ok || !reply.data.restarting){
    toast(t("console.not_restarting"), "danger", reply.error || t("console.the_node_refused"));
    return;
  }
  waitForReturn(gone);
}
["restart-btn", "restart-go"].forEach((id) =>
  $(id).addEventListener("click", (event) => withBusy(event.target, restartNode)));

SCREENS["settings"] = {
  paint(state){ $("version-pill").textContent = state.version || ""; },
  enter(){ refreshPseudo(); loadChoices(); paintPrefs(); },
  forget(){
    UPDATE_OFFER = null; UPDATE_BRANCH = ""; SETTINGS_REVISION = "";
    $("update-apply").hidden = true; $("version-pill").textContent = "";
    $("language-card").hidden = true; $("power-card").hidden = true;
  },
};
"""

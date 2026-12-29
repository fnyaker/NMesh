"""
Advanced, Configuration: every option this node reads from its file.
"""

HTML = """        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.configuration_file">Configuration file</h2>
            <div class="sub" data-i18n="console.every_option_this_node_reads_from">Every option this machine reads from its file</div></div>
            <span id="config-pill" class="badge"></span></div>
          <div class="card-body">
            <p id="config-path" class="msg mono"></p>
            <div id="config-problems" class="notice warn" hidden></div>
            <h3 data-i18n="console.applies_now_2">Applies now</h3>
            <p class="muted small" data-i18n="console.applies_now_what">These take effect as soon as they are saved.</p>
            <div id="config-fields" class="form-grid"></div>
            <h3 data-i18n="console.after_a_restart">After a restart</h3>
            <p class="muted small" data-i18n="console.after_a_restart_what">These are read when the program starts.</p>
            <div id="config-fields-restart" class="form-grid"></div>
            <div class="btn-row">
              <button id="config-save" class="primary" data-i18n="console.save_configuration">Save configuration</button>
              <button id="config-reload" data-i18n="console.reload_from_file">Reload from file</button>
            </div>
            <p id="config-status" class="msg" role="status"></p>
          </div>
        </article>
"""

JS = r"""
// ---- configuration file ----------------------------------------------------
// The form is built from what the node reports, never from a list hard-coded
// here: a setting added on the node side shows up on its own, and one the node
// refuses to expose cannot be typed into existence from this page. Each setting
// also says whether the running node takes it (`live`), and the form is split
// on that rather than marked field by field: "after a restart" is a property of
// a group a person can see at a glance, not a footnote under each label.
let CONFIG_FIELDS = [];
// What the file was when it was read (`config.get`). Sent back with a save, so
// the node can refuse to undo a change made elsewhere since. A node too old to
// say is not sent one: it would not know the word.
let CONFIG_REVISION = "";
const configFieldId = (name) => "cfg-" + String(name).replace(/_/g, "-");

// A box ticked means it is on. The file spells some of these the other way
// round, and "no chat: yes" is a sentence to read twice; the file keeps its
// spelling, and the box is turned round in one place.
const CONFIG_POSITIVE = {
  no_udp: ["config.udp", "config.udp_help"],
  no_chat: ["config.chat", "config.chat_help"],
  no_tls: ["config.tls", "config.tls_help"],
  no_listen: ["config.accept", "config.accept_help"],
  no_punch: ["config.punch", "config.punch_help"],
  no_abuse_gossip: ["config.gossip", "config.gossip_help"],
};
const configPositive = (name) =>
  Object.prototype.hasOwnProperty.call(CONFIG_POSITIVE, name) ? CONFIG_POSITIVE[name] : null;
// The few that have their own control elsewhere: one setting, and this is where
// a person usually meets it.
const CONFIG_ELSEWHERE = {
  language: ["settings", "language"], pseudo: ["settings", "name"],
  update_check_minutes: ["advanced", "publishing"], update_when_active: ["advanced", "publishing"],
  dynamic_address: ["advanced", "network"], transport_balance: ["advanced", "network"],
};

const configInputValue = (setting, input) => setting.kind !== "bool" ? input.value
  : configPositive(setting.name) ? !input.checked : input.checked;
// Only what the person changed. Sending the whole form made every save answer
// for every field: one value the node would not take back as it had shown it
// refused the language and the name with it, and a form left open overwrote what
// had been changed elsewhere since.
function changedSettings(fields, read){
  const changed = {};
  for(const setting of fields){
    if(!setting.editable) continue;
    const value = read(setting);
    if(value !== undefined && value !== setting.shown) changed[setting.name] = value;
  }
  return changed;
}
const settingLabel = (name) => name === "language" ? t("language.label")
  : configPositive(name) ? t(configPositive(name)[0]) : String(name).replace(/_/g, " ");

function configField(setting, profiled){
  const id = configFieldId(setting.name);
  const label = document.createElement("label");
  label.className = "field";
  const title = document.createElement("span");
  title.textContent = settingLabel(setting.name);
  const mark = (text, tone) => {
    const chip = document.createElement("span");
    chip.className = "badge" + (tone ? " " + tone : ""); chip.textContent = text;
    title.append(" ", chip);
  };
  // The bar in Settings moves these; a hand edit here makes the node "custom".
  if(profiled.has(setting.name)) mark(t("console.energy_bar"));
  // Why a control does not move is said beside it, not discovered on saving.
  if(setting.fixed_by_launch) mark(t("console.fixed_by_launch"), "warn");
  else if(!setting.editable) mark(t("console.not_from_here"));
  label.appendChild(title);
  let input, holder = label;
  if(setting.kind === "bool"){
    input = document.createElement("input"); input.type = "checkbox";
    input.setAttribute("role", "switch");
    input.checked = configPositive(setting.name) ? !setting.value : !!setting.value;
    label.className = "check";
    // The name over its explanation, beside the box: three columns of a
    // word, a box and a paragraph read as three unrelated things.
    holder = document.createElement("span");
    holder.className = "field";
    holder.appendChild(title);
    label.replaceChildren(input, holder);
  }else if(setting.kind === "list"){
    input = document.createElement("textarea");
    input.className = "mono"; input.rows = 3;
    input.value = (setting.value || []).join("\n");
    label.appendChild(input);
  }else if(setting.kind === "choice"){
    input = document.createElement("select");
    fillChoices(input, setting);
    label.appendChild(input);
  }else{
    input = document.createElement("input");
    input.type = setting.kind === "int" ? "number" : "text";
    // The node validates and says why it refused; a browser range guessed
    // from "it is probably a port" refused values that are correct — 0 turns
    // the update sweep off, and this form could not type it.
    if(setting.kind === "int") input.min = 0;
    input.value = setting.value == null ? "" : String(setting.value);
    label.appendChild(input);
  }
  input.id = id;
  // What the form showed before anybody touched it, read back through the
  // control itself: a browser may hold a value in another shape than it came.
  setting.shown = configInputValue(setting, input);
  // Not editable here means not editable here: `launch` chooses what the node
  // executes, and `data` is the installer's business.
  if(!setting.editable || setting.fixed_by_launch) input.disabled = true;
  const help = document.createElement("small");
  help.className = "hint";
  help.textContent = (setting.name === "language" ? t("language.help")
    : configPositive(setting.name) ? t(configPositive(setting.name)[1]) : setting.help || "") +
    (setting.flag ? "  ·  " + setting.flag : "");
  holder.appendChild(help);
  const elsewhere = Object.prototype.hasOwnProperty.call(CONFIG_ELSEWHERE, setting.name)
    ? CONFIG_ELSEWHERE[setting.name] : null;
  if(elsewhere){
    const link = document.createElement("a");
    link.className = "small"; link.href = "#" + elsewhere.join("/");
    link.textContent = t("console.easier_elsewhere");
    holder.append(link);
  }
  return label;
}
function fillChoices(select, setting){
  select.textContent = "";
  for(const choice of setting.choices || []){
    const option = document.createElement("option");
    option.value = choice;
    option.textContent = setting.name !== "language" ? choice
      : choice ? t("language.name." + choice) : t("language.auto");
    option.selected = choice === (setting.value || "");
    select.appendChild(option);
  }
}

function paintConfig(data){
  const pill = $("config-pill"), problems = $("config-problems");
  $("config-fields").innerHTML = ""; $("config-fields-restart").innerHTML = "";
  CONFIG_FIELDS = [];
  CONFIG_REVISION = (data && typeof data.revision === "string" && data.revision) || "";
  problems.hidden = true;
  $("config-save").disabled = $("config-reload").disabled = !data || !data.available;
  if(!data || !data.available){
    pill.textContent = t("console.unavailable");
    $("config-path").textContent = t("console.no_configuration_file");
    return;
  }
  const settings = data.settings || [];
  const live = settings.filter((setting) => setting.live).length;
  pill.textContent = t("console.apply_now_at_restart", {live, live2: (settings.length - live)});
  $("config-path").textContent = data.path;
  if(data.problems && data.problems.length){
    problems.textContent = t("console.problems_in_the_file", {problems: data.problems.join(" · ")});
    problems.hidden = false;
  }
  const profiled = new Set(Object.keys(((data.profiles || [])[0] || {}).values || {}));
  for(const setting of settings){
    CONFIG_FIELDS.push(setting);
    $(setting.live ? "config-fields" : "config-fields-restart")
      .appendChild(configField(setting, profiled));
  }
}
async function loadConfig(){
  try{ paintConfig(await CHANNEL.call("config.get")); return true; }
  catch(error){
    if(!isStale(error)) setMessage("config-status", t("console.could_not_read_the_configuration"), true);
    return false;
  }
}
// One way to save settings, whoever asks: with what the file was when it was
// read, and an answer that says when it was not that any more.
async function saveSettings(settings, revision){
  const params = {settings};
  if(revision) params.revision = revision;
  const reply = await CHANNEL.ask("config.save", params);
  reply.moved = !reply.ok && reply.code === "conflict" && !!(reply.detail || {}).conflicts;
  return reply;
}
// What a save did, said in the order it matters: what is in force now, what
// still waits, and anything the node would not take.
function savedSentence(data){
  const parts = [];
  const named = (names) => names.map(settingLabel).join(", ");
  if((data.applied || []).length)
    parts.push(t("console.in_force_now", {names: named(data.applied)}));
  if((data.pending || []).length)
    parts.push(t("console.waiting_for_a_restart", {names: named(data.pending)}));
  if((data.problems || []).length)
    parts.push(t("console.the_node_did_not_take", {problems: data.problems.join(" · ")}));
  return parts.join(" ") || t("console.saved_nothing_changed");
}
$("config-save").addEventListener("click", (event) => withBusy(event.target, async () => {
  const settings = changedSettings(CONFIG_FIELDS, (setting) => {
    const input = $(configFieldId(setting.name));
    return input ? configInputValue(setting, input) : undefined;
  });
  if(!Object.keys(settings).length){
    setMessage("config-status", savedSentence({})); return;
  }
  setMessage("config-status", t("console.saving"));
  try{
    const {ok, error, detail, data, moved} = await saveSettings(settings, CONFIG_REVISION);
    if(moved){
      // Somebody else changed the same settings. What is on screen is no longer
      // what is in the file, so it is read again — and said.
      if(await loadConfig()) setMessage("config-status", t("console.changed_elsewhere",
        {names: detail.conflicts.map((row) => settingLabel(row.name)).join(", ")}), true);
      return;
    }
    if(!ok){
      // The sentence and the fields: a refusal names which settings were
      // refused so the rest of what was typed can stay on screen.
      setMessage("config-status", (error || t("console.save_failed")) +
        ((detail || {}).rejected ? " " + detail.rejected.join(" · ") : ""), true);
      return;
    }
    toast(t("config.saved"));
    await loadConfig();
    setMessage("config-status", savedSentence(data), (data.problems || []).length > 0);
    tick();
  }catch(error){
    if(!isStale(error)) setMessage("config-status", t("console.save_failed"), true);
  }
}));
$("config-reload").addEventListener("click", async () => {
  if(await loadConfig()) setMessage("config-status", "");
});
SCREENS["advanced/config"] = {
  enter: loadConfig,
  forget(){ paintConfig(null); $("config-path").textContent = ""; },
};
"""

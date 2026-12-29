"""
One node, described once — in a dialog, on a page of its own, from anywhere.

The console had this view inside a `<dialog>` in its own page. That was fine
while the console was the only place anyone looked at a node. It is not: from a
conversation you want to know what the link to that person actually is, and from
the fleet you want to write to the machine you are managing. Three copies of the
same view, drifting apart, was the alternative.

So the view lives here, once, and two things mount it:

* the console's node dialog, over the state it already polls;
* ``/node#<id>``, a page of its own that chat and fleet open — in a panel, a
  window or a tab, whichever the operator chose.

## Two depths

**The simple view** is what somebody opens the card for: which machine this is
(its name, and always its identifier beside it), how it stands in one sentence,
what the two machines are to each other, and four actions — Message, Manage,
Test, Forget.

**Expert mode** adds every number and every word of protocol: the links drawn
as wires, the round trips, the address book with what each address last did,
the packages it offers, the identity and session facts, the speed test. Those
carry ``.only-expert``, so switching the mode redraws nothing.

A name is somebody's own word, and copying one costs nothing. So the title is
the name *this* person gave the machine when it is in their contacts, what it
calls itself is said apart, and a stranger wearing a contact's name is marked.

## What another machine says is text

Under a remote context every value here comes from another node's console, which
may be lying. Text goes through ``esc()``, a number through ``num()``, and
nothing a node said is ever part of a selector: a slot is named by its position.

It is **live** on both counts. A link that comes up is a change, so the card is
told (`EVENTS`) and re-reads at once, apps included. Latency, jitter, loss and
what a link has carried are not changes — they never stop moving — so they come
from the statistics cadence every other view is on (`REFRESH.on`), reading only
the live rows. A card nobody is looking at reads nothing: a closed dialog keeps
its contents in the page, so being connected is not the same as being read.

What it *offers* is not decided here either. It asks the app API what is running
(:mod:`src.app_api`) and draws the buttons those apps make possible: chat says
whether it knows this identity, fleet says how the two nodes stand. An app that
is not installed contributes nothing and no button is drawn — rather than a
button that fails when pressed.

The page is a page like the others: the markup is public, every call it makes
carries the console session. Nothing here decides who may do what; it asks, and
the app answers with the same rules it always applies.
"""

from . import ui

# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------
# Only what is this view's own — the identity header, the wires, the link rows.
# Everything else — cards, stats, badges, folds, menus — comes from the design
# system, which is the whole point of there being one.

CSS = """
.nodeview{display:flex;flex-direction:column;gap:var(--s-4);min-width:0}

/* -- who this is --------------------------------------------------------- */
.nv-head{display:flex;align-items:flex-start;gap:var(--s-3);min-width:0}
.nv-mark{width:44px;height:44px;flex:none;border-radius:14px;display:grid;
  place-items:center;background:var(--accent-soft);color:var(--accent);
  font:700 var(--fs-md)/1 var(--mono);letter-spacing:.02em}
.nv-head .grow{min-width:0}
.nv-title{font-size:var(--fs-xl);font-weight:640;letter-spacing:-.02em;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.nv-sub{display:flex;flex-wrap:wrap;gap:var(--s-2);margin-top:4px}
/* The full identity is 40 characters nobody reads and everybody copies. */
.nv-id code{font-size:var(--fs-xs)}

/* -- what we are to each other ------------------------------------------- */
/* Sentences, not a table. "managed" and "controls this node" are independent,
   and reading them apart is the whole difficulty. */
.nv-rel{display:flex;flex-direction:column;gap:var(--s-2);margin:0;padding:0;
  list-style:none}
.nv-rel li{display:flex;align-items:flex-start;gap:var(--s-2);
  font-size:var(--fs-sm);color:var(--text)}
.nv-rel .ic{flex:none;margin-top:2px;color:var(--text-muted)}
.nv-rel li.warn .ic{color:var(--warn)}

.nv-rel li.danger .ic{color:var(--danger)}
.nv-state{margin:0;font-size:var(--fs-sm);color:var(--text-muted);display:flex;
  align-items:center;gap:var(--s-2)}
.nv-state::before{content:"";width:9px;height:9px;border-radius:50%;flex:none;
  background:var(--text-faint)}
.nv-state.ok::before{background:var(--ok)}
/* What sits behind the one obvious action. */
.fold>summary{cursor:pointer;color:var(--text-muted);font-size:var(--fs-sm);font-weight:560;
  min-height:var(--tap);display:flex;align-items:center;gap:var(--s-2);list-style:none}
.fold>summary::-webkit-details-marker{display:none}
.fold>summary::before{content:"";width:6px;height:6px;flex:none;
  border-right:1.6px solid var(--text-faint);border-bottom:1.6px solid var(--text-faint);
  transform:rotate(-45deg)}
.fold[open]>summary::before{transform:rotate(45deg)}
.fold>.stack{padding-top:var(--s-2)}
.fold .btn-row{flex-wrap:wrap}
/* A choice of rights: three levels, then the rights themselves. */
.rights .notice:empty{display:none}
.rights{display:flex;flex-direction:column;gap:var(--s-3)}
.levels{display:grid;gap:var(--s-2);grid-template-columns:repeat(auto-fit,minmax(min(180px,100%),1fr))}
.levels .check b{display:block}
.check .risk{display:inline-block;color:var(--danger);font-size:var(--fs-xs);font-weight:600}
.cap-pick{display:grid;gap:var(--s-2);grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr))}
/* A row the mode hides must not leave its gap: the column spaces what shows. */
.nv-block{display:flex;flex-direction:column;gap:var(--s-4);min-width:0}

/* -- the links, drawn ---------------------------------------------------- */
.nv-wires{width:100%;height:auto;display:block;overflow:visible}
.nv-wire{fill:none;stroke:var(--ok);stroke-linecap:round}
.nv-wire.warn{stroke:var(--warn)}
.nv-wire.idle{stroke:var(--text-faint);stroke-dasharray:5 5}
.nv-node{fill:var(--accent-soft);stroke:var(--accent)}
.nv-node.them{fill:var(--surface-2);stroke:var(--border-strong)}
.nv-glyph{fill:var(--accent);font:700 9px var(--mono)}
.nv-glyph.them{fill:var(--text-muted)}
.nv-cap{fill:var(--text-muted);font:500 9px var(--font)}
.nv-wire-label{fill:var(--text-muted);font:600 9px var(--font);
  font-variant-numeric:tabular-nums}

/* -- one row per link ---------------------------------------------------- */
.nv-links{display:flex;flex-direction:column;gap:var(--s-2)}
.nv-link{border:1px solid var(--border);border-radius:var(--r-md);
  background:var(--surface);overflow:hidden}
.nv-link>summary{display:flex;align-items:center;gap:var(--s-3);
  padding:var(--s-2) var(--s-3);cursor:pointer;min-height:var(--tap);
  font-size:var(--fs-sm);list-style:none}
.nv-link>summary::-webkit-details-marker{display:none}
.nv-link>summary:hover{background:var(--surface-2)}
.nv-link>summary .ic.turn{color:var(--text-muted)}
.nv-link .nv-scheme{flex:none;font:600 var(--fs-2xs)/1 var(--mono);
  text-transform:uppercase;letter-spacing:.05em;padding:4px 6px;
  border-radius:var(--r-sm);background:var(--surface-2);color:var(--text-muted)}
.nv-link .nv-where{flex:1 1 auto;min-width:0}
.nv-link .nv-num{flex:none;font-variant-numeric:tabular-nums;
  color:var(--text-muted);font-size:var(--fs-xs)}
.nv-link-body{padding:0 var(--s-3) var(--s-3);border-top:1px solid var(--border)}
.nv-link-body .kv{margin-top:var(--s-3)}

/* -- folds --------------------------------------------------------------- */
/* Sections that answer "and what about…" rather than "what is this": folded,
   because an address table nobody asked for is the reason the first version
   needed scrolling before it said anything. */
.nodeview details.card>summary{padding:var(--s-3) var(--s-4);font-size:var(--fs-sm)}
.nodeview details.card>.card-body{padding:var(--s-4)}
.nodeview details.card>summary .tail{margin-left:auto;color:var(--text-muted);
  font-weight:500;font-size:var(--fs-xs)}

/* -- speed test ---------------------------------------------------------- */
/* Its own block under the buttons, not a line in the status: a measurement is
   five numbers and a sentence, and a status line held one of them at a time
   until the next message replaced it. */
.nv-speed{border:1px solid var(--border);border-radius:var(--r-md);
  padding:var(--s-3) var(--s-4);display:flex;flex-direction:column;gap:var(--s-3);
  background:var(--surface-2)}
.nv-speed-head{display:flex;align-items:baseline;gap:var(--s-2);flex-wrap:wrap;
  font-size:var(--fs-sm)}
.nv-speed-head b{font-weight:620}
.nv-speed .stats{grid-template-columns:repeat(auto-fit,minmax(min(120px,100%),1fr))}
.nv-speed .stat{background:var(--surface)}
"""


# ---------------------------------------------------------------------------
# The view
# ---------------------------------------------------------------------------
# Loaded by every mount. `NODEVIEW.mount(container, id, options)` is the whole
# public surface; everything below it is private to this file.

JS = r"""
// ── one node, described ─────────────────────────────────────────────────────
// What a dial ended in: its words, and how bad it is. A Map, because the name
// comes from a node and `{}["constructor"]` is something.
const ADDRESS_STATES = new Map([
  ["in-use", ["node.address_in_use", "ok"]], ["connected", ["node.address_connected", "ok"]],
  ["timeout", ["node.address_timeout", "warn"]], ["refused", ["node.address_refused", "danger"]],
  ["no-answer", ["node.address_no_answer", "warn"]], ["untried", ["node.address_untried", ""]],
  ["advertised", ["node.address_advertised", "accent"]],
  ["invalid", ["node.address_invalid", "danger"]],
  ["no transport", ["node.address_no_transport", "danger"]],
  ["local only", ["node.address_local_only", "danger"]],
  ["wrong node", ["node.address_wrong_node", "danger"]],
  ["peer limit", ["node.address_peer_limit", "warn"]]]);
const addressState = (said) => {
  const known = ADDRESS_STATES.get(said);
  return known ? {text: t(known[0]), tone: known[1]} : {text: String(said || "—"), tone: ""};
};
const listOf = (value) => (Array.isArray(value) ? value : [])
  .filter((entry) => typeof entry === "string" || typeof entry === "number").map(String);

// ---- rights ----------------------------------------------------------------
// A grant is a list of rights, and that is what travels and what is stored. What
// a person reads is a level: three lists with a name. A grant that is none of
// them is "customised", never rounded to the nearest one.
//
// Written once, for this sheet and for the fleet page. `said` is the fleet app's
// answer (its snapshot, or `fleet.relation`): the lists (`levels`) and what each
// right weighs (`capabilities[].level`) are its to say, and these are the same
// for one too old to say them.
const RIGHT_LEVELS = [
  {name:"see", caps:["status", "logs", "links"], label:"fleet.level_see", does:"fleet.level_see_does"},
  {name:"maintain", caps:["status", "logs", "links", "invite", "update", "scan", "manage"],
   label:"fleet.level_maintain", does:"fleet.level_maintain_does"},
  {name:"full", caps:["full"], label:"fleet.level_full", does:"fleet.level_full_does"},
];
// The whole machine, under its own name or a smaller one: a terminal, the docker
// socket, a program installed as an administrator, and the say over whose code
// runs each lead to the rest.
const HEAVY_RIGHTS = ["shell", "docker", "provision", "govern", "full"];
// A right this page has no words for is shown under its own name, with what the
// console says of it.
const RIGHTS = {
  status:["fleet.right_status", "fleet.right_status_does"],
  logs:["fleet.logs", "fleet.right_logs_does"],
  links:["fleet.right_links", "fleet.right_links_does"],
  invite:["fleet.right_invite", "fleet.right_invite_does"],
  update:["fleet.right_update", "fleet.right_update_does"],
  scan:["fleet.right_scan", "fleet.right_scan_does"],
  provision:["fleet.right_provision", "fleet.right_provision_does"],
  shell:["term.terminal", "fleet.right_shell_does"],
  docker:["", "fleet.right_docker_does"],          // a name, and not a word
  manage:["fleet.right_manage", "fleet.right_manage_does"],
  govern:["fleet.right_govern", "fleet.right_govern_does"],
  passwordless:["fleet.right_passwordless", "fleet.right_passwordless_does"],
  apps:["fleet.right_apps", "fleet.right_apps_does"],
  full:["fleet.level_full", "fleet.level_full_does"],
};
// A word a machine sent is looked up through here: only our own entries count, or
// one named `constructor` finds something nobody wrote.
const known = (table, word) => Object.prototype.hasOwnProperty.call(table, word);
const capabilitiesOf = (said) => ((said && Array.isArray(said.capabilities)) ? said.capabilities : [])
  .filter((entry) => entry && typeof entry.name === "string" && entry.name);
function rightLevels(said){
  const lists = (said && said.levels) || {};
  return RIGHT_LEVELS.map((level) => {
    const caps = known(lists, level.name) ? listOf(lists[level.name]) : [];
    return caps.length ? Object.assign({}, level, {caps}) : level;
  });
}
function heavyRights(said){
  const weighed = capabilitiesOf(said).filter((entry) => entry.level);
  return weighed.length ? weighed.filter((entry) => entry.level === "full").map((entry) => entry.name)
                        : HEAVY_RIGHTS;
}
const rightName = (cap) => cap === "docker" ? "Docker" : known(RIGHTS, cap) ? t(RIGHTS[cap][0]) : String(cap);
const rightNames = (caps) => listOf(caps).map(rightName).join(", ");
// The level a list of rights *is*, or none of them.
function levelOf(caps, said){
  const held = listOf(caps), all = rightLevels(said);
  if(held.includes("full")) return all[2];
  return all.find((level) => level.caps.length === held.length &&
    level.caps.every((cap) => held.includes(cap))) || null;
}
// The level it *amounts to*: the highest any right in it reaches, and one this
// page has never heard of reaches the top until somebody says otherwise.
function rightLevel(caps, said){
  const held = listOf(caps), all = rightLevels(said), heavy = heavyRights(said);
  if(!held.length) return "";
  if(held.every((cap) => all[0].caps.includes(cap))) return "see";
  return held.some((cap) => heavy.includes(cap) || !known(RIGHTS, cap)) ? "full" : "maintain";
}
// The picker: three levels, and the rights themselves behind "Customise". What
// is ticked is the answer — a level only ticks for you — so the two cannot
// disagree. `offered` is the rights there are to choose from; a level that needs
// one that is not among them is shown and cannot be taken.
let PICKERS = 0;
function rightsPicker(box, checked, said, offered){
  const all = rightLevels(said), heavy = heavyRights(said).filter((cap) => cap !== "full");
  const names = offered ? listOf(offered) : capabilitiesOf(said).map((entry) => entry.name);
  const does = (cap) => known(RIGHTS, cap) ? t(RIGHTS[cap][1])
    : String((capabilitiesOf(said).find((entry) => entry.name === cap) || {}).description || "");
  const group = "level-" + (++PICKERS);
  box.innerHTML = '<div class="levels" role="radiogroup" aria-label="' + esc(t("fleet.level")) + '">' +
    all.map((level) => '<label class="check card-like"><input type="radio" name="' + group +
      '" value="' + level.name + '"' + (level.caps.every((cap) => names.includes(cap)) ? "" : " disabled") +
      "><span><b>" + esc(t(level.label)) + "</b>" + esc(t(level.does)) + "</span></label>").join("") +
    '</div><details class="fold"><summary>' + esc(t("fleet.customise")) + '</summary><div class="cap-pick">' +
    names.map((cap) => '<label class="check card-like" title="' + esc(cap) + '">' +
      '<input type="checkbox" value="' + esc(cap) + '"' +
      (listOf(checked).includes(cap) ? " checked" : "") + "><span><b>" + esc(rightName(cap)) +
      "</b><br>" + esc(does(cap)) + (heavy.includes(cap)
        ? '<br><span class="risk">' + esc(t("fleet.same_as_full")) + "</span>" : "") +
      "</span></label>").join("") + '</div></details><div class="notice danger"></div>';
  const paint = () => {
    const held = capsOf(box), level = levelOf(held, said);
    $$('input[type="radio"]', box).forEach((radio) => { radio.checked = !!level && radio.value === level.name; });
    const risky = heavy.filter((cap) => held.includes(cap));
    box.querySelector(".notice").textContent = held.includes("full") ? t("fleet.full_control_warning")
      : risky.length ? t("fleet.these_are_full_control", {rights: rightNames(risky)}) : "";
    if(held.length && !level) box.querySelector(".fold").open = true;
  };
  box.onchange = (event) => {
    if(event.target.type === "radio"){
      const level = all.find((entry) => entry.name === event.target.value);
      $$('input[type="checkbox"]', box).forEach((tick) => {
        tick.checked = !!level && level.caps.includes(tick.value);
      });
    }
    paint();
  };
  paint();
}
function capsOf(container){
  return $$('input[type="checkbox"]:checked', container).map((input) => input.value);
}
// A number a node sent, or `null`. Everything drawn into markup or computed
// with goes through here: a counter that arrives as text would otherwise be
// glued to the next one, or be markup. `plain` is the same for a value shown as
// it came: `patchValues` takes `{html}` for markup, and an answer may be that.
const plain = (value) => value == null || typeof value === "object" ? "—" : String(value);
const num = (value) => typeof value === "number" && Number.isFinite(value) ? value : null;
const bytesOf = (link) => {
  const counters = (link.link || {}).counters || link.counters || {};
  return {received: num(counters.bytes_in) || 0, sent: num(counters.bytes_out) || 0};
};
const lossOf = (link) => {
  const loss = num(((link.link || {}).quality || {}).loss);
  return loss == null ? null : Math.round(loss * 100);
};
// Above this share of probes lost, a link is drawn as troubled rather than
// merely slow. One in ten is where a human starts noticing.
const LOSS_TROUBLE = 0.1;
// Links drawn as wires. Past this the picture stops being a picture; the list
// below it still carries every one of them.
const MAX_WIRES = 6;

// An invitation another machine made for us, on this page and on fleet's: which
// kind to ask for, and what came back. Shown once: nothing here keeps it.
const inviteForms = (id) =>
  '<label class="field"><span data-i18n="fleet.which_invitation">Kind of invitation</span>' +
  '<select id="' + id + '">' + ["short", "long"].map((form) => '<option value="' + form + '">' +
    esc(t("invite." + form)) + "</option>").join("") + "</select></label>";
// Why a machine could make none: a key this page has a sentence for, or its own.
const noInvitationKey = (said) => ["invite.why.", "net.why."].map((family) => family + ((said || {}).why || ""))
  .find((name) => STRINGS[name] != null);
const noInvitationFor = (said) => noInvitationKey(said) !== undefined;
const noInvitationText = (who, said) => t("fleet.invite_refused", {who,
  reason: noInvitationFor(said) ? t(noInvitationKey(said)) : String(said.error || t("common.unknown"))});
function inviteHTML(invite){
  const short = invite.form !== "long", text = String(invite.text || "");
  return (short ? '<p class="invite-code mono">' + esc(text) + "</p>"
    : '<textarea class="mono" rows="4" readonly aria-label="' + esc(t("invite.long")) + '">' +
      esc(text) + "</textarea>") +
    '<div class="btn-row"><button type="button" data-invite-copy="' + esc(text) +
    '" data-i18n="common.copy">Copy</button></div><p class="muted small">' +
    esc(t(short ? "fleet.code_shown_once" : "fleet.text_shown_once")) + "</p>" +
    qrHTML(invite.qr_svg);
}
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-invite-copy]");
  if(button) copyText(button.dataset.inviteCopy);
});

const NODEVIEW = {
  // What the app API says is reachable right now, read once per mount.
  apps: {},
  // Whose point of view this view takes. A mount inside a local app (chat's
  // panel, fleet's sheet) asks *this* node about the identity on screen, even
  // while the console is driving another one: "what is my link to this person"
  // is a different question depending on who "my" is, and answering it from the
  // wrong machine gives a confidently wrong answer rather than an error.
  here: false,
  // The mount that is open, so a change on the mesh can repaint it.
  current: null,
  // One repaint of this card is five requests — two scopes of the node list,
  // the state, and what chat and fleet make of the identity. The stream's frame
  // bounds events at ten a second, which would be fifty calls a second here, so
  // the card keeps a floor of its own on top of it. Half a second is under what
  // anybody reads as a delay and an order of magnitude off the cost.
  REREAD_FLOOR: 500,
  reread: null,
  lastRead: 0,
  // Set when the next repaint has to re-ask the apps as well as the node.
  deep: false,
  // The last speed test per node id, kept so a repaint that rebuilds the card
  // draws it again rather than losing it — and the one running, if any.
  speed: {},
  speedTimer: null,

  // Every call this view makes goes through one of these two, so a mount
  // cannot half follow the context. `op` is the control plane — what this view
  // asks of a node — and `ask` is the routes that have not moved onto it yet
  // (`Docs/Architecture/control-plane.md`).
  ask(path, method, body){
    return apiJson(path, method, body, {local:this.here});
  },

  op(name, params){
    return CHANNEL.call(name, params, {local:this.here});
  },

  // Everything this view is holding, dropped — and picked up again for
  // whatever is still on screen. (`forget` further down is a different verb:
  // it drops a *node* from the routing table.)
  reset(){
    this.apps = {};
    // A measurement belongs to the link it loaded, and that link was the node
    // we just left's. Nothing of it describes the one we arrived on.
    this.speed = {};
    if(this.speedTimer){ clearInterval(this.speedTimer); this.speedTimer = null; }
    const held = this.current;
    this.current = null;
    if(this.reread){ clearTimeout(this.reread); this.reread = null; }
    this.lastRead = 0;
    this.deep = false;
    const element = held && held.element;
    const dialog = element && element.closest && element.closest("dialog");
    // A card inside a dialog nobody has open is not on screen, and re-reading
    // it would be a call to the new machine for a panel nobody is looking at.
    const shown = element && element.isConnected && !(dialog && !dialog.open);
    if(shown) this.mount(element, held.id, held.options).catch(() => {});
  },

  async catalogue(){
    try{
      // What the apps on the node being driven offer *this* caller: an app
      // that is not running, or one whose author did not let an operation be
      // driven from a distance, is simply not in the answer.
      const data = await this.op("apps.catalogue");
      const out = {};
      (data.apps || []).forEach((entry) => { out[entry.app] = entry.operations; });
      this.apps = out;
    }catch(_){}        // no answer is not "no app": what was known stays
    // And what the node itself exposes to whoever is driving it. Not every
    // operation reaches a remote console — dialling a node's addresses back
    // takes longer than the relay carries — so the buttons for those are not
    // drawn rather than drawn and refused (`src/control/plane.py`).
    if(!this.here) await CHANNEL.operations();
    return this.apps;
  },

  has(app, op){
    return (this.apps[app] || []).some((entry) => entry.name === op);
  },

  async call(app, op, args){
    const data = await this.op("apps.call", {app, op, args: args || {}});
    return data.result || {};
  },

  // -- gathering ------------------------------------------------------------
  // Everything the view needs, from the endpoints that already exist. A node
  // this console has never heard of still renders: the identity is real, the
  // rest is simply empty.
  //
  // `node.list` with scope "active" answers one row **per link**, and a node
  // may hold several. Taking the first and calling it "the link" is what made a
  // node reached over tcp *and* udp look like a node reached over tcp.
  async facts(id, selfId, seed, keep){
    const rows = async (scope) => {
      try{
        const data = await this.op("node.list",
                                   {scope, query:id, limit:20, offset:0});
        return (data.items || []).filter((item) => item.id === id);
      }catch(error){
        if(isStale(error)) throw error;
        return [];
      }
    };
    // `keep` is the previous read's routing-table row, handed back on the
    // cadence. Every number that moves — latency, jitter, loss, what the link
    // has carried, how long it has been up — is in the *active* rows; the
    // address book and the identity key are not, and asking for them again
    // every two seconds doubles what an open card costs for nothing. A
    // structural change re-reads both.
    let known = keep || [], active = [];
    if(id !== selfId){
      const answers = await Promise.all(
        [rows("active").catch(() => [])].concat(
          keep ? [] : [rows("known").catch(() => [])]));
      active = answers[0];
      if(!keep) known = answers[1];
    }
    const view = Object.assign({}, known[0] || {}, active[0] || {}, seed || {}, {id});
    view.self = view.self || id === selfId;
    view.direct = active.length > 0;
    view.knownHere = known.length > 0;
    view.links = active;
    view.known = known;          // handed to the next cadence read as `keep`
    view.addresses = this.addressRows(known, active);
    // This node has no entry in its own routing table, so its addresses are the
    // ones it advertises. Without this the card said "no address is advertised
    // for this node" about the node doing the advertising.
    if(view.self) view.addresses = await this.ownAddresses();
    return view;
  },

  async ownAddresses(){
    try{
      const data = await this.op("node.state");
      return (data.advertised || []).map((uri) => ({uri, outcome:"advertised"}));
    }catch(_){ return []; }
  },

  // One row per address, from every link and from the routing table. The live
  // one wins: an address carrying traffic right now is "in use" whatever it did
  // last week, and it is the row somebody is looking for.
  addressRows(known, active){
    const seen = new Map();
    const consider = (row) => {
      if(!row || !row.uri) return;
      const held = seen.get(row.uri);
      if(!held || row.outcome === "in-use") seen.set(row.uri, row);
    };
    (known[0] ? known[0].address_status || [] : []).forEach(consider);
    active.forEach((link) => (link.address_status || []).forEach(consider));
    if(!seen.size)
      ((known[0] || active[0] || {}).addresses || [])
        .forEach((uri) => consider({uri, outcome:"untried"}));
    return [...seen.values()];
  },

  async extras(id, self, pseudo){
    const out = {chat:null, fleet:null, contacts:null, packages:[], lookalike:""};
    // What this machine publishes is asked of every node, its own included: a
    // node that published its own code is exactly the one an operator wants to
    // see it on. Answered from what this node already holds — the button below
    // is what spends a round of queries on the network.
    try{ out.packages = await PACKAGES.forNode(id, false); }catch(_){}
    if(self) return out;
    const jobs = [];
    if(this.has("chat", "peer"))
      jobs.push(this.call("chat", "peer", {node:id})
                    .then((value) => { out.chat = value; }).catch(() => {}));
    // Whether somebody is in the address books is the contacts app's answer, not
    // chat's: chat only keeps a copy of it, and only where it was allowed to.
    if(this.has("contacts", "find"))
      jobs.push(this.call("contacts", "find", {node:id})
                    .then((value) => { out.contacts = value; }).catch(() => {}));
    if(this.has("fleet", "relation"))
      jobs.push(this.call("fleet", "relation", {node:id})
                    .then((value) => { out.fleet = value; }).catch(() => {}));
    // Somebody else in the address books goes by the name this one gives itself.
    if(pseudo && this.has("contacts", "search"))
      jobs.push(this.call("contacts", "search", {query:pseudo, limit:20})
                    .then((value) => { out.lookalike = this.lookalike(id, pseudo, value); })
                    .catch(() => {}));
    await Promise.all(jobs);
    if(this.saved(out)) out.lookalike = "";
    return out;
  },

  // The contact wearing this name that does *not* answer to this node, or "".
  // Compared the way the node compares names: no case, no accents.
  lookalike(id, pseudo, found){
    const fold = (text) => String(text || "").normalize("NFD")
      .replace(/\p{Mn}/gu, "").toLowerCase().trim();
    const same = ((found || {}).contacts || []).find((row) => row &&
      fold(row.name) === fold(pseudo) &&
      !(row.nodes || []).some((node) => node && node.id === id));
    return same ? String(same.name) : "";
  },

  // In the address books, as the contacts app says; chat's own copy of that
  // answer only where the contacts app is not running to ask.
  saved(extras){
    if(extras.contacts) return (extras.contacts.contacts || []).length > 0;
    return !!(extras.chat && extras.chat.contact);
  },

  // What this person calls it, else what it calls itself, else its identifier.
  nameOf(view, extras){
    const held = ((extras.contacts || {}).contacts || [])[0];
    return String((held && held.name) || view.pseudo || shortId(view.id));
  },

  // -- drawing --------------------------------------------------------------
  // Drawn once, then written into. This card repaints every tick, and rewriting
  // its markup shut every fold the reader had opened, dropped what they were
  // selecting, and moved the row under their finger. So the *shape* — which
  // links exist, which buttons are drawn, which addresses are listed — decides
  // whether anything is rebuilt, and the numbers are patched into the markup
  // that is already there. See `paintLive` in the design system.

  render(view, extras, options){
    return '<div class="nodeview">' +
      this.headerHTML(view, extras) +
      this.relationHTML(view, extras, options) +
      this.actionsHTML(view, extras, options) +
      '<p class="msg" data-nv-status role="status"></p>' +
      '<div class="nv-block only-expert">' +
      '<div data-nv-speed>' + this.speedHTML(view.id) + "</div>" +
      this.linksHTML(view) +
      this.packagesHTML(view, extras) +
      this.foldHTML(t("node.addresses"), this.addressHTML(view), this.addressCount(view)) +
      this.foldHTML(t("node.identity_and_session"), this.identityHTML(view), "") +
      "</div></div>";
  },

  // Everything the markup is built from, and nothing that merely fills it.
  // A link appearing changes this; its latency does not.
  shape(view, extras, options){
    const chat = extras.chat || {}, fleet = extras.fleet || {};
    return JSON.stringify([
      view.id, view.self, view.direct, view.knownHere, view.has_key, view.pseudo,
      this.nameOf(view, extras), extras.lookalike,
      view.links.map((link) => this.linkKey(link)),
      view.addresses.map((row) => row.uri),
      (extras.packages || []).map(
        (row) => row.id + ":" + row.version + ":" + (row.published ? "p" : "s")),
      (options.hide || []), !!extras.chat, this.saved(extras), !!chat.seen,
      num(chat.unread), !!extras.fleet, !!fleet.managed, !!fleet.operator,
      (fleet.caps || []), (fleet.operator_caps || []),
      !!fleet.waiting_on_them, !!fleet.waiting_on_us, (fleet.asked_caps || []),
    ]);
  },

  // One link, named by what does not change while it is up. Two links on one
  // scheme are told apart by their endpoint.
  linkKey(link){
    const detail = link.link || {};
    return (detail.scheme || link.transport || "?") + "|" +
           (detail.remote || detail.dialled || "");
  },

  // What gets written into that markup on every tick.
  values(view, extras){
    const out = {};
    const ms = (value) => num(value) == null ? "—" : fmtNum(value) + " ms";
    if(!view.self && view.links.length){
      const best = this.bestLink(view);
      const quality = (best.link || {}).quality || {};
      const loss = lossOf(best);
      const carried = view.links.reduce((sum, link) =>
        sum + bytesOf(link).received + bytesOf(link).sent, 0);
      out["glance:rtt"] = ms(best.rtt_ms);
      out["glance:jitter"] = ms(quality.jitter_ms);
      out["glance:loss"] = loss == null ? "—" : loss + "%";
      out["glance:carried"] = carried ? fmtBytes(carried) : "—";
      out["glance:spark"] = {html: sparkHTML(
        (Array.isArray(quality.samples_ms) ? quality.samples_ms : []).map(num))};
      // The wires are a drawing, so they are replaced whole rather than
      // patched — an SVG holds no fold, no selection and no focus.
      out.wires = {html: this.wiresHTML(view)};
    }
    view.links.forEach((link, index) => {
      const key = "link:" + index;
      const detail = link.link || {};
      const probes = num((detail.quality || {}).probes);
      const loss = lossOf(link), bytes = bytesOf(link);
      out[key + ":rtt"] = ms(link.rtt_ms);
      out[key + ":up"] = fmtDuration(num(detail.since));
      out[key + ":carried"] = t("node.received_and_sent", {
        total: fmtBytes(bytes.received + bytes.sent),
        received: fmtBytes(bytes.received), sent: fmtBytes(bytes.sent)});
      out[key + ":probes"] = !probes ? t("node.none_yet")
        : loss == null ? fmtNum(probes)
        : t("node.probes_and_lost", {probes: fmtNum(probes), loss});
      out[key + ":malformed"] = plain(detail.malformed);
      Object.entries(detail.stats || {}).slice(0, 16).forEach(([name, value], at) => {
        out[key + ":stat:" + at] = typeof value === "boolean" ? t(value ? "console.yes" : "console.no")
          : name === "profile" && value === "default" ? t("link_stat.profile_default") : plain(value);
      });
    });
    view.addresses.forEach((row, index) => {
      const key = "address:" + index;
      out[key + ":state"] = addressState(row.outcome);
      out[key + ":detail"] = row.detail ? plain(saidIn(row, "detail")) : "";
      out[key + ":tried"] = num(row.ago) == null ? "—"
        : fmtAgo(row.ago) + (num(row.ms) == null ? "" : " · " + ms(row.ms));
    });
    out.seen = num(view.seen_ago) == null ? t("node.right_now") : fmtAgo(view.seen_ago);
    return out;
  },

  // Which machine this is, and how it stands, in one sentence. The identifier
  // is always there: a name is never proof of who this is.
  headerHTML(view, extras){
    const name = this.nameOf(view, extras);
    const state = view.self ? "node.state_self" : view.direct ? "node.state_connected"
      : view.knownHere ? "node.state_not_connected" : "node.state_through_others";
    return '<header class="nv-head"><span class="nv-mark" aria-hidden="true">' +
      esc(name.trim().slice(0, 2).toUpperCase()) + "</span>" +
      '<div class="grow"><div class="nv-title">' + esc(name) + "</div>" +
      '<p class="nv-state' + (view.self || view.direct ? " ok" : "") + '">' +
      esc(t(state)) + "</p>" +
      '<div class="nv-sub only-expert">' +
      (view.links.length ? badge(t("node.over", {media: this.schemes(view).join(" + ")}), "ok") : "") +
      (view.has_key === false ? badge(t("node.no_identity_key"), "warn") : "") +
      "</div></div>" +
      this.menuHTML(view, extras) + "</header>" +
      '<div class="copyable nv-id"><code class="mono" data-nv-id>' + esc(view.id) +
      '</code><button class="sm" data-nv-act="copy">' + esc(t("common.copy")) + "</button></div>";
  },

  // What the two are to each other, in sentences. The two fleet directions are
  // independent — holding rights over a machine says nothing about what it
  // holds over this one — so they are two lines, never one summary.
  relationHTML(view, extras, options){
    const hide = options.hide || [];
    const chat = extras.chat, fleet = extras.fleet;
    const lines = [];
    const say = (name, text, tone, more) =>
      lines.push('<li' + (tone ? ' class="' + tone + '"' : "") + ">" +
                 icon(name) + "<span>" + esc(text) + (more || "") + "</span></li>");
    const rights = (caps) => '<span class="only-expert tiny muted"> ' +
      esc(t("node.rights_listed", {rights: rightNames(caps)})) + "</span>";
    if(extras.lookalike)
      say("person", t("node.same_name_as_a_contact", {name: extras.lookalike}), "danger");
    if(this.saved(extras)) say("person", t("node.in_your_contacts"));
    else if(chat && chat.seen) say("person", t("node.seen_in_chat"));
    if(view.pseudo && !view.self && this.nameOf(view, extras) !== view.pseudo)
      say("person", t("node.it_calls_itself", {name: view.pseudo}));
    if(chat && num(chat.unread)) say("send", plural(chat.unread, "unread message"));

    if(fleet && hide.indexOf("fleet") < 0){
      const held = rightLevel(fleet.caps, fleet), holds = rightLevel(fleet.operator_caps, fleet);
      if(fleet.managed && held)
        say("server", t(held === "see" ? "node.you_can_see_it"
          : held === "maintain" ? "node.you_can_maintain_it" : "node.you_control_it"),
          "", rights(fleet.caps));
      if(fleet.operator && holds)
        say("server", t(holds === "see" ? "node.it_can_see_this_machine"
          : holds === "maintain" ? "node.it_can_maintain_this_machine"
          : "node.it_controls_this_machine"), "warn", rights(fleet.operator_caps));
      if(fleet.waiting_on_them)
        say("server", t("node.waiting_for_them"), "", rights(fleet.asked_caps));
      if(fleet.waiting_on_us) say("server", t("node.waiting_for_you"), "warn");
      // What this console *collects* from it, which is a different sentence
      // from what it is allowed to ask of it.
      if(fleet.logs) lines.push('<li class="only-expert">' + icon("gauge") +
        "<span>" + this.logsSentence(fleet.logs) + "</span></li>");
    }
    return lines.length ? '<ul class="nv-rel">' + lines.join("") + "</ul>" : "";
  },

  // One control and what it holds. A policy this page has never heard of still
  // renders, because the list comes back with the answer.
  logsSentence(logs){
    const words = {always: t("node.log_always"), active: t("node.log_while_open"),
                   never: t("node.log_never")};
    const said = (name) => Object.prototype.hasOwnProperty.call(words, name) ? words[name] : name;
    return '<label>' + esc(t("node.keep_its_log_here")) + ' <select class="sm" data-nv-logs>' +
      listOf(logs.policies).map((name) =>
        '<option value="' + esc(name) + '"' +
        (logs.policy === name ? " selected" : "") + ">" +
        esc(said(name)) + "</option>").join("") + '</select></label> <span class="muted">' +
      esc(num(logs.records) ? plural(logs.records, "line") : t("node.nothing_kept_yet")) +
      (logs.following ? " · " + esc(t("node.following_now")) : "") + "</span>";
  },

  schemes(view){
    return [...new Set(view.links.map((link) =>
      (link.link || {}).scheme || link.transport || "?"))];
  },

  // Four actions, always in the same place: message, manage, test, forget. The
  // rest goes behind the ⋯.
  actionsHTML(view, extras, options){
    const button = (act, text, more) => '<button data-nv-act="' + act + '"' + (more || "") + ">" +
      text + "</button>";
    if(view.self)
      return '<div class="btn-row">' + button("refresh", esc(t("common.refresh"))) + "</div>";
    const hide = options.hide || [];
    const chat = extras.chat, fleet = extras.fleet;
    const buttons = [];
    if(chat && hide.indexOf("chat") < 0)
      buttons.push('<button class="primary" data-nv-act="message">' + esc(t("node.message")) +
        (num(chat.unread) ? " " + badge(chat.unread, "danger") : "") + "</button>");
    if(fleet && hide.indexOf("fleet") < 0){
      if(fleet.managed)
        buttons.push('<button data-nv-act="fleet">' + esc(t("node.manage")) + "</button>");
      else if(fleet.waiting_on_them)
        buttons.push("<button disabled>" + esc(t("node.access_requested")) + "</button>");
      else buttons.push(button("enrol", esc(t("node.ask_to_manage"))));
    }
    buttons.push('<button data-nv-act="ping">' + icon("pulse") + esc(t("node.test")) + "</button>");
    // Only where there is a link to load: with no direct link this could only
    // ever answer "no", and the node says so first (`node.console_speedtest`).
    if(view.connected && CHANNEL.has("node.speedtest"))
      buttons.push('<button class="only-expert" data-nv-act="speedtest">' + icon("gauge") +
                   esc(t("node.speed_test")) + "</button>");
    buttons.push('<button class="danger" data-nv-act="forget">' + esc(t("node.forget")) + "</button>");
    return '<div class="btn-row">' + buttons.join("") + "</div>";
  },

  // Secondary actions only: what goes behind a ⋯ is what people would otherwise
  // never find, so nothing they need often is put here.
  menuHTML(view, extras){
    // Nothing to hide behind a ⋯ for this node's own card: the id has its own
    // copy button, and a one-item menu is a button with a lid on.
    if(view.self) return "";
    const fleet = extras.fleet;
    const items = [];
    const item = (act, glyph, text, more) => items.push('<button class="item' + (more || "") +
      '" data-nv-act="' + act + '" data-menu-close>' + icon(glyph) + esc(text) + "</button>");
    if(this.has("contacts", "add") && !this.saved(extras))
      item("contact", "person", t("node.add_to_contacts"));
    item("window", "window", t("node.open_in_its_own_window"));
    if(fleet && fleet.managed && (fleet.allows || []).indexOf("invite") >= 0)
      items.push('<button class="item" data-nv-act="invite" data-menu-close>' +
                 icon("send") + esc(t("node.invite_title")) + "</button>");
    if(view.addresses.length)
      items.push('<button class="item only-expert" data-nv-act="retry-all" data-menu-close>' +
                 icon("pulse") + esc(t("node.retry_every_address")) + "</button>");
    return '<div class="menu-wrap"><button class="icon" data-menu="nv-menu" ' +
      'aria-haspopup="true" aria-expanded="false" aria-label="' + esc(t("node.more_actions")) + '">' +
      icon("dots") + "</button>" +
      '<div id="nv-menu" class="menu" role="region" hidden aria-label="' +
      esc(t("node.node_actions")) + '">' + items.join("") + "</div></div>";
  },

  // -- the links ------------------------------------------------------------
  linksHTML(view){
    if(view.self) return "";
    if(!view.links.length)
      return '<div class="card"><div class="card-body">' +
        emptyHTML(t("node.no_link"),
          t(view.knownHere ? "node.retry_an_address" : "node.travels_through_the_mesh")) +
        "</div></div>";
    return '<article class="card"><div class="card-head"><div class="grow">' +
      "<h2>" + esc(plural(view.links.length, "link")) + "</h2>" +
      '<div class="sub">' + esc(this.schemes(view).join(" · ")) + "</div></div></div>" +
      '<div class="card-body"><div data-v="wires"></div>' + this.glanceHTML(view) +
      '<div class="nv-links">' +
      view.links.map((link, index) => this.linkHTML(link, index)).join("") +
      "</div></div></article>";
  },

  // The links as one picture rather than as a list of rows: one wire per link,
  // thicker with what it carries, amber when it is losing probes, its latency
  // written on it. A node reached two ways is the normal case here, and a table
  // never showed that as a shape.
  wiresHTML(view){
    const links = view.links.slice(0, MAX_WIRES);
    const rows = links.length;
    const height = 62 + Math.max(0, rows - 1) * 22;
    const mid = height / 2;
    const carried = links.map((link) => bytesOf(link).received + bytesOf(link).sent);
    const busiest = Math.max(1, ...carried);
    const wires = links.map((link, index) => {
      const loss = lossOf(link), rtt = num(link.rtt_ms);
      const apex = mid + (index - (rows - 1) / 2) * 22;
      const control = 2 * apex - mid;
      // Two to six pixels: enough that the busy wire reads as the busy one,
      // never so much that a quiet link disappears.
      const width = (2 + 4 * Math.min(1, carried[index] / busiest)).toFixed(1);
      const troubled = loss != null && loss >= LOSS_TROUBLE * 100;
      const tone = troubled ? " warn" : (rtt == null ? " idle" : "");
      const label = (link.link || {}).scheme || link.transport || "?";
      // The colour says it too, and colour is never the only signal: a wire
      // drawn amber has to read as amber in words as well.
      const latency = (rtt == null ? "" : " · " + fmtNum(rtt) + " ms") +
        (troubled ? " · " + t("node.percent_lost", {loss}) : "");
      return '<path class="nv-wire' + tone + '" stroke-width="' + width + '" d="M46 ' +
        mid.toFixed(1) + " Q160 " + control.toFixed(1) + " 274 " + mid.toFixed(1) + '"/>' +
        '<text class="nv-wire-label" x="160" y="' + (apex - 5).toFixed(1) +
        '" text-anchor="middle">' + esc(label + latency) + "</text>";
    }).join("");
    const hidden = view.links.length - links.length;
    return '<svg class="nv-wires" viewBox="0 0 320 ' + height +
      '" role="img" aria-label="' +
      esc(plural(view.links.length, "link")) + '">' + wires +
      '<circle class="nv-node" cx="32" cy="' + mid + '" r="13"/>' +
      '<text class="nv-glyph" x="32" y="' + (mid + 3) + '" text-anchor="middle">NM</text>' +
      '<text class="nv-cap" x="32" y="' + (height - 5) + '" text-anchor="middle">' + esc(t("node.here")) + "</text>" +
      '<circle class="nv-node them" cx="288" cy="' + mid + '" r="13"/>' +
      '<text class="nv-glyph them" x="288" y="' + (mid + 3) + '" text-anchor="middle">' +
      esc((view.pseudo || shortId(view.id)).trim().slice(0, 2).toUpperCase()) + "</text>" +
      '<text class="nv-cap" x="288" y="' + (height - 5) + '" text-anchor="middle">' +
      esc(shortId(view.id)) + "</text>" +
      (hidden > 0 ? '<text class="nv-cap" x="160" y="' + (height - 5) +
        '" text-anchor="middle">' + esc(t("node.more_below", {count: hidden})) + "</text>" : "") +
      "</svg>";
  },

  // The four numbers that say whether this is any good, before any of the
  // detail. One round trip cannot tell a steady link from a flapping one, which
  // is why the spread is beside it rather than behind a fold.
  glanceHTML(view){
    const best = this.bestLink(view);
    if(!best) return "";
    const loss = lossOf(best);
    // The numbers are written in afterwards (`values`), so the cells here are
    // empty slots. `patchValues` sets them as text, never as markup, which is
    // the same guarantee `esc()` gave: under a remote context these come
    // verbatim from *another* node's console and are network input.
    const cell = (key, label, extra) =>
      '<div class="stat sm"><span class="v" data-v="glance:' + key +
      '"></span><span class="k">' + esc(label) + "</span>" + (extra || "") + "</div>";
    return '<div class="stats">' +
      cell("rtt", t("node.round_trip"),
           '<div data-v="glance:spark"' +
           ((loss != null && loss >= 10) ? ' class="spark warn"' : "") + "></div>") +
      cell("jitter", t("node.jitter")) +
      cell("loss", t("node.probes_lost")) +
      cell("carried", t("node.carried")) +
      "</div>";
  },

  // The yardstick is the fastest link, and its spread is the one worth showing:
  // the jitter of a link nobody is using answers no question.
  bestLink(view){
    let best = null;
    view.links.forEach((link) => {
      if(num(link.rtt_ms) == null) return;
      if(best == null || link.rtt_ms < best.rtt_ms) best = link;
    });
    return best || view.links[0] || null;
  },

  linkHTML(link, index){
    const detail = link.link || {};
    const key = "link:" + index;
    const slot = (name) => '<span data-v="' + esc(key + ":" + name) + '"></span>';
    const mono = (value) => value ? '<span class="mono">' + esc(value) + "</span>" : "—";
    const outbound = detail.direction ? detail.direction === "outbound" : link.is_client_side;
    const rows = [
      [t("node.direction"), esc(t(outbound ? "node.outbound" : "node.inbound"))],
      [t("node.up_for"), slot("up")],
      [t("node.local_address"), mono(detail.local)],
      [t("node.remote_address"), mono(detail.remote)],
    ];
    if(detail.dialled && detail.dialled !== detail.remote)
      rows.push([t("node.dialled"), mono(detail.dialled)]);
    rows.push([t("node.carried"), slot("carried")]);
    rows.push([t("node.probes"), slot("probes")]);
    rows.push([t("node.malformed_input"), slot("malformed")]);
    // Whatever the medium chose to report. This view does not know what a
    // retransmit or an SNR is — it renders the names it is given, in the
    // reader's language for the media that ship here.
    Object.keys(detail.stats || {}).slice(0, 16).forEach((name, at) =>
      rows.push([wordsOr("link_stat." + keyPart(name), name), slot("stat:" + at)]));
    const where = detail.remote || detail.dialled || link.transport || "—";
    return '<details class="nv-link"><summary>' +
      icon("chevron", "", "turn") +
      '<span class="nv-scheme">' + esc(detail.scheme || link.transport || "?") + "</span>" +
      '<span class="nv-where mono truncate">' + esc(where) + "</span>" +
      '<span class="nv-num" data-v="' + key + ':rtt"></span>' +
      '<span class="nv-num" data-v="' + key + ':up"></span></summary>' +
      '<div class="nv-link-body"><dl class="kv">' + rows.map(([name, value]) =>
        "<dt>" + esc(name) + "</dt><dd>" + value + "</dd>").join("") +
      "</dl></div></details>";
  },

  // -- the folds ------------------------------------------------------------
  // A fold with a count in its summary: closed it still says how much is in
  // there, so nobody has to open it to find out there is nothing.
  foldHTML(title, body, count){
    if(!body) return "";
    return '<details class="card"><summary>' + esc(title) +
      '<span class="tail">' + esc(count) + "</span></summary>" +
      '<div class="card-body">' + body + "</div></details>";
  },

  addressCount(view){
    return view.addresses.length ? String(view.addresses.length) : t("node.none");
  },

  addressHTML(view){
    const rows = view.addresses;
    if(!rows.length)
      return '<p class="small muted">' + esc(t(view.self
        ? "node.nothing_can_dial_it" : "node.no_address_known")) + "</p>";
    // A node advertising four addresses of which one works is the normal case;
    // "try that one again, now" is the question an operator has while looking
    // at this table, so the button is in the table.
    const offered = !view.self && (this.here || CHANNEL.has("node.retry"));
    const action = offered ? '<th class="tight"></th>' : "";
    return '<div class="table-wrap"><table><thead><tr><th>' + esc(t("node.address")) +
      "</th><th>" + esc(t("node.state")) + '</th><th class="num">' + esc(t("node.tried")) +
      "</th>" + action + "</tr></thead><tbody>" +
      rows.map((row, index) => {
        const key = "address:" + index;
        return '<tr><td class="mono">' + esc(row.uri) + "</td><td>" +
          '<span class="badge" data-base="badge" data-v="' + key + ':state"></span>' +
          ' <span class="tiny muted" data-v="' + key + ':detail"></span>' +
          '</td><td class="num" data-v="' + key + ':tried"></td>' + (offered ?
            '<td class="tight"><button class="sm" data-nv-retry="' + esc(row.uri) + '">' +
            esc(t("common.retry")) + "</button></td>" : "") + "</tr>";
      }).join("") + "</tbody></table></div>";
  },

  // What this node offers. **The only place a package is tied to a node**, and
  // the tie is a sentence the node signed about itself: "I hold this and I
  // serve it". Four groups, because two distinctions matter to whoever is
  // looking: what kind of thing it is, and whether the node also proved it
  // holds the key the release was signed with.
  //
  // Neither group is authority. Both mean the same practical thing — the bytes
  // can be had from here — and what may be installed is decided by the keys
  // this console has pinned, never by which list a row landed in.
  packageGroupHTML(rows, kind, published, title){
    const found = rows.filter((row) => row.kind === kind
                              && !!row.published === published);
    if(!found.length) return "";
    return '<p class="eyebrow">' + esc(title) + "</p>" +
      PACKAGES.hitsHTML(found);
  },

  packagesHTML(view, extras){
    const rows = extras.packages || [];
    const groups =
      this.packageGroupHTML(rows, "core", true, t("node.software_it_publishes")) +
      this.packageGroupHTML(rows, "core", false, t("node.software_it_passes_on")) +
      this.packageGroupHTML(rows, "app", true, t("node.apps_it_publishes")) +
      this.packageGroupHTML(rows, "app", false, t("node.apps_it_passes_on"));
    const body = groups ||
      '<p class="small muted">' + esc(t("node.it_offers_nothing")) + "</p>";
    return this.foldHTML(t("node.packages"),
      body + '<div class="btn-row"><button data-nv-act="packages">' +
      esc(t("node.ask_the_network")) + "</button></div>",
      rows.length ? String(rows.length) : t("node.none"));
  },

  identityHTML(view){
    const rows = [
      [t("node.session"), esc(t(view.self ? "node.session_local"
        : view.has_session === false ? "node.session_none"
        : view.direct ? "node.session_open" : "node.session_not_observed"))],
      [t("node.last_seen"), '<span data-v="seen"></span>'],
      [t("node.identity_key"), esc(t(view.has_key == null ? "common.unknown"
        : view.has_key ? "node.key_known" : "node.key_missing"))],
      [t("node.malformed_input"), view.malformed == null ? "—" : esc(view.malformed)],
    ];
    return '<dl class="kv">' + rows.map(([key, value]) =>
      "<dt>" + esc(key) + "</dt><dd>" + value + "</dd>").join("") + "</dl>";
  },

  // -- mounting -------------------------------------------------------------
  // `options.hide` names the buttons that point back where the viewer came
  // from; `options.onGone` is called when the node is forgotten, so the mount
  // can close itself; `options.local` makes this view ask *this* node.
  async mount(container, id, options){
    options = options || {};
    const element = typeof container === "string" ? $(container) : container;
    if(!element) return;
    // Two rows pressed one after the other: only the last one is drawn, even
    // where the first answers later.
    const turn = this.turn = (this.turn || 0) + 1;
    // Set before the first call: everything below reads it.
    this.here = !!options.local;
    if(element.dataset.nvId !== id) element.innerHTML = skeletonHTML(4);
    // Asked at every opening: an app turned on since the page was loaded has
    // its button, and one turned off has none that can only fail.
    await this.catalogue();
    let selfId = options.selfId || null;
    if(selfId == null){
      try{
        selfId = (await this.op("node.state")).id;
      }catch(_){ selfId = null; }
    }
    if(this.turn !== turn) return;
    if(!element.dataset.nvWired){
      element.dataset.nvWired = "1";
      element.addEventListener("click", (event) => this.act(event, element, options));
      // A `<select>` is changed, not clicked: the one control in here that the
      // click handler above would never see.
      element.addEventListener("change", (event) => {
        const picker = event.target.closest("[data-nv-logs]");
        if(picker) this.setLogPolicy(element, picker, options);
      });
    }
    element.dataset.nvId = id;
    this.current = {id, selfId, options, element, extras:null};
    await this.read(true);
  },

  // Read this node again and repaint. `deep` also re-asks the apps what they
  // make of the identity; the cadence does not, because "in your contacts" and
  // "you hold status on it" do not move between two ticks and asking every two
  // seconds would triple the cost of a card being open for nothing.
  async read(deep){
    const open = this.current;
    if(!open || !open.element.isConnected) return;

    const element = open.element;
    this.here = !!open.options.local;
    this.lastRead = Date.now();
    let view;
    try{
      view = await this.facts(open.id, open.selfId, open.options.seed,
                              deep ? null : (open.view || {}).known);
    }catch(error){
      if(isStale(error) || this.current !== open) return;
      element.innerHTML = errorHTML(t("node.cannot_be_shown"), t("node.console_did_not_answer"));
      return;
    }
    if(this.current !== open) return;      // mounted elsewhere while we asked
    if(deep || open.extras == null)
      open.extras = await this.extras(open.id, view.self, view.pseudo);
    if(this.current !== open) return;
    open.view = view;
    // The shape decides whether anything is rebuilt; the numbers are written
    // into what is already there. A card repainted every second that rewrote
    // its markup shut every fold the reader had opened.
    try{
      paintLive(element, this.shape(view, open.extras, open.options),
                () => this.render(view, open.extras, open.options),
                this.values(view, open.extras));
    }catch(_){
      // An answer in a shape no node of ours sends: say so, not a blank card.
      delete element.dataset.shape;
      element.innerHTML = errorHTML(t("node.cannot_be_shown"), t("node.answer_not_understood"));
    }
  },

  // Repaint what is open, on a trailing edge and never faster than the floor
  // above. `deep` when something structural moved — a link, a name, a grant —
  // and not on the plain cadence, which is only about the numbers.
  refresh(deep){
    if(!this.showing()) return;
    if(deep) this.deep = true;
    if(this.reread) return;
    const wait = Math.max(0, this.REREAD_FLOOR - (Date.now() - this.lastRead));
    this.reread = setTimeout(() => { this.reread = null; this.repaint(); }, wait);
  },

  // Mounted, in the document, and actually drawing something. A dialog that is
  // closed keeps its contents in the page, so `isConnected` alone would have
  // this card polling for ever behind a card nobody is looking at; a box with
  // no client rect has no reader.
  showing(){
    const open = this.current;
    return !!(open && open.element.isConnected
              && open.element.getClientRects().length);
  },

  repaint(){
    const open = this.current;
    if(!this.showing()) return;
    // Never while the ⋯ is open: replacing the panel under the finger that
    // opened it is worse than being a beat late. Try again rather than dropping
    // the change, or the card stays stale until the next thing moves.
    if(MENU.open === "nv-menu"){ this.refresh(); return; }
    const deep = this.deep;
    this.deep = false;
    this.read(deep);
  },

  say(element, text, bad){
    const box = element.querySelector("[data-nv-status]");
    if(!box) return;
    box.textContent = text || "";
    box.className = "msg" + (bad ? " error" : "");
  },

  // What did not happen, and the node's own reason where it gave one.
  failed(element, key, error){
    if(isStale(error)) return;
    this.say(element, t(key) + (isRefused(error) ? " " + error.message : ""), true);
  },

  async act(event, element, options){
    const retry = event.target.closest("[data-nv-retry]");
    if(retry){ await this.retry(element, retry, retry.dataset.nvRetry); return; }
    // A package this node offers opens on its own, where it can be read,
    // downloaded, installed or watched. The card here only names it.
    const pkg = event.target.closest("[data-pkg-open]");
    if(pkg){ openLinked("/package#" + pkg.dataset.pkgOpen, "nmesh-package"); return; }
    const button = event.target.closest("[data-nv-act]");
    if(!button) return;
    const id = element.dataset.nvId;
    const what = button.dataset.nvAct;
    if(what === "copy"){ copyText(id); return; }
    if(what === "refresh"){ await this.mount(element, id, options); return; }
    if(what === "window"){ openLinked("/node#" + id); return; }
    if(what === "retry-all"){ await this.retry(element, button, ""); return; }
    if(what === "message"){ openLinked("/chat#c/" + id); return; }
    if(what === "fleet"){ openLinked("/fleet#nodes"); return; }
    if(what === "ping"){ await this.ping(element, button, id); return; }
    if(what === "speedtest"){ await this.speedtest(element, button, id); return; }
    if(what === "packages"){ await this.askPackages(element, button, id, options); return; }
    if(what === "contact"){ await this.contact(element, button, id, options); return; }
    if(what === "invite"){ await this.invite(element, button, id); return; }
    if(what === "enrol"){ await this.enrol(element, button, id, options); return; }
    if(what === "forget"){ await this.forget(element, id, options); return; }
  },

  async setLogPolicy(element, picker, options){
    const id = element.dataset.nvId;
    picker.disabled = true;
    try{
      await this.call("fleet", "logs_policy", {node:id, policy:picker.value});
      await this.mount(element, id, options);
    }catch(error){
      this.failed(element, "node.could_not_change", error);
    }finally{ picker.disabled = false; }
  },

  // The fold answers from what this node already holds; this spends a round of
  // queries on the network, which is why it is a button.
  async askPackages(element, button, id, options){
    await withBusy(button, async () => {
      this.say(element, t("node.asking_the_network"));
      try{
        const rows = await PACKAGES.forNode(id, true);
        this.say(element, rows.length
          ? "" : t("node.network_knows_nothing"));
        await this.mount(element, id, options);
      }catch(error){
        this.failed(element, "node.could_not_ask", error);
      }
    });
  },

  async ping(element, button, id){
    await withBusy(button, async () => {
      this.say(element, t("node.testing"));
      try{
        const data = await this.op("node.ping_node", {node:id});
        const ms = num(data.rtt_ms);
        this.say(element, !data.reachable ? t("node.it_does_not_answer")
          : ms == null || !EXPERT.on() ? t("node.it_answers")
          : t(data.via === "direct" ? "node.it_answers_directly_in" : "node.it_answers_through_others_in",
              {ms: fmtNum(ms)}), !data.reachable);
      }catch(error){
        this.failed(element, "node.test_could_not_run", error);
      }
    });
  },

  // Every other reading on this card *watches* the link — round trips, loss,
  // the bytes that happened to flow. This one loads it, which is the only way
  // to answer "how fast is it" and the reason it is a button somebody presses
  // rather than something on a cadence. The node bounds it (ten seconds, eight
  // megabytes, whichever ends first); this just waits, because the operation
  // travels as a job and `CHANNEL.ask` already knows how to wait for one.
  SPEED_SECONDS: 10,

  async speedtest(element, button, id){
    if(this.speed[id] && this.speed[id].running) return;
    const run = {running:true, started:Date.now()};
    this.speed[id] = run;
    this.paintSpeed(element, id);
    // The bar moves with the clock, against the node's own ceiling: the honest
    // reading of "how far along" for a test that ends on bytes *or* seconds.
    if(this.speedTimer) clearInterval(this.speedTimer);
    this.speedTimer = setInterval(() => this.tickSpeed(element, id), 250);
    await withBusy(button, async () => {
      try{
        // `ask`, not `call`: the answer is `{ok, error, data}`. Destructuring
        // that shape out of `call` — which hands back the data itself — is
        // what made every result vanish into "the speed test failed".
        const {ok, error, data} = await CHANNEL.ask(
          "node.speedtest", {node:id}, {local:this.here});
        if(!ok || !data || data.ok === false)
          run.error = (data && data.error) || error || t("node.could_not_measure");
        else run.data = data;
      }catch(error){
        if(isStale(error)) return;
        run.error = t("node.speed_test_unfinished");
      }finally{
        run.running = false;
        run.finished = Date.now();
        if(this.speedTimer){ clearInterval(this.speedTimer); this.speedTimer = null; }
      }
      if(this.speed[id] === run) this.paintSpeed(element, id);
    });
  },

  paintSpeed(element, id){
    const box = element.querySelector("[data-nv-speed]");
    if(box && element.dataset.nvId === id) setHTML(box, this.speedHTML(id));
  },

  tickSpeed(element, id){
    const run = this.speed[id];
    if(!run || !run.running) return;
    const seconds = Math.min(this.SPEED_SECONDS, (Date.now() - run.started) / 1000);
    const bar = element.querySelector("[data-nv-speed-bar]");
    if(bar) bar.value = seconds;
    const clock = element.querySelector("[data-nv-speed-clock]");
    if(clock) clock.textContent = t("node.s_of_at_most", {seconds: Math.floor(seconds), speed_seconds: this.SPEED_SECONDS});
  },

  speedHTML(id){
    const run = this.speed[id];
    if(!run) return "";
    const head = (tail) => '<div class="nv-speed-head"><b>' + esc(t("node.speed_test")) + "</b>" +
      '<span class="grow"></span>' + tail + "</div>";
    if(run.running)
      return '<div class="nv-speed" role="status">' +
        head('<span class="tiny muted num" data-nv-speed-clock>' +
             esc(t("node.s_of_at_most", {seconds: 0, speed_seconds: this.SPEED_SECONDS})) + "</span>") +
        '<progress class="meter" data-nv-speed-bar max="' + this.SPEED_SECONDS +
        '" value="0"></progress>' +
        '<p class="tiny muted">' + esc(t("node.measuring")) + "</p></div>";
    if(run.error)
      return '<div class="nv-speed" role="status">' + head("") +
        '<p class="msg error">' + esc(run.error) + "</p></div>";
    const data = run.data || {};
    const ms = (value) => num(value) == null ? "—" : fmtNum(value) + " ms";
    const mbit = (bps) => fmtNum(Math.round((num(bps) || 0) * 8 / 1e5) / 10) + " Mbit/s";
    const tile = (value, label, extra) =>
      '<div class="stat sm"><span class="v">' + esc(value) +
      '</span><span class="k">' + esc(label) + "</span>" +
      (extra ? '<span class="tiny muted">' + esc(extra) + "</span>" : "") + "</div>";
    const tiles = [
      tile(fmtRate(num(data.one_way_bps)), t("node.speed_each_way"), mbit(data.one_way_bps)),
      tile(ms(data.idle_ms), t("node.latency_at_rest")),
      tile(ms(data.rtt_ms), t("node.latency_under_load")),
      tile(fmtNum(num(data.loss_percent) || 0) + " %", t("node.lost")),
      tile(fmtRate(num(data.round_trip_bps)), t("node.speed_both_ways")),
      tile(ms(data.best_ms), t("node.best_round_trip")),
      tile(fmtNum(num(data.lost_probes) || 0) + " / " + fmtNum(num(data.probes) || 0),
           t("node.probes_lost")),
      tile(fmtBytes(num(data.sent_bytes)), t("node.sent")),
    ];
    return '<div class="nv-speed" role="status">' +
      head('<span class="tiny muted">' + esc(data.transport || "") +
           " · " + esc(fmtNum(num(data.seconds))) + " s</span>") +
      '<div class="stats">' + tiles.join("") + "</div>" +
      '<p class="tiny muted">' + esc(this.speedVerdict(data)) + "</p></div>";
  },

  // One sentence a person can act on. The figures above are the evidence; this
  // is what they add up to, said only when the evidence says it.
  speedVerdict(data){
    const idle = num(data.idle_ms), busy = num(data.rtt_ms);
    if(!data.echoed_bytes) return t("node.verdict_nothing_back");
    if((num(data.loss_percent) || 0) >= 5) return t("node.verdict_loss");
    if(idle != null && busy != null && busy - idle > Math.max(20, idle))
      return t("node.verdict_queue", {idle: fmtNum(idle), busy: fmtNum(busy)});
    return t("node.verdict_steady");
  },

  async retry(element, button, uri){
    const id = element.dataset.nvId;
    await withBusy(button, async () => {
      this.say(element, uri ? t("node.dialling", {address: uri}) : t("node.dialling_every_address"));
      try{
        const {ok, error, data} = await CHANNEL.ask(
          "node.retry", {node:id, uri:uri || ""}, {local:this.here});
        if(!ok){ this.say(element, error || t("node.retry_refused"), true); return; }
        this.say(element, (data.results || []).map((row) =>
          row.uri + " — " + addressState(row.outcome).text +
          (row.detail ? " (" + saidIn(row, "detail") + ")" : ""))
          .join(" · ") || t("node.nothing_to_dial"), !data.connected);
      }catch(error){ this.failed(element, "node.retry_failed", error); }
    });
  },

  async contact(element, button, id, options){
    await withBusy(button, async () => {
      try{
        await this.call("contacts", "add", {node:id});
        toast(t("node.added_to_contacts"), "ok");
        await this.mount(element, id, options);
      }catch(error){ this.say(element, String(error.message || error), true); }
    });
  },

  // A right of its own (`invite`), separate from driving their console: that
  // node makes the invitation, hosts it, and vouches for whoever uses it.
  async invite(element, button, id){
    const name = this.titled(id);
    const agreed = await confirmAction({
      title:t("node.invite_title"),
      confirmLabel:t("node.create"),
      body:'<p class="muted small">' + esc(t("fleet.invite_explained", {who: name})) + "</p>" +
        inviteForms("nv-form"),
    });
    if(!agreed) return;
    const form = $("nv-form").value;
    await withBusy(button, async () => {
      try{
        const result = await this.call("fleet", "invite", {node:id, form});
        if(result.error){
          this.say(element, noInvitationFor(result) ? noInvitationText(name, result) : result.error, true);
          return;
        }
        await confirmAction({
          title:t("node.invitation_from", {name}),
          confirmLabel:t("common.close"),
          body:inviteHTML(result),
        });
      }catch(error){ this.say(element, String(error.message || error), true); }
    });
  },

  // Asking for rights is a request, never a grant: someone on that machine has
  // to agree. The picker says which rights, because "access" alone is not a
  // thing anybody can answer.
  async enrol(element, button, id, options){
    const fleet = (this.current && this.current.extras.fleet) || {};
    if(!capabilitiesOf(fleet).length){ this.say(element, t("node.fleet_is_off"), true); return; }
    const agreed = confirmAction({
      title:t("node.ask_to_manage_name", {name: this.titled(id)}),
      confirmLabel:t("node.send_the_request"),
      body:'<p class="muted small">' + esc(t("node.nothing_is_granted_by_asking")) + "</p>" +
        '<div class="rights"></div>',
    });
    const box = $("confirm-body").querySelector(".rights");
    rightsPicker(box, rightLevels(fleet)[0].caps, fleet);
    if(!(await agreed)) return;
    const wanted = capsOf(box);
    if(!wanted.length){ this.say(element, t("fleet.tick_at_least_one_right"), true); return; }
    await withBusy(button, async () => {
      try{
        const result = await this.call("fleet", "enrol", {node:id, caps:wanted});
        if(!result.sent){ this.say(element, t("node.request_refused"), true); return; }
        toast(t("node.request_sent_someone_there_has_to"), "ok");
        await this.mount(element, id, options);
      }catch(error){ this.say(element, String(error.message || error), true); }
    });
  },

  // A machine as a question names it: what the card calls it, and the
  // identifier, because two may wear one name.
  titled(id){
    const open = this.current;
    const name = open && open.id === id && open.view ? this.nameOf(open.view, open.extras || {}) : "";
    return nodeLabel(id, name === shortId(id) ? "" : name);
  },

  async forget(element, id, options){
    const agreed = await confirmAction({
      title:t("node.forget_name", {name: this.titled(id)}),
      danger:true,
      confirmLabel:t("node.forget"),
      body:'<p class="muted small">' + esc(t("node.forget_explained")) + "</p>" +
        '<p class="mono small">' + esc(id) + "</p>",
    });
    if(!agreed) return;
    try{
      await this.op("node.forget", {node:id});
      toast(t("node.node_forgotten"));
      this.current = null;
      if(options.onGone) options.onGone();
    }catch(error){
      this.failed(element, "node.could_not_forget", error);
    }
  },
};

// This view is mounted by four pages, so it drops what it holds *itself* when
// the node being driven changes — the alternative was four pages each
// remembering to, and three of them did not: a card opened from chat kept
// describing the machine you had just left until the page was reloaded.
//
// And it comes back rather than going blank: what is on screen is a question
// ("tell me about this node"), and the answer now comes from another machine.
CONTEXT.subscribe(() => NODEVIEW.reset());

// A link that came up is the thing this view is about, so it does not wait for
// a timer. The stream's frame already bounds how often that can happen, and a
// structural change is the one worth re-asking the apps about.
EVENTS.on(["links", "nodes", "names"], () => NODEVIEW.refresh(true));
// And the numbers on it move without anything "happening" — latency, jitter,
// loss, what the link has carried — so the card is on the statistics cadence
// like every other view that shows one. It used to be on neither, and stood
// still for as long as it was open.
REFRESH.on(() => NODEVIEW.refresh());
"""


# ---------------------------------------------------------------------------
# The standalone page
# ---------------------------------------------------------------------------
# Deliberately bare: no rail, no tabs. It is opened *about* something, from
# somewhere else, and it should look like a card that belongs to whatever
# opened it rather than a second console.

PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#f6f8fa" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0a0e13" media="(prefers-color-scheme: dark)">
<title data-i18n="node.nmesh_node">NMesh machine</title>
<script src="/theme.js"></script>
<script src="/i18n.js"></script>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/node.css">
</head>
<body data-app-name="NMesh node">

<div id="login" class="gate hidden">
  <form id="login-form">
    <div class="mark" aria-hidden="true" data-i18n="console.nm">NM</div>
    <div><p class="eyebrow" data-i18n="node.node">Machine</p><h1 data-i18n="fleet.sign_in">Sign in</h1></div>
    <p class="muted small" data-i18n="node.this_page_reads_the_console_of_this">This page uses the console of this machine, so it needs the console password.</p>
    <label class="field"><span data-i18n="console.console_password">Console password</span>
      <input id="password" type="password" autocomplete="current-password" autofocus></label>
    <button type="submit" class="primary wide" data-i18n="fleet.enter">Sign in</button>
    <p id="login-error" class="msg error" role="alert"></p>
  </form>
</div>

<main id="main" class="node-page hidden">"""  + ui.ctx_bar(leave=False) + """
  <header class="node-page-head">
    <a class="brand" href="/"><span class="mark" aria-hidden="true" data-i18n="console.nm">NM</span>
      <span><b>NMesh</b><span data-i18n="node.node">Machine</span></span></a>
    <span class="grow"></span>
    <label class="check small"><input type="checkbox" role="switch" data-expert-toggle>
      <span data-i18n="console.expert_mode">Expert mode</span></label>
    <button id="theme-toggle" class="icon" aria-label="Switch theme" data-i18n-attr="aria-label:console.switch_theme"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.8A8.6 8.6 0 0 1 9.2 3.5a8.6 8.6 0 1 0 11.3 11.3Z"/></svg></button>
  </header>
  <div id="view"></div>
</main>

<dialog id="confirm-dialog" aria-labelledby="confirm-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="confirm-title"></h2></header>
    <div class="sheet-body"><div id="confirm-body"></div></div>
    <footer class="sheet-foot">
      <button id="confirm-cancel" data-i18n="common.cancel">Cancel</button>
      <button id="confirm-ok" class="primary" data-i18n="console.confirm">Confirm</button>
    </footer>
  </div>
</dialog>

<div id="toasts" class="toasts" role="status" aria-live="polite"></div>
<script src="/node.js"></script>
</body>
</html>
"""


NODE_PAGE_CSS_FULL = CSS + """
.node-page{max-width:760px;margin:0 auto;padding:var(--s-4) var(--s-4) var(--s-8);
  display:flex;flex-direction:column;gap:var(--s-4)}
.node-page-head{display:flex;align-items:center;gap:var(--s-3)}
/* Framed inside another app, the header is chrome the host already provides. */
.framed .node-page-head{display:none}
.framed .node-page{padding-top:var(--s-3)}
"""


PAGE_JS = r"""
// ── /node ───────────────────────────────────────────────────────────────────
// Opened about one identity, from somewhere else. The id is in the fragment
// (never the path: a fragment is not sent to the server, and this page is
// opened by pasting a link as often as by clicking one) and `?from=` names the
// app that opened it, so the button pointing back there is not drawn.
//
// `?from=` also settles whose point of view the page takes. Opened from chat or
// fleet it answers for *this* node, because those apps run here whatever the
// console is driving; opened from the console it follows the console.

function targetId(){
  const raw = (location.hash || "").replace(/^#/, "").trim().toLowerCase();
  return /^[0-9a-f]{40}$/.test(raw) ? raw : "";
}

function openedFrom(){
  return new URLSearchParams(location.search).get("from") || "";
}

function hiddenActions(){
  const from = openedFrom();
  return ["chat", "fleet"].filter((name) => name === from);
}

async function draw(){
  const id = targetId();
  if(!id){
    $("view").innerHTML = errorHTML(t("node.no_machine_named"), t("node.address_needs_an_id"));
    return;
  }
  await NODEVIEW.mount("view", id, {
    hide: hiddenActions(),
    local: ["chat", "fleet"].includes(openedFrom()),
    onGone(){
      $("view").innerHTML = emptyHTML(t("node.node_forgotten"),
        t("node.you_can_close_this_page"));
    },
  });
}

function enter(){
  $("login").classList.add("hidden");
  $("main").classList.remove("hidden");
  // Drawn once, after the claim in the address has been settled: a card is a
  // description of a machine, and drawing the wrong machine's first and
  // correcting it is how somebody reads a number that was never true.
  CONTEXT.confirm().then(draw, draw);
  // The card is registered with both already; this is what arms them. Without
  // it the page opened, drew once and stood still — the one view in the product
  // that was on no cadence at all.
  REFRESH.mount();
}

async function boot(){
  THEME.paint();
  const toggle = $("theme-toggle");
  if(toggle) toggle.addEventListener("click", () => THEME.toggle());
  EXPERT.paint();
  const expert = document.querySelector("[data-expert-toggle]");
  if(expert) expert.addEventListener("change", () => EXPERT.set(expert.checked));
  const close = $("confirm-cancel");
  if(close) close.addEventListener("click", () => $("confirm-dialog").close());
  $$("dialog").forEach((element) => element.addEventListener("click", (event) => {
    if(event.target === element) element.close();
  }));
  // The view's ⋯ is a shell menu like any other, and this page has no shell.
  MENU.mount();
  // Framed by another app: drop our own chrome so it reads as one panel.
  if(window.self !== window.top) document.body.classList.add("framed");
  window.addEventListener("hashchange", draw);
  // Opened beside a console driving another machine, this page describes that
  // machine — the id travels in the address, because `noopener` leaves this
  // window with no sessionStorage to inherit it from. It is a claim until the
  // console holding the remote session agrees; `confirm` drops it if it does
  // not, and the strip above says which node is on screen either way.
  CONTEXT.restore();
  CONTEXT.paint();

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const {token, error} = await signIn($("password").value);
    if(!token){ setMessage("login-error", error, true); return; }
    SESSION.set(token);
    enter();
  });

  // Ask before drawing. A stored token can be stale, and a console reached
  // over loopback may not need one at all — the same test settles both, and
  // the same test every other page in this product makes.
  SESSION.load();
  try{
    // `local`, deliberately: this asks whether *this* console knows us, and
    // the context restored a moment ago would otherwise send the question to
    // the node being managed — whose answer says nothing about our session
    // here, and whose silence would drop us at a login screen we do not need.
    const {ok} = await CHANNEL.ask("node.state", null, {local:true});
    if(ok){ enter(); return; }
  }catch(_){}
  SESSION.clear();
  $("login").classList.remove("hidden");
}

boot();
"""

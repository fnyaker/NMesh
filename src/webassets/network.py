"""
The network, on the console: who is in it, letting a machine in, getting in.

Its views stand under Machines: ``MEMBERS_HTML`` is the page of the network
(`#machines/network`), ``INVITE_HTML`` and ``JOIN_HTML`` are the two halves of
*Add a machine* (`#machines/add/invite`, `#machines/add/use`). What only an
expert needs, ``SETTINGS_HTML``, is on *Advanced, Trust*. They share the one
reading of ``members.status`` (``NET``) and the sentences for a refusal. The node
decides everything; each reason it gives is a key
(``net.why.*``, ``invite.why.*``, ``join.why.*``) and the sentence says what to do
next. ``NET`` carries the first rows of each list; ``members.list`` gives the rest.

Two kinds of invitation exist (``Docs/Design/protocol-v2.md`` §8): a short code
to write down, and a long text or ``.nmesh`` file. One field takes both, and says
what it was given while it is typed.
"""

MEMBERS_HTML = """        <div class="page-head">
          <div class="grow"><h1 data-i18n="net.title">Your network</h1>
            <p class="lede" data-i18n="net.lede">The machines that belong together, and who may let another one in.</p></div>
          <a class="btn" href="#machines" data-i18n="console.back_to_machines">Back to machines</a>
        </div>
        <p id="net-loading" class="msg" role="status" data-i18n="common.loading">Loading…</p>
        <article id="net-offers-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.choose">Which network is yours?</h2>
            <div class="sub" data-i18n="net.choose_sub">Several networks could be this machine's. Compare the mark with the one shown on another of your machines, then choose.</div></div></div>
          <div class="card-body"><div id="net-offers" class="net-rows"></div></div>
        </article>
        <article id="net-elsewhere" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.elsewhere">This machine is in a version 1 network</h2>
            <div class="sub" id="net-elsewhere-text"></div></div></div>
        </article>
        <article id="net-create-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.create">Create your network</h2>
            <div class="sub" data-i18n="net.create_sub">On your first machine only. The others join it with an invitation.</div></div>
            <button id="net-to-join" data-i18n="net.join_instead">I have an invitation</button></div>
          <form id="net-create" class="card-body">
            <label class="field"><span data-i18n="net.name">Name of the network</span>
              <input id="net-name" maxlength="64" autocomplete="off" spellcheck="false" aria-describedby="net-name-hint">
              <span id="net-name-hint" class="hint" data-i18n="net.name_hint">For example: Home. Every member sees it.</span></label>
            <fieldset id="net-known-block" class="bare stack" hidden>
              <legend data-i18n="net.known">Tick the machines that are yours</legend>
              <p class="muted small" data-i18n="net.known_hint">They are already in your version 1 network. Leave out any machine you do not recognise: it will not become a member.</p>
              <input id="net-find-known" class="net-find" type="search" maxlength="128" autocomplete="off" spellcheck="false" hidden placeholder="Name, or start of the identifier" aria-label="Name, or start of the identifier" data-i18n-attr="placeholder:net.find;aria-label:net.find">
            <div id="net-known" class="net-rows"></div>
              <div id="net-page-known" class="pager" hidden></div>
            </fieldset>
            <div class="notice warn"><span id="net-backup-text"></span></div>
            <label class="check"><input id="net-backup" type="checkbox">
              <span data-i18n="net.backup_done">I have copied this file to a safe place</span></label>
            <div class="btn-row"><button class="primary" type="submit" data-i18n="net.create_do">Create the network</button></div>
            <p id="net-create-msg" class="msg" role="status"></p>
          </form>
        </article>
        <article id="net-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 id="net-title"></h2>
            <div class="sub" id="net-role"></div></div>
            <button id="net-invite" class="primary" data-i18n="invite.title">Invite a machine</button></div>
          <div class="card-body">
            <p class="net-mark-line"><span class="muted" data-i18n="net.mark">Mark</span>
              <b id="net-mark" class="net-mark mono"></b></p>
            <p class="muted small" data-i18n="net.mark_hint">Every machine of this network shows the same mark. The name alone proves nothing: anybody can copy it.</p>
            <p id="net-msg" class="msg" role="status"></p>
          </div>
        </article>
        <article id="net-unknown-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.unknown">Machines asking to come back</h2>
            <div class="sub" data-i18n="net.unknown_sub">They proved who they are, but nothing says they belong to this network. Accept one only if you recognise its identifier.</div></div></div>
          <div class="card-body"><div id="net-unknown" class="net-rows"></div></div>
        </article>
        <article id="net-members-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.members">Members</h2>
            <div class="sub" id="net-count"></div></div></div>
          <div class="card-body"><input id="net-find-members" class="net-find" type="search" maxlength="128" autocomplete="off" spellcheck="false" hidden placeholder="Name, or start of the identifier" aria-label="Name, or start of the identifier" data-i18n-attr="placeholder:net.find;aria-label:net.find">
            <div id="net-members" class="net-rows"></div>
            <div id="net-page-members" class="pager" hidden></div></div>
        </article>
        <article id="net-old-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.old">Machines of version 1 not let in yet</h2>
            <div class="sub" data-i18n="net.old_sub">They work for now, thanks to their old membership only. Accept those you recognise, or they will be cut off when version 1 is closed.</div></div></div>
          <div class="card-body"><input id="net-find-old" class="net-find" type="search" maxlength="128" autocomplete="off" spellcheck="false" hidden placeholder="Name, or start of the identifier" aria-label="Name, or start of the identifier" data-i18n-attr="placeholder:net.find;aria-label:net.find">
            <div id="net-old" class="net-rows"></div>
            <div id="net-page-old" class="pager" hidden></div></div>
        </article>
        <article id="net-bans-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.bans">Banned machines</h2></div></div>
          <div class="card-body"><input id="net-find-bans" class="net-find" type="search" maxlength="128" autocomplete="off" spellcheck="false" hidden placeholder="Name, or start of the identifier" aria-label="Name, or start of the identifier" data-i18n-attr="placeholder:net.find;aria-label:net.find">
            <div id="net-bans" class="net-rows"></div>
            <div id="net-page-bans" class="pager" hidden></div></div>
        </article>
        <article id="net-upgrade" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="net.upgrade">Finish moving to version 2</h2>
            <div class="sub" data-i18n="net.upgrade_sub">Version 1 is still accepted so that no machine is cut off. Take these steps in order, when you are ready.</div></div></div>
          <div class="card-body">
            <h3 data-i18n="net.step_update">1. Update every machine</h3>
            <p class="muted small" data-i18n="net.step_update_text">A machine still in version 1 is marked in the list above.</p>
            <h3 data-i18n="net.step_commit">2. Confirm version 2 on each machine</h3>
            <p class="muted small" data-i18n="net.step_commit_text">Once confirmed, the others refuse version 1 with that machine. Do it on every machine, from its own console.</p>
            <div class="btn-row"><button id="net-commit"></button><span id="net-commit-state" class="muted small"></span></div>
            <h3 data-i18n="net.step_close">3. Close version 1</h3>
            <p id="net-close-text" class="muted small"></p>
            <input id="net-find-late" class="net-find" type="search" maxlength="128" autocomplete="off" spellcheck="false" hidden placeholder="Name, or start of the identifier" aria-label="Name, or start of the identifier" data-i18n-attr="placeholder:net.find;aria-label:net.find">
            <div id="net-not-ready" class="net-rows"></div>
            <div id="net-page-late" class="pager" hidden></div>
            <div class="btn-row"><button id="net-close" class="danger" data-i18n="net.close_do">Close version 1</button></div>
          </div>
        </article>
        <div class="btn-row"><button id="net-leave" class="danger" hidden data-i18n="net.leave">Leave this network</button></div>
"""

# On *Advanced, Trust*.
SETTINGS_HTML = """        <details id="net-settings" class="card" hidden><summary data-i18n="net.settings">Name and duration of memberships</summary>
          <form id="net-settings-form" class="card-body">
            <div class="form-grid">
              <label class="field"><span data-i18n="net.name">Name of the network</span>
                <input id="net-new-name" maxlength="64" autocomplete="off" spellcheck="false"></label>
              <label class="field"><span data-i18n="net.days">Days a membership lasts</span>
                <input id="net-new-days" type="number" min="1" max="400" step="1">
                <span class="hint" data-i18n="net.days_hint">It is renewed on its own. A machine switched off for longer than this has to be invited again.</span></label>
            </div>
            <div class="btn-row"><button class="primary" type="submit" data-i18n="common.save">Save</button></div>
          </form>
        </details>
"""

INVITE_HTML = """        <article id="invite-none" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 id="invite-none-title" data-i18n="invite.none">This machine is in no network yet</h2>
            <div id="invite-none-text" class="sub" data-i18n="invite.none_sub">Create your network here, or join one that exists. After that you can invite other machines.</div></div></div>
          <div class="card-body"><div class="btn-row">
            <button id="invite-create" class="primary" data-go="members" data-i18n="net.create">Create your network</button>
            <button data-go="join" data-i18n="join.title">Join a network</button></div></div>
        </article>
        <article id="invite-not-allowed" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="invite.not_allowed">This machine may not invite</h2>
            <div class="sub" id="invite-who"></div></div></div>
        </article>
        <div id="invite-panel" class="stack" hidden>
          <div id="invite-choices" class="cards">
            <article class="card"><div class="card-body">
              <h2 data-i18n="invite.short">Short code</h2>
              <p class="muted" data-i18n="invite.short_sub">To write down or read out: groups of four letters and digits. Good for one machine.</p>
              <button id="invite-short" class="primary" data-i18n="invite.short_do">Make a short code</button>
            </div></article>
            <article class="card"><div class="card-body">
              <h2 data-i18n="invite.long">Long invitation</h2>
              <p class="muted" data-i18n="invite.long_sub">To copy into a message, or put on a USB key. It lasts longer. Good for one machine.</p>
              <button id="invite-long" class="primary" data-i18n="invite.long_do">Make a long invitation</button>
            </div></article>
          </div>
          <p id="invite-progress" class="msg" role="status"></p>
          <div id="invite-problem" class="notice warn" role="alert" hidden>
            <div class="stack"><p id="invite-problem-text"></p>
              <div class="btn-row"><button id="invite-try-lan" data-i18n="invite.try_lan">Make one for this local network</button>
              <button id="invite-try-long" data-i18n="invite.try_long">Make a long invitation instead</button>
              <button id="invite-try-address" data-i18n="invite.try_address">I know the address of this machine</button></div></div>
          </div>
          <article id="invite-made" class="card" tabindex="-1" hidden aria-labelledby="invite-made-title">
            <div class="card-head"><div class="grow"><h2 id="invite-made-title"></h2>
              <div class="sub" id="invite-left"></div></div>
              <button id="invite-done" class="sm" data-i18n="invite.hide">Hide it</button></div>
            <div class="card-body">
              <p id="invite-code" class="invite-code mono" hidden></p>
              <textarea id="invite-text" class="mono" rows="4" readonly hidden aria-label="Long invitation" data-i18n-attr="aria-label:invite.long"></textarea>
              <div class="btn-row"><button id="invite-copy" data-i18n="common.copy">Copy</button>
                <button id="invite-save" hidden data-i18n="invite.save">Save as a .nmesh file</button></div>
              <div id="invite-notes" class="stack"></div>
              <ol class="steps">
                <li id="invite-step-1"></li>
                <li><span data-i18n="invite.step_mark">When it has joined, check that it shows this network and this mark:</span>
                  <b id="invite-network"></b> · <b id="invite-mark" class="net-mark mono"></b></li>
              </ol>
              <p id="invite-by" class="muted small"></p>
              <details id="invite-qr-block"><summary data-i18n="invite.qr">Show it as a QR code</summary><div id="invite-qr"></div></details>
            </div>
          </article>
          <details class="card" id="invite-more"><summary data-i18n="invite.options">Options</summary>
            <div class="card-body">
              <div class="form-grid">
                <label class="field"><span data-i18n="invite.short_for">A short code lasts</span>
                  <select id="invite-short-for"></select></label>
                <label class="field"><span data-i18n="invite.long_for">A long invitation lasts</span>
                  <select id="invite-long-for"></select></label>
                <label class="field"><span data-i18n="invite.label">Note for yourself</span>
                  <input id="invite-label" maxlength="60" autocomplete="off" aria-describedby="invite-label-hint">
                  <span id="invite-label-hint" class="hint" data-i18n="invite.label_hint">For example: Marie's laptop. Only you see it.</span></label>
              </div>
              <label class="check"><input id="invite-lan" type="checkbox">
                <span data-i18n="invite.lan">For this local network only: the new machine must be on the same Wi-Fi or cable network</span></label>
              <fieldset class="bare stack">
                <legend data-i18n="invite.hosts">Machines that answer long invitations</legend>
                <p class="muted small" data-i18n="invite.hosts_hint">A new machine needs one of them switched on to get in. Machines that may invite always answer.</p>
                <div class="notice warn"><span data-i18n="invite.hosts_warning">Tick only machines you trust fully: a machine that answers could let strangers in for up to 60 days.</span></div>
                <input id="invite-find" class="net-find" type="search" maxlength="128" autocomplete="off" spellcheck="false" hidden placeholder="Name, or start of the identifier" aria-label="Name, or start of the identifier" data-i18n-attr="placeholder:net.find;aria-label:net.find">
                <div id="invite-hosts" class="net-rows"></div>
                <p id="invite-hosts-more" class="muted small" hidden></p>
                <p id="invite-hosts-msg" class="msg" role="status"></p>
              </fieldset>
              <details id="invite-advanced"><summary data-i18n="invite.advanced">Advanced: give the address yourself</summary>
                <div class="stack">
                  <label class="field"><span data-i18n="invite.address">Address of this machine, seen from outside</span>
                    <input id="invite-address" class="mono" maxlength="1000" autocomplete="off" spellcheck="false" placeholder="203.0.113.5:9000" aria-describedby="invite-address-hint">
                    <span id="invite-address-hint" class="hint" data-i18n="invite.address_hint">Only if you opened a port on your router towards this machine and know its address on the Internet. This machine alone will let the new one in.</span></label>
                  <div class="notice warn"><span data-i18n="invite.address_warning">Nobody checks this address. If it is wrong, the invitation is made all the same and does not work.</span></div>
                </div></details>
            </div>
          </details>
          <article class="card">
            <div class="card-head"><div class="grow"><h2 data-i18n="invite.list">Your invitations</h2></div></div>
            <div class="card-body"><div id="invite-list" class="net-rows"></div></div>
          </article>
        </div>
"""

JOIN_HTML = """        <div id="join-has" class="notice" hidden><div class="stack"><p id="join-has-text"></p>
          <div class="btn-row"><button data-go="members" data-i18n="net.see">See this network</button></div></div></div>
        <article id="join-card" class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="join.title">Join a network</h2>
            <div class="sub" data-i18n="join.sub">Type the short code you were given, paste the long invitation, or open its .nmesh file.</div></div></div>
          <form id="join-form" class="card-body">
            <label class="field"><span data-i18n="join.field">Code or invitation</span>
              <textarea id="join-text" class="mono" rows="3" autocomplete="off" autocapitalize="characters" spellcheck="false" aria-describedby="join-read"></textarea></label>
            <p id="join-read" class="msg" role="status"></p>
            <div id="join-fix" class="notice warn" hidden><div class="stack">
              <p data-i18n="join.fixed">There was a typing mistake. Is this the code you were given? Compare it letter by letter.</p>
              <p id="join-fixed" class="invite-code mono"></p>
              <p id="join-fixed-where" class="small"></p>
              <div class="btn-row"><button id="join-yes" type="button" class="primary" data-i18n="join.yes">Yes, join with this code</button>
                <button id="join-no" type="button" data-i18n="join.no">No, correct it</button></div></div></div>
            <div class="btn-row">
              <button id="join-go" class="primary" type="submit" data-i18n="console.join">Join</button>
              <button id="join-open" type="button" data-i18n="join.open">Open a .nmesh file</button>
              <button id="join-scan" type="button" data-i18n="console.scan_with_camera">Scan with camera</button>
              <button id="join-scan-stop" type="button" hidden data-i18n="console.stop_camera">Stop camera</button>
            </div>
            <input id="join-file" type="file" hidden accept=".nmesh,text/plain" aria-label="Open a .nmesh file" data-i18n-attr="aria-label:join.open">
            <p class="muted small" data-i18n="join.drop">You can also drop the file here.</p>
            <video id="join-video" class="qr-video" hidden muted playsinline></video>
          </form>
        </article>
        <div id="join-result" role="status"></div>
"""


CSS = """
.net-rows{display:flex;flex-direction:column}
.net-rows>*{display:flex;flex-wrap:wrap;align-items:center;gap:var(--s-2) var(--s-3);
  padding:var(--s-3) 0;border-bottom:1px solid var(--border);min-width:0}
.net-rows>:first-child{padding-top:0}
.net-rows>:last-child{border-bottom:0;padding-bottom:0}
#invite-choices{grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr))}
.net-rows .who{flex:1 1 220px;min-width:0;overflow-wrap:anywhere}
.net-rows .who .sub{display:block;font-size:var(--fs-xs);color:var(--text-muted)}
.net-find{width:100%;max-width:420px;margin-bottom:var(--s-3)}
.net-mark{letter-spacing:.08em;white-space:nowrap}
.net-mark-line{display:flex;align-items:baseline;gap:var(--s-3)}
.net-mark-line .net-mark{font-size:var(--fs-2xl)}
#net-title,#invite-network{overflow-wrap:anywhere}
#join-card.over{outline:2px dashed var(--accent);outline-offset:2px}
#join-fixed mark{background:var(--warn);color:var(--surface);border-radius:3px;padding:0 1px}
#invite-advanced>.stack{margin-top:var(--s-3)}
#confirm-body .field{margin-top:var(--s-3)}
legend{padding:0;font-weight:620;margin-bottom:var(--s-2)}
"""


JS = r"""
// ── the network: members, inviting, joining ─────────────────────────────────

// `members.status` as last read, or null. The one description of the network
// this page has; every view below, Home and the bar across the top read it.
// `NET_OLD`: the machine being driven is from before these networks.
let NET = null, NET_OLD = false;

// ---- words -----------------------------------------------------------------
// A name somebody else chose, shown without the characters that could hide it
// or turn the rest of the line around. Escaping is for whoever builds markup.
const plainName = (text) => String(text == null ? "" : text).replace(
  /[\u0000-\u001f\u007f-\u009f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g, "\ufffd");
const netWho = (row) => nodeLabel(row.node, plainName(row.name));
const inFours = (text) => plainName(text).replace(/\s+/g, "")
  .replace(/(.{4})(?=.)/g, "$1 ");
const fmtDate = (seconds) => new Date(seconds * 1000)
  .toLocaleString(LANG, {dateStyle:"medium", timeStyle:"short"});
const secondsLeft = (at) => Math.max(0, Math.round(at - Date.now() / 1000));
// Minutes and seconds while it is short: that is a code being typed right now.
function fmtLeft(seconds){
  if(seconds >= 3600) return fmtDuration(seconds);
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}
// The sentence for a reason, or the node's own words when it gave a reason this
// page has never heard of.
function whyText(family, why, params, spare){
  const key = family + ".why." + why;
  return STRINGS[key] != null ? t(key, params)
    : t("net.refused", {reason: spare || why || t("common.unknown")});
}
function refusal(answer){
  const why = (answer.detail || {}).why;
  if(why) return whyText(STRINGS["invite.why." + why] != null ? "invite" : "net", why, {},
                         answer.error);
  if(answer.code === "failed") return t("net.why.failed");
  if(answer.code === "refused") return t("net.no_right");
  if(answer.code === "unavailable") return t("net.no_answer");
  return t("net.refused", {reason: refusalText(answer) || t("common.unknown")});
}

// ---- reading it ------------------------------------------------------------
let NET_ERROR = "";
async function loadNet(){
  try{
    const answer = await CHANNEL.ask("members.status");
    NET_OLD = !answer.ok && answer.code === "not_found";
    if(NET_OLD) NET = null;
    if(answer.ok){ NET = answer.data; NET_ERROR = ""; await turnPages(); }
    else NET_ERROR = NET_OLD ? t("net.too_old") : refusal(answer);
  }catch(error){
    if(isStale(error)) return;
    NET_ERROR = t("net.no_answer");
  }
  paintNet();
}
function forgetNet(){
  NET = null; NET_OLD = false; NET_ERROR = ""; NET_IGNORED.clear(); NET_TICKED.clear(); GIVEN_UP.clear();
  for(const page of Object.values(NET_PAGES)) Object.assign(page, {query:"", offset:0, rows:null});
  $$(".net-find").forEach((field) => { field.value = ""; });
  $("invite-address").value = "";
  hideInvitation(); stopScan();
  JOIN_TURN += 1; JOIN_READING += 1;
  $("join-text").value = ""; $("join-fix").hidden = true; setMessage("join-read", "");
  setHTML("join-result", ""); setHTML("invite-list", ""); setHTML("invite-hosts", "");
  setMessage("net-msg", ""); setMessage("invite-progress", "");
  paintNet();
}
EVENTS.on(["network"], () => {
  loadNet();
  if(ROUTER.sub === "add" && ROUTER.part === "invite") loadInvitations();
});
// The two halves of *Add a machine*: `half` is the one on show, if any.
function enterAdd(half){
  if(half !== "use") stopScan();
  loadNet();
  if(half === "invite"){ loadInvitations(); loadHosts(); }
  if(half === "use") followJoin(true);
}
const NET_VIEWS = {members: ["machines", "network"], invite: ["machines", "add/invite"],
                   join: ["machines", "add/use"], update: ["settings", "update"]};
const goNet = (view) => ROUTER.go(...NET_VIEWS[view]);
document.addEventListener("click", (event) => {
  const go = event.target.closest("[data-go]");
  if(go) goNet(go.dataset.go);
});

// ---- lists longer than a page ------------------------------------------------
// `of` is the node's name for the list; `rows` is null while the first page, the
// one that came with `members.status`, is the one shown.
const NET_LIMIT = 20;
const netPage = (of) => ({of, query:"", offset:0, limit:NET_LIMIT, total:0, rows:null});
const NET_PAGES = {members:netPage("members"), bans:netPage("bans"), known:netPage("known"),
                   old:netPage("known"), late:netPage("not_ready")};
const netCount = (of) => {
  const counts = (NET || {}).counts || {};
  return counts[of] != null ? counts[of] : ((NET || {})[of] || []).length;
};
const netRows = (name) => NET_PAGES[name].rows || (NET || {})[NET_PAGES[name].of] || [];
async function turnPage(page){
  const {query, offset} = page;
  if(!query && !offset){ page.rows = null; page.total = netCount(page.of); return; }
  const answer = await CHANNEL.ask("members.list", {of:page.of, query, offset, limit:page.limit});
  if(query !== page.query || offset !== page.offset) return;      // typed on since
  if(!answer.ok){ setMessage("net-msg", refusal(answer), true); return; }
  if(offset && offset >= answer.data.total){ page.offset = 0; return turnPage(page); }
  page.rows = answer.data.rows; page.total = answer.data.total;
}
const turnPages = () => Promise.all(Object.values(NET_PAGES).map(turnPage));
async function showPage(page){
  try{ await turnPage(page); }
  catch(error){ if(!isStale(error)) setMessage("net-msg", t("net.no_answer"), true); return; }
  paintNet();
}
// The search and the pages of one list, there only when it needs them.
function paintPages(){
  for(const [name, page] of Object.entries(NET_PAGES)){
    const long = netCount(page.of) > page.limit;
    $("net-find-" + name).hidden = !long;
    $("net-page-" + name).hidden = !long;
    if(long) paintPager(page, "net-page-" + name, () => showPage(page));
  }
}
const nobodyFound = (name) => NET_PAGES[name].query && !netRows(name).length
  ? '<p class="muted">' + esc(t("net.find_none")) + "</p>" : "";
for(const [name, page] of Object.entries(NET_PAGES))
  $("net-find-" + name).addEventListener("input", debounce(() => {
    page.query = $("net-find-" + name).value.trim(); page.offset = 0; showPage(page);
  }, 250));
// The field sits in a form that founds a network: Enter there is no answer to that.
$("net-find-known").addEventListener("keydown", (event) => {
  if(event.key === "Enter") event.preventDefault();
});

// ---- where this machine stands ---------------------------------------------
const inNetwork = () => !!(NET && NET.adopted);
const inVersion1 = () => !!(NET && !NET.adopted && (NET.other_root ||
  ["member", "root"].includes(((STATE || {}).trust || {}).standing)));
// What is wrong with it, for the bar on every screen and for Home; null when
// nothing is. `soon` is what Home does not say by itself.
function netNotice(net, trust){
  const said = trust.standing;
  if(!net){
    return NET_OLD && (said === "expired" || said === "none")
      ? {tone:"warn", go:"update", head:t("net.too_old")} : null;
  }
  if(!net.adopted){
    if((net.offers || []).length) return {tone:"warn", go:"members", head:t("net.bar_choose")};
    if(said === "member" || said === "root") return null;
    return said === "expired" ? {tone:"danger", go:"join", head:t("net.bar_v1_expired")}
      : {tone:"warn", go:"join", head:t("net.bar_none")};
  }
  if(net.banned) return {tone:"danger", go:"members", head:t("net.bar_banned")};
  if(net.membership == null && !net.legacy_allowed)
    return {tone:"danger", go:"members", head:t("net.bar_expired")};
  const own = ownRow(net);
  if(own && own.expires_at && secondsLeft(own.expires_at) <= 3 * 86400)
    return {tone:"warn", go:"members", soon:true,
            head:t("net.bar_expires", {date:fmtDate(own.expires_at)})};
  return null;
}
const ownRow = (net) => net.own || (net.members || []).find((row) => row.self);
const GO_WORDS = {join:"join.title", members:"net.see", update:"console.updates"};
function paintStandingBar(){
  const notice = STATE ? netNotice(NET, STATE.trust || {}) : null;
  // Home says the same thing in its own first line, and Machines, to a machine
  // in no network, in the card above its list and on the pages behind it.
  $("standing-bar").hidden = !notice || (ROUTER.section === "home" && !notice.soon) ||
    (ROUTER.section === "machines" && !!NET && !NET.adopted);
  if(!notice) return;
  $("standing-bar").classList.toggle("warn", notice.tone === "warn");
  $("standing-head").textContent = notice.head;
  $("standing-go").dataset.go = notice.go;
  $("standing-go").textContent = t(GO_WORDS[notice.go]);
}
// One line on the list of machines: which network this is, and what waits there.
function paintNetLine(){
  const adopted = inNetwork(), asking = netAsking().length;
  $("net-line").hidden = !NET;
  if(!NET) return;
  $("net-line-name").textContent = adopted ? plainName(NET.name) : t("net.title");
  $("net-line-mark").textContent = adopted ? inFours(NET.mark) : "";
  $("net-line-what").textContent = adopted ? plural(netCount("members"), "machine")
    : t((NET.offers || []).length ? "net.bar_choose" : inVersion1() ? "net.elsewhere"
        : (STATE && STATE.trust || {}).standing === "expired" ? "net.bar_v1_expired" : "net.bar_none");
  $("net-line-go").textContent = t(adopted || NET.other_root ? "net.see"
    : (NET.offers || []).length ? "console.home_choose" : "net.create");
  $("net-line-asking").hidden = !asking;
  $("net-line-asking").textContent = asking ? t("net.asking", {count: asking}) : "";
}
// Those nothing speaks for, that this machine may let back in and has not been
// told to ignore.
const netAsking = () => inNetwork() && NET.may_invite
  ? (NET.unrecognised || []).filter((row) => !NET_IGNORED.has(row.key)) : [];

// ---- the page --------------------------------------------------------------
const NET_IGNORED = new Set();
const ROLE_NAMES = {root:"net.role_root", inviter:"net.role_inviter",
                    retired:"net.role_retired", member:"net.role_member",
                    provisional:"net.role_provisional"};
const act = (what, key, label, tone) =>
  '<button class="sm' + (tone ? " " + tone : "") + '" data-net-act="' + what +
  '" data-key="' + esc(key) + '">' + esc(t(label)) + "</button>";

function memberActs(net, row){
  if(row.self || row.role === "root") return "";
  let out = "";
  const plain = row.role === "member" || row.role === "retired";
  if(net.is_root && plain) out += act("designate", row.key, "net.designate");
  if(net.is_root && row.role === "inviter")
    out += act("retire", row.key, "net.retire") + act("remove", row.key, "net.remove", "danger");
  if(net.is_root && row.retired) out += act("drop", row.key, "net.drop");
  if(net.may_invite && (plain || row.role === "provisional")) out += act("ban", row.key, "net.ban", "danger");
  return out;
}
function memberHTML(net, row){
  const old = net.legacy_allowed && !row.committed;
  return '<div><span class="who">' + esc(netWho(row)) +
    (row.expires_at ? '<span class="sub">' +
      esc(t("net.until", {date:fmtDate(row.expires_at)})) + "</span>"
     : row.role === "retired" ? '<span class="sub">' + esc(t("net.retired_out")) + "</span>" : "") +
    (row.role === "provisional" ? '<span class="sub">' +
      esc(t("net.provisional_out", {who: plainName(row.host)})) + "</span>" : "") +
    "</span>" +
    (row.self ? badge(t("net.this_one"), "accent") : "") +
    badge(t(ROLE_NAMES[row.role] || "common.unknown"),
          row.role === "root" || row.role === "inviter" ? "info" : "") +
    (old ? badge(t("net.v1_open"), "warn") : "") +
    memberActs(net, row) + "</div>";
}
function paintNet(){
  paintStandingBar(); paintNetLine(); paintInvitePanel(); paintJoinHas();
  if(ROUTER.sub === "add") paintAdd();
  if(STATE && ROUTER.section === "home") paintHome(STATE);
  const net = NET;
  $("net-loading").hidden = !!net && !NET_ERROR;
  setMessage("net-loading", NET_ERROR || t("common.loading"), !!NET_ERROR);
  const adopted = inNetwork(), out = !!net && !adopted;
  const offers = out ? net.offers || [] : [];
  $("net-offers-card").hidden = !offers.length;
  setHTML("net-offers", offers.map((row) => '<div><span class="who"><b>' +
    esc(plainName(row.name)) + '</b><span class="sub net-mark mono">' + esc(inFours(row.mark)) +
    "</span></span>" + act("adopt", row.net, "net.choose_this") + "</div>").join(""));
  const elsewhere = out && !!net.other_root;
  $("net-elsewhere").hidden = !elsewhere;
  if(elsewhere) $("net-elsewhere-text").textContent =
    t("net.elsewhere_text", {node: shortId(net.other_root)});
  if(net) paintPages();
  $("net-create-card").hidden = !out || elsewhere;
  if(out && !elsewhere) paintCreate(net);
  $("net-leave").hidden = !adopted;
  ["net-card", "net-members-card"].forEach((id) => { $(id).hidden = !adopted; });
  const trust = (STATE || {}).trust || {};
  $("net-v1").hidden = !(NET_OLD || (net && (net.legacy_allowed ||
    (out && trust.standing && trust.standing !== "none"))));
  $("net-settings").hidden = !(adopted && net.is_root);
  if(!adopted){
    ["net-unknown-card", "net-bans-card", "net-old-card", "net-upgrade"].forEach((id) => { $(id).hidden = true; });
    return;
  }
  $("net-title").textContent = plainName(net.name);
  $("net-mark").textContent = inFours(net.mark);
  $("net-role").textContent = t(net.banned ? "net.you_banned" : net.is_root ? "net.you_root"
    : net.may_invite ? "net.you_inviter" : net.membership === 2 ? "net.you_new"
    : net.membership == null ? "net.you_out" : "net.you_member");
  $("net-invite").hidden = !net.may_invite;
  $("net-count").textContent = plural(netCount("members"), "machine");
  setHTML("net-members", netRows("members").map((row) => memberHTML(net, row)).join("") +
    nobodyFound("members"));
  $("net-bans-card").hidden = !netCount("bans");
  setHTML("net-bans", netRows("bans").map((row) => '<div><span class="who">' + esc(netWho(row)) +
    "</span>" + (net.may_invite ? act("unban", row.key, "net.unban") : "") +
    (net.is_root && row.retired ? act("drop", row.key, "net.drop") : "") + "</div>").join("") +
    nobodyFound("bans"));
  $("net-old-card").hidden = !(net.may_invite && netCount("known"));
  setHTML("net-old", netRows("old").map((row) => '<div><span class="who">' + esc(netWho(row)) +
    "</span>" + act("accept", row.node, "net.accept") + "</div>").join("") + nobodyFound("old"));
  const unknown = netAsking();
  $("net-unknown-card").hidden = !unknown.length;
  setHTML("net-unknown", unknown.map((row) => '<div><span class="who mono">' +
    esc(shortId(row.key)) + (row.address ? '<span class="sub">' + esc(plainName(row.address)) +
    "</span>" : "") + "</span>" + act("accept", row.key, "net.accept") +
    act("ignore", row.key, "net.ignore") + "</div>").join(""));
  paintUpgrade(net);
  // A field somebody is in is theirs until they leave it.
  if(!$("net-settings").contains(document.activeElement)){
    $("net-new-name").value = plainName(net.name);
    $("net-new-days").value = net.member_days || "";
  }
}

// ---- creating it -----------------------------------------------------------
let NET_KEY_FILE = null;
async function findKeyFile(){
  NET_KEY_FILE = "node.key";
  try{
    const answer = await CHANNEL.ask("config.get");
    const row = ((answer.data || {}).settings || []).find((entry) => entry.name === "data");
    if(row && row.value) NET_KEY_FILE = String(row.value).replace(/\/+$/, "") + "/node.key";
  }catch(_){}
  if(NET && !NET.adopted) paintCreate(NET);
}
function paintCreate(net){
  if(NET_KEY_FILE === null) findKeyFile();
  $("net-backup-text").textContent = t("net.backup", {file: NET_KEY_FILE || "node.key"});
  const known = netRows("known");
  $("net-known-block").hidden = !netCount("known");
  // Drawn once for one set of machines: a repaint must not take the focus away.
  paintLive("net-known", JSON.stringify([NET_PAGES.known.query,
                                         known.map((row) => [row.node, row.name])]), () =>
    known.map((row) => '<label class="check"><input type="checkbox" value="' + esc(row.node) +
      '"' + (NET_TICKED.has(row.node) ? " checked" : "") + '><span class="who">' +
      esc(netWho(row)) + "</span></label>").join("") + nobodyFound("known"), {});
}
// The machines ticked, on every page of the list. More than one decision takes
// can be accepted afterwards, one by one.
const NET_TICKED = new Set(), NET_AT_ONCE = 256;
$("net-known").addEventListener("change", (event) => {
  NET_TICKED[event.target.checked ? "add" : "delete"](event.target.value);
});
$("net-create").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("net-name").value.trim();
  const say = (key, field) => {
    setMessage("net-create-msg", t(key), true); $(field).focus();
  };
  if(!name) return say("net.name_missing", "net-name");
  if(new TextEncoder().encode(name).length > 64) return say("net.name_long", "net-name");
  if(!$("net-backup").checked) return say("net.backup_missing", "net-backup");
  const members = [...NET_TICKED];
  if(members.length > NET_AT_ONCE) return setMessage("net-create-msg",
    t("net.known_most", {count: NET_AT_ONCE}), true);
  setMessage("net-create-msg", t("net.working"));
  await netDo("members.create", {name, members}, event.submitter, "net-create-msg", "net.created");
});

// ---- deciding --------------------------------------------------------------
// One decision: asked, said, and read back. True once the node took it.
async function netDo(op, params, button, where, done){
  let ok = false;
  await withBusy(button, async () => {
    try{
      const answer = await CHANNEL.ask(op, params);
      ok = answer.ok;
      setMessage(where, ok ? "" : refusal(answer), !ok);
      if(ok && answer.data.on_disk === false) setMessage(where, t("net.not_saved"), true);
      if(ok) toast(t(done || "net.done"), "ok");
    }catch(error){
      if(!isStale(error)) setMessage(where, t("net.no_answer"), true);
      return;
    }
    await loadNet();
  });
  if(!ok) $(where).scrollIntoView({block:"nearest"});
  return ok;
}
const ask = (title, text, label, danger, extra) => confirmHere({
  title: t(title), danger: !!danger, confirmLabel: t(label),
  body: "<p>" + esc(text) + "</p>" + (extra || "")});
const findMember = (key) => Object.keys(NET_PAGES).flatMap(netRows)
  .find((row) => row.key === key || row.node === key) || {node:key.slice(0, 40), name:""};
// What only that machine vouched for falls with it: the members it let in, shown
// first, and kept only if somebody recognises them. True once it was done.
async function undoing(op, key, button, text){
  const answer = await CHANNEL.ask("members.falls_with", {node:key});
  if(!answer.ok){ setMessage("net-msg", refusal(answer), true); return; }
  const falls = answer.data.members || [], bans = answer.data.bans || [];
  const more = ((answer.data.counts || {}).members || 0) - falls.length;
  const extra = (falls.length ? "<p>" + esc(t("net.remove_members")) + '</p><div class="net-rows">' +
      falls.map((row) => '<label class="check"><input type="checkbox" data-net-keep value="' +
        esc(row.key) + '"><span class="who">' + esc(netWho(row)) + "</span></label>").join("") +
      "</div>" : "") +
    (more > 0 ? "<p>" + esc(t("net.remove_more", {count: more})) + "</p>" : "") +
    (bans.length ? "<p>" + esc(t("net.remove_bans",
      {list: bans.map(netWho).join(", ")})) + "</p>" : "");
  if(!await ask("net." + op, t(text, {who: netWho(findMember(key))}), "net." + op, true, extra))
    return;
  const keep = $$("#confirm-body [data-net-keep]:checked").map((box) => box.value);
  return netDo("members.authority", {[op]:[key], keep}, button, "net-msg");
}

const NET_ACTS = {
  adopt: async (key, button) => {
    const offer = (NET.offers || []).find((row) => row.net === key) || {};
    if(await ask("net.choose", t("net.adopt_ask", {name: plainName(offer.name),
                 mark: inFours(offer.mark)}), "net.choose_this"))
      return netDo("members.adopt", {net:key}, button, "net-msg");
  },
  designate: async (key, button) => {
    if(await ask("net.designate", t("net.designate_ask", {who: netWho(findMember(key))}),
                 "net.designate"))
      return netDo("members.authority", {designate:[key]}, button, "net-msg");
  },
  retire: async (key, button) => {
    if(await ask("net.retire", t("net.retire_ask", {who: netWho(findMember(key))}), "net.retire"))
      return netDo("members.authority", {retire:[key]}, button, "net-msg");
  },
  remove: (key, button) => undoing("remove", key, button, "net.remove_ask"),
  drop: (key, button) => undoing("drop", key, button, "net.drop_ask"),
  ban: async (key, button) => {
    const reasons = '<label class="field"><span data-i18n="console.reason">Reason</span>' +
      '<select id="net-ban-why">' + [[1, "net.ban_stolen"], [2, "net.ban_replaced"],
        [3, "net.ban_left"], [0, "net.ban_other"]].map(([value, label]) =>
        '<option value="' + value + '">' + esc(t(label)) + "</option>").join("") +
      "</select></label>";
    if(!await ask("net.ban", t("net.ban_ask", {who: netWho(findMember(key))}),
                  "net.ban", true, reasons)) return;
    return netDo("members.ban", {node:key, reason:Number($("net-ban-why").value)},
                 button, "net-msg");
  },
  unban: async (key, button) => {
    if(await ask("net.unban", t("net.unban_ask", {who: netWho(findMember(key))}), "net.unban"))
      return netDo("members.unban", {node:key}, button, "net-msg");
  },
  accept: async (key, button) => {
    const known = netRows("old").find((row) => row.node === key);
    if(await ask("net.accept", known ? t("net.accept_old", {who: netWho(known)})
                 : t("net.accept_ask", {who: inFours(key.slice(0, 16))}), "net.accept"))
      return netDo("members.accept", {node:key}, button, "net-msg");
  },
  ignore: (key) => { NET_IGNORED.add(key); paintNet(); },
};
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-net-act]");
  if(!button || !NET) return;
  try{ await NET_ACTS[button.dataset.netAct](button.dataset.key, button); }
  catch(error){ if(!isStale(error)) setMessage("net-msg", t("net.no_answer"), true); }
});
$("net-settings-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const params = {}, name = $("net-new-name").value.trim(), days = Number($("net-new-days").value);
  if(new TextEncoder().encode(name).length > 64){
    setMessage("net-msg", t("net.name_long"), true); $("net-new-name").focus(); return;
  }
  if(name && name !== plainName(NET.name)) params.name = name;
  if(days && days !== NET.member_days) params.member_days = days;
  if(Object.keys(params).length)
    netDo("members.authority", params, event.submitter, "net-msg");
});
async function leaveNetwork(button, where){
  if(!NET) await loadNet();
  if(!inNetwork()) return;
  if(await ask("net.leave", t(NET.is_root ? "net.leave_root" : "net.leave_ask",
               {name: plainName(NET.name)}), "net.leave", true)){
    if(await netDo("members.leave", {}, button, where, "net.left")) setHTML("join-result", "");
  }
}
$("net-leave").addEventListener("click", (event) => leaveNetwork(event.currentTarget, "net-msg"));
$("net-invite").addEventListener("click", () => goNet("invite"));
$("net-to-join").addEventListener("click", () => goNet("join"));

// ---- from version 1 to version 2 -------------------------------------------
// Machines the closing would leave behind: members that have not confirmed version
// 2 (`not_ready`), and those known by a version 1 certificate alone (`known`). The
// ones given up are held here, name and all, whatever page of the list is shown.
const GIVEN_UP = new Map();
function paintUpgrade(net){
  $("net-upgrade").hidden = !net.legacy_allowed;
  if(!net.legacy_allowed) return;
  $("net-commit").textContent = t(net.committed ? "net.commit_undo" : "net.commit_do");
  $("net-commit").className = net.committed ? "" : "primary";
  $("net-commit-state").textContent = net.committed ? t("net.commit_is") : "";
  const late = netRows("late"), alone = (net.inviters || 0) < 2;
  $("net-close-text").textContent = t(!net.is_root ? "net.close_elsewhere"
    : alone ? "net.close_alone" : netCount("not_ready") ? "net.close_late"
    : netCount("known") ? "net.close_old" : "net.close_ready");
  $("net-close").hidden = !net.is_root;
  $("net-close").disabled = alone;
  if(!net.is_root){
    setHTML("net-not-ready", ""); delete $("net-not-ready").dataset.shape;
    $("net-find-late").hidden = $("net-page-late").hidden = true;
    return;
  }
  paintLive("net-not-ready", JSON.stringify([NET_PAGES.late.query, late]), () =>
    late.map((row) => row.self ? '<div><span class="who">' + esc(netWho(row)) +
      '<span class="sub">' + esc(t("net.commit_first")) + "</span></span></div>"
      : '<label class="check"><input type="checkbox" value="' + esc(row.key) + '"' +
      (GIVEN_UP.has(row.key) ? " checked" : "") + '><span class="who">' + esc(netWho(row)) +
      '<span class="sub">' + esc(t("net.give_up")) + "</span></span></label>").join("") +
    nobodyFound("late"), {});
}
$("net-not-ready").addEventListener("change", (event) => {
  const key = event.target.value;
  if(event.target.checked) GIVEN_UP.set(key, netWho(findMember(key))); else GIVEN_UP.delete(key);
});
$("net-commit").addEventListener("click", async (event) => {
  const button = event.currentTarget, on = !NET.committed;
  if(await ask(on ? "net.commit_do" : "net.commit_undo",
               t(on ? "net.commit_ask" : "net.commit_undo_ask"),
               on ? "net.commit_do" : "net.commit_undo"))
    await netDo("members.commit", {on}, button, "net-msg");
});
$("net-close").addEventListener("click", async (event) => {
  const button = event.currentTarget, late = netCount("not_ready");
  const left = netRows("late").filter((row) => !GIVEN_UP.has(row.key)).map(netWho);
  if(left.length || GIVEN_UP.size < late){
    setMessage("net-msg", t("net.close_waiting",
      {list: left.join(", ") || plural(late - GIVEN_UP.size, "machine")}), true);
    $("net-msg").scrollIntoView({block:"nearest"});
    return;
  }
  const old = netRows("old"), more = netCount("known") - old.length;
  const lost = [...GIVEN_UP.values(), ...old.map(netWho), ...(more > 0 ? [plural(more, "machine")] : [])];
  if(await ask("net.close_do", lost.length ? t("net.close_ask_lost", {list: lost.join(", ")})
               : t("net.close_ask"), "net.close_do", true))
    await netDo("members.authority", {legacy_allowed:false,
                  given_up:[...GIVEN_UP.keys(), ...old.map((row) => row.node)]},
                button, "net-msg");
});

// ---- inviting --------------------------------------------------------------
const INVITE_TIMES = {short:[[300, "minute", 5], [900, "minute", 15], [1800, "minute", 30],
                             [3600, "hour", 1]],
                      long:[[3600, "hour", 1], [86400, "hour", 24], [604800, "day", 7],
                            [2592000, "day", 30]]};
const INVITE_USUAL = {short:900, long:86400};
for(const form of ["short", "long"])
  $("invite-" + form + "-for").innerHTML = INVITE_TIMES[form].map(([seconds, unit, count]) =>
    '<option value="' + seconds + '"' + (seconds === INVITE_USUAL[form] ? " selected" : "") +
    ">" + esc(plural(count, unit)) + "</option>").join("");

// The invitation on screen: a secret, so it is held here only while it is shown.
let MADE = null, MADE_TIMER = null, INVITING = false;

function paintInvitePanel(){
  $("invite-none").hidden = !NET || inNetwork();
  if(NET && !inNetwork()){
    // One of version 1 is in a network, which cannot let anybody in this way.
    const far = NET.other_root;
    $("invite-none-title").textContent = t(inVersion1() ? "net.elsewhere" : "invite.none");
    $("invite-none-text").textContent = far ? t("net.elsewhere_text", {node: shortId(far)})
      : t("invite.none_sub");
    $("invite-create").hidden = !!far;
  }
  const may = inNetwork() && NET.may_invite && !NET.banned;
  $("invite-panel").hidden = !may;
  $("invite-not-allowed").hidden = !inNetwork() || may;
  if(inNetwork() && !may){
    const able = (NET.officers || NET.members || [])
      .filter((row) => row.role === "root" || row.role === "inviter").map(netWho);
    $("invite-who").textContent = t("invite.who_can", {list: able.join(", ")});
  }
}
async function makeInvitation(form, lan, button){
  if(INVITING) return;
  INVITING = true;
  // An address given by hand is this machine's on the Internet: it says more
  // than "this local network only", which is another way out of the same trouble.
  const addresses = lan ? "" : $("invite-address").value.trim();
  const buttons = ["invite-short", "invite-long", "invite-try-lan", "invite-try-long",
                   "invite-try-address"].map($);
  hideInvitation();
  setMessage("invite-progress", t(addresses ? "invite.making_address"
    : lan ? "invite.making_lan" : "invite.making"));
  buttons.forEach((each) => { each.disabled = true; });
  button.setAttribute("aria-busy", "true");
  let problem = null;
  try{
    const answer = await CHANNEL.ask("invite.create", {form, lan, ...(addresses ? {addresses} : {}),
      seconds: Number($("invite-" + form + "-for").value), label: $("invite-label").value.trim()});
    if(answer.ok) showInvitation(answer.data); else problem = answer;
  }catch(error){
    if(!isStale(error)) problem = {code:"unavailable"};
  }finally{
    INVITING = false;
    buttons.forEach((each) => { each.disabled = false; });
    button.removeAttribute("aria-busy");
    setMessage("invite-progress", "");
  }
  if(problem) showInviteProblem(form, lan, problem);
  loadInvitations();
}
// Ways out that a click can take: a code that works on the local network when
// nobody outside can reach us, a long invitation when a short one asks for more
// than this network can prove.
const NEEDS_REACH = ["no_host", "no_witness", "no_ipv4"];
const NEEDS_ADDRESS = ["no_host", "no_witness", "address"];
const LONG_HELPS = ["no_witness", "no_ipv4", "host_silent", "host_refused", "host_full", "clock"];
function showInviteProblem(form, lan, answer){
  const why = (answer.detail || {}).why || "";
  $("invite-problem-text").textContent = refusal(answer);
  $("invite-try-lan").hidden = lan || !NEEDS_REACH.includes(why);
  $("invite-try-lan").dataset.form = form;
  $("invite-try-long").hidden = form === "long" || !LONG_HELPS.includes(why);
  $("invite-try-long").dataset.lan = lan ? "1" : "";
  $("invite-try-address").hidden = lan || !NEEDS_ADDRESS.includes(why);
  $("invite-problem").hidden = false;
}
function hideInvitation(){
  clearInterval(MADE_TIMER); MADE = null;
  $("invite-made").hidden = true; $("invite-problem").hidden = true;
  $("invite-code").textContent = ""; $("invite-text").value = "";
  setHTML("invite-qr", ""); $("invite-qr-block").open = false;
}
function showInvitation(made){
  MADE = made;
  const short = made.form === "short";
  $("invite-made-title").textContent = t(short ? "invite.made_short" : "invite.made_long");
  $("invite-code").hidden = !short; $("invite-text").hidden = short;
  $(short ? "invite-code" : "invite-text")[short ? "textContent" : "value"] =
    short ? inFours(made.text) : made.text;
  $("invite-save").hidden = short || !made.file;
  $("invite-step-1").textContent = t(short ? "invite.step_short" : "invite.step_long");
  $("invite-network").textContent = plainName(made.network);
  $("invite-mark").textContent = inFours(made.mark);
  const hosts = made.hosts || [];
  const notes = [];
  if(made.lan) notes.push(t("invite.note_lan"));
  else if(hosts.some((row) => !row.checked)) notes.push(t("invite.note_unchecked"));
  setHTML("invite-notes", notes.map((text) =>
    '<div class="notice warn"><span>' + esc(text) + "</span></div>").join(""));
  $("invite-by").textContent = t("invite.by", {list: hosts.map((row) =>
    netWho(row) + " (" + (row.addresses || []).map(plainName).join(", ") + ")").join("; ")});
  const picture = qrHTML(made.qr_svg);
  $("invite-qr-block").hidden = !picture;
  $("invite-qr").innerHTML = picture;
  $("invite-made").hidden = false;
  clearInterval(MADE_TIMER);
  MADE_TIMER = setInterval(countDown, 1000);
  countDown();
  $("invite-made").focus({preventScroll:true});
  $("invite-made").scrollIntoView({block:"nearest"});
}
function countDown(){
  if(!MADE) return;
  const left = secondsLeft(MADE.expires_at);
  if(left) $("invite-left").textContent = t("invite.left", {time: fmtLeft(left)});
  else{ hideInvitation(); setMessage("invite-progress", t("invite.ran_out"), true); loadInvitations(); }
}
for(const form of ["short", "long"])
  $("invite-" + form).addEventListener("click", (event) =>
    makeInvitation(form, $("invite-lan").checked, event.currentTarget));
$("invite-try-lan").addEventListener("click", (event) =>
  makeInvitation(event.currentTarget.dataset.form, true, $("invite-" + event.currentTarget.dataset.form)));
$("invite-try-long").addEventListener("click", (event) =>
  makeInvitation("long", !!event.currentTarget.dataset.lan, $("invite-long")));
$("invite-try-address").addEventListener("click", () => {
  $("invite-more").open = $("invite-advanced").open = true;
  $("invite-lan").checked = false;
  $("invite-address").focus();
  $("invite-advanced").scrollIntoView({block:"nearest"});
});
// The two say opposite things: whoever sets one means it.
$("invite-address").addEventListener("input", () => { $("invite-lan").checked = false; });
$("invite-lan").addEventListener("change", () => {
  if($("invite-lan").checked) $("invite-address").value = "";
});
$("invite-done").addEventListener("click", hideInvitation);
$("invite-copy").addEventListener("click", () => MADE &&
  copyText(MADE.form === "short" ? inFours(MADE.text) : MADE.text));
$("invite-save").addEventListener("click", () => MADE && saveBytes(
  "invitation-" + String(MADE.mark || "nmesh").replace(/[^A-Z0-9]/gi, "") + ".nmesh",
  new TextEncoder().encode(MADE.file), "text/plain"));

// ---- those already made ----------------------------------------------------
const INVITE_STATES = {placed:["invite.state_waiting", "info"], used:["invite.state_used", "ok"],
                       completed:["invite.state_done", "ok"], withdrawn:["invite.state_withdrawn", ""],
                       expired:["invite.state_expired", ""]};
const inviteState = (row) =>
  row.status === "placed" && !secondsLeft(row.expires_at) ? "expired" : row.status;
async function loadInvitations(){
  let rows;
  try{
    const answer = await CHANNEL.ask("invite.list");
    if(!answer.ok) return;
    rows = answer.data.invitations || [];
  }catch(_){ return; }
  const mine = MADE && rows.find((row) => row.id === MADE.id);
  if(mine && (mine.status === "used" || mine.status === "completed")){
    const text = t("invite.joined", {who: netWho({node: mine.subject, name: mine.name}),
                                     mark: inFours(MADE.mark)});
    hideInvitation(); setMessage("invite-progress", text); toast(text, "ok");
  }else if(mine && mine.status === "withdrawn") hideInvitation();
  setHTML("invite-list", rows.length ? rows.slice().reverse().map((row) => {
    const state = inviteState(row), [word, tone] = INVITE_STATES[state] || ["common.unknown", ""];
    return '<div><span class="who">' + esc(row.label ? plainName(row.label)
        : t(row.form === "short" ? "invite.short" : "invite.long")) + '<span class="sub">' +
      esc(row.subject ? netWho({node: row.subject, name: row.name})
        : t(state === "expired" ? "invite.expired_on" : "invite.expires_on",
            {date: fmtDate(row.expires_at)})) + "</span></span>" +
      badge(t(word), tone) + (state === "placed" ? '<button class="sm danger" data-withdraw="' +
        esc(row.id) + '">' + esc(t("invite.withdraw")) + "</button>" : "") + "</div>";
  }).join("") : '<p class="muted">' + esc(t("invite.list_empty")) + "</p>");
}
$("invite-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-withdraw]");
  if(!button) return;
  await withBusy(button, async () => {
    try{
      const answer = await CHANNEL.ask("invite.withdraw", {id: button.dataset.withdraw});
      if(!answer.ok) setMessage("invite-progress", refusal(answer), true);
      else if(!answer.data.withdrawn) setMessage("invite-progress", t("invite.too_late"), true);
      else toast(t("invite.withdrawn"), "ok");
    }catch(error){ if(!isStale(error)) setMessage("invite-progress", t("net.no_answer"), true); }
  });
  loadInvitations();
});

// ---- who answers a newcomer ------------------------------------------------
async function loadHosts(){
  const query = $("invite-find").value.trim();
  try{
    const answer = await CHANNEL.ask("invite.hosts", {query});
    if(!answer.ok || query !== $("invite-find").value.trim()) return;
    const rows = answer.data.hosts || [], more = (answer.data.total || 0) - rows.length;
    paintHosts(rows);
    if(more > 0) $("invite-find").hidden = false;
    $("invite-hosts-more").hidden = !(more > 0);
    $("invite-hosts-more").textContent = more > 0 ? t("invite.hosts_more", {count: more}) : "";
  }catch(_){}
}
$("invite-find").addEventListener("input", debounce(loadHosts, 250));
function paintHosts(rows){
  setHTML("invite-hosts", rows.map((row) => '<label class="check"><input type="checkbox" value="' +
    esc(row.key) + '"' + (row.office ? " checked disabled" : row.ticked ? " checked" : "") +
    '><span class="who">' + esc(netWho(row)) + '<span class="sub">' +
    esc((row.addresses || []).length ? row.addresses.map(plainName).join(", ")
      : t("invite.no_address")) + "</span></span></label>").join(""));
  // `setHTML` leaves equal markup alone, and a box somebody ticked with it.
  rows.filter((row) => !row.office).forEach((row) => {
    const box = $$("#invite-hosts input").find((each) => each.value === row.key);
    if(box) box.checked = !!row.ticked;
  });
}
$("invite-hosts").addEventListener("change", async () => {
  const boxes = $$("#invite-hosts input");
  const keys = boxes.filter((box) => box.checked && !box.disabled).map((box) => box.value);
  try{
    const answer = await CHANNEL.ask("invite.set_hosts", {keys});
    setMessage("invite-hosts-msg", answer.ok ? t("common.saved") : refusal(answer), !answer.ok);
    loadHosts();
  }catch(error){ if(!isStale(error)) setMessage("invite-hosts-msg", t("net.no_answer"), true); }
});

// ---- joining ---------------------------------------------------------------
let JOIN_TURN = 0, JOIN_READING = 0;
const JOIN_MOST = 16000;          // what the node takes; a whole e-mail may be longer

// The invitation inside whatever was pasted, when the whole is too long to send.
function invitationIn(text){
  const clean = String(text == null ? "" : text).replace(/\u0000/g, "");
  if(clean.length <= JOIN_MOST) return clean;
  const at = clean.search(/nmesh2:/i);
  return at < 0 ? clean.slice(0, JOIN_MOST) : clean.slice(at, at + JOIN_MOST);
}
function paintJoinHas(){
  $("join-has").hidden = !inNetwork();
  if(inNetwork()) $("join-has-text").textContent =
    t("join.has", {name: plainName(NET.name), mark: inFours(NET.mark)});
}
// What a text is, or what is wrong with it: `[sentence, is it a mistake]`.
// Characters still to come are no mistake while somebody is typing them.
function joinRead(found){
  if(found.ok){
    if(found.form === "short")
      return [t(found.lan ? "join.read_short_lan" : "join.read_short",
                {address: plainName(found.address)}), false];
    const date = fmtDate(found.expires_at), mark = inFours(found.mark);
    return secondsLeft(found.expires_at) ? [t("join.read_long", {mark, date}), false]
      : [t("join.read_expired", {date}), true];
  }
  if(found.why === "empty") return ["", false];
  if(found.why === "length") return found.count < 0
    ? [t("join.missing", {count: -found.count}), false]
    : [t("join.extra", {count: found.count}), true];
  if(found.why === "character"){
    const code = String(found.character || "").codePointAt(0) || 0;
    const shown = plainName(found.character).trim() && plainName(found.character) !== "\ufffd"
      ? found.character : "U+" + code.toString(16).toUpperCase().padStart(4, "0");
    return [t("join.why.character", {character: shown}), true];
  }
  return [whyText("join", found.why, {network: plainName(found.network)}), true];
}
function paintJoinRead(found){
  const fix = !!(found.corrected || []).length && (found.ok || found.why === "confirm");
  $("join-fix").hidden = !fix; $("join-go").hidden = fix;
  if(!fix){ const [text, bad] = joinRead(found); setMessage("join-read", text, bad); return; }
  setMessage("join-read", "");
  const wrong = new Set(found.corrected);
  $("join-fixed").innerHTML = [...String(found.text || "").replace(/\s+/g, "")].map((c, i) =>
    (i && i % 4 === 0 ? " " : "") + (wrong.has(i) ? "<mark>" + esc(c) + "</mark>" : esc(c))).join("");
  $("join-fixed-where").textContent = t(found.lan ? "join.read_short_lan" : "join.read_short",
                                        {address: plainName(found.address)});
}
async function readJoin(){
  const turn = ++JOIN_READING, text = invitationIn($("join-text").value);
  if(!text.trim()){ paintJoinRead({ok:false, why:"empty"}); return; }
  try{
    const answer = await CHANNEL.ask("join.read", {text});
    if(turn !== JOIN_READING) return;           // typed on since
    if(answer.ok) paintJoinRead(answer.data);
    else setMessage("join-read", refusal(answer), true);
  }catch(error){
    if(turn === JOIN_READING && !isStale(error)) setMessage("join-read", t("net.no_answer"), true);
  }
}
$("join-text").addEventListener("input", debounce(readJoin, 250));
$("join-text").addEventListener("keydown", (event) => {
  // A code is one line: Enter means "go", as in any other field.
  if(event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if(!$("join-go").hidden) $("join-form").requestSubmit($("join-go"));
});

async function startJoin(button, confirmed){
  const text = invitationIn($("join-text").value);
  JOIN_READING += 1;                            // what was being read no longer matters
  if(!text.trim()){
    setMessage("join-read", t("join.why.empty"), true); $("join-text").focus(); return;
  }
  setHTML("join-result", "");
  await withBusy(button, async () => {
    try{
      const answer = await CHANNEL.ask("join.start", {text, confirmed: !!confirmed});
      if(!answer.ok) setMessage("join-read", refusal(answer), true);
      else if(!answer.data.ok && answer.data.why !== "running"){ paintJoinRead(answer.data); }
      else{
        $("join-fix").hidden = true; $("join-go").hidden = false;
        setMessage("join-read", "");
        await followJoin(false);
      }
    }catch(error){
      if(!isStale(error)) setMessage("join-read", t("net.no_answer"), true);
    }
  });
}
$("join-form").addEventListener("submit", (event) => {
  event.preventDefault(); startJoin($("join-go"), false);
});
$("join-yes").addEventListener("click", (event) => startJoin(event.currentTarget, true));
$("join-no").addEventListener("click", () => {
  $("join-fix").hidden = true; $("join-go").hidden = false; $("join-text").focus();
});

// The join goes on in the node whatever this page does; nothing here says
// "joined" before the node does. `quiet` is a look on arrival: it picks up a
// join still running and repeats a failure, and says nothing else.
async function followJoin(quiet){
  const turn = ++JOIN_TURN;
  for(let missed = 0; missed < 10;){
    let answer = null;
    try{ answer = await CHANNEL.ask("join.status"); }
    catch(error){ if(isStale(error)) return; }
    if(turn !== JOIN_TURN) return;
    if(answer && answer.ok){
      const state = answer.data;
      if(!state.running){ showJoinEnd(state, quiet); return; }
      missed = 0; quiet = false;
      setHTML("join-result", '<div class="notice"><span>' + esc(t("join.running")) +
        "</span></div>");
    }else missed += 1;
    await new Promise((done) => setTimeout(done, 1000));
    if(turn !== JOIN_TURN) return;
  }
  if(!quiet) setHTML("join-result", '<div class="notice warn"><span>' +
    esc(t("join.lost")) + "</span></div>");
}
function showJoinEnd(state, quiet){
  if(state.connected){
    if(quiet) return;
    $("join-text").value = "";                  // spent, and still a secret
    setHTML("join-result", '<article class="card"><div class="card-head"><div class="grow"><h2>' +
      esc(t("join.done", {name: plainName(state.network)})) + "</h2></div></div>" +
      '<div class="card-body"><p class="net-mark-line"><span class="muted">' + esc(t("net.mark")) +
      '</span><b class="net-mark mono">' + esc(inFours(state.mark)) + "</b></p><p>" +
      esc(t("join.compare")) + '</p><div class="btn-row"><button class="primary" data-go="members">' +
      esc(t("join.same")) + '</button><button class="danger" id="join-leave">' +
      esc(t("join.differs")) + "</button></div></div></article>");
    toast(t("join.done", {name: plainName(state.network)}), "ok");
    loadNet(); tick(false);
    return;
  }
  if(!state.why) return;
  const tried = state.tried || [];
  setHTML("join-result", '<div class="notice danger"><div class="stack"><p>' +
    esc(whyText("join", state.why, {}, state.detail)) + "</p>" +
    (tried.length ? '<details class="only-expert"><summary>' + esc(t("join.tried")) + "</summary><ul>" +
      tried.map((row) => '<li class="small">' + esc(plainName(row.uri) + " — " +
        whyText("join", row.why, {}, plainName(row.detail))) +
        (row.detail ? ' <code class="muted">' + esc(plainName(row.detail)) + "</code>" : "") +
        "</li>").join("") + "</ul></details>" : "") +
    "</div></div>");
}
$("join-result").addEventListener("click", (event) => {
  if(event.target.closest("#join-leave")) leaveNetwork(event.target, "join-read");
});

// ---- a file, or a picture --------------------------------------------------
async function openInvitation(file){
  if(!file) return;
  // An invitation is a few kilobytes: this much of anything else says so.
  let text = "";
  try{ text = await file.slice(0, 200000).text(); }catch(_){}
  $("join-text").value = invitationIn(text);
  if($("join-text").value.trim()) readJoin();
  else setMessage("join-read", t("join.file_empty"), true);
}
$("join-open").addEventListener("click", () => $("join-file").click());
$("join-file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  openInvitation(file);
});
["dragover", "dragleave", "drop"].forEach((name) =>
  $("join-card").addEventListener(name, (event) => {
    event.preventDefault();
    $("join-card").classList.toggle("over", name === "dragover");
    if(name !== "drop") return;
    if(event.dataTransfer.files.length) openInvitation(event.dataTransfer.files[0]);
    else{ $("join-text").value = invitationIn(event.dataTransfer.getData("text/plain")); readJoin(); }
  }));

// Scanning uses the browser's own BarcodeDetector. Where it is missing, say so:
// typing and pasting still work.
let SCAN_STOP = null;
async function startScan(){
  const video = $("join-video"), status = "join-read";
  let formats = [];
  try{ formats = await window.BarcodeDetector.getSupportedFormats(); }catch(_){}
  if(!formats.includes("qr_code")){ setMessage(status, t("join.no_scanner"), true); return; }
  let stream;
  try{
    stream = await navigator.mediaDevices.getUserMedia({video:{facingMode:"environment"}});
  }catch(_){
    // Denied, no camera, or a page not served over HTTPS/localhost.
    setMessage(status, t("join.no_camera"), true);
    return;
  }
  const detector = new window.BarcodeDetector({formats:["qr_code"]});
  video.srcObject = stream; video.hidden = false;
  $("join-scan").hidden = true; $("join-scan-stop").hidden = false;
  setMessage(status, t("join.point_camera"));
  const timer = setInterval(async () => {
    try{
      const found = await detector.detect(video);
      if(!SCAN_STOP || !found || !found.length) return;
      $("join-text").value = invitationIn(found[0].rawValue);
      stopScan(); readJoin();
    }catch(_){ /* a frame that could not be read is not an error worth showing */ }
  }, 350);
  SCAN_STOP = () => {
    clearInterval(timer);
    stream.getTracks().forEach((track) => track.stop());
    video.srcObject = null; video.hidden = true;
    $("join-scan").hidden = false; $("join-scan-stop").hidden = true;
    SCAN_STOP = null;
  };
  await video.play().catch(() => {});
}
function stopScan(){ if(SCAN_STOP) SCAN_STOP(); }
$("join-scan").addEventListener("click", startScan);
$("join-scan-stop").addEventListener("click", stopScan);

for(const [word, view] of [["net.title", "members"], ["invite.title", "invite"], ["join.title", "join"]])
  PALETTE.add(t(word), t("console.go_to"), () => goNet(view));

SCREENS["machines/network"] = {enter: loadNet};
"""

// The contacts, machine and package pages, run in a real browser against a
// console that is not there: every request is answered from this file, so an
// answer can be refused, malformed, or held back until somebody has moved on.
// Nothing here reaches a network.
//
//   node people_pages_test.js <directory of page assets> [scenario ...]
//
// One JSON line per scenario: {"name", "ok", "error"}.
const fs = require("fs");
const path = require("path");
const {chromium} = require(process.env.NMESH_PLAYWRIGHT || "playwright");

const ROOT = process.argv[2];
const ONLY = process.argv.slice(3);
const HOST = "http://console.invalid";
const ME = "0".repeat(40), A = "a".repeat(40), B = "b".repeat(40), C = "c".repeat(40);
const PKG = "d".repeat(40), KEY = "e".repeat(40);
const EVIL = '<img src=x onerror="window.pwned=1">';
const CAPS = ["status", "logs", "links", "invite", "update", "scan", "provision", "shell",
              "docker", "manage", "full"];

const scenarios = {};
function check(ok, what, seen){
  if(!ok) throw new Error(what + (seen === undefined ? "" : " — saw " + JSON.stringify(seen)));
}
async function until(what, read, wanted){
  const deadline = Date.now() + 4000;
  let seen;
  do{
    seen = await read();
    if(wanted ? wanted(seen) : seen) return seen;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }while(Date.now() < deadline);
  throw new Error("never happened: " + what + " — saw " + JSON.stringify(seen));
}
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
function gate(){
  const held = {};
  held.wait = new Promise((resolve) => { held.open = resolve; });
  return held;
}
const clone = (value) => JSON.parse(JSON.stringify(value));
const refuse = (error) => ({refused: {ok:false, code:"failed", error}});

// The console, as far as a page can tell. `op[name]` answers one operation of
// the control plane, `app["name.op"]` one of an app, `on[path]` one route.
class Console {
  constructor(){
    this.calls = [];
    this.active = [link({})];
    this.known = [{id:A, pseudo:"alpha", seen_ago:4, has_key:true, addresses:[],
                   address_status:[{uri:"tcp://192.0.2.7:9000", outcome:"timeout", ago:60}]}];
    this.pkg = {id:PKG, name:"tool", version:"1.0", kind:"app", signer_id:KEY, node_id:A,
      ts:1, attesters:1, published:true, trusted:false, notes:"", agreeing:0, needed:1,
      equivocated:false, subscription:null};
    this.apps = {chat:["peer"], contacts:["find", "add", "search"],
                 fleet:["relation", "enrol", "invite", "logs_policy"]};
    this.app = {
      "chat.peer": () => ({id:A, seen:true, contact:false, unread:0}),
      "contacts.find": () => ({contacts:[]}),
      "contacts.search": () => ({contacts:[]}),
      "fleet.relation": () => ({managed:false, operator:false, caps:[], operator_caps:[],
        capabilities:CAPS.map((name) => ({name, description:name}))}),
      "fleet.enrol": () => ({sent:true}),
    };
    this.op = {
      "node.state": () => ({id:ME, advertised:[]}),
      "node.list": (params) => ({items: params.scope === "active" ? this.active : this.known}),
      "apps.catalogue": () => ({apps: Object.entries(this.apps).map(([app, names]) =>
        ({app, operations:names.map((name) => ({name}))}))}),
      "apps.call": (params) => {
        const said = (this.app[params.app + "." + params.op] || (() => ({})))(params.args);
        return said && said.refused ? said : {result: said};
      },
      "control.catalogue": () => ({modules:[{module:"node",
        operations:["state", "list", "retry", "speedtest", "forget", "ping_node"].map((name) => ({name}))}]}),
      "packages.held": () => ({results:[]}),
      "packages.entry": () => this.pkg,
    };
    this.on = {};
    this.contacts = {me:ME, build:"", book:"b1", names:{}, offers:[], unsent:[],
      books:[book("b1", "Mine"), book("b2", "Work")],
      contacts:[{id:"c1", name:"Ada", note:"", fav:false, nodes:[{id:A, label:""}]},
                {id:"c2", name:"Bo", note:"", fav:false, nodes:[{id:B, label:""}]}]};
  }
  sent(what){
    return this.calls.filter((call) => call.what === what).map((call) => call.params);
  }
  async answer(where, method, query, body){
    if(where === "/api/control"){
      const params = body.params || {};
      this.calls.push({what:body.op, params});
      if(body.op === "apps.call")
        this.calls.push({what:params.app + "." + params.op, params:params.args});
      const said = this.op[body.op] ? await this.op[body.op](params) : {};
      return said && said.refused ? said.refused : {ok:true, id:body.id, result:said};
    }
    this.calls.push({what:where, params:method === "GET" ? query : body});
    if(this.on[where]) return this.on[where](method === "GET" ? query : body);
    if(where === "/api/contacts/state") return this.contacts;
    return where.startsWith("/api/contacts/") ? {ok:true} : {ok:false, error:"not found"};
  }
}
const book = (id, name, extra) => Object.assign({id, name, color:"blue", role:"owner", owner:ME,
  members:{}, shared:false, writable:true, count:2, default:id === "b1"}, extra || {});
function link(extra){
  return Object.assign({id:A, pseudo:"alpha", connected:true, transport:"tcp", rtt_ms:12, seen_ago:1,
    has_session:true, has_key:true, addresses:[], address_status:[],
    link:{scheme:"tcp", remote:"192.0.2.7:9000", since:60, malformed:0,
          counters:{bytes_in:10, bytes_out:20}, quality:{loss:0, probes:4, jitter_ms:1, samples_ms:[1, 2]},
          stats:{}}}, extra);
}

// ---- driving the page --------------------------------------------------------
async function open(browser, server, where, options){
  const page = await browser.newPage();
  await page.setViewportSize({width:1280, height:900});
  page.setDefaultTimeout(4000);
  page.errors = [];
  page.on("pageerror", (error) => page.errors.push(String(error)));
  if((options || {}).expert)
    await page.addInitScript(() => { try{ localStorage.setItem("nmesh_expert", "1"); }catch(_){} });
  await page.route("**/*", async (route) => {
    const request = route.request(), url = new URL(request.url());
    if(url.origin !== HOST) return route.abort();
    if(!url.pathname.startsWith("/api/")){
      const name = {"/contacts":"contacts.html", "/node":"node.html",
                    "/package":"package.html"}[url.pathname] || url.pathname.slice(1);
      const file = path.join(ROOT, path.basename(name));
      if(!fs.existsSync(file)) return route.fulfill({status:404, body:""});
      const type = {".html":"text/html", ".js":"text/javascript", ".css":"text/css"}[path.extname(file)];
      return route.fulfill({status:200, contentType:type, body:fs.readFileSync(file, "utf8")});
    }
    if(url.pathname === "/api/events") return route.abort();
    const said = await server.answer(url.pathname, request.method(),
      Object.fromEntries(url.searchParams), request.postDataJSON() || {});
    await route.fulfill({status:200, contentType:"application/json",
      body:JSON.stringify(said)}).catch(() => {});
  });
  await page.goto(HOST + where);
  if((options || {}).bare) return page;
  await page.waitForSelector(where.startsWith("/contacts") ? ".ct-book"
    : where.startsWith("/node") ? ".nv-title" : ".pkg-title");
  return page;
}
const text = (page, selector) => page.locator(selector).innerText();
const asking = (page) => page.evaluate(() => document.querySelector("#confirm-dialog").open);
const toasts = (page) => page.locator("#toasts").innerText();
const card = (page) => text(page, "#view");
async function clean(page){
  await pause(150);
  check(!(await page.evaluate(() => window.pwned)), "what a node said ran as code");
  check(!(await page.locator('img[src="x"]').count()), "what a node said became markup");
  check(!page.errors.length, "the page raised", page.errors);
}

// ---- the machine sheet -------------------------------------------------------
scenarios.simple_view_says_who_and_what_and_no_number = async (browser, server) => {
  const page = await open(browser, server, "/node#" + A);
  const seen = await card(page);
  for(const wanted of ["alpha", A, "Connected to this machine.", "Message", "Ask to manage", "Test", "Forget"])
    check(seen.includes(wanted), "the simple view must say " + wanted, seen);
  for(const hidden of ["12 ms", "tcp", "Addresses", "Speed test", "session"])
    check(!seen.includes(hidden), "the simple view must not say " + hidden, seen);
  await page.check("[data-expert-toggle]");
  const all = await card(page);
  for(const wanted of ["12 ms", "Addresses", "Speed test"])
    check(all.includes(wanted), "expert mode must say " + wanted, all);
};
scenarios.a_machine_nobody_met_says_so = async (browser, server) => {
  server.active = []; server.known = [];
  const page = await open(browser, server, "/node#" + A);
  check((await card(page)).includes("other machines pass messages on"), "how it stands", await card(page));
};
// A6: an identity chat has nothing on, with the app running.
scenarios.chat_knowing_nothing_leaves_the_card_standing = async (browser, server) => {
  server.app["chat.peer"] = () => null;
  server.app["contacts.find"] = () => null;
  server.app["fleet.relation"] = () => null;
  const page = await open(browser, server, "/node#" + A);
  check((await card(page)).includes("Test"), "the card must be drawn");
  await clean(page);
};
// A16: the apps are those running now, not those running when the page loaded.
scenarios.an_app_started_since_has_its_button_and_a_stopped_one_does_not = async (browser, server) => {
  const all = server.apps;
  server.apps = {contacts:all.contacts};
  const page = await open(browser, server, "/node#" + A);
  check(!(await page.locator('[data-nv-act="message"]').count()), "chat is not running");
  server.apps = {chat:all.chat};
  await page.evaluate((id) => NODEVIEW.mount("view", id, {}), A);
  await until("the button of the app started since", () => page.locator('[data-nv-act="message"]').count());
  server.apps = {contacts:all.contacts};
  await page.evaluate((id) => NODEVIEW.mount("view", id, {}), A);
  await until("no button for a stopped app", () => page.locator('[data-nv-act="message"]').count(),
              (count) => count === 0);
};
// S67: every value comes from a console that may be lying, `{html}` included.
scenarios.nothing_a_node_says_becomes_markup = async (browser, server) => {
  const html = {html:EVIL};
  server.active = [link({pseudo:EVIL, transport:EVIL, rtt_ms:EVIL, seen_ago:EVIL, malformed:EVIL,
    address_status:[{uri:EVIL, outcome:EVIL, detail:html, ago:EVIL, ms:EVIL}],
    link:{scheme:EVIL, remote:EVIL, dialled:"x" + EVIL, local:EVIL, direction:EVIL, since:EVIL,
          malformed:html, counters:{bytes_in:EVIL, bytes_out:EVIL},
          quality:{loss:EVIL, probes:EVIL, jitter_ms:html, samples_ms:[EVIL, 1, EVIL]},
          stats:{[EVIL]:html, plain:EVIL}}})];
  server.app["chat.peer"] = () => ({seen:true, contact:false, unread:EVIL});
  server.app["contacts.search"] = () => ({contacts:[{name:EVIL, nodes:[{id:B}]}]});
  server.app["fleet.relation"] = () => ({managed:true, operator:true, caps:[EVIL], operator_caps:[EVIL],
    allows:["invite"], waiting_on_them:true, asked_caps:[EVIL], capabilities:[{name:EVIL, description:EVIL}],
    logs:{policies:[EVIL], policy:EVIL, records:EVIL, following:true}});
  server.op["packages.held"] = () => ({results:[Object.assign({}, server.pkg,
    {id:EVIL, name:EVIL, version:EVIL})]});
  const page = await open(browser, server, "/node#" + A, {expert:true});
  for(const fold of await page.locator("#view details").all())
    await fold.evaluate((element) => { element.open = true; });
  await clean(page);
};
scenarios.a_measurement_that_is_markup_is_text = async (browser, server) => {
  server.op["node.speedtest"] = () => ({ok:true, transport:EVIL, seconds:EVIL, one_way_bps:EVIL,
    idle_ms:EVIL, rtt_ms:EVIL, loss_percent:EVIL, round_trip_bps:EVIL, best_ms:EVIL,
    lost_probes:EVIL, probes:EVIL, sent_bytes:EVIL, echoed_bytes:1});
  const page = await open(browser, server, "/node#" + A, {expert:true});
  await page.click('[data-nv-act="speedtest"]');
  await until("the figures", () => page.locator(".nv-speed .stat").count());
  await clean(page);
};
scenarios.a_shape_no_node_sends_is_said = async (browser, server) => {
  server.active = [link({address_status:{length:1}, link:{quality:{samples_ms:{}}, stats:[]}})];
  server.known = [{id:A, address_status:7}];
  const page = await open(browser, server, "/node#" + A, {bare:true});
  await until("words, not an endless wait", () => card(page),
              (seen) => /cannot be shown|alpha/i.test(seen));
};
// S70: a name is anybody's to take.
scenarios.a_stranger_wearing_a_contacts_name_is_marked = async (browser, server) => {
  server.app["contacts.search"] = () => ({contacts:[{name:"ÁLPHA", nodes:[{id:B}]}]});
  const page = await open(browser, server, "/node#" + A);
  const seen = await card(page);
  check(seen.includes("same name as your contact “ÁLPHA”"), "the warning", seen);
  check(seen.includes(A), "the identifier beside the name", seen);
};
scenarios.a_contact_is_called_what_its_person_calls_it = async (browser, server) => {
  server.app["contacts.find"] = () => ({contacts:[{name:"Ada", nodes:[{id:A}]}]});
  server.app["contacts.search"] = () => ({contacts:[{name:"alpha", nodes:[{id:B}]}]});
  const page = await open(browser, server, "/node#" + A);
  check(await text(page, ".nv-title") === "Ada", "the title is the saved name");
  const seen = await card(page);
  check(seen.includes("It calls itself “alpha”"), "its own name is said apart", seen);
  check(!seen.includes("same name as"), "a contact is not a stranger", seen);
};
scenarios.the_test_says_what_the_node_answered = async (browser, server) => {
  server.op["node.ping_node"] = () => ({reachable:false});
  const page = await open(browser, server, "/node#" + A);
  await page.click('[data-nv-act="ping"]');
  await until("no answer", () => card(page), (seen) => seen.includes("does not answer right now"));
  server.op["node.ping_node"] = () => ({reachable:true, rtt_ms:9, via:"direct"});
  await page.click('[data-nv-act="ping"]');
  await until("an answer", () => card(page), (seen) => seen.includes("This machine answers."));
};
scenarios.forget_names_the_machine_and_a_refusal_is_not_success = async (browser, server) => {
  server.op["node.forget"] = () => refuse("not now");
  const page = await open(browser, server, "/node#" + A);
  await page.click('[data-nv-act="forget"]');
  const asked = await text(page, "#confirm-dialog");
  check(asked.includes("alpha") && asked.includes("aaaa"), "the question names the machine", asked);
  await page.click("#confirm-ok");
  await until("the reason", () => card(page), (seen) => seen.includes("not now"));
  check(!(await toasts(page)).includes("forgotten"), "a refusal was announced as done");
};
// Three levels, and what is sent is exactly what is ticked behind them.
scenarios.asking_to_manage_is_three_levels = async (browser, server) => {
  const page = await open(browser, server, "/node#" + A);
  const ask = async (act) => {
    await page.click('[data-nv-act="enrol"]');
    await act();
    const before = server.sent("fleet.enrol").length;
    await page.click("#confirm-ok");
    const sent = await until("the request", async () => server.sent("fleet.enrol"),
                             (rows) => rows.length > before);
    return sent.pop().caps;
  };
  check(JSON.stringify(await ask(async () => {})) === '["status","logs","links"]', "see is the default");
  const maintain = await ask(() => page.check('#confirm-body [value="maintain"]'));
  check(maintain.includes("update") && !maintain.includes("shell") && !maintain.includes("full"),
        "maintain is no terminal", maintain);
  check(JSON.stringify(await ask(() => page.check('#confirm-body [type="radio"][value="full"]')))
        === '["full"]', "full control is full");
  const custom = await ask(async () => {
    await page.click("#confirm-body summary");
    const seen = await text(page, "#confirm-body");
    check(/The same as full control of the machine/.test(seen), "a terminal is full control", seen);
    await page.check('#confirm-body [value="docker"]');
    check(!(await page.locator('#confirm-body [type="radio"]:checked').count()),
          "a choice of one's own is none of the levels");
  });
  check(JSON.stringify(custom) === '["status","logs","links","docker"]', "what is ticked is sent", custom);
};
scenarios.rights_read_as_the_level_they_amount_to = async (browser, server) => {
  server.app["fleet.relation"] = () => ({managed:true, operator:true, caps:["status", "update"],
    operator_caps:["status", "docker"], allows:[], capabilities:[]});
  const page = await open(browser, server, "/node#" + A);
  const seen = await card(page);
  check(seen.includes("see and maintain it"), "what we hold", seen);
  check(seen.includes("full control of this machine"), "docker is full control", seen);
};
// Two rows pressed one after the other, the first answering last.
scenarios.the_last_machine_opened_is_the_one_drawn = async (browser, server) => {
  const page = await open(browser, server, "/node#" + A);
  const held = gate();
  let asked = 0;
  const said = server.op["apps.catalogue"];
  server.op["apps.catalogue"] = async () => { if(!asked++) await held.wait; return said(); };
  await page.evaluate(([a, b]) => { NODEVIEW.mount("view", a, {}); NODEVIEW.mount("view", b, {}); }, [B, C]);
  await until("the second", () => card(page), (seen) => seen.includes(C));
  held.open(); await pause(300);
  check((await card(page)).includes(C), "the first answer replaced the machine asked for last");
};

// ---- contacts ----------------------------------------------------------------
const contacts = (browser, server) => open(browser, server, "/contacts");
const pollNow = (page) => page.evaluate(() => poll());
// B22: a row just added is not painted away by the next read.
scenarios.a_node_being_added_survives_the_next_read = async (browser, server) => {
  const page = await contacts(browser, server);
  await page.click('.ct-row[data-id="c1"]');
  await page.click("#node-add");
  await pollNow(page);
  check(await page.locator(".ct-node").count() === 2, "the new row is gone");
};
scenarios.leaving_an_unsaved_contact_asks = async (browser, server) => {
  const page = await contacts(browser, server);
  await page.click('.ct-row[data-id="c1"]');
  await page.fill("#f-name", "Ada L");
  await page.click('.ct-row[data-id="c2"]');
  await until("the question", () => asking(page));
  await page.click("#confirm-cancel");
  check(await page.inputValue("#f-name") === "Ada L", "what was typed was thrown away");
  await page.click('.ct-row[data-id="c2"]');
  await page.click("#confirm-ok");
  await until("the other contact", () => page.inputValue("#f-name"), (seen) => seen === "Bo");
};
// B25: a slow answer to an earlier word.
scenarios.a_late_search_does_not_replace_the_later_one = async (browser, server) => {
  const held = gate();
  server.on["/api/contacts/people"] = async (query) => {
    if(query.q === "al"){ await held.wait; return {results:[{kind:"node", node:B, pseudo:"albert"}]}; }
    return {results:[{kind:"node", node:C, pseudo:"alice"}]};
  };
  const page = await contacts(browser, server);
  await page.click("#add");
  await page.fill("#people-q", "al");
  await until("the first word asked", async () => server.sent("/api/contacts/people").length);
  await page.fill("#people-q", "alice");
  await until("the second answer", () => text(page, "#people-rows"), (seen) => seen.includes("alice"));
  held.open(); await pause(300);
  await page.click('[data-a="pick"]');
  check(await page.inputValue('.ct-node [data-f="id"]') === C, "the wrong person was added");
};
scenarios.a_name_already_taken_is_marked_in_the_results = async (browser, server) => {
  server.on["/api/contacts/people"] = () => ({results:[{kind:"node", node:C, pseudo:"ada", like:"Ada"}]});
  const page = await contacts(browser, server);
  await page.click("#add");
  await page.fill("#people-q", "ada");
  const seen = await until("the row", () => text(page, "#people-rows"), (all) => all.includes("ada"));
  check(seen.includes("Same name as your contact “Ada”") && seen.includes("cccc"), "marked, with its id", seen);
};
scenarios.an_offer_says_who_with_the_identifier = async (browser, server) => {
  server.contacts.offers = [
    {book:"o1", from:B, name:"Team", role:"read", count:3, saved:"Bo", pseudo:"zed", like:""},
    {book:"o2", from:C, name:"Other", role:"write", count:1, saved:"", pseudo:"ada", like:"Ada"},
    {book:"o3", from:A, name:"Blank", role:"write", count:1, saved:"", pseudo:"", like:""}];
  const page = await contacts(browser, server);
  const rows = await page.locator(".ct-offer").allInnerTexts();
  check(rows[0].includes("Bo") && rows[0].includes("bbbb"), "the saved name and the id", rows[0]);
  check(rows[1].includes("Same name as your contact “Ada”") && rows[1].includes("cccc"), "the lookalike", rows[1]);
  check(rows[2].includes("a machine you do not know") && rows[2].includes("aaaa"), "a stranger", rows[2]);
};
// B34: the move is said done only when it was.
scenarios.a_refused_move_is_not_success = async (browser, server) => {
  server.on["/api/contacts/save"] = (body) => ({ok:true, contact:{id:"c1", name:body.name, note:"", nodes:body.nodes}});
  server.on["/api/contacts/move"] = () => ({ok:false, why:"full"});
  const page = await contacts(browser, server);
  await page.click('.ct-row[data-id="c1"]');
  await page.selectOption("#f-move", "b2");
  await page.click("#save");
  await until("the reason", () => text(page, "#editor-msg"), (seen) => seen.includes("not moved"));
  check(!(await toasts(page)).includes("is now in"), "a refused move was announced as done");
  server.on["/api/contacts/move"] = () => ({ok:true});
  await page.selectOption("#f-move", "b2");
  await page.click("#save");
  await until("where it went", () => toasts(page), (seen) => seen.includes("Ada is now in “Work”"));
};
const importing = async (page) => page.setInputFiles("#m-import",
  {name:"people.vcf", mimeType:"text/vcard", buffer:Buffer.from("BEGIN:VCARD\nEND:VCARD\n")});
scenarios.an_import_says_everything_it_left_out = async (browser, server) => {
  server.on["/api/contacts/import"] = () => ({ok:true, added:2, same:1, differ:1, full:3, details_dropped:2, more:true});
  const page = await contacts(browser, server);
  await importing(page);
  await until("the report", () => page.evaluate(() => document.querySelector("#report").open));
  const seen = await text(page, "#report");
  for(const wanted of ["2 contacts", "1 was already here", "with other machines", "3 did not fit",
                       "phone numbers", "first 1000"])
    check(seen.includes(wanted), "the report must say " + wanted, seen);
  await page.click('[data-shut="report"]');
  check(!(await page.evaluate(() => document.querySelector("#report").open)), "it must close");
};
scenarios.a_file_with_no_contact_says_so = async (browser, server) => {
  server.on["/api/contacts/import"] = () => ({ok:false, why:"no_cards"});
  const page = await contacts(browser, server);
  await importing(page);
  await until("the reason", () => toasts(page), (seen) => seen.includes("no contact in that file"));
};
scenarios.a_change_the_owner_has_not_received_is_marked = async (browser, server) => {
  server.contacts.unsent = ["c1"];
  const page = await contacts(browser, server);
  check((await text(page, '.ct-row[data-id="c1"]')).includes("Not sent yet"), "the row says it");
  check(!(await text(page, '.ct-row[data-id="c2"]')).includes("Not sent yet"), "only that row");
  await page.click('.ct-row[data-id="c1"]');
  check((await text(page, "#editor-msg")).includes("has not received this change"), "and explains it");
};
scenarios.what_a_contact_holds_is_text = async (browser, server) => {
  const row = clone(server.contacts.contacts[0]);
  Object.assign(server.contacts, {names:{[A]:EVIL, [B]:EVIL}, unsent:["c1"],
    books:[book("b1", EVIL, {members:{[B]:{state:EVIL, role:EVIL}}, shared:true, count:EVIL}), book("b2", EVIL)],
    contacts:[Object.assign(row, {name:EVIL, note:EVIL, nodes:[{id:A, label:EVIL}]})],
    offers:[{book:EVIL, from:EVIL, name:EVIL, role:EVIL, count:EVIL, saved:EVIL, pseudo:EVIL, like:EVIL}]});
  const page = await contacts(browser, server);
  await page.click(".ct-row");
  await page.click("#book-share");
  await clean(page);
};

// ---- packages ----------------------------------------------------------------
const pkg = (browser, server) => open(browser, server, "/package#" + PKG);
// B32: two contents under one version is a danger, in words.
scenarios.two_contents_under_one_version_is_a_danger = async (browser, server) => {
  server.pkg.equivocated = true;
  const page = await pkg(browser, server);
  check(await page.locator(".pkg-sub .badge.danger").count() === 1, "the badge is a danger");
  check((await card(page)).includes("do not install it before you know why"), "and says why");
  await page.click('[data-pkg-act="install"]');
  check((await text(page, "#confirm-dialog")).includes("do not install it"), "the question repeats it");
};
scenarios.a_refused_unsubscribe_is_not_success = async (browser, server) => {
  server.pkg.subscription = {id:PKG, auto:false, quorum:1};
  server.op["packages.subscribe"] = () => refuse("could not write");
  const page = await pkg(browser, server);
  await page.click('[data-pkg-act="watch"]');
  await until("the reason", () => card(page), (seen) => seen.includes("could not write"));
  check(await page.isChecked('[data-pkg-act="watch"]'), "the box must say what the node holds");
  check(!(await toasts(page)).includes("no longer"), "a refusal was announced as done");
};
scenarios.what_an_install_did_stays_on_screen = async (browser, server) => {
  server.op["packages.install"] = () => ({});
  const page = await pkg(browser, server);
  await page.click('[data-pkg-act="install"]');
  await page.click("#confirm-ok");
  await until("the outcome", () => text(page, "#pkg-status"), (seen) => seen.includes("Installed"));
  await pause(200);
  check((await text(page, "#pkg-status")).includes("tool 1.0"), "the outcome was painted away");
};
// The version shown is the one installed; 0.5.0 refuses that argument by name.
scenarios.the_version_shown_is_the_one_asked_for = async (browser, server) => {
  const asked = [];
  server.pkg.release = B;
  server.op["packages.install"] = (params) => {
    asked.push(params);
    return "release" in params && server.old ? refuse("unknown argument 'release'") : {};
  };
  for(server.old of [false, true]){
    const page = await pkg(browser, server);
    await page.click('[data-pkg-act="install"]');
    await page.click("#confirm-ok");
    await until("the outcome", () => text(page, "#pkg-status"), (seen) => seen.includes("Installed"));
  }
  check(asked.map((params) => params.release || "").join() === [B, B, ""].join(), JSON.stringify(asked));
};
// What replaces the program is a signed version, in Settings: not a package here.
scenarios.nmesh_itself_is_not_installed_from_a_package = async (browser, server) => {
  // Only a machine from before 0.5.0 files one.
  const page = await pkg(browser, server);
  server.pkg.kind = "core";
  await page.evaluate(() => draw());
  await until("the answer", () => text(page, "#view"), (seen) => seen.includes("Settings, Updates"));
  check(await page.locator("[data-pkg-act]").count() === 0, "something is offered");
  server.op["packages.held"] = () => ({results:[server.pkg, Object.assign({}, server.pkg, {id:B, kind:"app"})]});
  check(await page.evaluate(async (node) => (await PACKAGES.forNode(node, false)).length, A) === 1,
        "it is listed among the apps");
};
// A number of keys asked for elsewhere is not lowered by ticking a box here.
scenarios.how_many_keys_must_agree_is_kept = async (browser, server) => {
  server.pkg.subscription = {id:PKG, auto:false, quorum:3};
  let asked = null;
  server.op["packages.subscribe"] = (params) => { asked = params; return {}; };
  const page = await pkg(browser, server);
  await page.click('[data-pkg-act="auto"]');
  await until("the request", async () => asked, (seen) => !!seen);
  check(asked.quorum === 3, "asked for " + JSON.stringify(asked));
};
scenarios.what_a_package_says_is_text = async (browser, server) => {
  Object.assign(server.pkg, {name:EVIL, version:EVIL, notes:EVIL, signer_id:EVIL, node_id:EVIL, ts:EVIL,
    attesters:EVIL, agreeing:EVIL, needed:EVIL, subscription:{id:EVIL, auto:true, quorum:EVIL}});
  const page = await open(browser, server, "/package#" + PKG, {expert:true});
  await page.click('[data-pkg-act="install"]');
  await clean(page);
};

(async () => {
  const browser = await chromium.launch(
    {executablePath: process.env.NMESH_CHROMIUM || undefined});
  let failed = 0;
  for(const [name, run] of Object.entries(scenarios)){
    if(ONLY.length && !ONLY.includes(name)) continue;
    const server = new Console();
    const context = await browser.newContext();
    let error = "";
    try{
      await Promise.race([run(context, server), pause(30000).then(() => {
        throw new Error("the scenario hung");
      })]);
    }
    catch(problem){ error = String(problem.message || problem).split("\n").slice(0, 4).join(" | "); }
    await context.close().catch(() => {});
    if(error) failed++;
    console.log(JSON.stringify({name, ok:!error, error}));
  }
  await browser.close();
  process.exit(failed ? 1 : 0);
})();
